import math
import hashlib
import json

import streamlit as st


def condition_text(row):
    number=lambda v:format(v,',g') if type(v) in (int,float) else ('Yes' if v else 'No') if isinstance(v,bool) else str(v)
    op,target=row['operator'],row.get('target')
    if op=='known':
        return 'Value must be known'
    if op=='between':
        return number(target[0])+' – '+number(target[1])+' (inclusive)'
    return {'eq':'=','gt':'>','gte':'≥','lt':'<','lte':'≤'}[op]+' '+number(target)


def render_conditions(definitions,existing,prefix,*,configuration=None):
    indexed={r['attribute']:r for r in existing}
    labels={'eq':'Exactly (=)','gt':'Greater than (>)','gte':'At least (≥)','lt':'Less than (<)','lte':'At most (≤)','between':'Range, inclusive'}
    result,errors=[],[]
    for definition in definitions:
        attr,label=definition['attribute'],definition['label']
        field_prefix=prefix
        if configuration is not None:
            version=next((r for r in configuration if r['attribute']==attr),None)
            field_prefix+=hashlib.sha256(json.dumps(version,sort_keys=True).encode()).hexdigest()[:12]+'_'
        old=indexed.get(attr)
        specified=any(r['attribute']==attr for r in configuration or [])
        enabled=st.checkbox('Set a price condition (optional)' if attr=='total_price_usd' else label,value=old is not None,key=field_prefix+'on_'+attr,
            disabled=specified,help='Specified in the product or search phrase. Remove it there to broaden this search.' if specified else None)
        if not enabled:
            continue
        if definition['type']=='number':
            ops=list(labels)
            default=(old or {}).get('operator', 'lte' if attr in ('total_price_usd','shutter_count') else 'gte' if attr=='battery_health_pct' else 'eq')
            op=st.selectbox(label+' comparison',ops,index=ops.index(default) if default in ops else 0,format_func=labels.get,key=field_prefix+'op_'+attr)
            oldvalue=(old or {}).get('target')
            bounds=oldvalue if isinstance(oldvalue,list) else [oldvalue,oldvalue]
            values=[]
            for n in range(2 if op=='between' else 1):
                text=label+(' lower bound' if n==0 else ' upper bound') if op=='between' else label+' value'
                text+=' ('+definition['unit']+')' if definition.get('unit') else ''
                default=float(bounds[n]) if type(bounds[n]) in (int,float) else None
                if default is not None and not definition.get('min',0)<=default<=definition.get('max',float('inf')):
                    default=None
                value=st.number_input(text,min_value=float(definition.get('min',0)),max_value=float(definition['max']) if 'max' in definition else None,
                    value=default,step=.01 if attr=='total_price_usd' else 1.,
                    key=field_prefix+'value_'+attr+'_'+op+'_'+str(n))
                values.append(value)
            if any(v is None or not math.isfinite(v) for v in values):
                errors.append('Enter '+label.lower()+'.')
                continue
            if op=='between' and values[0]>values[1]:
                errors.append(label+': lower bound must not exceed upper bound.')
                continue
            if attr.endswith('_count') and any(v!=int(v) for v in values):
                errors.append(label+' must be a whole number.')
                continue
            target=values if op=='between' else values[0]
        else:
            op='eq'
            if definition['type']=='boolean':
                target=st.selectbox(label+' requirement',[True,False],index=0 if (old or {}).get('target',True) else 1,
                    format_func=lambda v:'Yes' if v else 'No',key=field_prefix+'text_'+attr)
            else:
                target=st.text_input(label+' requirement',value=str((old or {}).get('target') or ''),key=field_prefix+'text_'+attr).strip()
                if not target:
                    errors.append('Enter '+label.lower()+'.')
                    continue
        result.append({'requirement_id':(old or {}).get('requirement_id',attr),'attribute':attr,'operator':op,'target':target,
            'unit':definition.get('unit',''),'evidence_kind':(old or {}).get('evidence_kind','observation')})
    return result,errors


def comparison_rows(report):
    rows=[]
    names={c['candidate_id']:str(n+1)+'. '+c['title'][:58] for n,c in enumerate(report['items'])}
    for row in report['rows']:
        record={'Detail':row['label']+(' ('+row['unit']+')' if row.get('unit') else '')}
        if row.get('condition'):
            record['Detail']+='\nRequired '+condition_text(row['condition'])
        for item in report['items']:
            cell=item['cells'][row['attribute']]
            value=cell.get('value')
            shown='Unknown' if value is None else 'Yes' if value is True else 'No' if value is False else format(value,',g') if type(value) in (int,float) else str(value)
            state=cell.get('condition_status')
            states={'MET':'✓ Meets condition','UNMET':'✗ Outside condition','UNKNOWN':'? Not verified'}
            record[names[item['candidate_id']]]=shown+'\n'+cell['source']+('\n'+states.get(state,state) if state else '')
            if cell.get('accepted_exception'):
                record[names[item['candidate_id']]]+='\nAccepted for this item only: '+cell['accepted_exception']
        rows.append(record)
    return rows
