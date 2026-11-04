from .goal_conditions import validate_conditions,canonical_request,fields


class GoalSpecificationService:
    def __init__(self,service):
        self.service,self.repo=service,service.repo

    def update(self,owner,identity,payload):
        goal=self.repo.get(owner,identity)
        category=payload['category'] if payload['category']!='unknown' else goal['category']
        if goal['category'] not in ('unknown',category):
            raise ValueError('start_a_new_purchase_for_a_different_category')
        query=' '.join(payload['search_query'].split())
        if len(query)<2:
            raise ValueError('marketplace_search_phrase_required')
        rows=validate_conditions(payload['conditions'],category,payload['budget_scope'],payload['notes'])
        previous={r['attribute']:r for r in (goal.get('intent') or {}).get('requirements',goal['requirements'])}
        from .goal_conditions import evidence_policy
        for row in rows:
            if row['attribute']!='total_price_usd' and row['attribute'] in previous and (not goal.get('conditions_confirmed') or evidence_policy(row['attribute'],goal['request'])=='observation'):
                row['evidence_kind']=previous[row['attribute']]['evidence_kind']
        supported={f['attribute'] for f in fields(category)}
        rows.extend(r for r in (goal.get('intent') or {}).get('requirements',goal['requirements']) if r['attribute'] not in supported|{'model'})
        request=canonical_request(query,rows,payload['notes'])
        self.repo.change(owner,identity,payload['event_id'],payload['expected_revision'],request,rows,
            changes={'search_query':query,'category':category,'budget_scope':payload['budget_scope'],'conditions_confirmed':True,'purchase_notes':payload['notes']})
        return self.service.view(owner,identity)
