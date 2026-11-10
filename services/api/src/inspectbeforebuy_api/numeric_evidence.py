from decimal import Decimal, InvalidOperation
import math
import re


NUMBER = r'[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
SPAN = re.compile(r'(?:(?P<currency>USD|EUR|GBP|CNY|\$|€|£|¥)\s*)?(?P<number>' + NUMBER
    + r')\s*(?P<unit>[A-Za-zµ°/]+|万|千|次|分钟|小时|克)?', re.I)


def validate_numeric_anchor(value, quote, number_quote=None, *, attribute=None):
    if type(value) not in (int, float):
        return
    if not math.isfinite(value):
        raise ValueError('research_numeric_anchor')
    from .semantic_verifier import percentage, negation_anchored
    span = number_quote
    if span is None:
        token = str(value).removesuffix('.0')
        match = re.search(r'(?<![A-Za-z0-9_.])' + re.escape(token) + r'(?![A-Za-z0-9_]|\.\d)', quote)
        if not match:
            from .spec_values import capacity_tokens
            candidates=capacity_tokens(quote,attribute=attribute) if attribute and attribute.endswith('_gb') else []
            candidates=[r for r in candidates if r['value']==value]
            if len(candidates)!=1:
                raise ValueError('research_numeric_anchor')
            span=candidates[0]['quote']
        else:
            span = match.group()
    if not isinstance(span, str) or not span or quote.count(span) != 1:
        raise ValueError('research_number_quote')
    if re.search(r'%|％|percent|百分之', span, re.I):
        if attribute and attribute.rsplit('_', 1)[-1].lower() in ('gb', 'mb', 'tb', 'usd'):
            raise ValueError('research_numeric_unit_mismatch')
        try:
            parsed = Decimal(str(percentage(span)))
        except ValueError:
            raise ValueError('research_number_quote') from None
    else:
        match = SPAN.fullmatch(span.strip())
        if not match:
            raise ValueError('research_number_quote')
        try:
            parsed = Decimal(match['number'].replace(',', ''))
        except InvalidOperation:
            raise ValueError('research_number_quote') from None
        if attribute:
            suffix = attribute.rsplit('_', 1)[-1].lower()
            units = {'gb': {'gb'}, 'mb': {'mb'}, 'tb': {'tb'}, 'usd': {'usd', '$'},
                'pct': {'%', '％', 'percent'}, 'percent': {'%', '％', 'percent'}}
            tail = quote[quote.index(span) + len(span):]
            adjacent = re.match(r'\s*(%|％|GB|MB|TB|USD|EUR|GBP|CNY|kWh|mAh|Hz|kg)(?![A-Za-z])', tail, re.I)
            unit = (match['unit'] or (adjacent[1] if adjacent else '')).lower()
            if unit in ('k','万','千') and (suffix=='usd' or attribute.endswith('_count')):
                parsed*=10000 if unit=='万' else 1000
                unit=''
            elif suffix=='gb' and unit in ('mb','gb','tb','g','t','mib','gib','tib'):
                from .spec_values import UNITS
                parsed*=Decimal(str(UNITS[unit]))
                unit='gb'
            before = quote[:quote.index(span)]
            prefix = re.search(r'(USD|EUR|GBP|CNY|\$|€|£|¥)\s*$', before, re.I)
            currency = (match['currency'] or (prefix[1] if prefix else '')).lower()
            if suffix in units and (unit and unit not in units[suffix] or currency and currency not in units[suffix]):
                raise ValueError('research_numeric_unit_mismatch')
            if suffix in ('pct', 'percent') and not 0 <= parsed <= 100:
                raise ValueError('research_numeric_anchor')
    if parsed != Decimal(str(value)):
        raise ValueError('research_number_quote')
    before = quote[:quote.index(span)]
    if negation_anchored({'quote': quote, 'number_quote': span}) or re.search(
            r'\bnot\s+(?:USD|EUR|GBP|CNY|\$|€|£|¥)\s*$', before, re.I):
        raise ValueError('research_negated_number')
