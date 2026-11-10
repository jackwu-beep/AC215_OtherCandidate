import math
import re
import unicodedata


OPERATORS = ('eq','gt','gte','lt','lte','between','known')


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value)


def validate_target(operator,target):
    if operator not in OPERATORS:
        raise ValueError('unsupported_comparison')
    if operator == 'between':
        if not isinstance(target,list) or len(target)!=2 or not all(numeric(v) for v in target) or target[0]>target[1]:
            raise ValueError('ordered_closed_range_required')
    elif isinstance(target,list) or operator in ('gt','gte','lt','lte') and not numeric(target):
        raise ValueError('numeric_requirement_target_required')
    elif operator!='known' and target is None:
        raise ValueError('requirement_target_required')


def matches(value,condition):
    op,target=condition['operator'],condition.get('target')
    if op=='known':
        return value is not None
    if value is None:
        return None
    if op=='eq':
        if isinstance(value,str) and isinstance(target,str):
            return canonical_value(value,condition.get('attribute'))==canonical_value(target,condition.get('attribute'))
        return (type(value)==type(target) or numeric(value) and numeric(target)) and value==target
    if not numeric(value):
        return None
    if op=='between':
        return target[0]<=value<=target[1]
    return {'gt':lambda:value>target,'gte':lambda:value>=target,'lt':lambda:value<target,'lte':lambda:value<=target}[op]()


def canonical_value(value,attribute=None):
    if not isinstance(value,str):
        return value
    text=' '.join(unicodedata.normalize('NFKC',value).casefold().split())
    if attribute=='lens_mount':
        text=re.sub(r'[- ]?mount$','',text).strip()
        return {'e':'sony e','sony e':'sony e','x':'fujifilm x','fujifilm x':'fujifilm x'}.get(text,text)
    if attribute=='cpu_model' and re.fullmatch(r'(?:apple )?m\d+(?: (?:pro|max|ultra))?',text):
        return text.removeprefix('apple ')
    return text


def compatible(first,second):
    if first['operator']=='known' or second['operator']=='known':
        return True
    if not numeric(first.get('target')) and first['operator']!='between' or not numeric(second.get('target')) and second['operator']!='between':
        return matches(first.get('target'),second) is True
    lows=[v for r in (first,second) if (v:=lower_bound(r)) is not None]
    highs=[v for r in (first,second) if (v:=upper_bound(r)) is not None]
    if not lows or not highs:
        return True
    low=max(v[0] for v in lows)
    high=min(v[0] for v in highs)
    return low<high or low==high and all(v[1] for v in lows if v[0]==low) and all(v[1] for v in highs if v[0]==high)


def upper_bound(condition):
    op,target=condition['operator'],condition.get('target')
    if op=='between':
        return target[1],True
    return (target,op!='lt') if op in ('lte','lt','eq') and numeric(target) else None


def lower_bound(condition):
    op,target=condition['operator'],condition.get('target')
    if op=='between':
        return target[0],True
    return (target,op!='gt') if op in ('gte','gt','eq') and numeric(target) else None


def exceeds_upper(value,condition):
    bound=upper_bound(condition)
    return bool(bound and (value>bound[0] or value==bound[0] and not bound[1]))


def describe(condition):
    op,value=condition['operator'],condition.get('target')
    number=lambda v:format(v,',g') if numeric(v) else str(v)
    if op=='between':
        return number(value[0])+' – '+number(value[1])+' (inclusive)'
    if op=='known':
        return 'Value must be known'
    return {'eq':'=','gt':'>','gte':'≥','lt':'<','lte':'≤'}[op]+' '+number(value)
