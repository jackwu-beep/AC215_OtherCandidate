from .goal_conditions import validate_conditions,canonical_request,fields,align_product_conditions,parsed_conditions,condition_coverage


class GoalSpecificationService:
    def __init__(self,service):
        self.service,self.repo=service,service.repo

    def update(self,owner,identity,payload):
        goal=self.repo.get(owner,identity)
        category=payload['category'] if payload['category']!='unknown' else goal['category']
        if goal['category'] not in ('unknown',category):
            raise ValueError('start_a_new_purchase_for_a_different_category')
        query=' '.join(payload['search_query'].split())
        import re
        from .spec_values import FOREIGN_CURRENCY,normalize
        query=normalize(query)
        if re.search(FOREIGN_CURRENCY,query,re.I):
            raise ValueError('Use an explicit USD budget; foreign currency amounts are not converted automatically.')
        if len(query)<2:
            raise ValueError('marketplace_search_phrase_required')
        rows=validate_conditions(payload['conditions'],category,payload['budget_scope'],payload['notes'])
        rows,questions=align_product_conditions(query,rows,category)
        questions.extend(parsed_conditions(query,category)[2])
        questions.extend(condition_coverage(query+'; '+payload['notes'],rows))
        from .goal_scope import model_keys
        if len(model_keys(query))>1:
            questions.append('Choose one exact model and variant before saving this search.')
        if questions:
            raise ValueError(questions[0])
        rows=validate_conditions(rows,category,payload['budget_scope'],payload['notes'])
        previous={r['attribute']:r for r in (goal.get('intent') or {}).get('requirements',goal['requirements'])}
        from .goal_conditions import evidence_policy
        for row in rows:
            if row['attribute']!='total_price_usd' and row['attribute'] in previous and (not goal.get('conditions_confirmed') or evidence_policy(row['attribute'],goal['request'])=='observation'):
                row['evidence_kind']=previous[row['attribute']]['evidence_kind']
        supported={f['attribute'] for f in fields(category)}
        rows.extend(r for r in (goal.get('intent') or {}).get('requirements',goal['requirements']) if r['attribute'] not in supported|{'model'})
        request=canonical_request(query,rows,payload['notes'])
        from .goal_scope import search_key
        from contracts.conditions import canonical_value
        def criteria(values):
            return sorted((r['attribute'],r['operator'],str(canonical_value(r['target'],r['attribute'])),r.get('evidence_kind')) for r in values)
        if (goal.get('conditions_confirmed') and criteria(rows)==criteria(previous.values())
                and search_key(query)==search_key(goal.get('search_query')) and category==goal['category']
                and payload['budget_scope']==goal['budget_scope'] and payload['notes'].strip()==goal.get('purchase_notes','').strip()):
            self.repo.mutate(owner,identity,payload['event_id'],payload['expected_revision'],{'specification':payload},
                lambda db,current:current.update(search_query=query,request=request))
            return self.service.view(owner,identity)
        self.repo.change(owner,identity,payload['event_id'],payload['expected_revision'],request,rows,
            changes={'search_query':query,'category':category,'budget_scope':payload['budget_scope'],'conditions_confirmed':True,'purchase_notes':payload['notes']})
        return self.service.view(owner,identity)
