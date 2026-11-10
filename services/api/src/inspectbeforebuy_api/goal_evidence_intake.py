import base64
from io import BytesIO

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
    from .spec_evidence import suggestions
    found,unresolved=suggestions(text,attributes)
    entries=[]
    source=text+('\nAttached image sha256: '+artifact if artifact else '')
    for row in found:
        entries.append({'evidence_id':'intake_'+digest([candidate_id,payload['kind'],source,row['attribute']])[:24],
            **row,'kind':payload['kind'],'text':source,'subject':candidate['item_id'],
            'time':'current','certainty':'asserted','supersedes':[]})
    return {'goal_id':identity,'candidate_id':candidate_id,'requirements_revision':goal['requirements_revision'],
        'case_revision':record.get('revision'),'evidence':entries,'artifact_sha256':artifact,
        'warnings':unresolved+([warning] if warning else []),
        'notice':'Suggestions only. Confirm the values and exact offered unit before saving. Seller promises remain seller claims.'}
