import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT / 'services/app/src'), str(ROOT)]

from inspectbeforebuy_api.agent.tools import digest
from scripts.check_investigator_live import write
from scripts.check_role_recall_live import EVENT, LedgerModel, make_app, prepare


def run(folder):
    planner, reviewer, world, update, gold, budget = prepare(folder)
    if budget.remaining != 1 or (folder / 'diagnostic-review.json').exists():
        raise ValueError('exactly_one_final_review_call_required')
    target = folder / 'diagnostic-review'
    target.mkdir()
    shutil.copytree(folder / 'case', target / 'case')
    engine = make_app(target, LedgerModel(planner, 'planner', folder, budget),
        LedgerModel(reviewer, 'reviewer', folder, budget)).state.investigator
    identity = 'inv_' + digest(EVENT)[:32]
    before = engine.repo.get(identity)
    engine.repo.resume(identity, before['revision'], 'diagnose-budget-stopped-plan')
    job = engine.repo.claim('diagnostic-review-only')
    if not job:
        raise ValueError('review_job_missing')
    record = engine.repo.get(identity)
    engine.review_goals(record)
    result = engine.review(job, record)
    record['status'] = before['status']
    engine.repo.audit(job, 'diagnostic_review_only', {'original_case_unchanged': True}, result.model_dump(), 'SUCCEEDED')
    engine.repo.save(job, record, done=True)
    trace = engine.repo.trace(identity)
    report = {'scope': 'third real call: unchanged production reviewer on a copy of the actual budget-stopped state; not a completed purchase flow',
        'original_failed_flow_preserved': True, 'review': result.model_dump(), 'trace': trace,
        'provider_requests_total': 3 - budget.remaining, 'remaining': budget.remaining,
        'case_result_not_overridden': True, 'additional_seller_sends': 0}
    write(folder / 'diagnostic-review.json', report)
    print(json.dumps({key: report[key] for key in ('scope', 'review', 'provider_requests_total', 'remaining')}, ensure_ascii=False))


if __name__ == '__main__':
    run(Path(sys.argv[1]))
