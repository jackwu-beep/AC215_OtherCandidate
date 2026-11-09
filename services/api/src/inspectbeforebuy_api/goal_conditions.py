import re

from contracts.conditions import describe,numeric
from contracts.investigation import Requirement


COMMON = [
    {'attribute':'total_price_usd','label':'Price','unit':'USD','type':'number','min':0},
    {'attribute':'condition','label':'Condition','unit':'','type':'text'},
]
FIELDS = {
    'phone':[{'attribute':'storage_gb','label':'Storage','unit':'GB','type':'number','min':1},
        {'attribute':'battery_health_pct','label':'Battery health','unit':'%','type':'number','min':0,'max':100},
        {'attribute':'carrier_unlocked','label':'Carrier unlocked','unit':'','type':'boolean'}],
    'camera':[{'attribute':'shutter_count','label':'Shutter count','unit':'actuations','type':'number','min':0},
        {'attribute':'lens_mount','label':'Lens mount','unit':'','type':'text'},
        {'attribute':'lens_included','label':'Lens included','unit':'','type':'boolean'}],
    'computer':[{'attribute':'memory_gb','label':'RAM','unit':'GB','type':'number','min':1},
        {'attribute':'storage_gb','label':'Storage','unit':'GB','type':'number','min':1},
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
    labels = {'storage_gb': r'storage|capacity|存储|容量', 'memory_gb': r'RAM|memory|内存', 'model': r'model|型号',
        'cpu_model': r'processor|CPU|处理器', 'lens_mount': r'mount|卡口', 'condition': r'condition|成色'}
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
    number=r'(\d[\d,]*(?:\.\d+)?)'
    currency=r'(?:USD\s*|\$\s*)?'
    patterns=[r'(?:budget|price|预算|价格)\s*(?:is|of|为|是|:|：)?\s*(?:between|from)?\s*'+currency+number+r'\s*(?:USD|美元|dollars)?\s*(?:to|and|到|至|[-–—~])\s*'+currency+number,
        r'(?:between|from)\s*'+currency+number+r'\s*(?:to|and|[-–—])\s*'+currency+number+r'\s*(?:USD|dollars)']
    for pattern in patterns:
        match=re.search(pattern,text,re.I)
        if match:
            return {'requirement_id':'price','attribute':'total_price_usd','operator':'between',
                'target':[float(match[1].replace(',','')),float(match[2].replace(',',''))],'evidence_kind':'seller_statement'}
    directions={'at least':'gte','no less than':'gte','至少':'gte','不低于':'gte','>=':'gte','≥':'gte',
        'at most':'lte','no more than':'lte','maximum':'lte','最多':'lte','不超过':'lte','<=':'lte','≤':'lte',
        'more than':'gt','over':'gt','大于':'gt','超过':'gt','>':'gt','less than':'lt','under':'lt','小于':'lt','低于':'lt','<':'lt',
        'exactly':'eq','等于':'eq','=':'eq'}
    direction='|'.join(re.escape(v) for v in sorted(directions,key=len,reverse=True))
    match=re.search(r'('+direction+r')\s*(?:(?:USD|\$)\s*'+number+'|'+number+r'\s*(?:USD|美元|dollars))',text,re.I)
    if match:
        return {'requirement_id':'price','attribute':'total_price_usd','operator':directions[match[1].lower()],
            'target':float((match[2] or match[3]).replace(',','')),'evidence_kind':'seller_statement'}
    return None


def parse_explicit(text,*,with_spans=False):
    text=re.sub(r'\bbatery\b','battery',text,flags=re.I)
    output={}
    spans=[]
    direction=r'(>=|<=|≥|≤|>|<|=|at least|at most|no more than|no less than|more than|less than|above|below|under|over|exactly|minimum|maximum|至少|最多|不低于|不超过|大于等于|小于等于|大于|小于|等于)?'
    operators={'>=':'gte','≥':'gte','at least':'gte','minimum':'gte','至少':'gte','不低于':'gte',
        '<=':'lte','≤':'lte','at most':'lte','maximum':'lte','最多':'lte','不超过':'lte',
        'no less than':'gte','大于等于':'gte','no more than':'lte','小于等于':'lte',
        '>':'gt','more than':'gt','above':'gt','over':'gt','大于':'gt','<':'lt','less than':'lt','below':'lt','under':'lt','小于':'lt','=':'eq','exactly':'eq','等于':'eq'}
    suffix=r'\s*(\+|or more|or less|plus|及以上|及以下|以上|以下)?'
    battery=r'(?:battery(?:\s+health|\s+capacity)?|电池(?:健康(?:度)?|容量)?)'
    number=r'(\d+(?:\.\d+)?)'
    ranges=[('battery_health_pct',battery+r'\s*(?:between\s*)?'+number+r'\s*[%％]?\s*(?:to|and|到|至|[-–—~])\s*'+number+r'\s*[%％]',1),
        ('storage_gb',r'(?:between\s*)?'+number+r'\s*(?:GB)?\s*(?:to|and|到|至|[-–—~])\s*'+number+r'\s*GB(?![A-Za-z])',1)]
    for attribute,pattern,scale in ranges:
        for match in re.finditer(pattern,text,re.I):
            field='memory_gb' if attribute=='storage_gb' and re.search(r'(?:RAM|memory|内存)\s*$',text[:match.start()],re.I) else attribute
            target=[float(match[1])*scale,float(match[2])*scale]
            if target[0]>target[1]:
                continue
            spans.append(match.span())
            output[field]={'requirement_id':field,'attribute':field,'operator':'between','target':target,'evidence_kind':evidence_policy(field,text)}
    storage_unit=r'(GB|TB|[GT](?=\s*(?:[+,.;，。；]|$|with\b|battery\b|carrier\b|unlocked\b|and\b|SSD\b|HDD\b|or more\b|or less\b|plus\b|以上|以下|及以上|及以下|容量|存储)))'
    patterns=[('battery_health_pct',battery+r'\s*'+direction+r'\s*'+number+r'\s*[%％]'+suffix),
        ('battery_health_pct',direction+r'\s*'+number+r'\s*[%％]'+suffix+r'\s*'+battery),
        ('storage_gb',direction+r'\s*'+number+r'\s*'+storage_unit+r'(?![A-Za-z])'+suffix),
        ('shutter_count',r'(?:shutter(?: count)?|快门(?:数|次数)?)\s*'+direction+r'\s*(\d[\d,]*)')]
    for attribute,pattern in patterns:
        for match in re.finditer(pattern,text,re.I):
            if any(start<=match.start()<end or match.start()<=start<match.end() for start,end in spans):
                continue
            before=text[:match.start()]
            if attribute=='storage_gb' and len(match[3])==1 and (float(match[2])<16 and match[3].lower()=='g'
                    or re.search(r'(?:weigh(?:s|ing)?|weight|mass|重|重量)\s*[:=]?\s*$',before,re.I)):
                continue
            ram_prefix=re.search(r'(?:RAM|memory|内存)\s*$',before,re.I) and not re.search(r'\d+\s*GB\s*(?:RAM|memory|内存)\s*$',before,re.I)
            if attribute=='storage_gb' and (ram_prefix or re.match(r'\s*(?:RAM|memory|内存)\b',text[match.end():],re.I)):
                continue
            spans.append(match.span())
            op=operators.get((match[1] or '').lower(),'gte' if attribute=='battery_health_pct' else 'eq')
            value=float(match[2].replace(',',''))
            if attribute=='storage_gb' and match[3].lower() in ('tb','t'):
                value*=1024
            tail=match[4] if attribute=='storage_gb' else match[3] if attribute=='battery_health_pct' else None
            if tail:
                op='lte' if tail.lower() in ('or less','以下','及以下') else 'gte'
            output[attribute]={'requirement_id':'battery' if attribute=='battery_health_pct' else 'storage' if attribute=='storage_gb' else attribute,
                'attribute':attribute,'operator':op,'target':value,'evidence_kind':evidence_policy(attribute,text)}
    for pattern in [r'(?:RAM|memory|内存)\s*'+direction+r'\s*(\d+(?:\.\d+)?)\s*GB\b',direction+r'\s*(\d+(?:\.\d+)?)\s*GB\s*(?:RAM|memory|内存)\b']:
        for match in re.finditer(pattern,text,re.I):
            spans.append(match.span())
            output['memory_gb']={'requirement_id':'memory','attribute':'memory_gb','operator':operators.get((match[1] or '').lower(),'eq'),
                'target':float(match[2]),'evidence_kind':evidence_policy('memory_gb',text)}
    return (list(output.values()),spans) if with_spans else list(output.values())


def remaining_context(text,query):
    text=re.sub(r'\bbatery\b','battery',text,flags=re.I)
    _,spans=parse_explicit(text,with_spans=True)
    for start,end in sorted(spans,reverse=True):
        text=text[:start]+' '*(end-start)+text[end:]
    text=re.sub(re.escape(query),' ',text,flags=re.I)
    text=re.sub(r'(?:(?:at most|at least|under|over|maximum|minimum|budget|预算|不超过|至少)\s*(?:is|of|为|是|:|：)?\s*)?(?:(?:USD|\$)\s*\d[\d,.]*|\d[\d,.]*\s*(?:dollars|美元))',' ',text,flags=re.I)
    text=re.sub(r'\s+',' ',text).strip(' ,.;，。;')
    return '' if re.fullmatch(r'(?:with|and|battery|capacity|storage|buy|i want to|我想买|和|的|\s)*',text,re.I) else text[:1200]
