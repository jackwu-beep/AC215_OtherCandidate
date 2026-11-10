import copy
import json
from pathlib import Path
from inspectbeforebuy_api.goal_input import analyze
from inspectbeforebuy_api.spec_conditions import scan
from inspectbeforebuy_api.spec_evidence import suggestions
from inspectbeforebuy_api.goal_listing_assessment import listing_claims
from inspectbeforebuy_api.goal_scope import scope,search_key
from inspectbeforebuy_app.goal_refresh import signature

results=[]
def check(group,name,input,expected,action,judge,kind='defect'):
 try:
  actual=action()
  ok=bool(judge(actual))
 except Exception as error:
  actual={'exception':type(error).__name__,'message':str(error)}
  ok=False
 results.append(dict(group=group,name=name,input=input,expected=expected,actual=actual,passed=ok,kind=kind))

def buyer(text,category='phone'):
 d=analyze({'request':text,'search_query':text,'category':category,'conditions':[]})
 return {k:d[k] for k in ('ready','requirements','clarifications')}
def has(d,attribute,target,operator='eq'):
 return d['ready'] and any(r['attribute']==attribute and r['target']==target and r['operator']==operator for r in d['requirements'])
def row(text,cat,attr,target,op='eq'):
 check('buyer',text,text,{'attribute':attr,'target':target,'operator':op},lambda:buyer(text,cat),lambda d:has(d,attr,target,op))
def unsafe_buyer(text,cat='phone',kind='defect'):
 check('buyer',text,text,'clarification required; do not activate an incorrect filter',lambda:buyer(text,cat),lambda d:not d['ready'],kind)

for raw in ['512G','512GB','５１２ＧＢ']:
 row('iPhone 15 Pro '+raw,'phone','storage_gb',512)
row('MacBook Air M2 16G RAM 1T SSD','computer','storage_gb',1000)
row('Nikon Z6 II shutter count under 20k','camera','shutter_count',20000,'lt')
row('相机快门不超过2万次','camera','shutter_count',20000,'lte')
row('phone not unlocked','phone','carrier_unlocked',False)
row('phone not carrier locked','phone','carrier_unlocked',True)
row('phone not network unlocked','phone','carrier_unlocked',False)
row('iPhone 15 Pro storage 512GB minimum','phone','storage_gb',512,'gte')
row('phone battery health no less than 90%','phone','battery_health_pct',90,'gte')
row('MacBook no more than 16GB RAM','computer','memory_gb',16,'lte')
row('phone battery health no more than 90%','phone','battery_health_pct',90,'lte')
row('Nikon Z6 II no lens included','camera','lens_included',False)
check('buyer','Nikon Z6 II without lens cap','Nikon Z6 II without lens cap','do not infer lens inclusion from a lens-cap statement',lambda:buyer('Nikon Z6 II without lens cap','camera'),lambda d:not any(r['attribute']=='lens_included' for r in d['requirements']))
unsafe_buyer('phone battery health >90% and <95%')
row('phone battery health >=90% and <=95%','phone','battery_health_pct',[90,95],'between')
row('MacBook RAM16GB SSD512GB VRAM8GB','computer','memory_gb',16)
for text,cat in [('phone storage 128-256-512GB','phone'),('phone storage 128GB to 256GB to 512GB','phone'),
 ('phone storage 1,5GB plus RAM 16GB','phone'),('MacBook storage 1,5GB RAM 16GB','computer'),
 ('phone not 512GB','phone'),('MacBook storage not 512GB','computer'),
 ('phone 512GB preferred','phone'),('phone 512GB optional','phone'),('phone 512GB or more if cheap','phone'),
 ('phone 512GB not required','phone'),('MacBook 2x1TB SSD','computer'),('MacBook storage 128 to 512GB or 1TB','computer')]:
 unsafe_buyer(text,cat)
for text,cat in [('iPhone 15 Pro must be blue','phone'),('iPhone 15 Pro must support eSIM','phone'),
 ('Nikon Z6 II must have clean sensor','camera'),('laptop must have touchscreen','computer')]:
 unsafe_buyer(text,cat,'unsupported_condition')

scopes=[
 ('iPhone 15 Pro 512GB','iPhone 15 Pro 512GB','MATCH'),
 ('iPhone 15 Pro 512GB','iPhone 15 Pro 128GB','MISMATCH'),
 ('MacBook Air M2','MacBook Pro M2','MISMATCH'),
 ('Nikon Z6 Mark II','Nikon Z6 II','MATCH'),
 ('Nikon Z6 II','Nikon Z6 III','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro Max','MISMATCH'),
 ('Samsung Galaxy S24+','Samsung Galaxy S24','MISMATCH'),
 ('Samsung Galaxy S24 Plus','Samsung Galaxy S24+','MATCH'),
 ('Pixel 9 Pro','Google Pixel 9 Pro Fold','MISMATCH'),
 ('ThinkPad T14 Gen 3','Lenovo ThinkPad T14 Gen 2','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro replacement screen','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro dummy display phone','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro parts or repair','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro / iPhone 14 Pro','UNCERTAIN'),
 ('Nikon Z6 II','Nikon Z6 II / Z6 III body','UNCERTAIN'),
 ('MacBook Air M2','MacBook Air M2 M3 select model','UNCERTAIN'),
 ('iPhone 15 Pro','iPhone 15 Pro case','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro BOX ONLY','MISMATCH'),
 ('iPhone 15 Pro','Replacement screen for iPhone 15 Pro','MISMATCH'),
 ('Sony A7C II','Sony A7C II cage','MISMATCH'),
 ('iPhone 15 Pro','iPhone 15 Pro battery','MISMATCH'),
]
for query,title,status in scopes:
 check('scope',title,{'query':query,'title':title},status,lambda q=query,t=title:scope({'search_query':q,'requirements':[]},{'title':t}),lambda d,s=status:d['status']==s)

attrs={'storage_gb','memory_gb','video_memory_gb','battery_health_pct','shutter_count','carrier_unlocked','lens_included'}
for text,expected in [('Storage: 1TB',{'storage_gb':1000}),('Battery health: 90%',{'battery_health_pct':90}),
 ('RAM: 16GB; Graphics memory: 8GB',{'memory_gb':16,'video_memory_gb':8}),
 ('Battery health: 90 mAh',{}),('Battery health: 90% or 85%',{}),('Maybe battery health: 90%',{}),
 ('Is carrier unlocked?',{}),('Please confirm lens included',{}),('Carrier unlocked: yes?',{}),
 ('Battery health: 90%?',{}),('Battery health: 90% on my old phone',{}),
 ('Battery health: 90% before battery replacement',{}),('Battery health: 90% last year',{}),
 ('Battery health: 90% is guaranteed',{}),('Battery health: 90% not measured',{}),
 ('It is not true that carrier unlocked: yes',{}),('Seller has not confirmed carrier unlocked',{}),
 ('Storage: 512GB, RAM: 16GB',{'storage_gb':512,'memory_gb':16}),
 ('8GB VRAM and 16GB RAM',{'video_memory_gb':8,'memory_gb':16})]:
 check('evidence',text,text,expected,lambda t=text:suggestions(t,attrs),lambda d,e=expected:{r['attribute']:r['value'] for r in d[0]}==e)
for text,attr,expected in [('Laptop 16GB RAM 512GB SSD 8GB VRAM','storage_gb',512),
 ('Laptop supports storage up to 1TB','storage_gb',None),('Laptop expandable storage up to 1TB','storage_gb',None),
 ('Phone 512GB iCloud included','storage_gb',None),('Laptop supports RAM up to 32GB','memory_gb',None),
 ('Laptop RAM not 16GB','memory_gb',None),('Laptop storage 512GB minimum','storage_gb',None),
 ('Laptop 2x1TB SSD','storage_gb',None)]:
 check('listing_fact',text,text,{'attribute':attr,'value':expected},lambda t=text:listing_claims({'title':t}),lambda d,a=attr,e=expected:d.get(a,{}).get('value')==e)

pairs=[('iPhone 15 Pro 512GB','IPHONE 15 PRO 512g',True),('Galaxy S24+','Galaxy S24',False),
 ('Pixel 9 Pro','Pixel 9 Pro Fold',False),('ThinkPad T14 Gen 2','ThinkPad T14 Gen 3',False),
 ('MacBook Air M2','MacBook Air M3',False),('iPhone 15 Pro blue','iPhone 15 Pro red',False)]
for first,second,same in pairs:
 check('query_reuse',first+' / '+second,[first,second],same,lambda a=first,b=second:search_key(a)==search_key(b),lambda d,e=same:d==e)

g={'goal_id':'g','candidates':[{'candidate_id':'a','status':'WAITING','investigation_summary':{'revision':1,'evidence':[]},'snapshot':{'item':{'title':'Phone 512GB'},'sha256':'a'}}]}
for name,change,expected in [('evidence',lambda d:d['candidates'][0]['investigation_summary']['evidence'].append({'value':90}),True),
 ('receipt_only',lambda d:d['candidates'][0]['investigation_summary'].update(revision=2),False),
 ('real_title',lambda d:d['candidates'][0]['snapshot']['item'].update(title='Phone 128GB'),True)]:
 def action(change=change):
  other=copy.deepcopy(g);change(other);return signature(g)!=signature(other)
 check('ui_refresh',name,name,expected,action,lambda d,e=expected:d==e)

out=Path('docs/evidence/ms3-edgecase-audit-20261109/results.json')
out.write_text(json.dumps({'summary':{'total':len(results),'passed':sum(r['passed'] for r in results),'failed':sum(not r['passed'] for r in results)},'cases':results},ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'total':len(results),'failed':sum(not r['passed'] for r in results)},ensure_ascii=False))
for row in results:
 if not row['passed']:print(json.dumps(row,ensure_ascii=False))
