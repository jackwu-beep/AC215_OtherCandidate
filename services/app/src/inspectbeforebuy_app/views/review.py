from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "review"

@guarded
def page():
    st.header('Review the exact item')
    keys=('preview_id','run_id','tracker_id')
    target={k:st.query_params[k] for k in keys if st.query_params.get(k)}
    if not target:
        target=dict(st.session_state.get('active_review') or {})
    if target.get('tracker_id'):
        go('workspace',tracker_id=target['tracker_id'],section='Evidence')
    if target.get('run_id') and not target.get('preview_id'):
        saved_run=call('GET','/inspections/'+target['run_id'])
        if saved_run.get('tracker_id'):
            go('workspace',tracker_id=saved_run['tracker_id'],section='Evidence')
        target['preview_id']=saved_run.get('preview_id')
    pid=target.get('preview_id')
    if not pid:
        records=call('GET','/trackers')
        if records:
            st.info('Choose a tracked listing to review its evidence, or add a new listing.')
            tid=st.selectbox('Listing to review',[r['tracker_id'] for r in records],
                format_func=lambda v:next(r['title'] for r in records if r['tracker_id']==v))
            if st.button('Review selected listing'): go('workspace',tracker_id=tid,section='Evidence')
        else:
            st.info('No listing selected for review. Add a listing to start its inspection.')
        if st.button('Add listing'): go('add')
        return
    # Restore canonical IDs so browser refresh also opens this same preview.
    st.query_params['preview_id']=pid
    if target.get('run_id'): st.query_params['run_id']=target['run_id']
    st.session_state['active_review']={k:v for k,v in target.items() if v}

    preview=call('GET','/ebay/previews/'+pid)
    if st.button('Back'): go('add')
    st.caption('Fetched '+preview['fetched_at'])
    if preview['requires_variant_selection']:
        ids=[i['item_id'] for i in preview['items']]
        selected=st.selectbox('Choose the exact listing variant',ids,index=None,format_func=lambda v:next(i['title']+' · '+', '.join(a['name']+': '+a['value'] for a in i['aspects'])+' · '+v for i in preview['items'] if i['item_id']==v))
        if st.button('Load selected variant',disabled=not selected):
            start_preview(call('POST','/ebay/previews',{'url':preview['canonical_url'].split('?')[0]+'?var='+selected.split('|')[-1],**reference_input(preview.get('buyer_requirements') or {})}))
        return
    item=preview['items'][0]
    photo,summary=st.columns([1,3])
    if item.get('gallery'): photo.image(item['gallery'][0],width=160)
    summary.subheader(item['title'])
    st.write('Seller:',item['seller'],' · Condition:',item['condition'])
    st.write('Advertised price:',item['price_display'])
    from inspectbeforebuy_app.purchase_view import money
    shipping=item.get('listing_facts',{}).get('shipping_price')
    st.write('Shipping:',money(shipping) if shipping is not None else 'Depends on destination / service')
    with st.expander('Original listing details'):
        st.link_button('View on eBay',preview['canonical_url'])
        st.text(item['description'])
        st.write('Advertised attributes',item['listing_facts'])
        st.write('Shipping options',item['shipping_options'])
    for warning in item['warnings']: st.warning(warning)
    rid=st.query_params.get('run_id')
    run=call('GET','/inspections/'+rid) if rid else None
    if run and run.get('preview_id')!=pid: st.error('Inspection does not belong to this preview.');return
    if run:
        show_requirement_reference(run.get('buyer_requirements'))
        st.subheader('Suggested photo types and readings')
        for image in run['images']:
            with st.expander('Photo '+str(image['gallery_index']+1)+' · '+image['view'].replace('_',' ')):
                st.image(item['gallery'][image['gallery_index']],width=260)
                photo_readings(image)
        st.caption('Photo association is unresolved until explicitly confirmed. Correct photo metadata in the listing workspace after import.')
        for fail in run['failures']: st.warning(fail['message'])
    else:
        st.info('Photos have not been inspected. You can inspect them now or import and review them in the workspace.')
        if st.button('Inspect listing photos'):
            inspection=call('POST','/inspections',{'event_id':uuid4().hex,'preview_id':pid})
            go('progress',run_id=inspection['run_id'])
    st.caption(f"{len(item['gallery'])} gallery references retained. Each inspection handles up to 12 photos.")
    with st.expander('Confirm or change purchase requirements'):
        req=requirements('review_'+pid+'_',reference_input(preview.get('buyer_requirements') or {}))
    if run and run.get('buyer_requirements'):
        original=reference_input(run['buyer_requirements'])
        if any(req.get(k)!=original.get(k) for k in ('buyer_profile_id','buyer_profile_revision','goals')):
            st.info('The final assessment will use your revised selection below. The photo run retains its original requirement reference; extracted readings are reused.')
    confirmed=check('I reviewed this listing and want to track this exact item or variant','confirm_'+pid)
    if st.button('Start purchase assessment',type='primary',disabled=bool(item.get('unavailable_reason'))):
        if not confirmed: st.error('Confirm the reviewed listing before importing.');return
        body=dict(preview_id=pid,confirmation=True,**req)
        if run and run['status'] in ('completed','partial'): body['inspection_id']=rid
        result=call('POST','/ebay/imports',body)
        st.session_state['notice']='Imported listing added.' if result['created'] else 'This item is already tracked. Opened its existing history.'
        purchase=call('POST','/purchases/from-tracker',{'tracker_id':result['tracker']['tracker_id']})
        go('investigate',case_id=purchase['case_id'])
page()
