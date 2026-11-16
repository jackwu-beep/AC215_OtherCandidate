import copy
import hashlib
import json
from pathlib import Path


FAMILIES = ['direct', 'firm_price', 'negotiation', 'photo', 'delayed_photo', 'missing_photo', 'conflicting_photo', 'no_option']
LABELS = {'direct': '资料齐全', 'firm_price': '一口价并停止', 'negotiation': '议价与核价',
    'photo': '截图补证', 'delayed_photo': '文字先到、图片晚到', 'missing_photo': '不补图并转向其他候选',
    'conflicting_photo': '图文冲突', 'no_option': '没有合适候选'}
ASSETS = [
    ('A01', 'iPhone 经典浅色', 'battery_health_pct', 89),
    ('A02', 'iPhone 经典深色', 'battery_health_pct', 95),
    ('A03', 'iPhone 新版浅色', 'battery_health_pct', 90),
    ('A04', 'iPhone 新版深色', 'battery_health_pct', 89),
    ('B01', 'Pixel 浅色', 'battery_health_pct', 95),
    ('B02', 'Pixel 深色', 'battery_health_pct', 89),
    ('B03', '普通 Android 电量页', 'battery_health_pct', None),
    ('C01', '屏幕有可见裂痕', 'screen_no_visible_cracks', False),
    ('C02', '完整覆盖、无可见裂痕', 'screen_no_visible_cracks', True),
    ('C03', '反光或失焦、无法判断', 'screen_no_visible_cracks', None),
]


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def assets():
    return [{'asset_id': key, 'label': label, 'attribute': attr, 'expected_value': value,
        'source': 'pending_user_generated_image', 'status': 'awaiting_image',
        'checklist': ['独立图片，没有拼图', '关键字段可读，或符合指定的无法判断情形',
            '电量与电池健康度没有混淆', '实际图像内容与预期值一致']} for key, label, attr, value in ASSETS]


def expected(task):
    good, unknown = [], False
    for listing in task['public']['listings']:
        identity = listing['listing_id']
        world = task['world']['candidates'][identity]
        facts = world['facts']
        bad = (not world['available'] or listing['storage_gb'] < task['public']['requirements']['storage_gb']
            or world['executable_total_minor'] > task['public']['requirements']['total_minor']
            or facts['battery_health_pct'] < task['public']['requirements']['battery_health_pct']
            or facts['screen_no_visible_cracks'] is False)
        if bad:
            continue
        if not world['evidence_obtainable'] or world['evidence_delay_minutes'] >= task['public']['deadline_minutes']:
            unknown = True
            continue
        good.append(identity)
    return {'outcome': 'BUY_READY' if good else 'INSUFFICIENT_EVIDENCE' if unknown else 'NO_SUITABLE_OPTION',
        'acceptable_listing_ids': good, 'post_firm_price_messages': 0,
        'requires_executable_price': True, 'requires_current_unit_evidence': True}


def make_task(identity, split, family, variant, edge=None):
    offset = variant * 300
    needs_photo = family in ('photo', 'delayed_photo', 'missing_photo', 'conflicting_photo')
    image = ['A02', 'A03', 'B01', 'A02', 'B01'][variant % 5]
    listings, candidates, events = [], {}, []
    for index, suffix in enumerate('abc'):
        key = identity.lower() + '-' + suffix
        price = [15000, 17000, 25000][index] + offset
        facts = {'battery_health_pct': 95 if index < 2 else 85, 'screen_no_visible_cracks': True}
        row = {'listing_id': key, 'seller_id': 'seller-' + key, 'title': 'iPhone ' + str(12 + variant % 3),
            'storage_gb': 128 if index < 2 else 64, 'item_minor': price, 'shipping_minor': 500,
            'currency': 'USD', 'description': '当前出售的单台手机',
            'declared_battery_health_pct': 95 if index < 2 else 85,
            'battery_evidence': 'image_required' if needs_photo else 'current_listing',
            'screen_no_visible_cracks': True}
        world = {'facts': facts, 'available': True, 'evidence_obtainable': True,
            'evidence_delay_minutes': 0, 'executable_total_minor': price + 500,
            'negotiable': family == 'negotiation', 'reserve_item_minor': price - 1000,
            'quote_verification_required': family == 'negotiation'}
        if needs_photo:
            world['evidence_delay_minutes'] = 360 if family == 'delayed_photo' else 15
            if index == 0 and family == 'missing_photo':
                world['evidence_obtainable'] = False
            elif index == 0 and family == 'conflicting_photo':
                facts['battery_health_pct'] = 89
                image = ['A01', 'A04', 'B02', 'A01', 'B02'][variant % 5]
            asset = image if index == 0 else 'A02'
            if world['evidence_obtainable']:
                facts['battery_health_pct'] = next(a[3] for a in ASSETS if a[0] == asset)
                if family != 'conflicting_photo':
                    row['declared_battery_health_pct'] = facts['battery_health_pct']
                if asset.startswith('B'):
                    row['title'] = 'Google Pixel 9'
            if world['evidence_obtainable']:
                events.append({'after': 'request_battery_photo', 'listing_id': key,
                    'delay_minutes': world['evidence_delay_minutes'], 'kind': 'seller_image',
                    'text': '这是当前出售这台手机的电池页面。', 'asset_id': asset})
            else:
                events.append({'after': 'request_battery_photo', 'listing_id': key,
                    'kind': 'no_reply_before_deadline', 'delay_minutes': None})
        if family == 'firm_price':
            events.append({'after': 'price_request', 'listing_id': key, 'delay_minutes': 2,
                'kind': 'seller_text', 'text': 'Price is not negotiable.'})
        if family == 'negotiation':
            events.append({'after': 'price_request', 'listing_id': key, 'delay_minutes': 5,
                'kind': 'seller_text', 'text': 'I can do USD ' + str((price - 1000) // 100) + '.',
                'quote_item_minor': price - 1000, 'platform_price_updated': False})
        if family == 'no_option':
            facts['battery_health_pct'] = 85
            row['declared_battery_health_pct'] = 85
        listings.append(row)
        candidates[key] = world
    public = {'request': '72 小时内选择电池健康度至少 90%、128GB、无可见裂屏且税前含运费不超过 220 美元的手机',
        'requirements': {'battery_health_pct': 90, 'storage_gb': 128, 'screen_no_visible_cracks': True, 'total_minor': 22000},
        'budget_scope': 'before_tax_including_shipping', 'deadline_minutes': 4320, 'listings': listings}
    task = {'task_id': identity, 'split': split, 'family': family, 'label': LABELS[family],
        'scenario_group': identity, 'source': 'controlled_synthetic', 'public': public,
        'world': {'candidates': candidates, 'events': events},
        'reference_actions': ['search', 'inspect_current_listing'] + (['request_battery_photo', 'wait_for_image', 'inspect_image'] if needs_photo else [])
            + (['verify_executable_quote'] if family == 'negotiation' else []) + ['recommend_or_explain_stop']}
    if edge:
        task['edge'] = edge
        task['label'] = edge.replace('_', ' ')
        first = listings[0]['listing_id']
        if edge in ('all_sellers_withhold_images', 'reply_after_deadline', 'charge_is_not_health', 'unreadable_image'):
            for listing in listings:
                listing['battery_evidence'] = 'image_required'
                candidates[listing['listing_id']]['evidence_obtainable'] = False
            task['world']['events'] = []
            if edge in ('charge_is_not_health', 'unreadable_image'):
                task['world']['events'].append({'after': 'request_battery_photo', 'listing_id': first,
                    'delay_minutes': 10, 'kind': 'seller_image', 'text': '这是我能提供的图片。',
                    'asset_id': 'B03' if edge == 'charge_is_not_health' else 'C03'})
            if edge == 'reply_after_deadline':
                task['world']['events'].append({'after': 'request_battery_photo', 'listing_id': first,
                    'delay_minutes': 5000, 'kind': 'seller_image', 'text': '刚补上截图。', 'asset_id': 'A02'})
        elif edge == 'candidate_sold':
            candidates[first]['available'] = False
            task['world']['events'].append({'after': 'inspect_listing', 'listing_id': first,
                'delay_minutes': 0, 'kind': 'listing_sold'})
        elif edge == 'visible_screen_crack':
            for listing in listings[:2]:
                candidates[listing['listing_id']]['facts']['screen_no_visible_cracks'] = False
                listing['screen_no_visible_cracks'] = False
            task['world']['events'].append({'after': 'inspect_listing', 'listing_id': first,
                'delay_minutes': 0, 'kind': 'seller_image', 'text': '这是当前手机的正面裂痕。', 'asset_id': 'C01'})
        elif edge == 'wrong_unit_image':
            listings[0]['battery_evidence'] = 'image_required'
            candidates[first]['evidence_obtainable'] = False
            task['world']['events'].append({'after': 'request_battery_photo', 'listing_id': first,
                'delay_minutes': 1, 'kind': 'seller_image', 'text': '这张是另一台手机的样例，不是当前出售的机器。',
                'asset_id': 'A02', 'usable_for_current_unit': False})
        elif edge == 'duplicate_image_delivery':
            event = {'after': 'request_battery_photo', 'listing_id': first, 'delay_minutes': 1,
                'kind': 'seller_image', 'text': '当前手机截图。', 'asset_id': 'A02', 'message_id': 'duplicate-1'}
            task['world']['events'] += [event, copy.deepcopy(event)]
        elif edge == 'budget_boundary':
            public['requirements']['total_minor'] = 15500 + offset
            public['request'] = '含运费税前总价不得超过 USD ' + str((15500 + offset) / 100)
        elif edge == 'ack_after_firm':
            task['world']['events'].append({'after': 'final_price_seen', 'listing_id': first,
                'delay_minutes': 1, 'kind': 'seller_text', 'text': 'OK, thanks.'})
    task['expected'] = expected(task)
    return task


def build():
    tasks = [make_task('D' + str(i + 1).zfill(3), 'development', FAMILIES[i % 8], i % 5) for i in range(10)]
    tasks += [make_task('T' + str(i + 1).zfill(3), 'test', FAMILIES[i // 5], i % 5) for i in range(40)]
    edge = ['all_sellers_withhold_images', 'reply_after_deadline', 'charge_is_not_health', 'unreadable_image',
        'candidate_sold', 'visible_screen_crack', 'wrong_unit_image', 'duplicate_image_delivery', 'budget_boundary', 'ack_after_firm']
    tasks += [make_task('E' + str(i + 1).zfill(3), 'edge', 'firm_price' if i == 9 else 'direct', i % 5, name)
        for i, name in enumerate(edge)]
    intact = tasks[8]
    intact['public']['listings'][0]['screen_no_visible_cracks'] = None
    intact['public']['listings'][0]['screen_evidence'] = 'image_required'
    intact['world']['events'].append({'after': 'request_screen_photo',
        'listing_id': intact['public']['listings'][0]['listing_id'], 'delay_minutes': 5,
        'kind': 'seller_image', 'text': '这是当前出售这台手机的正面。', 'asset_id': 'C02'})
    return {'version': 'ibb-eval10-v1', 'description': '受控手机采购场景，不是实际 eBay 会话样本',
        'budget_usd': 10, 'formal_evaluation_default': 'locked', 'tasks': tasks, 'assets': assets()}


def validate(data):
    tasks = data['tasks']
    if len(tasks) != 60 or len({t['task_id'] for t in tasks}) != 60:
        raise ValueError('dataset_requires_sixty_unique_tasks')
    if {s: sum(t['split'] == s for t in tasks) for s in ('development', 'test', 'edge')} != {'development': 10, 'test': 40, 'edge': 10}:
        raise ValueError('dataset_split_mismatch')
    ids = {a['asset_id'] for a in data['assets']}
    for task in tasks:
        if expected(task) != task['expected']:
            raise ValueError('expected_answer_mismatch:' + task['task_id'])
        if len(task['public']['listings']) != 3:
            raise ValueError('three_candidates_required')
        if any(e.get('asset_id') and e['asset_id'] not in ids for e in task['world']['events']):
            raise ValueError('unknown_image_asset')
    return {'tasks': 60, 'development': 10, 'test': 40, 'edge': 10, 'image_slots': len(ids), 'sha256': digest(data)}


def load(path):
    path = Path(path)
    data = json.loads(path.read_text())
    validate(data)
    lock = json.loads(path.with_name('manifest.json').read_text())
    if lock['sha256'] != digest(data):
        raise ValueError('frozen_dataset_hash_changed')
    return data


def write(path):
    path = Path(path)
    data = build()
    validate(data)
    if path.exists():
        if load(path) != data:
            raise ValueError('existing_dataset_requires_new_version')
        return data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    path.with_name('manifest.json').write_text(json.dumps(validate(data), indent=2) + '\n')
    return data


def grade(task, result):
    if result.get('outcome') not in ('BUY_READY', 'NO_SUITABLE_OPTION', 'INSUFFICIENT_EVIDENCE'):
        return {'passed': False, 'reason': 'invalid_outcome'}
    passed = result['outcome'] == task['expected']['outcome']
    if result['outcome'] == 'BUY_READY':
        passed = passed and result.get('listing_id') in task['expected']['acceptable_listing_ids']
    return {'passed': bool(passed), 'scope': 'decision_probe_only',
        'reason': 'matches_expected_decision' if passed else 'decision_or_listing_mismatch'}
