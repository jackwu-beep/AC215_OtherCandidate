from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "review"

@guarded
def page():
    st.header('Review listing')
    pid=st.query_params.get('preview_id')
    if not pid: go('add')
    preview=call('GET','/ebay/previews/'+pid)
    if st.button('Back'): go('add')
    st.caption(preview['canonical_url']+' · fetched '+preview['fetched_at'])
    if preview['requires_variant_selection']:
        ids=[i['item_id'] for i in preview['items']]
        selected=st.selectbox('Choose the exact listing variant',ids,index=None,format_func=lambda v:next(i['title']+' · '+', '.join(a['name']+': '+a['value'] for a in i['aspects'])+' · '+v for i in preview['items'] if i['item_id']==v))
        if st.button('Load selected variant',disabled=not selected):
            start_preview(call('POST','/ebay/previews',{'url':preview['canonical_url'].split('?')[0]+'?var='+selected.split('|')[-1]}))
        return
    item=preview['items'][0]
    st.subheader(item['title'])
    st.write('Seller:',item['seller'],' · Condition:',item['condition'])
    st.write('Advertised price:',item['price_display'])
    st.write('Shipping options:',item['shipping_options'])
    st.text(item['description'])
    st.write('Advertised attributes',item['listing_facts'])
    for warning in item['warnings']: st.warning(warning)
    rid=st.query_params.get('run_id')
    run=call('GET','/inspections/'+rid) if rid else None
    if run and run.get('preview_id')!=pid: st.error('Inspection does not belong to this preview.');return
    if run:
        st.subheader('Suggested photo types and readings')
        for image in run['images']:
            with st.expander('Photo '+str(image['gallery_index']+1)+' · '+image['view'].replace('_',' ')):
                st.image(item['gallery'][image['gallery_index']],width=260)
                photo_readings(image)
        st.caption('Photo association is unresolved until explicitly confirmed. Correct photo metadata in the listing workspace after import.')
        for fail in run['failures']: st.warning(fail['message'])
    else:
        st.info('Photos have not been inspected. You can inspect them now or import and review them in the workspace.')
        if st.button('Inspect listing photos'): start_preview(preview)
    st.caption(f"{len(item['gallery'])} gallery references retained. Each inspection handles up to 12 photos.")
    req=requirements('review_'+pid+'_')
    confirmed=check('I reviewed this listing and want to track this exact item or variant','confirm_'+pid)
    if st.button('Confirm import to tracking board',type='primary',disabled=bool(item.get('unavailable_reason'))):
        if not confirmed: st.error('Confirm the reviewed listing before importing.');return
        body=dict(preview_id=pid,confirmation=True,**req)
        if run and run['status'] in ('completed','partial'): body['inspection_id']=rid
        result=call('POST','/ebay/imports',body)
        st.session_state['notice']='Imported listing added.' if result['created'] else 'This item is already tracked. Opened its existing history.'
        go('workspace',tracker_id=result['tracker']['tracker_id'],section='Overview')
page()
