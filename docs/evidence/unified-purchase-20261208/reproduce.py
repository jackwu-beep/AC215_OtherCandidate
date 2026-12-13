import json
from pathlib import Path
import sys

from test import test_investigator as fixtures
from test import test_unified_purchase as purchases

test = fixtures.InvestigatorTests()
test.setUp()
try:
    store = test.app.state.store
    old = purchases.UnifiedPurchaseTests.legacy(test)
    case = test.app.state.purchase_agent.pipeline.from_tracker(old['tracker_id'])
    repo = test.engine.repo
    # Controlled prior-result fixture; no paid model or seller call.
    with store.connect() as db:
        case.update(status='COMPLETE', result_fresh=True)
        repo._write(db, case)
    run = test.app.state.agent_repository.for_tracker(old['tracker_id'])
    response = test.client.post('/agent/runs/' + run['run_id'] + '/evidence', json={
        'event_id': 'new-battery', 'expected_revision': old['revision'],
        'message': 'The battery health is 87% on the actual offered phone.'})
    current = repo.get(case['case_id'])
    with store.connect() as db:
        rows = db.execute('SELECT payload FROM research_jobs WHERE case_id=? ORDER BY rowid', (case['case_id'],)).fetchall()
    report = {'http_status': response.status_code,
        'tracker_revision': store.get(old['tracker_id'])['revision'],
        'investigation_revision': current['revision'],
        'result_fresh': current['result_fresh'], 'status': current['status'],
        'evidence_texts': [e['text'] for e in current['evidence']],
        'job_revisions': [json.loads(r[0])['revision'] for r in rows],
        'fixture_model_calls': len(test.engine.model.calls),
        'worker_ticks_after_reply': 0}
    Path(sys.argv[1]).write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report))
finally:
    test.tearDown()
