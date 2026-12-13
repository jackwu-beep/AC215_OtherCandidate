import copy
import re

from contracts.investigation import InvestigationDecision, PlannerDecision, ReviewerDecision
from .agent.tools import digest


def check_scope(record):
    return digest({identity: {key: value for key, value in row.items()
        if key not in ('requirement_status', 'evidence_status', 'evidence_ids', 'related_evidence_ids')}
        for identity, row in record['checks'].items()})


def parse_received(data, record=None):
    model = PlannerDecision if isinstance(data, dict) and 'review' not in data else InvestigationDecision
    return parse_plan(data, record, model=model)


def bounded_reason(data):
    reason = data.get('reason') if isinstance(data, dict) else None
    if not isinstance(reason, str) or len(reason) <= 2000:
        return data, []
    return {**data, 'reason': reason[:1987] + '… [shortened]'}, [{'field': 'reason',
        'origin': 'bounded_explanation', 'original_characters': len(reason), 'original_sha256': digest(reason)}]


def parse_plan(data, record=None, *, model=PlannerDecision):
    body, repairs = bounded_reason(data)
    if isinstance(body, dict) and isinstance(body.get('actions'), list):
        body = copy.deepcopy(body)
        fields = {'prepare_seller_question': {'check_ids', 'check_attributes', 'question'},
            'request_human_check': {'check_ids', 'question', 'choices'}}
        for number, action in enumerate(body['actions']):
            if not isinstance(action, dict) or action.get('tool') not in fields:
                continue
            misplaced = set(action) - {'tool', 'params'}
            params = action.get('params', {})
            if (not misplaced or not misplaced <= fields[action['tool']] or not isinstance(params, dict)
                    or any(key in params and params[key] != action[key] for key in misplaced)):
                continue
            action['params'] = {**params, **{key: action.pop(key) for key in sorted(misplaced)}}
            repairs.append({'field': 'actions[' + str(number) + '].params',
                'origin': 'unambiguous_parameter_nesting', 'moved_fields': sorted(misplaced)})
    if isinstance(body, dict) and set(body) == set(model.model_fields) - {'schema_version'}:
        version = model.model_json_schema()['properties']['schema_version']['const']
        body = {'schema_version': version, **body}
        repairs.append({'field': 'schema_version', 'value': version, 'origin': 'requested_protocol_metadata'})
    if record is not None and isinstance(body, dict) and isinstance(body.get('checks'), list):
        body = copy.deepcopy(body)
        for number, row in enumerate(body['checks']):
            if not isinstance(row, dict):
                continue
            requirement=next((r for r in record['intent']['requirements'] if r['requirement_id']==row.get('requirement_id')
                and r['attribute']==row.get('attribute')),None)
            if requirement and 'applicability' not in row:
                row['applicability']='APPLICABLE'
                repairs.append({'field':'checks['+str(number)+'].applicability','value':'APPLICABLE','origin':'immutable_buyer_requirement'})
            candidates = [c for c in record['checks'].values() if c['attribute'] == row.get('attribute')
                and c.get('requirement_id') == row.get('requirement_id') and c['evidence_kind'] == row.get('evidence_kind', 'observation')]
            previous = candidates[0] if len(candidates) == 1 else None
            if row.get('check_id') and (not previous or row['check_id'] != previous['check_id']):
                continue
            for key in ('requirement_status', 'evidence_status', 'evidence_ids', 'related_evidence_ids'):
                if key in row and previous and key in previous and row[key] == previous[key]:
                    repairs.append({'field': 'checks[' + str(number) + '].' + key,
                        'value': row.pop(key), 'origin': 'matching_server_readonly_echo'})
    return model.model_validate(body), repairs


def parse_review(data, record):
    reason_repair=[]
    if isinstance(data,dict) and 'reason' not in data and data.get('decision')=='REVISE' and isinstance(data.get('issues'),list) and data['issues'] and all(isinstance(i,dict) and isinstance(i.get('reason'),str) and i['reason'].strip() for i in data['issues']):
        data={**data,'reason':' '.join(i['reason'] for i in data['issues'])}
        reason_repair=[{'field':'reason','origin':'existing_issue_explanations','issue_count':len(data['issues'])}]
    body, repairs = bounded_reason(data)
    repairs=reason_repair+repairs
    decision = ReviewerDecision.model_validate(body)
    sources = set(record['sources']) | {e['evidence_id'] for e in record['evidence']} | {'intent', 'product'}
    for issue in decision.issues:
        if not set(issue.check_ids) <= set(record['checks']):
            raise ValueError('review_unknown_check')
        if not set(issue.source_ids) <= sources:
            raise ValueError('review_unknown_source')
        if issue.assumption_id and issue.assumption_id not in record.get('assumptions',{}):
            raise ValueError('review_unknown_assumption')
    return decision, repairs


def adapt_legacy(data, record, *, review=False):
    old, repairs = parse_plan(data, record, model=InvestigationDecision)
    if not review:
        if old.review is not None:
            raise ValueError('legacy_planner_review_not_null')
        body = old.model_dump(exclude={'review'})
        body['schema_version'] = 'investigation-plan-v1'
        return PlannerDecision.model_validate(body), repairs
    if old.disposition != 'FINISH' or old.checks or old.assertions or old.assumptions or old.actions or old.review is None:
        raise ValueError('legacy_review_contract')
    audit = old.review
    issues = []
    for field, kind in [('unsupported_claims', 'evidence'), ('unresolved_conflicts', 'conflict'), ('unverified_assumptions', 'assumption')]:
        issues.extend({'kind': kind, 'reason': reason, 'required_fix': reason} for reason in getattr(audit, field))
    if not audit.coverage_complete:
        issues.append({'kind': 'coverage', 'reason': audit.reason, 'required_fix': audit.reason})
    if not audit.reasonable_actions:
        issues.append({'kind': 'action', 'reason': audit.reason, 'required_fix': audit.reason})
    return ReviewerDecision.model_validate({'schema_version': 'investigation-review-v1',
        'decision': 'REVISE' if issues else 'APPROVE', 'issues': issues, 'reason': audit.reason}), repairs


def empty_decision(reason='Controller review of existing buyer requirements'):
    return PlannerDecision.model_validate({'schema_version': 'investigation-plan-v1', 'checks': [],
        'assertions': [], 'assumptions': [], 'actions': [], 'disposition': 'WAIT', 'reason': reason})


def anchored_quote(quote, source):
    if not isinstance(quote, str):
        return None
    if len(quote) >= 6 and source.count(quote) == 1:
        return quote
    for prefix in ('我', '本人', '买家', 'I ', 'The buyer ', 'the buyer '):
        if quote.startswith(prefix):
            candidate = quote[len(prefix):].strip()
            if len(candidate) >= 6 and source.count(candidate) == 1:
                return candidate
    return None


def ensure_requirements(record):
    for requirement in record['intent']['requirements']:
        identity = 'check_' + digest([record['product']['subject'], requirement['attribute'],
            requirement['requirement_id'], requirement['evidence_kind']])[:24]
        existing = record['checks'].get(identity) or {}
        record['checks'][identity] = {**existing, 'check_id': identity, 'attribute': requirement['attribute'],
            'requirement_id': requirement['requirement_id'], 'question': existing.get('question') or 'Does the actual unit meet this buyer requirement?',
            'why_material': existing.get('why_material') or 'Explicit buyer requirement', 'importance': 'required',
            'applicability': 'APPLICABLE', 'origin': 'buyer', 'source_ids': existing.get('source_ids', []),
            'evidence_kind': requirement['evidence_kind'], 'operator': requirement['operator'], 'target': requirement['target'],
            'expected_boolean': existing.get('expected_boolean'), 'buyer_quote': existing.get('buyer_quote')}


def redundant_numeric_assertion(record, row):
    from .investigator import numeric_anchor, source_index
    source = source_index(record).get(row['source_id'], {})
    if (type(row['value']) not in (int, float) or type(source.get('value')) not in (int, float)
            or source.get('kind') not in ('observation', 'buyer_confirmation')
            or source.get('attribute') != row['attribute'] or source.get('value') != row['value']
            or source.get('subject') != record['product']['subject'] or source.get('time') != 'current'
            or source.get('certainty') != 'asserted' or source.get('text', '').count(row['quote']) != 1):
        return False
    try:
        numeric_anchor(row['value'], row['quote'], attribute=row['attribute'])
    except ValueError:
        return False
    return True


def reconcile(engine, record, decision):
    from .investigator import TOOL_INPUTS
    working = copy.deepcopy(record)
    accepted = empty_decision(decision.reason).model_dump()
    accepted.update(disposition=decision.disposition)
    notes = []
    check_aliases = {}
    requirements = {r['requirement_id']: r for r in working['intent']['requirements']}
    for group in ('checks', 'assertions', 'assumptions'):
        for item in getattr(decision, group):
            row = item.model_dump()
            original = copy.deepcopy(row)
            try:
                if group == 'checks':
                    requirement = requirements.get(row['requirement_id'])
                    if requirement:
                        if row['importance'] != 'required' or row['applicability'] != 'APPLICABLE':
                            raise ValueError('research_requirement_strength_changed')
                        attribute = row['attribute']
                        alias = re.sub(r'_(?:value|reading|measurement)$', '', attribute)
                        if attribute != requirement['attribute'] and alias != requirement['attribute']:
                            raise ValueError('research_requirement_attribute_mismatch')
                        if row['evidence_kind'] != requirement['evidence_kind']:
                            raise ValueError('research_requirement_evidence_policy_changed')
                        if row['operator'] != 'known' and (row['operator'] != requirement['operator'] or row['target'] != requirement['target']):
                            raise ValueError('research_requirement_target_changed')
                        row.update(attribute=requirement['attribute'], importance='required', applicability='APPLICABLE',
                            operator=requirement['operator'], target=requirement['target'])
                        if row != original:
                            notes.append({'kind': 'canonical_requirement_binding', 'original': original, 'accepted': copy.deepcopy(row)})
                    elif row['importance'] == 'required':
                        quote = anchored_quote(row['buyer_quote'], working['intent']['use'])
                        if quote and quote != row['buyer_quote']:
                            notes.append({'kind': 'verbatim_anchor_normalized', 'original_quote': row['buyer_quote'], 'quote': quote})
                            row['buyer_quote'] = quote
                        observational = [r for r in requirements.values() if r['evidence_kind'] == 'observation']
                        if quote and len(observational) == 1 and re.search(r'screenshot|photo|evidence|record|截图|照片|证据|记录', quote, re.I):
                            notes.append({'kind': 'evidence_subcheck_already_required', 'proposal': original,
                                'requirement_id': observational[0]['requirement_id'], 'quote': quote})
                            check_aliases[row['attribute']] = observational[0]['attribute']
                            continue
                if group == 'assumptions' and row['resolved'] and row['source_id'] == 'intent':
                    quote = anchored_quote(row['quote'], working['intent']['use'])
                    if quote:
                        row['quote'] = quote
                one = empty_decision().model_dump()
                one[group] = [row]
                probe = copy.deepcopy(working)
                engine.apply(probe, PlannerDecision.model_validate(one))
                if group == 'assertions' and probe['assertions'] == working['assertions']:
                    notes.append({'kind': 'assertion_not_applicable', 'proposal': original,
                                  'reason': 'Source scope, time or certainty does not establish a current offered-unit fact'})
                    continue
                working = probe
                accepted[group].append(row)
            except (ValueError, TypeError, KeyError) as error:
                redundant = group == 'assertions' and str(error) == 'research_number_quote' and redundant_numeric_assertion(working, row)
                notes.append({'kind': 'redundant_assertion_ignored' if redundant else 'proposal_quarantined',
                    'group': group, 'proposal': original, 'reason': str(error)})
    for item in decision.actions:
        try:
            params = TOOL_INPUTS[item.tool].model_validate(item.params).model_dump()
            if item.tool == 'prepare_seller_question' and params.get('check_attributes'):
                identities = []
                for attribute in params['check_attributes']:
                    attribute = check_aliases.get(attribute, attribute)
                    matches = [c['check_id'] for c in working['checks'].values() if c['attribute'] == attribute]
                    if len(matches) != 1:
                        raise ValueError('research_check_attribute_ambiguous_or_unknown')
                    identities.append(matches[0])
                params = {'check_ids': list(dict.fromkeys(identities)), 'question': params['question']}
                notes.append({'kind': 'action_check_attributes_bound', 'attributes': item.params['check_attributes'],
                    'check_ids': params['check_ids'], 'strategy_changed': False})
            elif item.tool == 'prepare_seller_question':
                params.pop('check_attributes', None)
            if item.tool in ('prepare_seller_question', 'request_human_check') and any(i not in working['checks'] for i in params['check_ids']):
                raise ValueError('research_unknown_check')
            accepted['actions'].append({'tool': item.tool, 'params': params})
        except (ValueError, TypeError, KeyError) as error:
            notes.append({'kind': 'action_quarantined', 'proposal': item.model_dump(), 'reason': str(error)})
    return working, PlannerDecision.model_validate(accepted), notes
