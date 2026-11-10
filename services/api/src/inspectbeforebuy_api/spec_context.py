import re

from .spec_values import normalize


def clauses(text):
    return [s.strip() for s in re.split(r'[;；\n。]|(?<=[.!?？])\s+|(?<!\d)[,，]|[,，](?!\d)',normalize(text)) if s.strip()]


def fact_issue(text,*,numeric=False):
    text=re.sub(r'https?://\S+',' ',normalize(text))
    if re.search(r'[?？]|\b(?:whether|not sure|not true|not confirmed|not measured|not verified|has not confirmed|no evidence)\b|不确定|未确认|未测量|是否',text,re.I):
        return 'Confirm an asserted fact; a question or an unconfirmed statement is not evidence.'
    if re.search(r'^\s*(?:is|are|does|do|can|could|would|please\s+(?:confirm|verify|check)|confirm\s+(?:if|whether))\b|请确认|请问',text,re.I):
        return 'Confirm the answer before saving a question as evidence.'
    if re.search(r'\b(?:maybe|perhaps|probably|uncertain|example|guarantee\w*|promis\w*|old\s+(?:phone|device|unit)|other\s+(?:phone|device|unit)|last\s+(?:year|month|week)|previous\s+(?:phone|device|unit|reading|measurement)|previously\s+(?:measured|read|showed|reported)|used to|before\s+(?:battery\s+)?replacement)\b|可能|示例|保证|承诺|另一台|旧手机|去年|更换前',text,re.I):
        return 'Confirm the current exact-unit value; examples, historical readings and promises are not measurements.'
    if numeric and re.search(r'\b(?:not|no|supports?|expandable|upgrad\w*|up to|at least|at most|minimum|min|maximum(?!\s+capacity)|max|around|approx\w*|between|or|more than|less than|over|under|above|below)\b|[<>≥≤]|\d\s*(?:%|percent)?\s*\+|至少|以上|以下|不超过|大约|扩展|支持',text,re.I):
        return 'Confirm one installed or measured value; limits, negation and alternatives are not exact facts.'
    return None
