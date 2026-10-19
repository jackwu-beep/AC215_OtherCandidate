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
    allow = {'DEEPSEEK_API_KEY','LLM_MODEL','LLM_BASE_URL','API_PORT','APP_PORT',
             'EBAY_ENVIRONMENT','EBAY_MARKETPLACE_ID','EBAY_CLIENT_ID','EBAY_CLIENT_SECRET'}
    config = ROOT / '.env'
    if config.exists():
        for line in config.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                key,value = line.split('=',1)
                if key.strip() in allow:
                    env.setdefault(key.strip(),value.strip().strip('\"\''))
    api_port, app_port = int(env.get('API_PORT','8000')), int(env.get('APP_PORT','8501'))
    env.update(PYTHONPATH=os.pathsep.join([str(ROOT/'services/api/src'),str(ROOT/'services/app/src'),str(ROOT/'services/rag/src'),str(ROOT/'services/vision/src'),str(ROOT)]),
        RAG_ROOT=str(ROOT),QDRANT_LOCAL_PATH=str(ROOT/'data/cache/qdrant_native'),TRACKING_ROOT=str(ROOT/'data/runtime'),
        VISION_ROOT=str(ROOT),VISION_URL='http://127.0.0.1:8002',RAG_URL='http://127.0.0.1:8001',API_URL=f'http://127.0.0.1:{api_port}')
    commands=[('rag',[str(ROOT/'services/rag/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_rag.main:app','--host','127.0.0.1','--port','8001']),
              ('vision',[str(ROOT/'services/vision/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_vision.main:app','--host','127.0.0.1','--port','8002']),
              ('api',[str(ROOT/'services/api/.venv/bin/python'),'-m','uvicorn','inspectbeforebuy_api.main:app','--host','127.0.0.1','--port',str(api_port)]),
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
        for url in ['http://127.0.0.1:8001/ready','http://127.0.0.1:8002/health',f'http://127.0.0.1:{api_port}/health',f'http://127.0.0.1:{app_port}/_stcore/health']:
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
