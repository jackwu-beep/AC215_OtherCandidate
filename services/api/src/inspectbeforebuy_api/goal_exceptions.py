import copy
from datetime import datetime, timezone

from contracts.conditions import describe, matches
from .agent.tools import digest
from .goal_candidates import advertised


def requirements(goal, candidate):
    rows=copy.deepcopy((goal.get('intent') or {}).get('requirements',goal.get('requirements',[])))
    facts=advertised(candidate)
    for row in rows:
        saved=(candidate.get('requirement_exceptions') or {}).get(row['requirement_id']) or {}
        if (saved.get('requirements_revision')==goal['requirements_revision'] and saved.get('original')==row
                and facts.get(row['attribute'])==saved.get('disclosed_value')):
            row.update(operator=saved['accepted']['operator'],target=saved['accepted']['target'])
    return rows


def active(goal,candidate):
    original=(goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))
    changed={r['requirement_id']:r for r in requirements(goal,candidate)}
    return [candidate['requirement_exceptions'][r['requirement_id']] for r in original if changed[r['requirement_id']]!=r]


def proposals(goal,candidate):
    from .goal_review import policy_block
    from .goal_scope import scope
    if (goal.get('lifecycle','OPEN')!='OPEN' or not fresh(candidate) or candidate.get('status')=='UNAVAILABLE' or (candidate.get('snapshot') or {}).get('item',{}).get('unavailable_reason')
            or policy_block(goal,candidate) or (scope(goal,candidate) or {}).get('status')=='MISMATCH'):
        return []
    facts=advertised(candidate);options=[]
    for row in requirements(goal,candidate):
        value=facts.get(row['attribute']);target=row.get('target')
        if row['attribute']=='total_price_usd' or type(value) not in (int,float) or matches(value,row) is not False:
            continue
        if row['operator']=='between':
            bound=target[0] if value<target[0] else target[1]
        elif type(target) in (int,float):bound=target
        else:continue
        tolerance=2 if row['attribute'].endswith('_pct') else max(abs(bound),1)*.05
        if abs(value-bound)>tolerance:
            continue
        accepted=copy.deepcopy(row)
        if row['operator']=='between':accepted['target']=[min(target[0],value),max(target[1],value)]
        else:
            accepted['target']=value
            accepted['operator']={'gt':'gte','lt':'lte'}.get(row['operator'],row['operator'])
        options.append({'proposal_id':digest([goal.get('goal_id'),goal['requirements_revision'],candidate.get('candidate_id'),candidate.get('item_id'),candidate['version'],row,value]),
            'requirement_id':row['requirement_id'],'attribute':row['attribute'],'original':row,'accepted':accepted,
            'confirmation_text':'For this listing only, I accept '+row['attribute']+' '+describe(accepted),
            'disclosed_value':value,'original_condition':describe(row),'accepted_condition':describe(accepted),
            'unit':row.get('unit') or ('%' if row['attribute'].endswith('_pct') else 'GB' if row['attribute'].endswith('_gb') else ''),
            'scope':'this_listing_only','evidence_kind_unchanged':True})
    if options:
        trial=copy.deepcopy(candidate)
        trial.setdefault('requirement_exceptions',{}).update({o['requirement_id']:{**o,'requirements_revision':goal['requirements_revision']} for o in options})
        from .goal_review import exclusion
        if exclusion(goal,trial):return []
    return options


def fresh(candidate):
    try:
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z','+00:00'))).total_seconds()
        return 0<=age<=3600
    except (ValueError,TypeError,KeyError):return False
