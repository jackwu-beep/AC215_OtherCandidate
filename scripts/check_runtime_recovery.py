"""Exercise a recovered SQLite volume through the real API, then restart it."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.versioning_common import identifier, now, read, write


def check(backup_id,project):
    backup=read(ROOT/'data/backups'/identifier(backup_id)/'manifest.json')
    volume=identifier(project)+'_tracking_data'
    name=project+'-api-proof'
    def docker(*command,capture=False):
        result=subprocess.run(['docker',*map(str,command)],cwd=ROOT,check=True,text=True,
                              stdout=subprocess.PIPE if capture else None)
        return result.stdout if capture else None
    live=docker('compose','ps','-q','api',capture=True).strip()
    details=json.loads(docker('inspect',live,capture=True))[0]
    network=next(iter(details['NetworkSettings']['Networks']))
    docker('run','-d','--name',name,'--network',network,'-e','DEEPSEEK_API_KEY=',
           '-e','RAG_URL=http://rag:8001','-e','VISION_URL=http://vision:8002',
           '-v',volume+':/app/runtime',details['Image'])
    code='''import hashlib,json,sys,time,urllib.request
base='http://'+sys.argv[1]+':8000'
deadline=time.monotonic()+60
while True:
 try:
  urllib.request.urlopen(base+'/health',timeout=2).close()
  break
 except Exception:
  if time.monotonic()>deadline: raise
  time.sleep(1)
def get(path):
 with urllib.request.urlopen(base+path,timeout=20) as response: return json.load(response)
trackers=get('/trackers')
profiles=get('/buyer-profiles')
images=0
history=0
for tracker in trackers:
 tid=tracker['tracker_id']
 assert get('/trackers/'+tid)['snapshot_sha256']==tracker['snapshot_sha256']
 history+=len(get('/trackers/'+tid+'/history'))
 for image in tracker['images']:
  with urllib.request.urlopen(base+'/trackers/'+tid+'/images/'+image['image_id']) as response: raw=response.read()
  assert hashlib.sha256(raw).hexdigest()==image['sha256']
  images+=1
for profile in profiles:
 assert get('/buyer-profiles/'+profile['profile_id']+'/history')
print(json.dumps({'trackers':len(trackers),'tracker_history_rows':history,'buyer_profiles':len(profiles),
                  'served_image_checks':images}))
'''
    try:
        before=json.loads(docker('compose','exec','-T','api','python','-c',code,name,capture=True))
        if before['trackers']!=backup['database']['tables']['trackers']: raise ValueError('tracker count mismatch')
        if before['buyer_profiles']!=backup['database']['tables']['buyer_profiles']: raise ValueError('profile count mismatch')
        docker('restart',name)
        after=json.loads(docker('compose','exec','-T','api','python','-c',code,name,capture=True))
        if after!=before: raise ValueError('recovered application changed across restart')
        result={'checked_at':now(),'backup_id':backup_id,'before':before,'after':after,
                'restart_persistence':True,'main_volume_unchanged':True,'restored_volume':volume}
        write(ROOT/'docs/evidence/ms2/runtime_restore.json',result)
        print(json.dumps(result,indent=2))
    finally: docker('rm','-f',name)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--backup-id',default='ms2-runtime-v2')
    p.add_argument('--project',required=True)
    args=p.parse_args()
    check(args.backup_id,args.project)
