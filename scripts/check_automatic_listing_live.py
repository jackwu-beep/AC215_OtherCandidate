import argparse
import json
import os
from pathlib import Path
import sqlite3

import httpx


def verify(api, token, freeze_path, budget_path, output):
    frozen = json.loads(freeze_path.read_text())
    identity = frozen['goal_id']
    outcomes = []
    with httpx.Client(base_url=api, headers={'Authorization':'Bearer '+token}, timeout=20, trust_env=False) as client:
        response = client.get('/v1/goals/'+identity)
        response.raise_for_status()
        goal = response.json()
        assert goal['requirements_revision'] == frozen['requirements_revision']
        candidates = [c for c in goal['candidates'] if c['display_group']=='candidate'
            and not c.get('snapshot',{}).get('item',{}).get('unavailable_reason')]
        assert candidates
        for candidate in candidates:
            response = client.get('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id'])
            response.raise_for_status()
            record = response.json()['investigation']
            assert record, candidate['item_id']
            findings = {f['attribute']:f for f in record['result']['findings']}
            assert findings['storage_gb']['requirement_status']=='MET', candidate['item_id']
            assert findings['battery_health_pct']['requirement_status']=='UNKNOWN', candidate['item_id']
            tasks = [t for t in record['pending_tasks'] if t['status'] in ('PENDING','AWAITING_REPLY')]
            assert tasks, candidate['item_id']
            assert not any(record['checks'][i]['attribute']=='storage_gb' for t in tasks for i in t['check_ids']), candidate['item_id']
            assert not any('storage' in t['text'].lower() for t in tasks), candidate['item_id']
            assert any('90' in t['text'] for t in tasks), candidate['item_id']
            outcomes.append({'candidate_id':candidate['candidate_id'],'item_id':candidate['item_id'],'title':candidate['title'],
                'url':candidate['url'],'status':candidate['status'],'listing_fetched_at':candidate['snapshot']['fetched_at'],
                'listing_assessment':candidate['listing_assessment'],'findings':record['result']['findings'],'pending_tasks':tasks,
                'case_id':record['case_id'],'last_error':record['last_error']})
        assert goal['recommendations']==[]
    with sqlite3.connect(budget_path) as db:
        receipts = [json.loads(row[0]) for row in db.execute("SELECT costs.payload FROM costs JOIN calls ON costs.call_id=calls.id WHERE calls.kind='model' ORDER BY calls.id")]
        reserved = db.execute('SELECT SUM(reserved_usd) FROM costs').fetchone()[0]
    new = receipts[frozen['model_calls_before']:]
    cost = sum(((r.get('usage') or {}).get('prompt_tokens',0)*.30+(r.get('usage') or {}).get('completion_tokens',0)*1.20)/1000000 for r in new)
    report = {'status':'PASS','goal_id':identity,'requirements_revision':goal['requirements_revision'],
        'source':'Real eBay details and native model outputs; not independent market-quality labels',
        'available_matching_candidates':len(candidates),'all_have_automatic_case':True,'all_storage_met':True,
        'all_have_battery_evidence_question':True,'repeated_storage_questions':0,'purchase_recommendations_without_battery_proof':0,
        'new_model_calls':len(new),'estimated_new_model_cost_usd':cost,'usage_complete':all(bool(r.get('usage')) for r in new),
        'bounded_total_model_calls':frozen['total_model_call_limit'],'calls_used_total':len(receipts),'reserved_cost_usd':reserved,
        'hidden_mismatches':sum(c['display_group']=='hidden' for c in goal['candidates']),
        'unavailable':sum(bool(c.get('snapshot',{}).get('item',{}).get('unavailable_reason')) for c in goal['candidates']),
        'candidates':outcomes}
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return {k:v for k,v in report.items() if k!='candidates'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--api',default='http://127.0.0.1:18094')
    parser.add_argument('--freeze',type=Path,required=True)
    parser.add_argument('--budget',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.api,os.environ['IBB_TEST_ACCESS_TOKEN'],args.freeze,args.budget,args.output),ensure_ascii=False))
