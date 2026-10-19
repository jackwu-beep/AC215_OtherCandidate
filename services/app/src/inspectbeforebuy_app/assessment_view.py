"""Present extracted photo readings separately from assessed requirement values.

This module does not decide eligibility or thresholds. The API owns those
outcomes; unqualified readings remain visible without being promoted to facts.
"""
import json


def display_value(field, value):
    if value is None:
        return '—'
    if field=='battery_capacity_pct' and type(value) in (float,int):
        return f'{value:g}%'
    if isinstance(value,(dict,list)):
        return json.dumps(value,ensure_ascii=False)
    return str(value)


def display_values(field, values):
    unique=dict.fromkeys(display_value(field,v) for v in values if v is not None)
    return ' / '.join(unique) or '—'


def finding_values(finding, single, plural):
    values=finding.get(plural) or []
    return values if values else [finding[single]] if finding.get(single) is not None else []


def assessment_rows(record):
    excluded={i for row in record.get('evidence_corrections',[]) for i in row.get('superseded_ids',[])}
    excluded.update(i for row in record.get('evidence_retractions',[]) for i in row.get('evidence_ids',[]))
    observations=record.get('observations',[])
    rows=[]
    for finding in record['analysis']['findings']:
        field=finding['field']
        # Profile assessments publish validated supersession; retain that authority.
        field_excluded=set(finding.get('superseded_source_ids',excluded))
        active=[o for o in observations if o.get('evidence_id') not in field_excluded]
        photos=[o for o in active if o.get('field')==field and o.get('value') is not None
                and o.get('method')!='resnet18_classifier']
        machine=[o for o in active if o.get('field')==field and o.get('method')=='resnet18_classifier'
                 and o.get('finding') in ('crack','no_crack')]
        extracted=display_values(field,[o['value'] for o in photos])
        if extracted=='—' and machine:
            extracted=' / '.join(dict.fromkeys(o['finding'].replace('_',' ')+' (provisional model signal)' for o in machine))
        assessed=finding_values(finding,'observed_value','observed_values')
        reasons=[]
        if any(o.get('association','unknown')=='unknown' for o in photos):
            reasons.append('Awaiting offered-unit association')
        if any(o.get('association')=='sample' for o in photos):
            reasons.append('Sample image; does not qualify for offered unit')
        if assessed:
            reasons.append('Qualified evidence available' if photos else 'Assessed from '+finding.get('basis','available evidence').replace('_',' '))
        if finding['evidence_status']=='CONFLICTING':
            reasons.append('Conflicting evidence; review applicable readings')
        if not assessed and (machine or any(o.get('method')=='buyer_image_review' for o in photos)):
            reasons.append('Explicit qualifying front-screen review required')
        if not assessed and any(o.get('association')=='seller_asserted_unit' for o in photos) and not reasons:
            reasons.append('Reading extracted; '+(finding.get('reason') or 'review evidence policy and conflicts'))
        if not reasons:
            reasons.append('No qualified reading yet' if not assessed else 'Qualified evidence available')
        rows.append({'Field':finding['label'], 'Target':display_value(field,finding.get('target')),
            'Seller claim':display_values(field,finding_values(finding,'declared_value','declared_values')),
            'Extracted reading':extracted, 'Evidence qualification':'; '.join(reasons),
            'Qualified reading':display_values(field,assessed), 'Requirement':finding['requirement_status'],
            'Evidence':finding['evidence_status'], 'Basis':finding['basis']})
    return rows
