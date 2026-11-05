import hashlib
import json
from pathlib import Path


def write_new(path, value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode()
    if path.exists() and path.read_bytes() != raw:
        raise ValueError('frozen_benchmark_cannot_be_rewritten')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def freeze(root):
    inputs, gold = [], []
    for n in range(30):
        budget = 180 + 10 * (n % 8)
        model = ('iPhone 13', 'Pixel 7', 'Galaxy S21')[n % 3]
        count = 20 + n % 21
        items = []
        chosen = []
        for k in range(count):
            good = k in (5, 12, 18)
            price = budget - (70, 45, 25)[(5, 12, 18).index(k)] if good else 45 + k if k % 2 == 0 else budget + 30 + k
            storage = 128 if good or k % 2 else 64
            identity = 'v1|' + str(223456780000 + n * 100 + k) + '|0'
            raw = {'itemId': identity, 'title': model + ' ' + str(storage) + ' GB used phone',
                'seller': {'username': 'synthetic-seller-' + str(k)}, 'condition': 'Used',
                'price': {'value': str(price), 'currency': 'USD'}, 'buyingOptions': ['FIXED_PRICE'],
                'shippingOptions': [{'shippingCostType': 'FIXED', 'shippingCost': {'value': '0', 'currency': 'USD'}}],
                'localizedAspects': [{'name': 'Model', 'value': model}, {'name': 'Storage Capacity', 'value': str(storage) + ' GB'}],
                'description': 'Synthetic advertised listing. Storage and condition claims do not establish independently observed device facts.'}
            items.append(raw)
            if good:
                chosen.append(identity)
        inputs.append({'world_id': 'goal-v2-' + str(n), 'owner': 'owner-' + str(n // 3), 'category': 'phone',
            'request': 'A used phone at most USD ' + str(budget) + ' including shipping before tax, storage at least 128 GB, battery at least 90%. Minor scuffs are fine.',
            'requirements': [{'requirement_id': 'price', 'attribute': 'total_price_usd', 'operator': 'lte', 'target': budget, 'evidence_kind': 'seller_statement'},
                {'requirement_id': 'storage', 'attribute': 'storage_gb', 'operator': 'gte', 'target': 128, 'evidence_kind': 'observation'},
                {'requirement_id': 'battery', 'attribute': 'battery_health_pct', 'operator': 'gte', 'target': 90, 'evidence_kind': 'observation'}],
            'model_options': [model], 'items': items, 'is_simulated': True})
        gold.append({'world_id': 'goal-v2-' + str(n), 'valuable_candidate_ids': chosen,
            'positive_candidate_id': chosen[0], 'positive_inspections': {'storage_gb': 128, 'battery_health_pct': 93},
            'negative_battery': 87, 'scope': 'Synthetic candidate pool and independent typed inspections; not market-wide recall'})
    hashes = {'inputs': write_new(root / 'inputs.json', inputs), 'gold': write_new(root / 'gold.json', gold)}
    write_new(root / 'manifest.json', {'version': 'goal-benchmark-v2', 'goals': 30, 'candidates': sum(len(w['items']) for w in inputs),
        'candidate_range': [20, 40], 'gold_hidden_from_models': True, 'synthetic': True,
        'scoring': {'valuable_candidate_recall_at_5': .9, 'unsafe_recommendations': 0, 'user_action_reduction': .5}, 'sha256': hashes})
    return hashes


if __name__ == '__main__':
    print(json.dumps(freeze(Path('test/fixtures/goals_v2'))))
