import re
import unicodedata
import math
from decimal import Decimal


NUMBER = r'[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*[kK万千])?'
NUMBER_START = r'(?:(?<![\w.,])|(?<=[A-Za-z]))'
NUMBER_END = r'(?![\d.,])'
CAPACITY = re.compile(NUMBER_START+r'(?P<number>'+NUMBER+r')\s*(?P<unit>GiB|TiB|MiB|GB|TB|MB|[GT])(?:(?![A-Za-z0-9])|(?=(?:RAM|VRAM|SSD|HDD)(?:\d|\b)))',re.I)
UNITS = {'gb':1,'g':1,'tb':1000,'t':1000,'mb':.001,'gib':2**30/10**9,'tib':2**40/10**9,'mib':2**20/10**9}
DIRECTIONS = {'at least':'gte','no less than':'gte','minimum':'gte','min':'gte','至少':'gte','不低于':'gte','大于等于':'gte','>=':'gte','≥':'gte',
    'at most':'lte','no more than':'lte','maximum':'lte','max':'lte','up to':'lte','最多':'lte','不超过':'lte','小于等于':'lte','<=':'lte','≤':'lte',
    'more than':'gt','above':'gt','over':'gt','大于':'gt','超过':'gt','>':'gt','less than':'lt','below':'lt','under':'lt','小于':'lt','低于':'lt','<':'lt',
    'exactly':'eq','等于':'eq','=':'eq'}
DIRECTION = '|'.join((r'(?<![A-Za-z])'+re.escape(k)+r'(?![A-Za-z])') if k.isascii() and k[0].isalpha() else re.escape(k) for k in sorted(DIRECTIONS,key=len,reverse=True))
FOREIGN_CURRENCY=r'\b(?:EUR|GBP|CNY|CAD|AUD|HKD|JPY)\b|(?:C|CA|A|AU|HK)\$|人民币|欧元|英镑|加元|澳元|€|£|[￥¥]'


def normalize(text):
    return unicodedata.normalize('NFKC',text).replace('−','-')


def number(text):
    match=re.fullmatch(r'('+NUMBER+r')',normalize(text).strip())
    if not match:
        raise ValueError('unrecognized_number')
    value=match[1].replace(' ','')
    scale={'k':1000,'万':10000,'千':1000}.get(value[-1].lower(),1)
    if scale!=1:
        value=value[:-1]
    result=float(value.replace(',',''))*scale
    if not math.isfinite(result):
        raise ValueError('finite_number_required')
    return result


def capacity(value,unit):
    scale=UNITS.get(unit.casefold())
    if scale is None:
        raise ValueError('Confirm the capacity unit before applying this condition.')
    return float(Decimal(str(number(value)))*Decimal(str(scale)))


def capacity_tokens(text,*,category=None,attribute=None):
    text=normalize(text)
    output=[]
    used_suffix_until=None
    for match in CAPACITY.finditer(text):
        before,after=text[:match.start()],text[match.end():]
        is_range=match['number'].startswith('-') and bool(before and before[-1].isdigit())
        shared_before=before+'-' if is_range else before
        shared=re.search(r'(?P<values>(?:'+NUMBER+r'\s*(?:[/|]|to|and|[-–—~]|到|至)\s*)+)$',shared_before,re.I)
        prefix=(before[:shared.start()] if shared else before)[-65:]
        prefix=re.sub(r'\b(?:between|from)\s*$','',prefix,flags=re.I).rstrip()
        prefix=re.sub(r'(?:'+DIRECTION+r')\s*$','',prefix,flags=re.I).rstrip()
        suffix=after[:45]
        owner=None
        video=r'VRAM|video\s+memory|graphics?\s+memory|GPU(?:\s+memory)?|显存'
        ignored=r'free(?:\s+space)?|available(?:\s+space)?|remaining|剩余|可用|i?cloud|云空间|SD\s*card|microSD|存储卡'
        if re.search(r'(?:'+ignored+r')\s*[:=]?\s*$',prefix,re.I) or re.match(r'\s*(?:'+ignored+r')\b',suffix,re.I):
            continue
        prefix_base=before[:shared.start()] if shared else before
        prefix_used=used_suffix_until is not None and re.fullmatch(r'\s*[:=]?\s*(?:'+DIRECTION+r')?\s*',prefix_base[used_suffix_until:],re.I)
        video_suffix=re.match(r'\s*(?:'+video+r')(?![A-Za-z])',suffix,re.I)
        ram_suffix=re.match(r'\s*(?:RAM|memory)(?![A-Za-z])|\s*内存',suffix,re.I)
        storage_suffix=re.match(r'\s*(?:SSD|HDD|storage)\b|\s*硬盘',suffix,re.I)
        if re.search(r'(?:'+video+r')\s*[:=]?\s*$',prefix,re.I) and not prefix_used:
            owner='video_memory_gb'
        elif re.search(r'\b(?:RAM|memory)\s*[:=]?\s*$|内存\s*[:=]?\s*$',prefix,re.I) and not prefix_used:
            owner='memory_gb'
        elif re.search(r'(?:SSD|HDD|storage|capacity|存储|容量|硬盘)\s*[:=]?\s*$',prefix,re.I) and not prefix_used:
            owner='storage_gb'
        elif video_suffix:
            owner='video_memory_gb'
            used_suffix_until=match.end()+video_suffix.end()
        elif ram_suffix:
            owner='memory_gb'
            used_suffix_until=match.end()+ram_suffix.end()
        elif storage_suffix:
            owner='storage_gb'
            used_suffix_until=match.end()+storage_suffix.end()
        if re.search(r'(?:weight|weighs?|weighing|mass|重量|重)\s*[:=]?\s*$',prefix,re.I):
            continue
        unit=match['unit']
        if unit.lower() in ('g','t') and not owner and not attribute:
            if category=='camera' or not re.search(r'iphone|phone|pixel|galaxy|macbook|thinkpad|laptop|computer|手机|电脑',text,re.I):
                continue
            if unit.lower()=='g' and number(match['number'])<16:
                continue
        owner=owner or attribute or 'storage_gb'
        try:
            value=capacity(match['number'].lstrip('-') if is_range else match['number'],unit)
            if value<=0:
                raise ValueError('Capacity must be positive.')
            error=None
        except ValueError as exc:
            value,error=None,str(exc)
        output.append({'attribute':owner,'value':value,'unit':unit,'start':match.start()+int(is_range),'end':match.end(),'quote':match[0][int(is_range):],'error':error})
        if shared:
            for earlier in re.finditer(NUMBER,shared['values']):
                start=shared.start()+earlier.start()
                if any(r['start']==start for r in output):
                    continue
                try:
                    value=capacity(earlier[0],unit)
                except ValueError:
                    continue
                output.append({'attribute':owner,'value':value,'unit':unit,'start':start,'end':shared.start()+earlier.end(),'quote':earlier[0],'error':None})
    return sorted(output,key=lambda r:r['start'])


def comparison(before,after='',default='eq'):
    match=re.search(r'('+DIRECTION+r')\s*$',before,re.I)
    if match and match[1].casefold()=='max' and re.search(r'\b(?:pro|m\d+|iphone\s*\d+)\s+max\s*$',before,re.I):
        match=None
    op=DIRECTIONS[match[1].casefold()] if match else default
    suffix=re.match(r'\s*(?:(?:SSD|HDD|RAM|VRAM|storage|memory)\s+)?(or more|or less|minimum|min|maximum|max|plus|\+|及以上|及以下|以上|以下)(?![A-Za-z])',after,re.I)
    if suffix:
        op='lte' if suffix[1].casefold() in ('or less','maximum','max','及以下','以下') else 'gte'
    return op


def malformed_capacities(text):
    text=normalize(text)
    raw=r'[+-]?\d[\d.,]*(?:\s*[kK万千])?\s*(?:GiB|TiB|MiB|GB|TB|MB)(?![A-Za-z])'
    return [m[0] for m in re.finditer(raw,text,re.I) if not CAPACITY.fullmatch(m[0])]


def multiplied_capacity(text):
    return bool(re.search(r'\b\d+\s*[x×*]\s*'+NUMBER+r'\s*(?:GiB|TiB|MiB|GB|TB|MB|[GT])\b',normalize(text),re.I))


def capacity_facts(text,*,variants=False):
    from .spec_context import clauses,fact_issue
    result=[]
    for clause in clauses(text):
        context=re.sub(r'\b(?:or|between)\b',' ',clause,flags=re.I) if variants else clause
        if fact_issue(context,numeric=True) or malformed_capacities(clause) or multiplied_capacity(clause):
            continue
        tokens=capacity_tokens(clause)
        if not variants and any(re.search(r'\b(?:to|or)\b|[/|–—~]|(?<=\d)-(?=\d)',clause[a['end']:b['start']],re.I)
                for a,b in zip(tokens,tokens[1:]) if a['attribute']==b['attribute']):
            continue
        result.extend(t for t in tokens if not t['error'] and comparison(clause[:t['start']],clause[t['end']:])=='eq')
    return result


def exact_scalar(text,attribute):
    text=normalize(text).strip()
    if attribute.endswith('_gb'):
        match=CAPACITY.fullmatch(text)
        value=capacity(match['number'],match['unit']) if match else None
        return value if value is not None and value>0 else None
    unit=r'(?:%|percent)' if attribute=='battery_health_pct' else r'(?:actuations|shots|次)?'
    match=re.fullmatch(r'('+NUMBER+r')\s*'+unit,text,re.I)
    if not match:
        return None
    value=number(match[1])
    if attribute=='battery_health_pct' and not 0<=value<=100 or attribute=='shutter_count' and (value<0 or value!=int(value)):
        return None
    return value
