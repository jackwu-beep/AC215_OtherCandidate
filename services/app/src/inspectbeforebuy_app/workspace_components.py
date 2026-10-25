from inspectbeforebuy_app.ui import *
from inspectbeforebuy_app.request_view import current_request

def shown_value(finding, singular, plural):
    value = finding.get(singular)
    if value is None:
        value = finding.get(plural) or None
    return '' if value is None else json.dumps(value) if isinstance(value, (dict, list)) else str(value)


def image_entries(files, view, association, relevance=None, coverage=None):
    entries = []
    for i, file in enumerate(files):
        entry = {'data_base64': base64.b64encode(file.getvalue()).decode(),
                 'view': view[i] if isinstance(view, list) else view,
                 'association': association[i] if isinstance(association, list) else association}
        for key, values in (('relevance', relevance), ('coverage', coverage)):
            if values is not None and values[i] != 'unknown':
                entry[key] = values[i]
        entries.append(entry)
    return entries


def front_metadata(prefix):
    relevance = st.selectbox('Front-screen relevance', ['unknown', 'phone_front', 'unrelated'], key=prefix+'_relevance',
        format_func=lambda value: {'unknown':'Not established', 'phone_front':'Phone front is shown', 'unrelated':'Unrelated image'}[value])
    coverage = st.selectbox('Front-screen coverage', ['unknown', 'full', 'partial'], key=prefix+'_coverage',
        format_func=lambda value: {'unknown':'Not established', 'full':'Whole front visible', 'partial':'Partial or obscured front'}[value])
    return relevance, coverage


def conversation(record):
    selected=record["tracker_id"]
    run=call('GET','/agent/trackers/'+selected)
    outstanding=current_request(record,result_fresh=run.get('result_fresh',True) if run else True)
    if outstanding:
        st.subheader('Request to seller')
        st.code(outstanding['text'], language=None)
        if outstanding['status'] == 'DRAFT' and record['status'] == 'DRAFT_READY':
            st.caption('Copy the draft into eBay yourself. This app currently does not send messages through eBay.')
            confirmed = st.checkbox('I sent this exact request to this seller for this listing' if not record['is_simulated'] else 'Record a simulated send for this demo')
            if st.button('Record sent', disabled=not confirmed):
                call('POST', f'/trackers/{selected}/sent', action(record, request_id=outstanding['request_id'],
                    mode='simulation' if record['is_simulated'] else 'manual', confirmation=True))
                go('workspace',tracker_id=selected,section='Overview')
        elif outstanding['status'] in ('AWAITING_REPLY', 'NO_REPLY'):
            if record['is_simulated'] and record['use_llm'] is False:
                examples = [r for r in DEMO_REPLIES if set(r['fields']).issubset(outstanding['fields'])]
                if examples:
                    with st.expander('Try a sample seller reply', expanded=True):
                        reply_id = st.selectbox('Example seller reply', [r['id'] for r in examples],
                            key='demo_reply_' + selected + '_' + outstanding['request_id'],
                            format_func=lambda value: next(r['label'] for r in examples if r['id'] == value))
                        example = next(r for r in examples if r['id'] == reply_id)
                        st.code(example['reply']['message'], language=None)
                        for image in example['reply']['images']:
                            st.image(str(DEMO_ROOT / image['file']), caption='Demo attachment · ' + image['association'], width=240)
                        st.caption('Expected on a fresh example with the 90% minimum and image-support policy: ' + example['expected'])
                        st.caption('This records a staged reply through the same assessment path as your own text and uploads. It does not send a seller message.')
                        if st.button('Record sample reply and reassess', key='apply_demo_reply_' + selected):
                            try:
                                call('POST', f'/trackers/{selected}/reply', action(record,
                                    request_id=outstanding['request_id'], **bundled_images(example['reply'])))
                                go('workspace',tracker_id=selected,section='Overview')
                            except (httpx.HTTPError, OSError) as error:
                                st.error(f'Sample reply rejected; refresh if the listing changed: {error}')
            uploads = st.file_uploader('Reply images (up to two)', type=['png','jpg','jpeg'], accept_multiple_files=True, key='uploads_'+selected)
            prefix='reply_'+selected+'_'+outstanding['request_id']
            drafts=st.session_state.setdefault('drafts',{})
            if uploads:
                drafts[prefix+'images']=[{'name':f.name,'data_base64':base64.b64encode(f.getvalue()).decode()} for f in uploads]
            saved=drafts.get(prefix+'images',[])
            message = text('Seller reply text',prefix+'message',area=True)
            entries=[]
            for n, image in enumerate(saved):
                st.caption(image['name'])
                view=choice('Reply image type',['other','battery_settings','device_info','account_settings','parts_settings','exterior','front_screen','back'],prefix+str(n)+'view')
                association=choice('Reply image relation',['unknown','seller_asserted_unit','sample'],prefix+str(n)+'association')
                relevance=choice('Front-screen relevance',['unknown','phone_front','unrelated'],prefix+str(n)+'relevance')
                coverage=choice('Front-screen coverage',['unknown','full','partial'],prefix+str(n)+'coverage')
                entries.append(dict(data_base64=image['data_base64'],view=view,association=association,relevance=relevance,coverage=coverage))
            if saved and st.button('Clear saved reply photos'): drafts.pop(prefix+'images',None);st.rerun()
            associated=draft_widget('multiselect','Seller explicitly confirmed these existing images show the offered unit',prefix+'associated',[],options=[i['image_id'] for i in record['images'] if i['association']=='unknown'])
            declined=draft_widget('multiselect','Seller explicitly declined these evidence requests',prefix+'declined',[],options=outstanding['fields'])
            if st.button('Record reply and reassess'):
                body=dict(request_id=outstanding['request_id'],message=message,images=entries,declined_fields=declined,associated_image_ids=associated)
                # Retry an uncertain response with the same event ID and original revision.
                signature=json.dumps(body,sort_keys=True)
                submission=drafts.setdefault(prefix+'submission',{})
                if submission.get('signature')!=signature:
                    submission.update(signature=signature,event_id=uuid4().hex,expected_revision=record['revision'])
                call('POST',f'/trackers/{selected}/reply',{**body,'event_id':submission['event_id'],'expected_revision':submission['expected_revision']})
                go('workspace',tracker_id=selected,section='Overview')
            if record['status'] == 'NO_REPLY' and st.button('Prepare one follow-up'):
                call('POST', f'/trackers/{selected}/follow-up', action(record))
                go('workspace',tracker_id=selected,section='Overview')
    

    if not outstanding: st.info("No outstanding seller request. Review the assessment or existing evidence.")
