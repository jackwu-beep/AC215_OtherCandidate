import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    env = dict(os.environ)
    sys.path.insert(0, str(ROOT / 'services/api/src'))
    from inspectbeforebuy_api.traceroot_monitor import load_checkout_credentials
    load_checkout_credentials(ROOT, env)
    allow = {'DEEPSEEK_API_KEY','OPENAI_API_KEY','LLM_API_KEY','LLM_PROVIDER','LLM_MODEL','LLM_BASE_URL',
             'LLM_AUTH_MODE','LLM_GOOGLE_PROJECT','LLM_GOOGLE_REGION','LLM_GOOGLE_ACCOUNT','LLM_GCLOUD_COMMAND','IBB_CODE_REF',
             'GOOGLE_CLOUD_PROJECT','GOOGLE_CLOUD_LOCATION','IBB_ENV_FILE',
             'LLM_TIMEOUT_SECONDS','LLM_MAX_OUTPUT_TOKENS','LLM_JSON_MODE','LLM_CALL_COST_CEILING_USD',
             'API_PORT','APP_PORT','RAG_PORT','VISION_PORT',
             'IBB_DATABASE_URL','IBB_DATABASE_SCHEMA','IBB_GCS_BUCKET','IBB_GCS_PREFIX','GCS_AUTH_MODE','GOOGLE_APPLICATION_CREDENTIALS','OCR_LANG',
             'EBAY_ENVIRONMENT','EBAY_MARKETPLACE_ID','EBAY_CLIENT_ID','EBAY_CLIENT_SECRET'}
    config = ROOT / '.env'
    if config.exists():
        for line in config.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key,value = line.split('=',1)
                if key.strip() in allow:
                    env.setdefault(key.strip(),value.strip().strip('\"\''))
    api_port, app_port = int(env.get('API_PORT','8000')), int(env.get('APP_PORT','8501'))
    rag_port, vision_port = int(env.get('RAG_PORT','8001')), int(env.get('VISION_PORT','8002'))
    env.update(PYTHONPATH=os.pathsep.join([str(ROOT/'services/api/src'),str(ROOT/'services/app/src'),str(ROOT/'services/rag/src'),str(ROOT/'services/vision/src'),str(ROOT)]),
        RAG_ROOT=str(ROOT),QDRANT_LOCAL_PATH=str(ROOT/'data/cache/qdrant_native'),TRACKING_ROOT=str(ROOT/'data/runtime'),
        VISION_ROOT=str(ROOT),VISION_URL=f'http://127.0.0.1:{vision_port}',RAG_URL=f'http://127.0.0.1:{rag_port}',API_URL=f'http://127.0.0.1:{api_port}',
        AGENT_EMBEDDED_WORKER='0')
    commands=[('rag',[str(ROOT/'services/rag/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_rag.main:app','--host','127.0.0.1','--port',str(rag_port)]),
              ('vision',[str(ROOT/'services/vision/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_vision.main:app','--host','127.0.0.1','--port',str(vision_port)]),
              ('api',[str(ROOT/'services/api/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_api.main:app','--host','127.0.0.1','--port',str(api_port)]),
              ('agent-worker',[str(ROOT/'services/api/.venv/bin/python'),'-m','inspectbeforebuy_api.agent.worker']),
              ('app',[str(ROOT/'services/app/.venv/bin/python'),'-m','streamlit','run',str(ROOT/'services/app/src/inspectbeforebuy_app/main.py'),'--server.address','127.0.0.1','--server.port',str(app_port),'--server.headless','true','--browser.gatherUsageStats','false'])]
    out=ROOT/'data/runtime/logs';out.mkdir(parents=True,exist_ok=True)
    processes=[]
    def stop(signum,frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try:
        for name,command in commands:
            if not Path(command[0]).exists():raise RuntimeError(f'{name} environment missing; uv sync --project services/{name} --frozen --python 3.11')
            with (out/(name+'.log')).open('w') as log:
                processes.append(subprocess.Popen(command,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT))
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        deadline=time.monotonic()+30
        for url in [f'http://127.0.0.1:{rag_port}/ready',f'http://127.0.0.1:{vision_port}/ready',f'http://127.0.0.1:{api_port}/health',f'http://127.0.0.1:{app_port}/_stcore/health']:
            while True:
                try:
                    with opener.open(url,timeout=1) as r:
                        if r.status==200:break
                except OSError:pass
                if any(p.poll() is not None for p in processes) or time.monotonic()>deadline:
                    raise RuntimeError('service startup failed; inspect data/runtime/logs or use free ports')
                time.sleep(.2)
        print(f'App: http://127.0.0.1:{app_port}\nAPI: http://127.0.0.1:{api_port}\nPress Ctrl-C to stop; tracking records are preserved',flush=True)
        while all(p.poll() is None for p in processes):time.sleep(.5)
        raise RuntimeError('a service exited; inspect data/runtime/logs')
    except KeyboardInterrupt:
        return 0
    finally:
        for p in processes:
            if p.poll() is None:p.terminate()
        for p in processes:
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait()


if __name__=='__main__':raise SystemExit(main())
