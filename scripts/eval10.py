import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.eval10.dataset import write, load, validate, grade
from inspectbeforebuy_api.eval10.workspace import DATASET, budget_for, save_result, readiness, attach_image
from inspectbeforebuy_api.eval10.budget import MODEL
from inspectbeforebuy_api.config_env import read_env_file
from inspectbeforebuy_api.llm import JsonModel, ModelSettings


def live_settings(budget):
    env = {**read_env_file(budget.path.parents[2] / '.env'), **os.environ}
    return ModelSettings.from_env(env=env)


def smoke(budget, data):
    settings = live_settings(budget)
    if settings.provider != 'vertex' or settings.model != MODEL or not settings.configured:
        raise ValueError('请先配置项目原有 Vertex DeepSeek；不会自动切换其他付费模型')
    with patch.dict(os.environ, {'IBB_EVAL10_BUDGET_DB': str(budget.path), 'IBB_EVAL10_PHASE': 'smoke'}):
        model = JsonModel(replace(settings, max_output_tokens=256, timeout=45))
        with patch.dict(os.environ, {'IBB_EVAL10_LABEL': 'minimal_json'}):
            answer = model.complete([{'role': 'user', 'content': 'Return exactly this JSON object: {"status":"OK"}'}])
        if answer.data != {'status': 'OK'}:
            raise ValueError('smoke_json_mismatch')
        save_result(budget, 'connection', 'smoke', {'check': 'real_provider_json', 'passed': True,
            'provider_request_id': answer.request_id, 'usage': answer.usage})
        task = data['tasks'][0]
        with patch.dict(os.environ, {'IBB_EVAL10_LABEL': 'dataset_decision'}):
            answer = model.complete([{'role': 'system', 'content': 'Select a listing only if all public requirements are met. '
                'Return JSON with outcome (BUY_READY, NO_SUITABLE_OPTION, INSUFFICIENT_EVIDENCE), listing_id and a short reason. '
                'Use only provided facts. This is a synthetic connectivity probe.'},
                {'role': 'user', 'content': json.dumps(task['public'], ensure_ascii=False)}])
        scored = grade(task, answer.data)
        save_result(budget, task['task_id'], 'smoke', {'check': 'dataset_decision', 'answer': answer.data,
            'grade': scored, 'provider_request_id': answer.request_id, 'usage': answer.usage})
        if not scored['passed']:
            raise ValueError('smoke_dataset_decision_mismatch')
        production_goal_probe(budget, settings, task)


def production_goal_probe(budget, settings, task):
    from inspectbeforebuy_api.purchase_goal_worker import GoalWorker
    from inspectbeforebuy_api.tracking_store import Store
    from inspectbeforebuy_api.staging import StagingModel
    from inspectbeforebuy_api.research_sources import FixtureSources
    with tempfile.TemporaryDirectory(prefix='ibb-eval10-probe-') as temp, patch.dict(os.environ, {
            'IBB_DATABASE_URL': '', 'IBB_GCS_BUCKET': '', 'IBB_EVAL10_LABEL': 'production_goal_planning'}):
        worker = GoalWorker(Store(temp), goal_model=JsonModel(replace(settings, max_output_tokens=1024, timeout=60)),
            planner_model=StagingModel(), reviewer_model=StagingModel(), market=object(), sources=FixtureSources([]))
        goal = worker.repo.create('eval-smoke', {'event_id': 'probe', 'request': task['public']['request'],
            'budget_scope': 'before_tax', 'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd',
                'operator': 'lte', 'target': 220, 'evidence_kind': 'seller_statement'}], 'is_simulated': True})
        worker.run_once()
        calls = worker.repo.requests('eval-smoke', goal['goal_id'])
        current = worker.repo.get('eval-smoke', goal['goal_id'])
        passed = len(calls) == 1 and calls[0]['status'] == 'SUCCEEDED' and not current.get('last_error') and current['phase'] == 'DISCOVERING'
        save_result(budget, task['task_id'], 'smoke', {'check': 'production_goal_planning', 'passed': passed,
            'phase': current['phase'], 'last_error': current.get('last_error'), 'model_requests': len(calls),
            'scope': 'one_real_goal_planning_step; marketplace and remaining roles are not run'})
        if not passed:
            raise ValueError('smoke_production_goal_planning_failed')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['prepare', 'status', 'validate', 'smoke', 'screen', 'finish-dev', 'images', 'cache-report', 'cache-probe'])
    parser.add_argument('--run', action='store_true')
    parser.add_argument('--tasks', nargs='+')
    parser.add_argument('--hold-images', action='store_true')
    parser.add_argument('--attempt', default='')
    parser.add_argument('--timeout', type=int, default=60)
    parser.add_argument('--packet-directory', type=Path, default=ROOT / 'docs/evidence/eval10-screen-claim-20261116')
    args = parser.parse_args()
    if not 15 <= args.timeout <= 180:
        raise ValueError('model_timeout_must_be_between_15_and_180_seconds')
    if args.tasks is None:
        args.tasks = ['D002', 'D003', 'D005', 'D007', 'D008', 'D009', 'D010'] if args.command == 'finish-dev' else ['D001', 'D004', 'D006']
    budget = budget_for()
    if args.command == 'prepare':
        binding = ROOT / '.eval10-campaign'
        if binding.exists() and (json.loads(binding.read_text())['database'] != str(budget.path) or not budget.path.is_file()):
            raise ValueError('existing_campaign_binding_requires_original_ledger')
        data = write(DATASET)
        status = budget.initialize()
        binding.write_text(json.dumps({'database': str(budget.path)}) + '\n')
        print(json.dumps({'dataset': validate(data), 'budget': status}, ensure_ascii=False, indent=2))
        return
    data = load(DATASET)
    if args.command == 'validate':
        print(json.dumps(validate(data), ensure_ascii=False, indent=2))
    elif args.command == 'status':
        print(json.dumps({'budget': budget.status(), 'readiness': readiness(budget, data)}, ensure_ascii=False, indent=2))
    elif args.command == 'cache-report':
        from inspectbeforebuy_api.eval10.cache_report import packet_report
        print(json.dumps(packet_report(args.packet_directory), ensure_ascii=False, indent=2))
    elif args.command == 'cache-probe':
        if not args.run:
            print(json.dumps({'mode': 'preview_no_provider_calls', 'maximum_calls': 4, 'maximum_usd': .03,
                'method': 'before-first, before-repeat, after-first, after-repeat', 'formal_evaluation_run': False}))
            return
        from inspectbeforebuy_api.eval10.cache_probe import run_probe
        from datetime import datetime, timezone
        settings = live_settings(budget)
        directory = ROOT / 'docs/evidence' / ('eval10-cache-probe-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
        summary = run_probe(budget, settings, args.packet_directory / 'D004-model-requests.json', directory)
        print(json.dumps({'directory': str(directory), 'rows': [{k: v for k, v in row.items() if k != 'capture'} for row in summary['rows']],
            'budget': summary['budget_after'], 'formal_evaluation_run': False}, ensure_ascii=False, indent=2))
    elif args.command == 'images':
        paths = {asset['asset_id']: DATASET.parents[1] / 'generated' / (asset['asset_id'] + '.png') for asset in data['assets']}
        available = {key: path for key, path in paths.items() if path.is_file()}
        output = {'mode': 'attach_generated_images' if args.run else 'preview_no_changes',
            'available': list(available), 'missing': sorted(set(paths) - set(available)), 'provider_calls': 0}
        if args.run:
            output['sha256'] = {key: attach_image(budget, key, path.read_bytes(), data) for key, path in available.items()}
        print(json.dumps(output, ensure_ascii=False, indent=2))
    elif args.command in ('screen', 'finish-dev'):
        from inspectbeforebuy_api.eval10.development import DevelopmentRunner, REMAINING
        finishing = args.command == 'finish-dev'
        selected = [t for t in data['tasks'] if t['task_id'] in args.tasks]
        if len(args.tasks) != len(set(args.tasks)) or len(selected) != len(args.tasks) or any(t['split'] != 'development' for t in selected):
            raise ValueError('unique_development_tasks_required')
        if finishing and not set(args.tasks).issubset(REMAINING) or not finishing and len(selected) > 3:
            raise ValueError('remaining_seven_or_three_screening_tasks_required')
        attempt = (args.attempt or 'development-completion-v1') if finishing else args.attempt
        if not args.run:
            print(json.dumps({'mode': 'preview_no_provider_calls', 'tasks': args.tasks,
                'attempt': attempt or 'initial', 'hold_images': args.hold_images, 'phase_lifetime_limit_usd': .50,
                'phase_lifetime_max_requests': 64 if finishing else 48, 'formal_evaluation_run': False}, ensure_ascii=False, indent=2))
            return
        from inspectbeforebuy_api.eval10.partial import PartialRunner
        settings = live_settings(budget)
        if settings.provider != 'vertex' or settings.model != MODEL or not settings.configured:
            raise ValueError('configured_project_deepseek_required')
        budget.initialize()
        if not finishing:
            budget.allow_screening()
        runner = (DevelopmentRunner if finishing else PartialRunner)(budget, data, attempt=attempt)
        models = [JsonModel(replace(settings, max_output_tokens=4096, timeout=args.timeout)) for _ in range(3)]
        runs = []
        for task_id in args.tasks:
            try:
                run = runner.advance(task_id, models, hold_images=args.hold_images)
            except Exception as error:
                identity = runner.identity(next(t for t in selected if t['task_id'] == task_id))
                run = runner.get(identity)
                if run:
                    runner.save(run, 'NEEDS_REVIEW')
                    runner.log(run, 'execution_error', {'type': type(error).__name__, 'error': str(error)[:300]})
                raise
            runs.append({'task_id': task_id, 'state': run['state'], 'payload': run['payload']})
        print(json.dumps({'runs': runs, 'formal_evaluation_run': False, 'budget': budget.status()}, ensure_ascii=False, indent=2))
    elif not args.run:
        settings = live_settings(budget)
        print(json.dumps({'mode': 'preview_no_provider_calls', 'model': settings.public(),
            'maximum_smoke_requests': 3, 'maximum_smoke_usd': .03, 'formal_enabled': False}, ensure_ascii=False, indent=2))
    else:
        try:
            smoke(budget, data)
        except Exception as error:
            save_result(budget, 'connection', 'smoke', {'passed': False, 'error': type(error).__name__ + ':' + str(error).split(':')[0]})
            print(json.dumps({'passed': False, 'error': type(error).__name__ + ':' + str(error).split(':')[0],
                'budget': budget.status()}, ensure_ascii=False, indent=2))
            raise SystemExit(1) from None
        print(json.dumps({'passed': True, 'formal_evaluation_run': False, 'budget': budget.status()}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
