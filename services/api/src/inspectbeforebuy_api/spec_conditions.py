import re

from contracts.conditions import lower_bound,upper_bound
from .spec_values import NUMBER,NUMBER_START,NUMBER_END,DIRECTION,capacity_tokens,comparison,normalize,number,malformed_capacities,multiplied_capacity


LABELS={'storage_gb':'storage','memory_gb':'RAM','video_memory_gb':'graphics memory','battery_health_pct':'battery health','shutter_count':'shutter count',
    'carrier_unlocked':'carrier unlock','lens_mount':'lens mount','lens_included':'included lens','cpu_model':'processor','condition':'condition'}


def scan(text,category=None):
    text=normalize(text)
    text=re.sub(r'\bbatery\b','battery',text,flags=re.I)
    records=[]
    issues=[]
    def add(attribute,target,start,end,op='eq'):
        records.append({'attribute':attribute,'operator':op,'target':target,'start':start,'end':end})
    for token in capacity_tokens(text,category=category):
        if token['error']:
            issues.append(token['error'])
            continue
        if re.search(r"(?:\bnot|don't need|do not need|不是|不需要)\s*(?:(?:"+DIRECTION+r')\s*)?$',text[:token['start']],re.I):
            issues.append('State the desired capacity positively; a negated value is not applied as a filter.')
            continue
        add(token['attribute'],token['value'],token['start'],token['end'],comparison(text[:token['start']],text[token['end']:]))
    labels={'battery_health_pct':r'(?:battery(?:\s+health(?:\s+level)?|\s+capacity)?|batt\s+health|\bBH\b|maximum capacity|电池健康(?:度)?|最大容量)',
        'shutter_count':r'(?:shutter(?:\s+count|\s+actuations)?|快门(?:数|次数)?)'}
    for attribute,label in labels.items():
        unit=r'(?:%|percent|％)' if attribute=='battery_health_pct' else r'(?:actuations|shots|次)?'
        pattern=label+r'\s*(?:(?:is|of|为|是)\s*|[:：=]\s*)?(?P<direction>'+DIRECTION+r')?\s*(?P<number>'+NUMBER+r')\s*'+unit+r'(?![A-Za-z\d]|[.,]\d)'
        for match in re.finditer(pattern,text,re.I):
            add(attribute,number(match['number']),match.start(),match.end(),comparison(match['direction'] or '',text[match.end():],default='gte' if attribute=='battery_health_pct' else 'eq'))
        if attribute=='battery_health_pct':
            pattern=NUMBER_START+r'(?P<number>'+NUMBER+r')\s*(?:%|percent)\s*(?P<suffix>\+|plus|or more)?\s*'+label
            for match in re.finditer(pattern,text,re.I):
                add(attribute,number(match['number']),match.start(),match.end(),comparison(text[:match.start()],match['suffix'] or '',default='gte'))
        else:
            for match in re.finditer(NUMBER_START+r'(?P<number>'+NUMBER+r')\s*(?:actuations|shots)?\s*'+label,text,re.I):
                add(attribute,number(match['number']),match.start(),match.end(),comparison(text[:match.start()]))
        ranged=label+r'\s*(?:between|from)?\s*(?P<lo>'+NUMBER+r')\s*(?:%|percent)?\s*(?:to|and|[-–—~]|到|至)\s*(?P<hi>'+NUMBER+r')\s*'+unit+r'(?![A-Za-z\d]|[.,]\d)'
        for match in re.finditer(ranged,text,re.I):
            records[:]=[r for r in records if not (r['attribute']==attribute and match.start()<=r['start']<match.end())]
            add(attribute,[number(match['lo']),number(match['hi'])],match.start(),match.end(),'between')
        for row in [r for r in records if r['attribute']==attribute and r['operator']!='between']:
            end=row['end']
            while match:=re.match(r'\s*(?:and|[,，]|且|并且)\s*(?P<direction>'+DIRECTION+r')\s*(?P<number>'+NUMBER+r')\s*'+unit+r'(?![A-Za-z\d]|[.,]\d)',text[end:],re.I):
                add(attribute,number(match['number']),end,end+match.end(),comparison(match['direction']))
                end+=match.end()
    if category in ('phone',None,'unknown'):
        for pattern,value in [(r'\b(?:factory\s+unlocked|carrier\s+unlocked|network\s+unlocked|not\s+(?:carrier\s+)?locked|unlocked\s+(?:phone|for\s+(?:any|all)\s+carrier))\b|无锁|全网通',True),
                (r'\b(?:carrier\s+locked|network\s+locked|locked\s+to\s+(?:a\s+)?carrier|not\s+(?:(?:factory|carrier|network)\s+)?unlocked)\b|有锁|锁机',False)]:
            for match in re.finditer(pattern,text,re.I):
                if value and re.search(r'\bnot\s*$',text[:match.start()],re.I):
                    continue
                if not any(r['attribute']=='carrier_unlocked' and r['start']<match.end() and r['end']>match.start() for r in records):
                    add('carrier_unlocked',value,*match.span())
        for match in re.finditer(r'\b(?:carrier\s+)?unlocked\b',text,re.I):
            if not any(r['attribute']=='carrier_unlocked' and r['start']<=match.start()<r['end'] for r in records):
                add('carrier_unlocked',True,*match.span())
    if category in ('camera',None,'unknown'):
        lens=r'lens\b(?!\s+(?:cap|caps|hood|adapter|filter)\b)'
        for pattern,value in [(r'\b(?:body\s+only|(?:without\s+(?:a\s+)?|no\s+)'+lens+r'(?:\s+included)?|lens\s+(?:is\s+)?not\s+included)\b|不含镜头|仅机身',False),
                (r'\blens\s+(?:is\s+)?included\b|\b(?:with|includes?)\s+(?:a\s+|the\s+)?'+lens+r'|含镜头',True)]:
            for match in re.finditer(pattern,text,re.I):
                if not any(r['attribute']=='lens_included' and r['start']<match.end() and r['end']>match.start() for r in records):
                    add('lens_included',value,*match.span())
        mount=r'Sony\s+E(?:[- ]mount)?|E[- ]mount|Canon\s+(?:EF-S|EF|RF-S|RF)(?:[- ]mount)?|Nikon\s+[FZ](?:[- ]mount)?|(?:Fujifilm\s+)?X[- ]mount|L[- ]mount'
        for match in re.finditer(r'(?<!\w)(?:'+mount+r')(?!\w)',text,re.I):add('lens_mount',match[0],*match.span())
    if category=='computer' or re.search(r'macbook|laptop|computer|电脑',text,re.I):
        processor=r'\b(?:Apple\s+)?M\d+(?:\s+(?:Pro|Max|Ultra))?\b|\b(?:Intel\s+)?(?:Core\s+)?i[3579]-\d{4,5}[A-Z]{0,3}\b|\b(?:AMD\s+)?Ryzen\s+[3579]\s+\d{4}[A-Z]{0,3}\b'
        for match in re.finditer(processor,text,re.I):
            value='Apple '+match[0] if re.fullmatch(r'M\d+(?:\s+(?:Pro|Max|Ultra))?',match[0],re.I) else match[0]
            add('cpu_model',value,*match.span())
    for match in re.finditer(r'\bcondition\s*[:=]\s*(new|used(?:\s*[-–]\s*(?:very good|good|excellent))?|refurbished|excellent|good)\b',text,re.I):
        add('condition',match[1],*match.span())
    for attribute,label in [('carrier_unlocked',r'carrier\s+unlocked'),('lens_included',r'lens\s+included')]:
        for match in re.finditer(r'(?:'+label+r')\s*[:=]\s*(true|false|yes|no|是|否)(?![A-Za-z])',text,re.I):
            records[:]=[r for r in records if not (r['attribute']==attribute and match.start()<=r['start']<match.end())]
            add(attribute,match[1].casefold() in ('true','yes','是'),*match.span())
    capacities=[r for r in records if r['attribute'].endswith('_gb')]
    ranges=[]
    for first,second in zip(capacities,capacities[1:]):
        gap=text[first['end']:second['start']]
        between=bool(re.search(r'\bbetween\s*$',text[:first['start']],re.I))
        if first['attribute']==second['attribute'] and re.fullmatch(r'\s*(?:to|[-–—~]|到|至|and)\s*',gap,re.I) and ('and' not in gap.lower() or between):
            if ranges and ranges[-1][-1] is first:
                ranges[-1].append(second)
            else:
                ranges.append([first,second])
    for group in ranges:
        records[:]=[r for r in records if not any(r is member for member in group)]
        if len(group)!=2:
            issues.append('Choose exactly two bounds for a range; a chain of capacities is ambiguous.')
            continue
        first,second=group
        add(first['attribute'],[first['target'],second['target']],first['start'],second['end'],'between')
    output=[]
    for attribute in dict.fromkeys(r['attribute'] for r in records):
        found=[r for r in records if r['attribute']==attribute]
        unique={(r['operator'],tuple(r['target']) if isinstance(r['target'],list) else r['target']) for r in found}
        if len(unique)==1:
            output.append(found[0])
            continue
        lows=[lower_bound(r) for r in found if lower_bound(r)]
        highs=[upper_bound(r) for r in found if upper_bound(r)]
        if lows and highs and all(r['operator'] in ('gte','lte','between') for r in found):
            low,high=max(v[0] for v in lows),min(v[0] for v in highs)
            if low<=high:
                output.append({**found[0],'operator':'between','target':[low,high]})
                continue
        issues.append('Choose one '+LABELS[attribute]+' condition or an explicit range; multiple values are not selected automatically.')
    for attribute,label in labels.items():
        if re.search(label+r'\s*[:=]?\s*\d',text,re.I) and not any(r['attribute']==attribute for r in records):
            issues.append('Enter '+LABELS[attribute]+' with '+('a percent value' if attribute=='battery_health_pct' else 'a whole count')+'.')
        if re.search(r'(?:\bnot\s+|不是|不需要)'+label+'|'+label+r'\s+(?:not|不是)\s*\d',text,re.I):
            output[:]=[r for r in output if r['attribute']!=attribute]
            issues.append('State the desired '+LABELS[attribute]+' condition positively before applying it.')
    for row in output[:]:
        values=row['target'] if isinstance(row['target'],list) else [row['target']]
        if (row['attribute'].endswith('_gb') or row['attribute'] in ('battery_health_pct','shutter_count')) and (any(v<0 for v in values)
                or row['attribute'].endswith('_gb') and any(v==0 for v in values)
                or row['attribute']=='battery_health_pct' and any(v>100 for v in values)
                or row['attribute']=='shutter_count' and any(v!=int(v) for v in values)
                or row['operator']=='between' and values[0]>values[1]):
            output.remove(row)
            issues.append('Check the '+LABELS[row['attribute']]+' value and range.')
    if malformed_capacities(text):
        issues.append('Use an unambiguous capacity number, for example 1,024 GB or 1024 GB.')
    if multiplied_capacity(text):
        output[:]=[r for r in output if not r['attribute'].endswith('_gb')]
        issues.append('Confirm the installed capacity and drive configuration; multiplied drive sizes are not treated as one drive.')
    for row in output[:]:
        before=re.split(r'[,;，。；.!?]',text[:row['start']])[-1][-35:]
        next_start=min((r['start'] for r in records if r['start']>=row['end'] and r is not row),default=len(text))
        after=re.split(r'[,;，。；.!?]',text[row['end']:next_start])[0]
        if re.search(r'\b(?:prefer|preferably|ideally|optional|maybe|perhaps|around|roughly|approximately)\b|最好|优先|可能|大约',before,re.I) or re.search(r'\b(?:preferred|optional|not required|not needed|if cheap|if possible)\b|可选|不需要|最好',after,re.I):
            output.remove(row)
            issues.append('Confirm whether '+LABELS[row['attribute']]+' is required or a preference before applying it as a filter.')
    return output,records,list(dict.fromkeys(issues))
