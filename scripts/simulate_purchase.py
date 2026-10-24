"""Run two isolated purchase episodes; --live allows at most three model calls."""
import argparse
import json
from pathlib import Path
import socket
import ssl
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.llm import JsonModel, ModelSettings
from inspectbeforebuy_api.simulation import EpisodeRunner, ModelBudget, PurchaseAgentAdapter, load_scenario


def preflight(model):
    settings = model.settings
    if (settings.provider, settings.google_project, settings.google_region, settings.model) != (
            'vertex', 'ac215-508614', 'global', 'deepseek-ai/deepseek-v4.1-flash-maas'):
        raise ValueError('live simulation requires the requested Vertex project, region and model')
    for host in ('oauth2.googleapis.com', 'aiplatform.googleapis.com'):
        socket.getaddrinfo(host, 443)
        with socket.create_connection((host, 443), timeout=15) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host):
                pass
    if not model.token_provider():
        raise ValueError('OAuth did not return a token')
    print(json.dumps({'preflight': 'passed', 'dns_https_oauth': True,
                      'project': settings.google_project, 'model': settings.model, 'token_disclosed': False}))


def run(args, root, model):
    statuses = []
    for index, name in enumerate(('case_a', 'case_b'), 1):
        scenario = load_scenario(args.scenarios, name,
            order=args.order if name == 'case_a' else None,
            reply=args.reply if name == 'case_b' else None)
        with PurchaseAgentAdapter(root / ('case-' + str(index)), model=model) as adapter:
            runner = EpisodeRunner(adapter, scenario, require_model=args.live,
                                   crash_before_plan=args.crash_before_plan)
            result = runner.run()
            statuses.append(result['status'])
            print(json.dumps({'scenario': name, **result}, ensure_ascii=False, indent=2))
            if result['status'] != 'passed':
                break
    return 0 if statuses == ['passed', 'passed'] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--order', choices=('human_first', 'seller_first'), default='human_first')
    parser.add_argument('--reply', choices=('sentence', 'bare'), default='sentence')
    parser.add_argument('--crash-before-plan', action='store_true')
    parser.add_argument('--storage-root', type=Path)
    parser.add_argument('--scenarios', type=Path, default=ROOT / 'test/fixtures/purchase_simulation/v1.json')
    args = parser.parse_args()
    if args.storage_root and args.storage_root.exists():
        parser.error('storage root must be a new directory; existing evidence is preserved')
    model = JsonModel(ModelSettings.from_env() if args.live else ModelSettings())
    budget = ModelBudget(model, 3) if args.live else model
    try:
        if args.live:
            preflight(model)
        if args.storage_root:
            result = run(args, args.storage_root.resolve(), budget)
        else:
            with tempfile.TemporaryDirectory(prefix='ibb-simulation-') as directory:
                result = run(args, Path(directory), budget)
    finally:
        calls = budget.calls if args.live else []
        print(json.dumps({'round_model_calls': len(calls), 'round_maximum_model_calls': 3,
            'usage': {k: sum(c.get('usage', {}).get(k, 0) for c in calls)
                      for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')},
            'provider_request_ids': [c.get('provider_request_id') for c in calls]}, indent=2))
    return result


if __name__ == '__main__':
    raise SystemExit(main())
