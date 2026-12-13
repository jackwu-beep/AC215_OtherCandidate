import json
import re
from datetime import datetime,timezone

from contracts.conditions import matches,numeric
from .goal_candidates import advertised,snapshot_total
from .goal_conditions import fields
from .goal_scope import scope,storage_values
from .tracking_store import now


def value_cell(candidate,record,attribute):
    entries=record.get('evidence',[])
    inactive={i for e in entries for i in e.get('supersedes',[])}
    active=[e for e in entries if e['evidence_id'] not in inactive and e['attribute']==attribute and e.get('value') is not None
        and e.get('subject')==candidate['item_id'] and e.get('time')=='current' and e.get('certainty')=='asserted']
    values={json.dumps(e['value'],sort_keys=True) for e in active}
    if len(values)>1:
        return {'value':None,'source':'Conflicting evidence','state':'CONFLICT','source_ids':[e['evidence_id'] for e in active]}
    if active:
        observed=[e for e in active if e['kind']!='seller_statement']
        entry=(observed or active)[-1]
        return {'value':entry['value'],'source':'Recorded unit evidence' if observed else 'Seller claim','state':'OBSERVED' if observed else 'CLAIM',
            'kind':entry['kind'],'source_ids':[entry['evidence_id']]}
    item=(candidate.get('snapshot') or {}).get('item') or candidate.get('display_item') or {}
    from .goal_listing_assessment import listing_claims
    claim=listing_claims(candidate).get(attribute,{})
    if claim.get('state')=='CONFLICT':
        return {'value':None,'source':'Conflicting listing details','state':'CONFLICT','source_ids':['listing:'+candidate['item_id']]}
    facts=advertised(candidate)
    value=claim.get('value',facts.get(attribute))
    if value is None and attribute=='storage_gb':
        choices=storage_values(candidate)
        value=choices[0] if len(choices)==1 else None
    if value is None and attribute=='condition':
        value=item.get('condition') or candidate.get('summary',{}).get('condition')
    if value is None and attribute=='lens_included':
        title=candidate['title']
        if re.search(r'\bwith\b[^,;]{0,35}\blens\b',title,re.I):
            value=True
        elif re.search(r'\bbody\s+only\b|no\s+lens',title,re.I):
            value=False
    if value is None:
        aspects=[a['value'] for a in item.get('aspects',[]) if re.sub(r'[^a-z0-9]','',a['name'].lower())==attribute.replace('_','')]
        if len(set(aspects))==1:
            value=aspects[0]
    if attribute=='repair_disclosure':
        lines=[line.strip() for line in item.get('description','').splitlines() if re.search(r'\brepair|replaced|replacement|维修|更换',line,re.I)]
        value='; '.join(lines)[:300] or None
    if attribute=='cosmetic_condition':
        lines=[line.strip() for line in item.get('description','').splitlines() if re.search(r'scratch|scuff|crack|dent|划痕|磕碰|裂纹',line,re.I)]
        value='; '.join(lines)[:400] or None
    if attribute=='return_policy':
        raw=(candidate.get('snapshot') or {}).get('raw',{})
        returns=raw.get('returnTerms') or {}
        value=('Returns accepted' if returns.get('returnsAccepted') else 'No returns') if 'returnsAccepted' in returns else None
    return {'value':value,'source':'Listing claim' if value is not None else 'Not provided','state':'CLAIM' if value is not None else 'UNKNOWN',
        'kind':'seller_statement','source_ids':['listing:'+candidate['item_id']] if value is not None else []}


def compare(service,owner,identity,candidate_ids):
    if len(set(candidate_ids))!=len(candidate_ids):
        raise ValueError('select_distinct_candidates')
    goal=service.repo.get(owner,identity)
    candidates=[service.repo.candidate(owner,identity,c) for c in candidate_ids]
    if any((scope(goal,c) or {}).get('status')=='MISMATCH' for c in candidates):
        raise ValueError('comparison_contains_out_of_scope_item')
    definitions={r['attribute']:r for r in fields(goal['category'])}
    definitions.update({'model':{'label':'Model','unit':''},'item_price':{'label':'Item price','unit':'USD'},
        'shipping_price':{'label':'Shipping','unit':'USD'},'listed_total':{'label':'Item + shipping, before tax','unit':'USD'},
        'repair_disclosure':{'label':'Repair disclosures','unit':''},'cosmetic_condition':{'label':'Cosmetic disclosures','unit':''},'return_policy':{'label':'Returns','unit':''}})
    requirements=(goal.get('intent') or {}).get('requirements',goal['requirements'])
    definitions['total_price_usd']={'label':'Checked checkout total' if goal['budget_scope']=='all_in' else 'Budget comparison total, before tax','unit':'USD'}
    attributes=['item_price']+[r['attribute'] for r in requirements]+['shipping_price','listed_total','model']
    attributes += [r['attribute'] for r in fields(goal['category']) if r['attribute']!='total_price_usd']+['cosmetic_condition','repair_disclosure','return_policy']
    columns=[]
    for candidate in candidates:
        record=service.detail(owner,identity,candidate['candidate_id'])['investigation'] or {}
        current=bool(record.get('result_fresh') and record.get('purchase_goal_requirements_revision')==goal['requirements_revision'])
        result=(record.get('result') or {}) if current else {}
        for finding in result.get('findings',[]):
            if finding['attribute'] not in attributes:
                attributes.append(finding['attribute'])
        cells={}
        from .goal_exceptions import active,requirements as listing_requirements
        exceptions=active(goal,candidate)
        effective={r['requirement_id']:r for r in listing_requirements(goal,candidate)}
        facts=advertised(candidate)
        for attribute in dict.fromkeys(attributes):
            if attribute in ('item_price','shipping_price','listed_total'):
                money=facts.get(attribute) if attribute!='listed_total' else None
                if attribute=='shipping_price':
                    money=(candidate.get('snapshot') or {}).get('item',{}).get('listing_facts',{}).get('shipping_price')
                    if money is None:
                        from .goal_candidates import display_item
                        money=display_item(candidate)['listing_facts'].get('shipping_price')
                total=snapshot_total(candidate.get('snapshot') or {}) if attribute=='listed_total' else None
                value=total/100 if total is not None else money['amount_minor']/100 if money and money.get('currency')=='USD' else None
                cell={'value':value,'source':'Listing price','state':'CLAIM' if value is not None else 'UNKNOWN','source_ids':['listing:'+candidate['item_id']]}
            else:
                cell=value_cell(candidate,record,attribute)
            if attribute=='total_price_usd':
                from .goal_checkout import checked_quote
                if goal['budget_scope']=='all_in':
                    valid=checked_quote(goal,candidate)
                    cell={'value':candidate['checkout_total']['amount_minor']/100 if valid else None,'source':'Buyer-checked checkout' if valid else 'Checkout total not confirmed',
                        'state':'OBSERVED' if valid else 'UNKNOWN','source_ids':[candidate['checkout_total']['evidence_id']] if valid else []}
                else:
                    total=snapshot_total(candidate.get('snapshot') or {})
                    cell={'value':total/100 if total is not None else None,'source':'Listing price','state':'CLAIM' if total is not None else 'UNKNOWN','source_ids':['listing:'+candidate['item_id']]}
            requirement=next((r for r in requirements if r['attribute']==attribute),None)
            finding=next((f for f in result.get('findings',[]) if f.get('requirement_id')==(requirement or {}).get('requirement_id') and requirement),None)
            cell['condition_status']=finding.get('requirement_status') if finding else 'UNKNOWN' if requirement else None
            exception=next((e for e in exceptions if e['attribute']==attribute),None)
            if exception:
                cell['accepted_exception']=exception['accepted_condition']
                cell['effective_condition']=effective[exception['requirement_id']]
            if requirement and numeric(cell.get('value')):
                cell['advertised_match']=matches(cell['value'],requirement)
            cells[attribute]=cell
        try:
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(candidate['snapshot']['fetched_at'].replace('Z','+00:00'))).total_seconds()
            stale=not 0<=age<=3600
        except (KeyError,ValueError):
            stale=True
        eligible=service.worker.eligible(goal,candidate) and candidate['candidate_id'] in goal['recommendations']
        cautions=[]
        if not result:
            cautions.append('Previous investigation needs reassessment' if record.get('result') else 'Investigation not completed')
        if stale:
            cautions.append('Listing facts need refreshing')
        if not eligible:
            cautions.append('Not approved for purchase')
        review_status=(result.get('review') or {}).get('decision') if result.get('coverage_reviewed') else 'AWAITING_REVIEW' if record.get('review_history') else 'NOT_REVIEWED'
        if review_status=='AWAITING_REVIEW':
            cautions.append('Updated investigation needs independent review')
        if any(c['state']=='CONFLICT' for c in cells.values()):
            cautions.append('Conflicting evidence')
        columns.append({'candidate_id':candidate['candidate_id'],'title':candidate['title'],'status':candidate['status'],'investigated':bool(result),
            'eligible':eligible,'cells':cells,'cautions':cautions,'badges':['Buyer accepted '+e['attribute']+' '+e['accepted_condition']+' for this item only' for e in exceptions],'review_status':review_status,
            'updated_at':candidate.get('updated_at'),'listing_fetched_at':(candidate.get('snapshot') or {}).get('fetched_at')})
        statuses=[cells[r['attribute']].get('condition_status') for r in requirements]
        missed=[r for r in requirements if cells[r['attribute']].get('condition_status')=='UNMET']
        if requirements and len(missed)==1 and all(s in ('MET','UNMET') for s in statuses) and result.get('coverage_reviewed'):
            from contracts.conditions import describe
            row=missed[0]
            columns[-1]['badges'].append('Alternative, fails '+definitions.get(row['attribute'],{}).get('label',row['attribute'])+' '+describe(row)+'; not recommended under current conditions')
    for column in columns:
        for attribute in attributes:
            column['cells'].setdefault(attribute,{'value':None,'source':'Not provided','state':'UNKNOWN','source_ids':[],'condition_status':None})
    prices=[c['cells']['listed_total']['value'] for c in columns]
    if all(numeric(v) for v in prices):
        cheapest=min(prices)
        for c,p in zip(columns,prices):
            c['price_gap_usd']=round(p-cheapest,2)
            if p==cheapest:
                c['badges'].append('Lowest listed total among compared items')
    item_prices=[c['cells']['item_price']['value'] for c in columns]
    if all(numeric(v) for v in item_prices):
        for c,p in zip(columns,item_prices):
            c['item_price_gap_usd']=round(p-min(item_prices),2)
    qualified=[c for c in columns if c['eligible']]
    if qualified:
        priced=[c for c in qualified if numeric(c['cells']['listed_total']['value'])]
        if priced:
            min(priced,key=lambda c:c['cells']['listed_total']['value'])['badges'].append('Lowest-price qualified option')
        if goal.get('value_priorities'):
            from .goal_value import comparison_key
            chosen=min((c for c in candidates if c['candidate_id'] in {x['candidate_id'] for x in qualified}),key=lambda c:comparison_key(goal,c,verified=True)[0])
            next(c for c in columns if c['candidate_id']==chosen['candidate_id'])['badges'].append('Best fit for your saved comparison priorities')
    return {'goal_id':identity,'requirements_revision':goal['requirements_revision'],'as_of':now(),
        'rows':[{'attribute':a,'label':definitions.get(a,{}).get('label',a.replace('_',' ').capitalize()),'unit':definitions.get(a,{}).get('unit',''),
            'condition':next((r for r in requirements if r['attribute']==a),None)} for a in dict.fromkeys(attributes)],
        'items':columns,'investigated_count':sum(c['investigated'] for c in columns),'purchase_recommendations':[c['candidate_id'] for c in qualified],
        'notice':'Observed differences explain the comparison, not a proven cause of the price gap. Missing seller replies stay unknown. Near matches never override your conditions.'}
