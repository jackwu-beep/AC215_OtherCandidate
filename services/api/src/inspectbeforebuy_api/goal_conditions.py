import re

from contracts.conditions import describe,numeric
from contracts.investigation import Requirement


COMMON = [
    {'attribute':'total_price_usd','label':'Price','unit':'USD','type':'number','min':0},
    {'attribute':'condition','label':'Condition','unit':'','type':'text'},
]
FIELDS = {
    'phone':[{'attribute':'storage_gb','label':'Storage','unit':'GB','type':'number','min':.001},
        {'attribute':'battery_health_pct','label':'Battery health','unit':'%','type':'number','min':0,'max':100},
        {'attribute':'carrier_unlocked','label':'Carrier unlocked','unit':'','type':'boolean'}],
    'camera':[{'attribute':'shutter_count','label':'Shutter count','unit':'actuations','type':'number','min':0},
        {'attribute':'lens_mount','label':'Lens mount','unit':'','type':'text'},
        {'attribute':'lens_included','label':'Lens included','unit':'','type':'boolean'}],
    'computer':[{'attribute':'memory_gb','label':'RAM','unit':'GB','type':'number','min':.001},
        {'attribute':'video_memory_gb','label':'Graphics memory','unit':'GB','type':'number','min':.001},
        {'attribute':'storage_gb','label':'Storage','unit':'GB','type':'number','min':.001},
        {'attribute':'battery_health_pct','label':'Battery health','unit':'%','type':'number','min':0,'max':100},
        {'attribute':'cpu_model','label':'Processor','unit':'','type':'text'}],
}


def fields(category):
    return COMMON+FIELDS.get(category,[])


def schema():
    return {'categories':{c:fields(c) for c in ('phone','camera','computer','unknown')},
        'operators':{'eq':'Exactly (=)','gt':'Greater than (>)','gte':'At least (≥)','lt':'Less than (<)',
            'lte':'At most (≤)','between':'Closed range (inclusive)'},'numeric_operators':['eq','gt','gte','lt','lte','between']}


def evidence_policy(attribute, text=''):
    from .goal_listing_assessment import METADATA
    labels = {'storage_gb': r'storage|capacity|存储|容量', 'memory_gb': r'RAM|memory|内存', 'video_memory_gb':r'VRAM|video memory|graphics memory|显存', 'model': r'model|型号',
        'cpu_model': r'processor|CPU|处理器', 'lens_mount': r'mount|卡口', 'lens_included':r'lens|镜头', 'condition': r'condition|成色'}
    label = labels.get(attribute, re.escape(attribute))
    proof = r'screenshot|photo|independent(?:ly)? verif\w*|截图|实机|独立验证'
    explicit = re.search(r'(?:' + label + r')[^.;。；\n]{0,60}(?:' + proof + r')|(?:' + proof + r')[^.;。；\n]{0,60}(?:' + label + r')', text, re.I)
    return 'seller_statement' if attribute in METADATA and not explicit else 'observation'


def validate_conditions(rows,category,budget_scope, text=''):
    definitions={f['attribute']:f for f in fields(category)}
    result=[]
    seen=set()
    for row in rows:
        raw=row.model_dump() if hasattr(row,'model_dump') else dict(row)
        attribute=raw['attribute']
        definition=definitions.get(attribute)
        if not definition or attribute in seen:
            raise ValueError('unknown_or_duplicate_condition')
        seen.add(attribute)
        target=raw.get('target')
        kind=definition['type']
        if kind=='number':
            values=target if raw['operator']=='between' else [target]
            if not all(numeric(v) and v>=definition.get('min',0) and v<=definition.get('max',float('inf')) for v in values):
                raise ValueError('condition_value_out_of_range')
            if attribute.endswith('_count') and any(v!=int(v) for v in values):
                raise ValueError('whole_count_required')
        elif raw['operator']!='eq' or (kind=='text' and (not isinstance(target,str) or not target.strip())) or (kind=='boolean' and not isinstance(target,bool)):
            raise ValueError('exact_text_or_boolean_condition_required')
        evidence='buyer_confirmation' if attribute=='total_price_usd' and budget_scope=='all_in' else 'seller_statement' if attribute=='total_price_usd' else evidence_policy(attribute,text)
        result.append(Requirement.model_validate({'requirement_id':raw.get('requirement_id') or attribute,'attribute':attribute,
            'operator':raw['operator'],'target':target,'unit':definition['unit'],'evidence_kind':evidence}).model_dump())
    return result


def condition_labels(rows):
    definitions={f['attribute']:f for c in FIELDS for f in fields(c)}
    return [{'attribute':r['attribute'],'label':definitions.get(r['attribute'],{}).get('label',r['attribute'].replace('_',' ').capitalize()),
        'comparison':describe(r),'unit':r.get('unit') or definitions.get(r['attribute'],{}).get('unit','')} for r in rows]


def canonical_request(query,rows,notes=''):
    labels=condition_labels(rows)
    return query+'. '+ '; '.join(r['label']+' '+r['comparison']+(' '+r['unit'] if r['unit'] else '') for r in labels)+('. '+notes.strip() if notes.strip() else '')


def parse_price(text):
    from .spec_values import normalize,number,NUMBER,DIRECTIONS,DIRECTION
    text=normalize(text)
    amount='('+NUMBER+r')(?![A-Za-z0-9_.,])'
    currency=r'(?:USD\s*|\$\s*)?'
    patterns=[r'(?:budget|price|预算|价格)\s*(?:is|of|为|是|:|：)?\s*(?:between|from)?\s*'+currency+amount+r'\s*(?:USD|美元|dollars)?\s*(?:to|and|到|至|[-–—~])\s*'+currency+amount,
        r'(?:between|from)\s*'+currency+amount+r'\s*(?:to|and|[-–—])\s*'+currency+amount+r'\s*(?:USD|dollars)']
    for pattern in patterns:
        match=re.search(pattern,text,re.I)
        if match:
            return {'requirement_id':'price','attribute':'total_price_usd','operator':'between',
                'target':[number(match[1]),number(match[2])],'evidence_kind':'seller_statement'}
    match=re.search(r'('+DIRECTION+r')\s*(?:(?:USD|\$)\s*'+amount+'|'+amount+r'\s*(?:USD|美元|dollars))',text,re.I)
    if match:
        if match[1].casefold()=='max' and re.search(r'\b(?:pro|m\d+|iphone\s*\d+)\s+$',text[:match.start()],re.I):
            return None
        return {'requirement_id':'price','attribute':'total_price_usd','operator':DIRECTIONS[match[1].casefold()],
            'target':number(match[2] or match[3]),'evidence_kind':'seller_statement'}
    match=re.search(r'(?:budget|预算)\s*(?:is|of|为|是|:|：)?\s*'+currency+amount,text,re.I)
    if match:
        return {'requirement_id':'price','attribute':'total_price_usd','operator':'lte','target':number(match[1]),'evidence_kind':'seller_statement'}
    return None


def parsed_conditions(text,category=None):
    from .spec_conditions import scan
    return scan(text,category)


def parse_explicit(text,*,with_spans=False,all_matches=False,category=None):
    rows,records,_=parsed_conditions(text,category)
    source=records if all_matches else rows
    identities={'storage_gb':'storage','memory_gb':'memory','battery_health_pct':'battery'}
    result=[{'requirement_id':identities.get(r['attribute'],r['attribute']),'attribute':r['attribute'],
        'operator':r['operator'],'target':r['target'],'evidence_kind':evidence_policy(r['attribute'],text)} for r in source]
    spans=[(r['start'],r['end']) for r in records]
    return (result,spans) if with_spans else result


def product_conditions(query):
    from .spec_values import FOREIGN_CURRENCY
    rows=parse_explicit(query or '')
    price=parse_price(query or '')
    if price and not re.search(FOREIGN_CURRENCY,query or '',re.I):
        rows.append(price)
    return rows


def condition_coverage(text,rows):
    from .spec_context import clauses
    from .spec_values import DIRECTION,NUMBER
    questions=[]
    definitions={f['attribute']:f['label'] for category in FIELDS for f in fields(category)}
    for clause in clauses(text):
        marker=re.search(r'\b(?:must(?:\s+not)?|requires?|required)\b|必须|一定要|需要',clause,re.I)
        if not marker:
            marker=re.search(r'\bneeds?\b',clause,re.I)
            if marker and re.fullmatch(r'\s*(?:a|an)\s+(?:(?:reliable|everyday|working|good|used|new|affordable)\s+)*(?:phone|camera|computer|laptop)(?:\s+for\s+(?!.*\b(?:with|that)\b).+)?',clause[marker.end():],re.I):
                continue
        if not marker:
            continue
        parsed,records,_=parsed_conditions(clause)
        masked=clause
        for row in sorted(records,key=lambda r:r['start'],reverse=True):
            masked=masked[:row['start']]+' '*(row['end']-row['start'])+masked[row['end']:]
        remainder=masked[marker.end():] if masked[marker.end():].strip(' .') else masked[:marker.start()]
        for row in [*rows,*parsed]:
            attribute=row['attribute']
            names=[definitions.get(attribute,''),attribute.replace('_',' ')]
            for name in names:
                if name:
                    remainder=re.sub(r'(?<!\w)'+re.escape(name)+r'(?!\w)',' ',remainder,flags=re.I)
            if isinstance(row.get('target'),str):
                remainder=re.sub(re.escape(row['target']),' ',remainder,flags=re.I)
            if attribute=='total_price_usd':
                remainder=re.sub(r'(?:USD|\$)\s*'+NUMBER+'|'+NUMBER+r'\s*(?:USD|dollars|美元)',' ',remainder,flags=re.I)
        remainder=re.sub(DIRECTION,' ',remainder,flags=re.I)
        remainder=re.sub(r'\b(?:a|an|the|i|we|my|our|it|with|and|be|have|has|support|supports|to|is|of|used|new|phone|iphone|camera|computer|laptop|macbook|air|pro|max|plus|mini|pixel|galaxy|sony|nikon|canon|eos|fujifilm|battery|health|storage|capacity|ram|ssd|hdd|gb|tb|percent|processor)\b',' ',remainder,flags=re.I)
        remainder=re.sub(r'\b(?:m\d+|z\d+|r\d+|a7[crs]?\d*|s\d+|[ivx]+|\d+)\b',' ',remainder,flags=re.I)
        remainder=re.sub(r'[^\w\u3400-\u9fff]+',' ',remainder).strip()
        if remainder:
            questions.append('This required condition is not covered by the available checks: '+remainder[:120]+'. Review or remove it before starting this search.')
    return list(dict.fromkeys(questions))


def align_product_conditions(query,rows,category):
    from contracts.conditions import compatible
    result=list(rows)
    indexed={r['attribute']:r for r in rows}
    supported={f['attribute']:f for f in fields(category)}
    questions=[]
    for row in product_conditions(query):
        attribute=row['attribute']
        if attribute not in supported:
            continue
        old=indexed.get(attribute)
        if old is None:
            result.append(row)
        elif not compatible(old,row):
            label=supported[attribute]['label'].lower()
            questions.append('The product name specifies '+label+' '+describe(row)+'. Update the product name or its '+label+' condition so they agree.')
    return result,questions


def review_conditions(goal):
    from .goal_listing_assessment import METADATA
    from .spec_conditions import LABELS
    saved=(goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))
    indexed={r['attribute'] for r in saved}
    source=goal.get('search_query') or ''
    if not goal.get('conditions_confirmed'):
        source+='; '+goal.get('request','')
    rows,questions=align_product_conditions(source,saved,goal.get('category','unknown'))
    questions.extend(condition_coverage((goal.get('search_query') or '')+'; '+goal.get('request','')+'; '+goal.get('purchase_notes',''),saved))
    questions.extend(parsed_conditions(goal.get('search_query') or '',goal.get('category'))[2])
    from .spec_values import FOREIGN_CURRENCY
    if re.search(FOREIGN_CURRENCY,goal.get('search_query') or '',re.I):
        questions.append('Confirm the budget currency before relying on this search; foreign amounts are not assumed to be USD.')
    for row in rows:
        if row['attribute'] not in indexed and (row['attribute'] not in METADATA or row['evidence_kind']!='seller_statement'):
            questions.append('Review and save the '+LABELS.get(row['attribute'],row['attribute'].replace('_',' '))+' condition before relying on purchase recommendations.')
    return list(dict.fromkeys(questions))


def remaining_context(text,query):
    from .spec_values import normalize
    text=re.sub(r'\bbatery\b','battery',normalize(text),flags=re.I)
    query=normalize(query)
    if query.strip():
        text=re.sub(r'(?<!\w)'+re.escape(query)+r'(?!\w)',' ',text,flags=re.I)
    _,spans=parse_explicit(text,with_spans=True)
    for start,end in sorted(spans,reverse=True):
        text=text[:start]+' '*(end-start)+text[end:]
    text=re.sub(r'(?:(?:at most|at least|under|over|maximum|minimum|budget|预算|不超过|至少)\s*(?:is|of|为|是|:|：)?\s*)?(?:(?:USD|\$)\s*\d[\d,.]*|\d[\d,.]*\s*(?:dollars|美元))',' ',text,flags=re.I)
    text=re.sub(r'\s+',' ',text).strip(' ,.;，。;')
    return '' if re.fullmatch(r'(?:with|and|battery|capacity|storage|buy|i want to|我想买|和|的|\s)*',text,re.I) else text[:1200]
