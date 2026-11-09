"""Read-only live Vision readiness and fixed-image prediction after activation."""
import argparse
import json
import subprocess
from pathlib import Path
from datetime import datetime, timezone


def check_policy(manifest, policy):
    candidate={key:manifest[key] for key in ('model_version','dataset_version','head_sha256','backbone_sha256')}
    candidate.update(preprocessing_version=manifest['config']['preprocessing']['version'],
                     threshold=manifest['confidence_threshold'],execution_mode='live')
    approved = policy.get(manifest['model_version'], policy)
    if candidate!=approved:
        raise ValueError('The API evidence policy does not approve this checkpoint. Review/version its provenance pin and rebuild API before promoting; the active model was not changed.')


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--model-id',required=True)
    parser.add_argument('--check-policy-only',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    import re
    if not re.fullmatch(r'[A-Za-z0-9_-]+',args.model_id): parser.error('invalid model ID')
    if args.check_policy_only:
        policy_code='import json; from inspectbeforebuy_api.vision_evidence import SUPPORTED_MODELS; print(json.dumps(SUPPORTED_MODELS))'
        result=subprocess.run(['docker','compose','run','--rm','--no-deps','--entrypoint','python','api',
                               '-c',policy_code],check=True,text=True,stdout=subprocess.PIPE)
        manifest=json.loads((root/'artifacts/vision'/args.model_id/'manifest.json').read_text())
        check_policy(manifest,json.loads(result.stdout))
        print(json.dumps({'api_policy_compatible':True,'model_id':args.model_id}))
        raise SystemExit(0)
    code='''import base64,json,sys,urllib.request
from pathlib import Path
from inspectbeforebuy_vision.model import Predictor
root=Path('/workspace')
local=Predictor(root)
asset=root/'services/app/src/inspectbeforebuy_app/demo_assets/screen_cracked.jpg'
raw=asset.read_bytes()
ready=json.load(urllib.request.urlopen('http://vision:8002/ready',timeout=10))
assert ready['model_version']==sys.argv[1]
body=json.dumps({'data_base64':base64.b64encode(raw).decode(),'view_type':'front_screen'}).encode()
request=urllib.request.Request('http://vision:8002/predict',body,{'Content-Type':'application/json'})
live=json.load(urllib.request.urlopen(request,timeout=30))
expected=local.predict(raw,'front_screen')
for key in ('finding','head_sha256','backbone_sha256','model_version'):
 assert live[key]==expected[key],key
print(json.dumps({'ready':True,'model_version':live['model_version'],'finding':live['finding'],'head_sha256':live['head_sha256']}))
'''
    result=subprocess.run(['docker','compose','-f','compose.yaml','-f','config/compose.vision-tools.yaml',
                    'run','--rm','--no-deps','--entrypoint','python','-w','/workspace','vision',
                    '-c',code,args.model_id],check=True,text=True,stdout=subprocess.PIPE)
    report={**json.loads(result.stdout),'checked_at':datetime.now(timezone.utc).isoformat()}
    dest=root/'docs/evidence/model-activation'/(args.model_id+'.json')
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
