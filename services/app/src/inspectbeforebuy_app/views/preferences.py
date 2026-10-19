from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "preferences"

@guarded
def page():
    st.header('Buyer preferences')
    profiles=call('GET','/buyer-profiles')
    pid=choice('Profile to edit',[None]+[p['profile_id'] for p in profiles],'preferences_edit',format_func=lambda v:'Create new profile' if v is None else next(p['name'] for p in profiles if p['profile_id']==v))
    current=call('GET','/buyer-profiles/'+pid) if pid else None
    prefix='preferences_'+str(pid)+'_'+str(current['revision'] if current else 0)
    name=text('Profile name',prefix+'name',current['name'] if current else '')
    values={}
    fields=[('model','Exact iPhone model','iPhone 13'),('storage','Minimum storage (GB)',128),('budget','Maximum price including known shipping (USD)','500.00'),
            ('battery','Minimum battery (%)',90),('carrier','Carrier lock','unlocked'),('screen','Screen condition','no_visible_crack')]
    for field,label,default in fields:
        initial=current['requirements'].get(field,{}) if current else {}
        importance=choice(label+' importance',['unused','required','preferred'],prefix+field+'importance',initial.get('importance','unused'))
        if importance=='unused': values[field]={'importance':'unused','target':None};continue
        target=initial.get('target')
        if target is None: target=default
        if isinstance(target,dict): target=f"{target['amount_minor']/100:.2f}"
        if field in ('storage','battery'):
            target=draft_widget('number_input',label,prefix+field,int(target),min_value=1,max_value=100 if field=='battery' else 10000)
        elif field in ('carrier','screen'):
            opts=['unlocked','locked'] if field=='carrier' else ['no_visible_crack']
            target=choice(label,opts,prefix+field,target)
        else: target=text(label,prefix+field,str(target))
        values[field]={'importance':importance,'target':target}
    if st.button('Save buyer profile',type='primary'):
        body={'name':name,'requirements':values}
        if current: body.update(action(current));saved=call('PUT','/buyer-profiles/'+pid,body)
        else: saved=call('POST','/buyer-profiles',body)
        st.session_state['notice']='Saved profile revision '+str(saved['revision'])+'. Existing listings keep their pinned revisions.'
        st.rerun()
    if current:
        with st.expander('Permanently remove buyer profile'):
            st.caption('Deletes this reusable profile and all its revisions. Existing listings and saved inspection runs keep their requirement snapshots and history.')
            confirmed=st.checkbox('Remove this buyer profile and its revisions',key='remove_profile_confirm_'+pid)
            if st.button('Permanently remove buyer profile',disabled=not confirmed):
                call('DELETE','/buyer-profiles/'+pid,{'expected_revision':current['revision'],'confirmation':True})
                drafts=st.session_state.get('drafts',{})
                for key in list(drafts):
                    if pid in key: del drafts[key]
                    elif drafts[key]==pid: drafts[key]=None
                st.session_state['notice']='Buyer profile removed. Existing listings retain their pinned requirements.'
                go('preferences',tracker_id=st.query_params.get('tracker_id'))
        with st.expander('Profile revisions'): st.json(call('GET','/buyer-profiles/'+pid+'/history'))
        tid=st.query_params.get('tracker_id')
        if tid:
            record=call('GET','/trackers/'+tid)
            if st.button('Apply this revision to listing and reassess'):
                call('POST','/trackers/'+tid+'/buyer-profile',action(record,profile_id=pid,profile_revision=current['revision']))
                go('workspace',tracker_id=tid,section='Overview')
page()
