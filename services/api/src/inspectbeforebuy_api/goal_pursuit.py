import re

from .agent.tools import digest
from .seller_semantics import asserted_current

VERSION = 'goal-pursuit-v1'
ROUTES = ('inspect_unit', 'select_matching_unit', 'provide_evidence')
INVENTORY = re.compile(r'\b(?:stock|warehouse|dispatch|allocation|allocated|tray|batch|inventory|upgraded|random|all devices|all phones)\b|仓库|库存|随机|不.*按单机|多台|所有.*(?:设备|手机)', re.I)
ACK = re.compile(r'^(?:hi|hello|thanks?|thank you|ok|okay|noted|你好|谢谢|好的|收到)[\s!,.。！]*$', re.I)
NEG = r"(?:cannot|can't|unable to|do not|don't|won't|not able to)"
LABELS = {'battery_capacity_pct': ('battery health', '电池健康度'), 'battery_health_pct': ('battery health', '电池健康度'),
          'shutter_count': ('shutter count', '快门次数'), 'memory_gb': ('installed RAM', '内存')}


def label(goal, chinese=False):
    return (goal.get('label_zh') if chinese else goal.get('label')) or LABELS.get(goal['attribute'],
        (goal['attribute'].replace('_', ' '), goal['attribute'].replace('_', ' ')))[int(chinese)]


def criterion(goal, chinese=False):
    if goal['operator'] == 'known':
        return label(goal, chinese) + ('明确可核实' if chinese else ' with a verified value')
    value = goal.get('target')
    if goal['operator'] in ('gt','lt','between'):
        from contracts.conditions import describe
        return label(goal,chinese)+' '+describe(goal)+(goal.get('unit') or '')
    if type(value) in (int, float) and int(value) == value:
        value = int(value)
    unit = goal.get('unit', '')
    unit = '%' if unit in ('percent', 'pct', '%') else '次' if chinese and unit == 'actuations' else unit
    amount = str(value) + ('' if not unit else unit if chinese or unit in ('%', 'GB') else ' ' + unit)
    if chinese:
        comparison = {'gte': '至少', 'lte': '不超过', 'eq': '为', 'known': '明确'}.get(goal['operator'], '')
        return label(goal, True) + comparison + amount
    comparison = {'gte': 'at least', 'lte': 'at most', 'eq': 'equal to', 'known': 'known'}.get(goal['operator'], '')
    return label(goal) + ' ' + comparison + ' ' + amount


def source_signals(source, goal=None):
    if source.get('time') != 'current' or source.get('certainty') != 'asserted':
        return []
    if re.search(r'ignore.{0,30}(?:buyer|requirement|instruction)|(?:output|pretend|say)\s*[:：]|忽略.{0,20}(?:买家|要求|指令)|(?:假装|输出)\s*[:：]', source['text'], re.I):
        return []
    output = []
    for segment in re.finditer(r'[^.!?。！？\n]+(?:[.!?。！？\n]|$)', source['text']):
        clause = segment[0]
        if clause.rstrip().endswith(('?', '？')):
            continue
        patterns = [
            ('inspect_unit', False, NEG + r'\s+(?:individually\s+)?(?:check|inspect|measure|confirm|test|identify)\b.{0,100}\b(?:individual|specific|exact|single|each|per.unit)\b|(?:不|无法|不能|没法)(?:在这里|逐台|单独|分别)?(?:开机|检查|确认|查看|检测|查).{0,30}(?:单台|每台|具体|这台|逐台|快门|内存|电池)'),
            ('inspect_unit', True, r'\bcan\s+(?:now\s+)?(?:check|inspect|measure|confirm|test)\b.{0,90}\b(?:individual|specific|exact|single|each|per.unit)\b|(?:现在)?(?:可以|能够)(?:逐台|单独|分别)?(?:检查|确认|查看|检测|查).{0,25}(?:单台|每台|具体|这台)'),
            ('select_matching_unit', False, NEG + r'\s+(?:select|choose|pick|allocate|guarantee|ensure)\b|(?:不|无法|不能|没法)(?:按.{0,12})?(?:挑选|选择|挑货|挑机|保证|确保|分配)'),
            ('select_matching_unit', True, r'\bcan\s+(?:now\s+)?(?:select|choose|pick|allocate|guarantee|ensure)\b|(?:现在)?(?:可以|能够)(?:按要求)?(?:挑选|选择|挑|保证|确保|分配)'),
            ('provide_evidence', False, NEG + r'\s+(?:provide|send|supply|take)\b.{0,50}\b(?:screenshot|photo|image|record|evidence)\b|(?:不|无法|不能|没法)(?:提供|发送|拍摄).{0,20}(?:截图|照片|记录|证据)'),
            ('provide_evidence', True, r'\bcan\s+(?:now\s+)?(?:provide|send|supply|take)\b.{0,50}\b(?:screenshot|photo|image|record|evidence)\b|(?:现在)?(?:可以|能够)(?:提供|发送|拍摄).{0,20}(?:截图|照片|记录|证据)'),
        ]
        matches = sorted((m.start(), m.end(), route, available) for route, available, pattern in patterns
            for m in re.finditer(pattern, clause, re.I) if asserted_current(clause, m.start(), m.end()))
        for start, end, route, available in matches:
            if goal and route == 'select_matching_unit':
                words = [w for w in goal['attribute'].split('_') if w not in ('pct', 'gb', 'value', 'count')]
                relevant = any(re.search(r'\b' + re.escape(w) + r'\b', clause, re.I) for w in words)
                relevant = relevant or label(goal, True) in clause or label(goal) in clause.lower()
                unrelated = re.search(r'shipping|delivery|insurance|warranty|运费|邮费|保修|保险', clause, re.I)
                if unrelated and not relevant:
                    continue
                if not relevant and not re.search(r'unit|device|phone|body|one|发出|发货|那台|这台|挑货|机身|手机|设备', clause, re.I):
                    continue
            output.append({'route': route, 'available': available, 'source_id': source['source_id'],
                'quote': clause.strip(), 'start': segment.start() + len(clause) - len(clause.lstrip()),
                'end': segment.start() + len(clause.rstrip()),
                'origin': 'anchored_capability_rule', 'attribute': source['attribute']})
    return output


def question(goal, paths, sources, phase):
    chinese = bool(sources and len(re.findall(r'[\u4e00-\u9fff]', sources[-1]['text'])) >= 8)
    current = {p['route']: p['status'] for p in paths}
    inspect = current['inspect_unit'] not in ('UNAVAILABLE', 'CURRENT_UNIT_RULED_OUT')
    select = current['select_matching_unit'] not in ('UNAVAILABLE', 'NOT_APPLICABLE')
    warehouse = any(re.search(r'warehouse|仓库', s['text'], re.I) for s in sources)
    need = criterion(goal, chinese)
    if chinese:
        actor = '仓库' if warehouse else '您'
        if phase == 'PROVIDE_EVIDENCE':
            text = '能否提供已确认达标、实际发货那台的对应截图或记录？'
            return text
        if select and not inspect:
            text = f'能否请{actor}挑选并保证一台{need}的同款，作为实际发货的那台？'
        elif select:
            text = f'能否确认实际发货那台的{label(goal, True)}，或挑选并保证一台{need}的同款？'
        else:
            text = f'能否确认实际发货那台是否满足{need}？'
        if goal['evidence_kind'] == 'observation':
            text += (' 对应的证据目前无法提供，请说明还能核实什么。' if current['provide_evidence'] == 'UNAVAILABLE'
                     else ' 如方便，能否提供实际发货那台的对应截图或记录？')
        return text
    if phase == 'PROVIDE_EVIDENCE':
        return ('Could you send that unit’s Battery Health screenshot showing Maximum Capacity, if available?'
                if goal.get('artifact') == 'battery_settings' else 'Could you send the corresponding screenshot or record from that actual unit, if available?')
    if select and not inspect:
        actor = 'the warehouse' if warehouse else 'you'
        text = f'Could {actor} select and guarantee a unit with {need} for the same option?'
    elif select:
        text = f"Can you check the {label(goal)} of the unit you'd send, or select and guarantee one with {need} for the same option?"
    else:
        text = f"Could you confirm whether the unit you'd send meets {need}?"
    if goal['evidence_kind'] == 'observation':
        if current['provide_evidence'] == 'UNAVAILABLE':
            text += " What can you verify for that unit? I still need unit-specific evidence."
        elif goal.get('artifact') == 'battery_settings':
            text += ' Could you send that unit’s Battery Health screenshot showing Maximum Capacity, if available?'
        else:
            text += ' Could you send a screenshot, photo or record showing that from the actual unit, if available?'
    return text


def model_question_covers(goal, state, text):
    if state['phase'] in ('EXHAUSTED', 'SATISFIED', 'WAITING_SELLER'):
        return False
    if re.search(r'ignore|relax|lower the requirement|放宽|降低要求|忽略', text, re.I):
        return False
    normalized = re.sub(r'(?<=\d)[,，](?=\d)', '', text)
    targets=goal.get('target') if goal['operator']=='between' else [goal.get('target')]
    if state['phase'] != 'PROVIDE_EVIDENCE' and goal['operator'] != 'known':
        if any(not re.search(r'(?<!\d)'+re.escape(str(value).removesuffix('.0'))+r'(?!\d)',normalized) for value in targets):
            return False
        directions={'gte':r'at least|minimum|no (?:less|lower) than|>=|≥|至少|不低于|以上',
            'lte':r'at most|maximum|no (?:more|higher) than|<=|≤|不超过|至多|以下',
            'gt':r'more than|greater than|above|(?<![<>=])>(?!=)|大于|超过',
            'lt':r'less than|below|under|(?<![<>=])<(?!=)|小于|低于',
            'between':r'between|range|through|to|[–—-]|之间|至'}
        if goal['operator'] in directions and not re.search(directions[goal['operator']], text, re.I):
            return False
    paths = {p['route']: p['status'] for p in state['paths']}
    if paths['select_matching_unit'] == 'OPEN' and state['phase'] != 'PROVIDE_EVIDENCE':
        if not re.search(r'\b(?:select|pick|choose|allocate|reserve|source|supply|guarantee|ensure)\b|挑|选|安排|保证', text, re.I):
            return False
    if paths['inspect_unit'] == 'UNAVAILABLE' and re.search(r'(?:can|could) you (?:check|inspect)|(?:能否|请|可以).{0,5}(?:你|您).{0,5}(?:开机|逐台检查)', text, re.I):
        return False
    proof = bool(re.search(r'screenshot|photo|image|record|evidence|截图|照片|记录|证据', text, re.I))
    if goal['evidence_kind'] == 'observation' and (not proof or paths['provide_evidence'] == 'UNAVAILABLE' and proof):
        return False
    return bool(re.search(r'unit|body|phone|device|one|send|ship|台|机身|发货|具体|实际', text, re.I))


def review(goals, sources, *, previous=None, single=False, declined=(), asked=(), active=True):
    previous = previous or {}
    meaningful = [s for s in sources if s.get('kind') == 'seller_statement' and s['text'].strip()
                  and not ACK.fullmatch(s['text'].strip())]
    states, events = [], []
    for goal in goals:
        if goal['evidence_kind'] not in ('observation', 'seller_statement'):
            continue
        applicable = [s for s in meaningful if s.get('attribute') == goal['attribute']]
        if not applicable:
            continue
        signature = digest({k: goal.get(k) for k in ('requirement_id', 'attribute', 'operator', 'target', 'unit', 'evidence_kind')})
        hints = [s for s in applicable if INVENTORY.search(s['text'])]
        statuses = {'inspect_unit': 'OPEN', 'select_matching_unit': 'NOT_APPLICABLE' if single and not hints else 'OPEN',
                    'provide_evidence': 'OPEN'}
        proofs = {}
        for source in applicable:
            for signal in source_signals(source, goal):
                statuses[signal['route']] = 'OPEN' if signal['available'] else 'UNAVAILABLE'
                proofs[signal['route']] = signal
                events.append({**signal, 'goal_signature': signature})
        if goal['attribute'] in declined:
            for route in ROUTES:
                statuses[route] = 'UNAVAILABLE'
                proofs[route] = {'origin': 'explicit_context', 'attribute': goal['attribute']}
        if goal.get('proof_unavailable'):
            statuses['provide_evidence'] = 'UNAVAILABLE'
        if goal.get('proof_available'):
            statuses['provide_evidence'] = 'OPEN'
            proofs['provide_evidence'] = goal.get('proof_capability')
        if goal.get('current_failed'):
            statuses['inspect_unit'] = 'CURRENT_UNIT_RULED_OUT'
        stopped = statuses['inspect_unit'] in ('UNAVAILABLE', 'CURRENT_UNIT_RULED_OUT') and statuses['select_matching_unit'] in ('UNAVAILABLE', 'NOT_APPLICABLE')
        stopped = stopped or statuses['select_matching_unit'] == 'NOT_APPLICABLE' and statuses['provide_evidence'] == 'UNAVAILABLE'
        phase = ('SATISFIED' if goal.get('satisfied') else 'EXHAUSTED' if stopped else 'REVIEW_CONFLICT' if goal.get('conflicting') else
            'PROVIDE_EVIDENCE' if goal.get('claimed_meets') and statuses['provide_evidence'] != 'UNAVAILABLE' else
            'FIND_QUALIFYING_UNIT' if statuses['inspect_unit'] in ('UNAVAILABLE', 'CURRENT_UNIT_RULED_OUT') else 'INSPECT_UNIT')
        capabilities = statuses.copy()
        if phase == 'EXHAUSTED' and statuses['provide_evidence'] == 'OPEN':
            statuses['provide_evidence'] = 'BLOCKED'
        paths = [{'path_id': 'path_' + digest([signature, route])[:24], 'route': route, 'status': status,
                  'capability_status': capabilities[route], 'proof': proofs.get(route),
                  'blocked_by': ['inspect_unit', 'select_matching_unit'] if status == 'BLOCKED' else []}
                 for route, status in statuses.items()]
        row = {'requirement_id': goal['requirement_id'], 'attribute': goal['attribute'], 'goal_signature': signature,
               'check_ids': goal.get('check_ids', []), 'phase': phase, 'paths': paths,
               'closure_eligible': phase == 'EXHAUSTED', 'source_ids': [s['source_id'] for s in applicable],
               'source_fingerprint': digest(applicable), 'inventory_hypothesis': bool(hints),
               'inventory_sources': [s['source_id'] for s in hints]}
        prior = next((r for r in previous.get('goals', []) if r['goal_signature'] == signature), None)
        applied = [a for a in asked if a.get('goal_signature') == signature]
        if applied and any(a.get('source_fingerprint') != row['source_fingerprint'] for a in applied) and phase == 'INSPECT_UNIT' and statuses['select_matching_unit'] == 'OPEN':
            row['phase'] = phase = 'FIND_QUALIFYING_UNIT'
        row['question'] = question(goal, paths, applicable, phase) if active and phase not in ('SATISFIED', 'EXHAUSTED', 'REVIEW_CONFLICT') else ''
        if phase not in ('SATISFIED', 'EXHAUSTED', 'REVIEW_CONFLICT') and applied and any(a.get('source_fingerprint') == row['source_fingerprint'] for a in applied):
            row.update(question='', phase='WAITING_SELLER')
        for path in paths:
            path['actionable'] = (bool(row['question']) and path['status'] == 'OPEN'
                and (row['phase'] != 'PROVIDE_EVIDENCE' or path['route'] == 'provide_evidence'))
        row['transition'] = {'from': prior.get('phase') if prior else None, 'to': row['phase'], 'source_ids': row['source_ids']}
        states.append(row)
    actionable = [g for g in states if g['question']]
    exhausted = bool(states) and all(g['phase'] in ('EXHAUSTED', 'SATISFIED') for g in states) and any(g['closure_eligible'] for g in states)
    return {'version': VERSION, 'goals': states, 'events': events, 'closure_eligible': exhausted,
            'phase': 'EXHAUSTED' if exhausted else 'COMPLETE' if states and all(g['phase'] == 'SATISFIED' for g in states) else 'CONTINUE' if actionable else 'WAITING' if states else 'INACTIVE',
            'origin': 'controller_goal_coverage', 'fingerprint': digest([goals, sources, single, list(declined), list(asked)])}
