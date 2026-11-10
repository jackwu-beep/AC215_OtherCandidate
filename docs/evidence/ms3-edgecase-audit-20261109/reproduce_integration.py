import json
from pathlib import Path
from test.test_goal_shopping_controls import ShoppingApiTests
from inspectbeforebuy_api.ebay import normalize_item
from inspectbeforebuy_api.agent.tools import digest

results=[]
for query,title,category,conditions in [
 ('iPhone 15 Pro','iPhone 15 Pro replacement screen','phone',[]),
 ('Samsung Galaxy S24+','Samsung Galaxy S24','phone',[]),
 ('iPhone 15 Pro','iPhone 15 Pro / iPhone 14 Pro','phone',[]),
 ('Laptop RAM 32GB','Laptop supports RAM up to 32GB','computer',[{'requirement_id':'ram','attribute':'memory_gb','operator':'eq','target':32,'evidence_kind':'seller_statement'}]),
 ('iPhone 15 Pro','iPhone 15 Pro','phone',[{'requirement_id':'battery','attribute':'battery_health_pct','operator':'gte','target':90,'evidence_kind':'observation'}]),
]:
 f=ShoppingApiTests();f.setUp()
 try:
  for snapshot in f.market.items.values():
   raw=snapshot['raw'];raw['title']=title
   snapshot.update(item=normalize_item(raw),sha256=digest(raw))
  conditions=[{'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':200,'evidence_kind':'seller_statement'},*conditions]
  response=f.client.post('/v1/goals',json={'event_id':'edge','request':query,'search_query':query,'category':category,'budget_scope':'before_tax','conditions_confirmed':True,'requirements':conditions})
  created=response.json();identity=created['goal_id'];f.drain()
  goal=f.view(identity)
  row={'query':query,'title':title,'initial_recommendations':len(goal['recommendations']),'candidates':[{'id':c['candidate_id'],'status':c['status'],'suitability':(c.get('result') or {}).get('suitability'),'scope':c.get('query_scope')} for c in goal['candidates']]}
  if any(r['attribute']=='battery_health_pct' for r in conditions):
   candidate=f.worker.repo.candidates('alice',identity)[0]
   detail=f.service.detail('alice',identity,candidate['candidate_id'])
   record=detail['investigation']
   observation=f.client.post('/v1/goals/'+identity+'/candidates/'+candidate['candidate_id']+'/observations',json={'event_id':'question-not-measurement','expected_revision':f.view(identity)['revision'],'text':'Battery health: 90%?','kind':'observation'})
   row['question_observation_status']=observation.status_code
   row['question_observation_response']=observation.json() if observation.status_code!=200 else {'accepted':True}
   f.drain()
   row['after_question_recommendations']=len(f.view(identity)['recommendations'])
   row['saved_question_evidence']=[{k:e.get(k) for k in ('attribute','value','kind','text','certainty','time')} for e in f.service.detail('alice',identity,candidate['candidate_id'])['investigation']['evidence'] if '?' in e.get('text','')]
  results.append(row)
 finally:f.tearDown()

f=ShoppingApiTests();f.setUp()
try:
 for text,category in [('phone storage 128GB to 256GB to 512GB','phone'),('MacBook storage 1,5GB RAM 16GB','computer'),('iPhone 15 Pro must support eSIM','phone')]:
  resp=f.client.post('/v1/input/preview',json={'request':text,'search_query':text,'category':category,'conditions':[]})
  data=resp.json()
  results.append({'preview_request':text,'status':resp.status_code,'response':data if resp.status_code!=200 else {k:data[k] for k in ('ready','requirements','clarifications','purchase_notes')}})
finally:f.tearDown()
Path('docs/evidence/ms3-edgecase-audit-20261109/integration-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n')
print('Integration cases:',len(results))
