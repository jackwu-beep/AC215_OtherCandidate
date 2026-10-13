"""Run profile/evidence HTTP regressions against an explicitly isolated stack.

This creates labeled synthetic records and confirms simulated seller contact.
It never sends an eBay message. The generated PNGs execute existing Tesseract
OCR; they test workflow behavior, not OCR or model accuracy on real listings.
Run again with --resume after restarting the isolated API to check persistence.
"""

import argparse
import copy
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import httpx


def money(cents):
    return {'amount_minor': cents, 'currency': 'USD'}


def criterion(value, importance='required'):
    return {'importance': importance, 'target': value}


def facts(**changes):
    return {'model': 'iPhone 13', 'storage_gb': 128, 'item_price': money(28000),
            'shipping_price': money(2000), 'sale_type': 'fixed_price', **changes}


def row(record, field):
    return next(item for item in record['analysis']['findings'] if item['field'] == field)


def ensure(condition, message):
    if not condition:
        raise AssertionError(message)


def validate_target(base_url, allow_mutations):
    parsed = urlparse(base_url)
    # Internal api:8000 is accepted only inside the Docker execution environment;
    # the host path is fixed to the isolated API's published loopback port.
    host_target = parsed.hostname in ('127.0.0.1', 'localhost') and parsed.port == 18000
    container_target = parsed.hostname == 'api' and parsed.port == 8000 and Path('/.dockerenv').exists()
    ensure(parsed.scheme == 'http' and (host_target or container_target),
           'Target must be isolated localhost:18000, or api:8000 inside the isolated Docker stack.')
    ensure(allow_mutations, 'Explicit --allow-isolated-mutations is required, including for --resume.')


class Workflow:
    def __init__(self, client):
        self.client = client
        self.suffix = uuid4().hex[:12]
        self.trackers = {}
        self.profiles = {}
        self.checks = []

    def request(self, method, path, body=None, expected=200):
        response = self.client.request(method, path, json=body)
        ensure(response.status_code == expected, f'{method} {path}: {response.status_code} {response.text[:600]}')
        return response.json()

    def profile(self, key, **criteria):
        result = self.request('POST', '/buyer-profiles', {'name': 'Synthetic Phase 2 ' + self.suffix,
                              'requirements': criteria}, expected=201)
        self.profiles[key] = result
        return result

    def create(self, key, profile=None, **changes):
        body = {'listing_id': 'phase2-synthetic-' + self.suffix + '-' + key,
                'seller': 'synthetic-workflow-seller', 'title': 'Apple iPhone 13 128 GB',
                'description': '', 'is_simulated': True, 'goals': {}, 'listing_facts': facts(),
                'context': {'inventory': 'single', 'access': 'available', 'power': 'available'}, **changes}
        if profile:
            body.update(buyer_profile_id=profile['profile_id'], buyer_profile_revision=profile['revision'])
        result = self.request('POST', '/trackers', body, expected=201)
        self.trackers[key] = result
        return result

    def action(self, key, route, event, **changes):
        record = self.trackers[key]
        body = {'event_id': self.suffix + '-' + event, 'expected_revision': record['revision'], **changes}
        result = self.request('POST', f"/trackers/{record['tracker_id']}/{route}", body)
        self.trackers[key] = result
        return result, body

    def send(self, key, event):
        record = self.trackers[key]
        request = next(item for item in reversed(record['requests']) if item['status'] == 'DRAFT')
        return self.action(key, 'sent', event, request_id=request['request_id'], mode='simulation', confirmation=True)[0]

    def reply(self, key, event, **changes):
        request = next(item for item in reversed(self.trackers[key]['requests']) if item['status'] in ('AWAITING_REPLY', 'NO_REPLY'))
        return self.action(key, 'reply', event, request_id=request['request_id'], **changes)

    def check(self, name):
        self.checks.append({'name': name, 'passed': True})


def run_workflow(client, root):
    sys.path.insert(0, str(root))
    from test.agent_helpers import picture

    workflow = Workflow(client)
    caps = workflow.request('GET', '/capabilities')
    ensure(caps['buyer_profiles'] and caps['buyer_profile_assessment'], 'Profile assessment capability is not enabled.')
    ensure(caps['outreach'] == 'manual_or_labelled_simulation' and caps['ebay_send'] is False,
           'Manual contact contract changed unexpectedly.')
    workflow.check('profile assessment capability and manual contact preserved')

    match_profile = workflow.profile('match', model=criterion('iPhone 13'), storage=criterion(128), budget=criterion(money(30000)))
    matched = workflow.create('matched', match_profile)
    for field in ('model', 'storage_gb', 'asking_price_plus_shipping'):
        ensure(row(matched, field)['requirement_status'] == 'MET', 'Advertised match did not support ' + field)
    ensure(not matched['requests'], 'Fully resolved advertised criteria must not produce a generic seller checklist.')
    ensure(matched['buyer_profile']['applied_to_assessment'], 'Profile was attached without assessment.')
    workflow.check('pinned model storage and item-plus-shipping budget applied at creation')

    missing_price = workflow.create('seller-price', match_profile, listing_facts=facts(shipping_price=None))
    ensure(row(missing_price, 'asking_price_plus_shipping')['requirement_status'] == 'UNKNOWN', 'Missing shipping became free delivery.')
    ensure(missing_price['analysis']['selected'][0]['field'] == 'asking_price_plus_shipping', 'Missing shipping question was not generated.')
    workflow.send('seller-price', 'price-send')
    confirmed_price, _ = workflow.reply('seller-price', 'price-reply',
        message='The fixed price is $280 and shipping is $20 in USD.', listing_facts=facts())
    ensure(row(confirmed_price, 'asking_price_plus_shipping')['requirement_status'] == 'MET', 'Typed seller price confirmation did not resolve the budget.')
    ensure(confirmed_price['snapshot'] == missing_price['snapshot'], 'Seller confirmation rewrote the original listing snapshot.')
    ensure(confirmed_price['replies'][-1]['facts_attribution'] == 'buyer_entered_seller_confirmation', 'Typed seller confirmation lost attribution.')
    workflow.check('typed seller price confirmation resolves missing shipping while retaining source attribution and original snapshot')

    seller_price_claim = next(value for value in confirmed_price['claims']
                              if value['field'] == 'asking_price_plus_shipping'
                              and value['source_id'].startswith('reply_'))
    price_conflict, _ = workflow.action('seller-price', 'update', 'price-refresh',
        listing_facts=facts(shipping_price=money(3000)))
    budget = row(price_conflict, 'asking_price_plus_shipping')
    ensure(budget['evidence_status'] == 'CONFLICTING' and budget['requirement_status'] == 'UNKNOWN',
           'Listing refresh silently resolved a contradictory seller price confirmation.')
    ensure(seller_price_claim['claim_id'] in budget['active_source_ids'],
           'Listing refresh incorrectly retracted the separately attributed seller price confirmation.')
    updated_price_claim = next(value for value in price_conflict['claims']
                               if value['field'] == 'asking_price_plus_shipping'
                               and value['source_id'].startswith('listing_update_'))
    corrected_price, _ = workflow.action('seller-price', 'correct-evidence', 'price-correction',
        superseded_ids=[seller_price_claim['claim_id']], replacement_id=updated_price_claim['claim_id'],
        reason='Seller identifies the earlier shipping confirmation as outdated; the updated listing is the current quote.')
    ensure(row(corrected_price, 'asking_price_plus_shipping')['requirement_status'] == 'UNMET',
           'Named price correction did not assess the updated $310 total against the $300 budget.')
    ensure(corrected_price['claims'] == price_conflict['claims'], 'Price correction removed historical claims.')
    price_history = workflow.request('GET', f"/trackers/{corrected_price['tracker_id']}/history")
    ensure(price_history[-2] == price_conflict and price_history[-1] == corrected_price,
           'Listing refresh and named price correction lost their assessment history.')
    workflow.check('listing refresh preserves conflicting seller quote until named correction with retained history')

    identity_profile = workflow.profile('identity', model=criterion('iPhone 13 Pro'), storage=criterion(256))
    identity = workflow.create('identity', identity_profile, title='Used Apple phone', listing_facts=facts(model=None, storage_gb=None))
    ensure(row(identity, 'model')['requirement_status'] == 'UNKNOWN' and row(identity, 'storage_gb')['requirement_status'] == 'UNKNOWN',
           'Missing device identity was inferred.')
    workflow.send('identity', 'identity-send')
    identity, _ = workflow.reply('identity', 'identity-reply', message='This About screen is from the offered phone.',
        images=[picture('Model Name: iPhone 13 Pro\nCapacity: 256 GB\nAvailable Capacity: 64 GB', view='device_info')])
    ensure(row(identity, 'model')['requirement_status'] == 'MET' and row(identity, 'storage_gb')['requirement_status'] == 'MET',
           'Labeled device-info OCR did not resolve model and storage.')
    ensure(row(identity, 'storage_gb')['observed_value'] == 256, 'Available capacity was mistaken for total storage.')
    workflow.check('real device-info OCR resolves exact model and total storage without using available capacity')

    mismatch = workflow.create('mismatch', match_profile, title='iPhone 13 Pro 128 GB', listing_facts=facts(model='iPhone 13 Pro'))
    ensure(row(mismatch, 'model')['requirement_status'] == 'UNMET', 'Exact model variants collapsed.')
    ensure(mismatch['analysis']['suitability'] == 'UNSUITABLE', 'Required model mismatch must be unsuitable.')
    preferred_profile = workflow.profile('preferred', model=criterion('iPhone 13', 'preferred'))
    preferred = workflow.create('preferred', preferred_profile, title='iPhone 13 Pro 128 GB', listing_facts=facts(model='iPhone 13 Pro'))
    ensure(row(preferred, 'model')['requirement_status'] == 'UNMET', 'Preferred mismatch was hidden.')
    ensure(preferred['analysis']['suitability'] == 'SUITABLE', 'Preferred mismatch incorrectly excluded the listing.')
    workflow.check('required exact-model failures exclude while preferred failures remain visible')

    evidence_profile = workflow.profile('evidence', battery=criterion(90), carrier=criterion('unlocked', 'preferred'))
    evidence = workflow.create('evidence', evidence_profile, description='Battery health 92%')
    selected = evidence['analysis']['selected']
    ensure(selected and selected[0]['field'] == 'battery_capacity_pct', 'Required battery gap must precede preferred carrier gap.')
    ensure(row(evidence, 'battery_capacity_pct')['requirement_status'] == 'UNKNOWN', 'Seller assertion falsely verified battery.')
    workflow.check('required missing evidence precedes preferred evidence and claims stay unverified')

    workflow.send('evidence', 'first-send')
    conflict, reply_body = workflow.reply('evidence', 'first-reply', message='This screenshot shows the offered phone.',
                                          images=[picture('Battery Health\nMaximum Capacity 87%')])
    battery = row(conflict, 'battery_capacity_pct')
    ensure(battery['evidence_status'] == 'CONFLICTING' and battery['requirement_status'] == 'UNKNOWN',
           'Listing92 versus actual OCR87 did not produce a consistent conflict.')
    old_observation = next(value for value in conflict['observations'] if value['field'] == 'battery_capacity_pct' and value['value'] == 87)
    ensure(old_observation['method'] == 'tesseract_eng' and old_observation['bbox'], 'Actual OCR provenance is missing.')
    replay = workflow.request('POST', f"/trackers/{conflict['tracker_id']}/reply", reply_body)
    ensure(replay == conflict, 'Reply replay added duplicate evidence or revisions.')
    workflow.check('real Tesseract reply produces conflict with bounding-box provenance and idempotent replay')

    workflow.send('evidence', 'second-send')
    later, _ = workflow.reply('evidence', 'second-reply', message='The earlier screenshot was outdated; this is the current battery.',
                              images=[picture('Battery Health\nMaximum Capacity 92%')])
    ensure(row(later, 'battery_capacity_pct')['evidence_status'] == 'CONFLICTING', 'Newest reply silently overwrote older evidence.')
    replacement = next(value for value in later['observations'] if value['field'] == 'battery_capacity_pct' and value['value'] == 92)
    corrected, correction_body = workflow.action('evidence', 'correct-evidence', 'correct-outdated-photo',
        superseded_ids=[old_observation['evidence_id']], replacement_id=replacement['evidence_id'],
        reason='Seller explicitly identifies the earlier87 screenshot as outdated for this offered phone.')
    ensure(row(corrected, 'battery_capacity_pct')['requirement_status'] == 'MET', 'Named correction did not resolve the battery conflict.')
    ensure(len(corrected['observations']) == 2 and any(value['value'] == 92 for value in corrected['claims']),
           'Correction removed the historical claims or observations.')
    ensure(not corrected['analysis']['all_device_facts_independently_verified'], 'Image support was overstated as independent device verification.')
    replay = workflow.request('POST', f"/trackers/{corrected['tracker_id']}/correct-evidence", correction_body)
    ensure(replay == corrected, 'Correction replay is not idempotent.')
    history = workflow.request('GET', f"/trackers/{corrected['tracker_id']}/history")
    ensure(row(history[-2], 'battery_capacity_pct')['evidence_status'] == 'CONFLICTING', 'Historical assessment conflict was overwritten.')
    ensure(sum(bool(value['sent_at']) for value in corrected['requests']) == 2, 'Existing two-send limit changed.')
    workflow.check('named correction resolves selected old evidence while preserving history and two-send limit')

    original_snapshot = copy.deepcopy(matched['snapshot'])
    over_budget, update_body = workflow.action('matched', 'update', 'shipping-reassessment', listing_facts=facts(shipping_price=money(2001)))
    ensure(row(over_budget, 'asking_price_plus_shipping')['requirement_status'] == 'UNMET', 'Shipping change did not reassess budget.')
    ensure(over_budget['snapshot'] == original_snapshot, 'Reassessment rewrote the original listing snapshot.')
    stale_body = {**update_body, 'event_id': workflow.suffix + '-stale-price', 'listing_facts': facts()}
    workflow.request('POST', f"/trackers/{over_budget['tracker_id']}/update", stale_body, expected=409)
    ensure(workflow.request('GET', f"/trackers/{over_budget['tracker_id']}") == over_budget, 'Stale action mutated current state.')
    workflow.check('known shipping updates budget with history and stale-event protection')

    legacy = workflow.create('legacy', description='Battery health 92%', listing_facts=None,
                             goals={'minimum_battery': 90.0, 'evidence': 'seller_statement'})
    ensure('buyer_profile' not in legacy and legacy['analysis']['findings'][0]['requirement_status'] == 'MET',
           'Legacy seller-statement assessment regressed.')
    workflow.check('no-profile legacy seller tracking policy remains compatible')

    state = {'trackers': workflow.trackers, 'profiles': workflow.profiles}
    return {'passed': True, 'checks': workflow.checks, 'state': state,
            'data_provenance': 'Generated synthetic listings and settings PNGs; actual Tesseract execution. No real listings or model accuracy claim.',
            'phase_scope': 'Evidence assessment only; automatic Vision, eBay ingestion, ranking, and frontend phases remain deferred.'}


def resume(client, previous):
    state = previous['state']
    for name, record in state['trackers'].items():
        response = client.get(f"/trackers/{record['tracker_id']}")
        ensure(response.status_code == 200 and response.json() == record, 'Tracker changed across API restart: ' + name)
        history = client.get(f"/trackers/{record['tracker_id']}/history")
        ensure(history.status_code == 200 and history.json()[-1] == record, 'Tracker history failed persistence: ' + name)
    for name, profile in state['profiles'].items():
        response = client.get(f"/buyer-profiles/{profile['profile_id']}/revisions/{profile['revision']}")
        ensure(response.status_code == 200 and response.json() == profile, 'Pinned profile failed persistence: ' + name)
    previous['checks'].append({'name': 'all synthetic tracker assessments evidence histories and pinned profiles survive isolated API restart', 'passed': True})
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
    validate_target(args.api_url, args.allow_isolated_mutations)
    start = time.perf_counter()
    with httpx.Client(base_url=args.api_url, timeout=90, trust_env=False) as client:
        if args.resume:
            report = resume(client, json.loads(args.output.read_text()))
        else:
            report = run_workflow(client, args.root)
    report['last_run_seconds'] = round(time.perf_counter() - start, 3)
    report['target'] = args.api_url
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'restart_verified': report.get('restart_verified', False), 'output': str(args.output)}))


if __name__ == '__main__':
    main()
