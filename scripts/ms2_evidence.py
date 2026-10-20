"""Capture real retrieval and dated Compose status; no credentials or LLM calls."""
import json
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.versioning_common import now, write


def capture():
    folder=ROOT/'docs/evidence/ms2'
    folder.mkdir(parents=True,exist_ok=True)
    query={'query':'How should I check battery maximum capacity and screen condition before buying a used iPhone on eBay?',
           'top_k':5}
    code='''import json,sys,urllib.request
request=urllib.request.Request('http://api:8000/retrieve',sys.argv[1].encode(),{'Content-Type':'application/json'})
print(json.dumps(json.load(urllib.request.urlopen(request,timeout=120))))
'''
    response=json.loads(subprocess.check_output(['docker','compose','exec','-T','api','python','-c',code,json.dumps(query)],cwd=ROOT,text=True))
    publishers={r['publisher'] for r in response['results']}
    if not {'apple','ebay'} <= publishers: raise ValueError('example must retrieve both Apple and eBay guidance')
    if response['evidence_scope']!='general_guidance_only': raise ValueError('guidance scope changed')
    write(folder/'rag_example.json',{'captured_at':now(),'example_kind':'real retrieval; manually written grounded answer',
          'query':query,'retrieval':response,
          'answer':'Ask for a readable Battery Health screenshot showing Maximum Capacity and confirm it belongs to the offered phone. '
                   'Review clear screen photos for cracks and other wear, and compare the observed condition with the advertised eBay condition. '
                   'These references explain what to inspect; they do not verify this listing, establish its battery percentage, or establish offered-unit association.',
          'answer_sources':[{'chunk_id':r['chunk_id'],'url':r['source_url']} for r in response['results']],
          'llm_called':False})
    lines=subprocess.check_output(['docker','compose','ps','--format','json'],cwd=ROOT,text=True).splitlines()
    services=[]
    for line in lines:
        row=json.loads(line)
        services.append({k:row.get(k) for k in ('Service','Name','State','Health','Status','Ports','Image')})
    if len(services)!=5 or any(s['State']!='running' for s in services): raise ValueError('five services must be running')
    write(folder/'containers.json',{'captured_at':now(),'services':services})
    # Honest rendering of recorded CLI output, suitable for a browser screenshot.
    # This is not a fabricated Docker Desktop UI.
    import html
    heading='SERVICE  STATE    HEALTH    PUBLISHED PORTS\n'
    text=heading+'\n'.join(f"{s['Service']:<8} {s['State']:<8} {(s['Health'] or 'not configured'):<15} {s['Ports']}" for s in services)
    (folder/'containers.html').write_text('<!doctype html><meta charset="utf-8"><title>InspectBeforeBuy — Docker Compose status</title>'
        '<style>body{background:#111827;color:#e5e7eb;font:20px system-ui;padding:52px}h1{font-size:30px;color:#93c5fd}'
        'pre{background:#1f2937;padding:26px;line-height:1.8;border-radius:12px;font-size:17px}small{color:#9ca3af}</style>'
        '<h1>InspectBeforeBuy · five running containers</h1><p>Actual Docker Compose CLI status</p><pre>'+
        html.escape(text)+'</pre><small>Captured '+html.escape(now())+
        ' · docker compose ps --format json<br>Rendered CLI output; this is not the Docker Desktop interface.</small>')
    print(json.dumps({'rag_publishers':sorted(publishers),'services':len(services),'output':str(folder)},indent=2))


if __name__=='__main__': capture()
