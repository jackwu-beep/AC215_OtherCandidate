import base64
from io import BytesIO
import re

from PIL import Image

from .agent.tools import digest


def preview(service,owner,identity,candidate_id,payload):
    detail=service.detail(owner,identity,candidate_id)
    goal=service.repo.get(owner,identity)
    record=detail['investigation'] or {}
    candidate=detail['candidate']
    text=payload['text'].strip()
    artifact=None
    warning=None
    if payload.get('image_base64'):
        raw=base64.b64decode(payload['image_base64'],validate=True)
        if len(raw)>4*1024*1024:
            raise ValueError('photo_exceeds_four_megabytes')
        try:
            with Image.open(BytesIO(raw)) as image:
                if image.format not in ('PNG','JPEG') or image.width*image.height>20000000:
                    raise ValueError('unsupported_photo')
                image.verify()
        except Exception:
            raise ValueError('invalid_photo') from None
        artifact=service.repo.store.artifacts.put(raw)['sha256']
        with service.repo.store.connect() as db:
            service.repo.store.artifacts.bind(db,'goal_photo',identity+':'+candidate_id,artifact)
        warning='Review the attached image and enter the facts it shows. Uploading a photo does not verify its unit identity or condition.'
    attributes={c['attribute'] for c in record.get('checks',{}).values()}
    attributes.update(r['attribute'] for r in (goal.get('intent') or {}).get('requirements',goal['requirements']))
    aliases={'battery_health_pct':r'battery(?: health| capacity)?|maximum capacity|电池健康(?:度)?|最大容量',
        'storage_gb':r'storage(?: capacity)?|容量|存储',
        'memory_gb':r'RAM|memory|内存','shutter_count':r'shutter(?: count)?|快门(?:数|次数)?'}
    entries=[]
    unresolved=[]
    for attribute in sorted(attributes):
        label=attribute.replace('_',' ')
        pattern=r'(?:'+aliases.get(attribute,re.escape(label))+r')\s*[:=为]?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:%|％|GB|次)?'
        values=list(re.finditer(pattern,text,re.I))
        if attribute not in aliases:
            values=list(re.finditer(r'(?:'+re.escape(label)+r')\s*[:=]\s*(true|false|yes|no|是|否)\b',text,re.I))
        if not values:
            continue
        if len({v[1].lower() for v in values})!=1:
            unresolved.append(label+': multiple values; choose the current value in the detailed form')
            continue
        before=text[max(0,values[0].start()-18):values[0].start()]
        if re.search(r'not|不是|并非|example|示例|old phone|other unit|另一台|旧手机',before,re.I):
            unresolved.append(label+': negated or example text requires manual review')
            continue
        raw_value=values[0][1].replace(',','')
        if attribute in aliases:
            value=float(raw_value)
            if attribute.endswith('_pct') and not 0<=value<=100 or attribute.endswith('_gb') and value<=0:
                unresolved.append(label+': value out of range')
                continue
        else:
            value=raw_value.lower() in ('true','yes','是')
        source=text+('\nAttached image sha256: '+artifact if artifact else '')
        entries.append({'evidence_id':'intake_'+digest([candidate_id,payload['kind'],source,attribute])[:24],
            'attribute':attribute,'value':value,'kind':payload['kind'],'text':source,
            'subject':candidate['item_id'],'time':'current','certainty':'asserted','supersedes':[]})
    return {'goal_id':identity,'candidate_id':candidate_id,'requirements_revision':goal['requirements_revision'],
        'case_revision':record.get('revision'),'evidence':entries,'artifact_sha256':artifact,
        'warnings':unresolved+([warning] if warning else []),
        'notice':'Suggestions only. Confirm the values and exact offered unit before saving. Seller promises remain seller claims.'}
