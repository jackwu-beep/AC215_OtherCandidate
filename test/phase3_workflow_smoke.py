"""Execute frozen Vision/OCR evidence workflows against the isolated stack.

All listings and PNGs are synthetic. Geometric images exercise inference and
provenance, not classifier accuracy or detection of real phones. No external
seller contact is performed. Rerun with --resume after restarting isolated API
to check SQLite assessment, image, prediction, and profile history persistence.
"""

import argparse
import copy
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx


def synthetic_front(association='seller_asserted_unit', relevance='phone_front', coverage='full', blank=False):
    """Generated geometric PNG, suitable for execution tests, not device truth."""
    import base64
    import io
    from PIL import Image, ImageDraw

    image = Image.new('RGB', (320, 480), '#d7c9ab' if not blank else 'white')
    if not blank:
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((60, 20, 260, 455), radius=18, fill='#141a24', outline='black', width=6)
        draw.rectangle((72, 45, 248, 428), fill='#456e91')
        draw.line((85, 90, 220, 370), fill='white', width=3)
        draw.line((220, 370, 110, 230), fill='#c8dfee', width=2)
        draw.ellipse((152, 30, 166, 40), fill='gray')
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    return {'data_base64': base64.b64encode(stream.getvalue()).decode(), 'view': 'front_screen',
            'association': association, 'relevance': relevance, 'coverage': coverage}


def predictions(record):
    return [item for item in record['observations'] if item.get('method') == 'resnet18_classifier']


def run_workflow(client, root):
    sys.path.insert(0, str(root))
    from test.agent_helpers import picture
    from test.phase2_workflow_smoke import Workflow, criterion, ensure, row

    workflow = Workflow(client)
    caps = workflow.request('GET', '/capabilities')
    ensure(caps['vision_model'] and caps.get('vision_integration'), 'Integrated live Vision capability is unavailable.')
    ensure(caps['ocr'] and caps['buyer_profile_assessment'], 'OCR or profile assessment is unavailable.')
    ensure(caps['outreach'] == 'manual_or_labelled_simulation' and caps['ebay_send'] is False,
           'Manual seller-contact compatibility changed.')
    workflow.check('live Vision integration OCR profiles and manual contact capabilities')

    profile = workflow.profile('screen-battery', battery=criterion(90), screen=criterion('no_visible_crack'))
    front = synthetic_front()
    record = workflow.create('listing-vision-ocr', profile, images=[front, picture('Battery Health\nMaximum Capacity 92%')])
    ensure(row(record, 'battery_capacity_pct')['requirement_status'] == 'MET', 'Listing Tesseract evidence did not resolve battery.')
    ensure(row(record, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Machine evidence definitively resolved screen condition.')
    ensure(record['analysis']['suitability'] == 'INSUFFICIENTLY_VERIFIED', 'Machine output produced an unsupported recommendation.')
    observed = predictions(record)
    ensure(len(observed) == 1, 'Eligible listing image prediction was not recorded exactly once.')
    observed = observed[0]
    ensure(observed['status'] in ('provisional', 'uncertain'), 'Nonblank synthetic image did not execute live classifier.')
    ensure(observed['source_id'] == 'listing' and observed['is_simulated'], 'Listing provenance or simulation label missing.')
    ensure(not observed['independent_device_verification'], 'Machine image prediction overstated device verification.')
    workflow.check('listing creation executes real Vision and Tesseract together while screen remains unverified')

    direct = workflow.request('POST', '/vision/predict', {'data_base64': front['data_base64'],
        'image_id': observed['image_id'], 'view_type': 'front_screen'})
    ensure(direct['image_sha256'] == observed['image_sha256'], 'Stored image digest does not match raw service response.')
    ensure(direct['finding'] == observed['finding'] and direct['model_score'] == observed['model_score']
           and direct['probabilities'] == observed['probabilities'], 'Stored scores do not match the actual frozen model.')
    ensure({key: direct[key] for key in observed['model_provenance']} == observed['model_provenance'],
           'Stored model/checkpoint/preprocessing fingerprints differ from actual inference.')
    image_bytes = client.get(f"/trackers/{record['tracker_id']}/images/{observed['image_id']}")
    ensure(image_bytes.status_code == 200 and hashlib.sha256(image_bytes.content).hexdigest() == observed['image_sha256'],
           'Persisted attachment does not match prediction image hash.')
    workflow.check('stored prediction scores and all frozen fingerprints match direct service response and attachment bytes')

    prior_predictions = copy.deepcopy(predictions(record))
    reviewed, review_body = workflow.action('listing-vision-ocr', 'review-image', 'listing-human-review',
        image_id=observed['image_id'], visible_crack=False, front_screen_confirmed=True, sufficient_coverage=True)
    ensure(row(reviewed, 'visible_crack')['requirement_status'] == 'MET', 'Explicit complete-front human review did not resolve screen.')
    ensure(reviewed['analysis']['suitability'] == 'SUITABLE', 'Resolved required criteria did not update suitability.')
    ensure(predictions(reviewed) == prior_predictions, 'Human review replaced model prediction history.')
    ensure(not reviewed['analysis']['all_device_facts_independently_verified'], 'Human review was overstated as device verification.')
    replay = workflow.request('POST', f"/trackers/{reviewed['tracker_id']}/review-image", review_body)
    ensure(replay == reviewed, 'Human review replay duplicated evidence or revisions.')
    history = workflow.request('GET', f"/trackers/{reviewed['tracker_id']}/history")
    ensure(history[0] == record and history[-1] == reviewed, 'Historical provisional assessment was overwritten.')
    workflow.check('explicit human front review resolves screen while preserving provisional prediction and prior assessment')

    first = workflow.create('seller-vision-ocr', profile)
    workflow.send('seller-vision-ocr', 'seller-request-send')
    replied, reply_body = workflow.reply('seller-vision-ocr', 'seller-vision-reply',
        message='Both settings and front photos are from the offered phone.',
        images=[picture('Battery Health\nMaximum Capacity 92%'), synthetic_front()])
    ensure(row(replied, 'battery_capacity_pct')['requirement_status'] == 'MET', 'Reply OCR failed alongside Vision.')
    ensure(row(replied, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Seller image model prediction became screen proof.')
    seller_prediction = predictions(replied)[0]
    ensure(seller_prediction['source_id'] == 'reply_' + reply_body['event_id'], 'Seller prediction lost reply attribution.')
    ensure(seller_prediction['image_id'] in replied['replies'][-1]['image_ids'], 'Prediction does not reference retained seller attachment.')
    ensure(not predictions(first), 'Vision appeared in earlier empty-image assessment history.')
    replay = workflow.request('POST', f"/trackers/{replied['tracker_id']}/reply", reply_body)
    ensure(replay == replied and len(predictions(replay)) == 1, 'Reply replay duplicated classifier observations.')
    workflow.check('seller reply executes real OCR and Vision with reply attribution and idempotent event replay')

    pending_initial = workflow.create('pending-battery-front-review', profile, images=[synthetic_front()])
    pending_sent = workflow.send('pending-battery-front-review', 'pending-battery-send')
    outstanding = copy.deepcopy(next(request for request in pending_sent['requests'] if request['status'] == 'AWAITING_REPLY'))
    pending_reviewed, _ = workflow.action('pending-battery-front-review', 'review-image', 'pending-front-review',
        image_id=pending_initial['images'][0]['image_id'], visible_crack=False,
        front_screen_confirmed=True, sufficient_coverage=True)
    ensure(row(pending_reviewed, 'visible_crack')['requirement_status'] == 'MET'
           and row(pending_reviewed, 'battery_capacity_pct')['requirement_status'] == 'UNKNOWN',
           'Front review did not resolve only the reviewed screen criterion.')
    ensure(pending_reviewed['status'] == 'AWAITING_REPLY'
           and next(request for request in pending_reviewed['requests'] if request['request_id'] == outstanding['request_id']) == outstanding,
           'Front review invalidated the pending battery evidence request.')
    pending_reply, pending_reply_body = workflow.reply('pending-battery-front-review', 'pending-battery-ocr-reply',
        message='This battery settings photo is from the offered phone.',
        images=[picture('Battery Health\nMaximum Capacity 92%')])
    ensure(pending_reply_body['request_id'] == outstanding['request_id'], 'Seller battery reply changed the outstanding request ID.')
    ensure(row(pending_reply, 'battery_capacity_pct')['requirement_status'] == 'MET'
           and row(pending_reply, 'visible_crack')['requirement_status'] == 'MET',
           'Actual OCR seller reply failed after intervening screen review.')
    ensure(pending_reply['analysis']['suitability'] == 'SUITABLE'
           and predictions(pending_reply) == predictions(pending_initial), 'Intervening review or OCR reply rewrote predictions or suitability.')
    ensure(next(request for request in pending_reply['requests'] if request['request_id'] == outstanding['request_id'])['status'] == 'REPLIED',
           'Pending evidence request did not finish on the original request ID.')
    workflow.check('front review preserves pending seller battery request and its actual OCR reply resolves remaining requirements')

    partial_profile = workflow.profile('screen-only', screen=criterion('no_visible_crack'))
    partial = workflow.create('partial-coverage', partial_profile, images=[synthetic_front(coverage='partial')])
    ensure(predictions(partial)[0]['status'] == 'uncertain' and predictions(partial)[0]['value'] is None,
           'Incomplete coverage acquired a provisional true/false requirement value.')
    limited, _ = workflow.action('partial-coverage', 'review-image', 'partial-negative-review',
        image_id=partial['images'][0]['image_id'], visible_crack=False,
        front_screen_confirmed=True, sufficient_coverage=False)
    ensure(row(limited, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Partial negative review proved absence of cracks.')
    visible, _ = workflow.action('partial-coverage', 'review-image', 'partial-positive-review',
        image_id=partial['images'][0]['image_id'], visible_crack=True,
        front_screen_confirmed=True, sufficient_coverage=False)
    ensure(row(visible, 'visible_crack')['requirement_status'] == 'UNMET', 'Partial positive human review did not identify a visible crack.')
    ensure(visible['analysis']['suitability'] == 'UNSUITABLE', 'Human-observed crack did not update a required screen criterion.')
    ensure(len(predictions(visible)) == 1 and predictions(visible)[0]['status'] == 'uncertain',
           'Human review erased the original incomplete-coverage model output.')
    workflow.check('partial coverage cannot establish no cracks but explicit human-visible crack can fail a requirement')

    unrelated = workflow.create('unrelated-front', partial_profile,
        images=[synthetic_front(relevance='unrelated')])
    unrelated_predictions = predictions(unrelated)
    ensure(not unrelated_predictions or all(item['status'] == 'skipped' for item in unrelated_predictions),
           'Unrelated image was submitted as applicable screen evidence.')
    ensure(row(unrelated, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Unrelated image definitively resolved screen.')
    blank = workflow.create('blank-front', partial_profile, images=[synthetic_front(blank=True)])
    abstained = predictions(blank)[0]
    ensure(abstained['status'] == 'abstained' and abstained['finding'] == 'abstain'
           and abstained['model_score'] is None and abstained['value'] is None, 'Blank image did not preserve live service abstention.')
    ensure('blank' in abstained['reason'] and abstained['model_provenance'], 'Abstention lost reason or actual model provenance.')
    ensure(row(blank, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Blank image became evidence of no cracks.')
    workflow.check('unrelated images stay ineligible and actual blank-image classifier abstention stays unresolved')

    blank_reviewed, _ = workflow.action('blank-front', 'review-image', 'blank-full-human-flags',
        image_id=blank['images'][0]['image_id'], visible_crack=False,
        front_screen_confirmed=True, sufficient_coverage=True)
    ensure(row(blank_reviewed, 'visible_crack')['requirement_status'] == 'UNKNOWN',
           'Human full-front flags overrode actual blank-image abstention as proof of no cracks.')
    ensure(predictions(blank_reviewed) == predictions(blank), 'Review of blank image erased actual classifier abstention.')
    replacement_gap = next((gap for gap in blank_reviewed['analysis']['selected'] if gap['field'] == 'visible_crack'), None)
    ensure(replacement_gap and replacement_gap['requested_artifact'] and replacement_gap['suppression_reason'] is None,
           'Known blank image incorrectly suppressed a replacement front-photo request.')
    workflow.check('blank image cannot acquire no-crack support through caller review flags and replacement evidence remains requested')

    unlinked = workflow.create('unlinked-front', partial_profile, images=[synthetic_front(association='unknown')])
    ensure(row(unlinked, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Unlinked image prediction became device evidence.')
    workflow.send('unlinked-front', 'unit-association-send')
    linked, _ = workflow.reply('unlinked-front', 'unit-association-reply', message='Yes, that is the offered phone.',
        associated_image_ids=[unlinked['images'][0]['image_id']])
    ensure(row(linked, 'visible_crack')['requirement_status'] == 'UNKNOWN', 'Seller assertion promoted provisional prediction to proof.')
    ensure(len(predictions(linked)) == len(predictions(unlinked)), 'Seller association reran or duplicated the classifier.')
    workflow.check('seller unit association retains provisional status and does not duplicate inference')

    legacy = workflow.create('legacy-exterior', listing_facts=None,
        goals={'no_cracks': True, 'evidence': 'observable_artifact'},
        images=[{key: value for key, value in synthetic_front().items() if key not in ('relevance', 'coverage')} | {'view': 'exterior'}])
    legacy_reviewed, _ = workflow.action('legacy-exterior', 'review-image', 'legacy-review',
        image_id=legacy['images'][0]['image_id'], visible_crack=False)
    ensure('buyer_profile' not in legacy_reviewed and row(legacy_reviewed, 'visible_crack')['requirement_status'] == 'MET',
           'Legacy exterior manual review compatibility regressed.')
    workflow.check('legacy no-profile exterior review remains compatible')

    return {'passed': True, 'checks': workflow.checks,
            'state': {'trackers': workflow.trackers, 'profiles': workflow.profiles},
            'data_provenance': 'Generated synthetic listings and PNGs; actual frozen ResNet-18 and Tesseract executions. No real listing or accuracy claim.',
            'phase_scope': 'Vision workflow integration only; eBay, ranking, frontend redesign, and benchmark efficacy remain deferred.'}


def resume(client, previous):
    from test.phase2_workflow_smoke import ensure
    for name, record in previous['state']['trackers'].items():
        response = client.get(f"/trackers/{record['tracker_id']}")
        ensure(response.status_code == 200 and response.json() == record, 'Tracker prediction state changed across restart: ' + name)
        history = client.get(f"/trackers/{record['tracker_id']}/history")
        ensure(history.status_code == 200 and history.json()[-1] == record, 'Evidence history failed persistence: ' + name)
    for name, profile in previous['state']['profiles'].items():
        response = client.get(f"/buyer-profiles/{profile['profile_id']}/revisions/{profile['revision']}")
        ensure(response.status_code == 200 and response.json() == profile, 'Pinned profile changed across restart: ' + name)
    previous['checks'].append({'name': 'prediction observations attachments assessment histories and pinned profiles survive isolated API restart', 'passed': True})
    previous['restart_verified'] = True
    return previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--api-url', default='http://api:8000' if Path('/.dockerenv').exists() else 'http://127.0.0.1:18000')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--allow-isolated-mutations', action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(args.root))
    from test.phase2_workflow_smoke import validate_target
    validate_target(args.api_url, args.allow_isolated_mutations)
    start = time.perf_counter()
    with httpx.Client(base_url=args.api_url, timeout=90, trust_env=False) as client:
        report = resume(client, json.loads(args.output.read_text())) if args.resume else run_workflow(client, args.root)
    report['last_run_seconds'] = round(time.perf_counter() - start, 3)
    report['target'] = args.api_url
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'restart_verified': report.get('restart_verified', False), 'output': str(args.output)}))


if __name__ == '__main__':
    main()
