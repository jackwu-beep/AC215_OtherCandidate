import re

from contracts.conditions import canonical_value
from .spec_conditions import scan,LABELS
from .spec_context import clauses,fact_issue
from .spec_values import NUMBER,capacity_facts,exact_scalar


ALIASES={'battery_health_pct':r'battery(?: health(?: level)?| capacity)?|maximum capacity|电池健康(?:度)?|最大容量',
    'storage_gb':r'storage(?: capacity)?|SSD|HDD|存储|容量','memory_gb':r'RAM|memory|内存','video_memory_gb':r'VRAM|video memory|graphics memory|显存',
    'shutter_count':r'shutter(?: count| actuations)?|快门(?:数|次数)?'}


def suggestions(text,attributes):
    output=[]
    warnings=[]
    attributes=set(attributes)
    for clause in clauses(text):
        issue=fact_issue(clause)
        if issue:
            warnings.append(issue)
            continue
        capacities=capacity_facts(clause)
        for token in capacities:
            if token['attribute'] in attributes:
                output.append({'attribute':token['attribute'],'value':token['value']})
        labels='|'.join('(?:'+v+')' for v in ALIASES.values())
        for attribute in sorted(attributes & ALIASES.keys()):
            label=LABELS[attribute]
            if attribute.endswith('_gb'):
                present=re.search(r'(?<![A-Za-z])(?:'+ALIASES[attribute]+r')(?![A-Za-z])',clause,re.I)
                if attribute=='memory_gb' and present and re.search(r'\b(?:video|graphics?|GPU)\s*$',clause[:present.start()],re.I):
                    present=None
                if present and not any(r['attribute']==attribute for r in capacities):
                    warnings.append(label+': confirm one installed value with the correct unit; limits and alternatives need review')
                continue
            pattern=r'(?<![A-Za-z])(?:'+ALIASES[attribute]+r')\s*(?:is\s*|[:=为是]\s*)?'
            for match in re.finditer(pattern,clause,re.I):
                tail=clause[match.end():]
                next_label=re.search(r'(?<![A-Za-z])(?:'+labels+r')\s*[:=为是]?',tail,re.I)
                if next_label:
                    tail=tail[:next_label.start()]
                tail=tail.strip(' ,，.。')
                unit=r'(?:%|percent)' if attribute=='battery_health_pct' else r'(?:actuations|shots|次)?'
                value_match=re.match(r'('+NUMBER+r')\s*'+unit+r'(?![\w.,])',tail,re.I)
                remaining=tail[value_match.end():].strip(' ,，.。') if value_match else tail
                if fact_issue(clause,numeric=True) or not value_match or re.search(r'\d|[/|<>≥≤+–—~]|(?<=\d)-',remaining):
                    warnings.append(label+': confirm one current exact-unit value with the correct unit')
                    continue
                try:
                    value=exact_scalar(value_match[0],attribute)
                except ValueError:
                    value=None
                if value is None:
                    warnings.append(label+': value or unit is not supported')
                else:
                    output.append({'attribute':attribute,'value':value})
        parsed,_,issues=scan(clause)
        for row in parsed:
            if row['attribute'] in attributes and row['attribute'] not in ALIASES and row['operator']=='eq' and not issues:
                output.append({'attribute':row['attribute'],'value':row['target']})
        for attribute in attributes-ALIASES.keys():
            label=attribute.replace('_',' ')
            for match in re.finditer(re.escape(label)+r'\s*[:=]\s*(true|false|yes|no|是|否)(?![A-Za-z])',clause,re.I):
                if re.search(r'\bnot\s*$',clause[:match.start()],re.I):
                    warnings.append(LABELS.get(attribute,label)+': confirm the exact-unit value before saving')
                    continue
                output.append({'attribute':attribute,'value':match[1].lower() in ('true','yes','是')})
    result=[]
    for attribute in sorted({r['attribute'] for r in output}):
        found=[r for r in output if r['attribute']==attribute]
        values={canonical_value(r['value'],attribute) for r in found}
        if len(values)!=1:
            warnings.append(LABELS.get(attribute,attribute.replace('_',' '))+': multiple values; choose the current value in the detailed form')
        elif not any(w.startswith(LABELS.get(attribute,attribute.replace('_',' '))+':') for w in warnings):
            result.append(found[0])
    return result,list(dict.fromkeys(warnings))
