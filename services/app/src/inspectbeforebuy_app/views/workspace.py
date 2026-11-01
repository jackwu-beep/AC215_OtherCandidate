from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "workspace"
from inspectbeforebuy_app.workspace_components import conversation
from inspectbeforebuy_app.agent_panel import purchase_panel
from inspectbeforebuy_app.purchase_view import money


def overview(record):
    purchase_panel(record)
    with st.expander('Information gaps and why we ask / stop'):
        st.dataframe([{'Field':g['field'],'Missing information':g['gap_type'],
            'Why it matters':g.get('decision_impact') or g.get('reason') or 'Required evidence is not yet verified.',
            'Deferred / stopped':g.get('suppression_reason')} for g in record['analysis']['gaps']],hide_index=True,width='stretch')
    with st.expander('Applicable reference material'):
        for group in record['guidelines']:
            for p in group['passages']:
                st.markdown(f"[{p['document_title']}]({p['source_url']})");st.write(p['text'])
        if record['guidance_status']=='unavailable': st.warning('Reference retrieval unavailable; no standard was inferred.')
    with st.expander('Update listing availability or buyer requirements'):
        prefix='update_'+record['tracker_id']+'_'+str(record['revision'])
        status=choice('Listing availability',['active','sold','withdrawn'],prefix+'status',record['listing_status'])
        battery=draft_widget('number_input','Updated battery minimum',prefix+'minimum',float(record['goals']['minimum_battery'] or 0),min_value=0.0,max_value=100.0,disabled=bool(record.get('buyer_profile')))
        variant=text('Current selected option',prefix+'variant',record['variant'])
        if st.button('Save changes and invalidate old draft'):
            goals=dict(record['goals']);goals['minimum_battery']=battery or None
            call('POST',f"/trackers/{record['tracker_id']}/update",action(record,status=status,goals=goals,variant=variant))
            go('workspace',tracker_id=record['tracker_id'],section='Overview')
    if record.get('buyer_profile'): st.caption('Pinned buyer-profile revision; change profiles explicitly under Buyer preferences.')
    if record['is_simulated'] and not record['listing_id'].startswith('loop-demo-'):
        with st.expander('Demo workflow walkthrough'):
            st.write('1. Review requirements and initial assessment. 2. Open Conversation and record a simulated send. 3. Choose a sample reply. 4. Compare before/after outcomes here; review photos under Evidence.')
            st.caption('Replies recorded: '+str(len(record['replies'])))
            sample=next((s for s in DEMO_LISTINGS if record['listing_id'].startswith('demo-'+s['id']+'-')),None)
            if sample and st.button('Start a fresh copy to try another reply'): open_created(add_demo(sample))
        with st.expander('Possible seller replies and their effects'):
            fields={f['field'] for f in record['analysis']['findings']}
            st.dataframe([{'Reply option':r['label'],'Seller could say':r['reply']['message'],'Expected effect':r['expected']}
                for r in DEMO_REPLIES if set(r['fields']).issubset(fields)],hide_index=True,width='stretch')


def evidence(record):
    tid=record['tracker_id']
    st.caption('Extracted readings, evidence qualification and requirement outcomes are separate. Screen condition always needs explicit human review.')
    assessment(record)
    if st.button('Inspect / retry listing photos'):
        run=call('POST','/inspections',dict(event_id=uuid4().hex,tracker_id=tid,expected_revision=record['revision']))
        go('progress',run_id=run['run_id'])
    gallery=record.get('ebay_source',{}).get('gallery',[])
    if gallery:
        with st.expander('All original gallery photos'):
            st.image(gallery,width=150,caption=['Photo '+str(i+1) for i in range(len(gallery))])
            start=st.number_input('Start inspection at photo',1,max(1,len(gallery)),1)
            if st.button('Inspect next gallery batch'):
                run=call('POST','/inspections',dict(event_id=uuid4().hex,tracker_id=tid,expected_revision=record['revision'],gallery_start=start-1))
                go('progress',run_id=run['run_id'])
    for image in record['images']:
        iid=image['image_id'];prefix=tid+'_'+iid
        with st.container(border=True):
            r=httpx.get(API+f'/trackers/{tid}/images/{iid}',timeout=10,trust_env=False)
            if r.status_code==200: st.image(r.content,width=360,caption=image['view'].replace('_',' ')+' · '+image['association'].replace('_',' '))
            photo_readings(image)
            if (image.get('inspection_id') or '').startswith('ins_'):
                with st.expander('Profile used for this photo inspection'):
                    run=call('GET','/inspections/'+image['inspection_id'])
                    show_requirement_reference(run.get('buyer_requirements'))
            elif image.get('inspection_id'):
                st.caption('Inspected by the agent · See Activity & technical details for the saved execution trace')
            with st.expander('Correct photo details and rerun inspection'):
                view=choice('Photo type',['other','battery_settings','device_info','account_settings','parts_settings','exterior','front_screen','back'],prefix+'view',image['view'])
                association=choice('Photo relation',['unknown','seller_asserted_unit','sample'],prefix+'association',image['association'],format_func=lambda v:{'unknown':'Not established','seller_asserted_unit':'Seller presents this as the offered unit','sample':'Sample / inventory image'}[v])
                relevance=choice('Front-screen relevance',['unknown','phone_front','unrelated'],prefix+'relevance',image.get('relevance','unknown'))
                coverage=choice('Front-screen coverage',['unknown','full','partial'],prefix+'coverage',image.get('coverage','unknown'))
                reason=text('Reason for correction',prefix+'reason')
                if st.button('Save photo details and reinspect',key='metadata_'+iid):
                    if not reason.strip(): st.error('Explain the correction before saving.');continue
                    result=call('POST',f'/trackers/{tid}/image-metadata',action(record,image_id=iid,view=view,association=association,relevance=relevance,coverage=coverage,reason=reason))
                    go('progress',run_id=result['inspection']['run_id'])
            if image['view'] in ('exterior','front_screen'):
                st.caption('Provisional model output does not establish screen condition.')
                rows=[o for o in image.get('observations',[]) if o.get('method')=='resnet18_classifier']
                for row in rows:
                    st.write('Screen model signal:',row.get('finding') or row['status'])
                    st.caption(row['reason'].replace('_',' '))
                    if row.get('model_score') is not None: st.write(f"Model score (uncalibrated): {row['model_score']:.3f}")
                with st.expander('Screen model evidence and provenance'): st.json(rows)
                cracked=check('I see a crack in this image',prefix+'crack')
                front=check('I reviewed the phone front in this image',prefix+'front')
                full=check('The whole front is visible and I reviewed all of it',prefix+'full')
                if st.button('Record my image review',key='human_'+iid,disabled=image['view']=='front_screen' and not front):
                    call('POST',f'/trackers/{tid}/review-image',action(record,image_id=iid,visible_crack=cracked,front_screen_confirmed=front,sufficient_coverage=full))
                    go('workspace',tracker_id=tid,section='Evidence')
    if not record['images']: st.info('No images yet. Attach seller-provided photos when recording a reply, or inspect the imported gallery.')


def history(record):
    st.dataframe(record['timeline'],hide_index=True,width='stretch')
    st.caption('Snapshot SHA-256: '+record['snapshot_sha256'])
    if record.get('ebay_source'):
        source=record['ebay_source'];st.caption('eBay response SHA-256: '+source['sha256'])
        if st.button('Show original eBay response'): st.json(call('GET',f"/trackers/{record['tracker_id']}/ebay-source"))
    for run_id in record.get('inspection_run_ids',[]):
        run=call('GET','/inspections/'+run_id)
        with st.expander('Inspection '+run_id):
            show_requirement_reference(run.get('buyer_requirements'))
            st.caption('Status: '+run['status']+' · Created '+run['created_at'])
    with st.expander('Image provenance, OCR attempts and diagnostics'): st.json(record['images'])
    with st.expander('Corrections and retractions'): st.json({k:record.get(k,[]) for k in ('image_metadata_history','evidence_corrections','evidence_retractions')})
    with st.expander('Saved tracker revisions'):
        if st.button('Load saved revisions'): st.json(call('GET',f"/trackers/{record['tracker_id']}/history"))
    for error in record['errors']: st.caption(error)


@guarded
def page():
    record=get_tracker();tid=record['tracker_id']
    unified = call('GET', '/purchases/trackers/' + tid)
    if unified:
        go('investigate', case_id=unified['case_id'])
        return
    if st.button('Continue with the purchase assistant', key='unify_' + tid):
        unified = call('POST', '/purchases/from-tracker', {'tracker_id': tid})
        go('investigate', case_id=unified['case_id'])
        return
    if st.button('← My listings',key='workspace_back'): go('listings')
    facts=record.get('listing_facts') or {}
    thumbnail,product,price=st.columns([0.6,2.4,1])
    if record['images']:
        image=httpx.get(API+'/trackers/'+tid+'/images/'+record['images'][0]['image_id'],timeout=10,trust_env=False)
        if image.status_code==200: thumbnail.image(image.content,width=90)
    elif record.get('ebay_source',{}).get('gallery'):
        thumbnail.image(record['ebay_source']['gallery'][0],width=90)
    product.header(record['title'])
    product.caption(record['seller']+' · '+str(facts.get('model') or 'Model not provided')+' · '+
        (str(facts['storage_gb'])+' GB' if facts.get('storage_gb') is not None else 'Storage not provided'))
    variant=record['variant'] or 'Not provided'
    if variant.startswith('v1|'):
        variant=(str(facts['storage_gb'])+' GB · ' if facts.get('storage_gb') is not None else '')+'Exact eBay option selected'
    product.caption('Selected option: '+variant)
    price.metric('Advertised price',money(facts.get('item_price')))
    price.caption('Shipping: '+money(facts.get('shipping_price')))
    source_url=record.get('ebay_source',{}).get('canonical_url') or record.get('snapshot',{}).get('url')
    if source_url: price.link_button('View on eBay',source_url)
    if record['is_simulated']: st.caption('Simulated listing and evidence · No real order or payment')
    overview(record)
    with st.expander('Buyer requirements & listing settings'):
        if st.button('Choose / update buyer profile'): go('preferences',tracker_id=tid)
        show_requirement_reference({'mode':'buyer_profile' if record.get('buyer_profile') else 'manual',
            'profile':record.get('buyer_profile',{}).get('profile'),'goals':record['goals']},'Current assessment reference')
        st.caption('Removes this tracker, conversations and history. Reusable profiles and shared images are retained.')
        confirm=st.checkbox('Remove this listing and its history',key='remove_'+tid)
        if st.button('Permanently remove listing',disabled=not confirm):
            call('DELETE','/trackers/'+tid,dict(expected_revision=record['revision'],confirmation=True))
            for key in list(st.session_state):
                if tid in key or key in ('manual_submission','completed_redirects'): del st.session_state[key]
            drafts=st.session_state.get('drafts',{})
            for key in list(drafts):
                if tid in key: del drafts[key]
            st.session_state.pop('active_review',None)
            st.session_state['notice']='Listing permanently removed. You can import it again as a fresh tracker.'
            go('listings')
    labels=['Evidence','Conversation','History']
    requested=st.query_params.get('section','Overview')
    if requested not in labels: requested='Evidence'
    # Keep section in the URL without binding it: switch_page must be able to
    # redirect within this workspace after a reply or image review.
    tab_key='workspace_tabs_'+tid
    if st.session_state.get(tab_key)!=requested: st.session_state[tab_key]=requested
    def tab_changed(): st.query_params['section']=st.session_state[tab_key]
    with st.expander('Evidence, conversation & history',expanded=st.query_params.get('section','Overview')!='Overview'):
        tabs=st.tabs(labels,default='Evidence',key=tab_key,on_change=tab_changed)
        for tab,render in zip(tabs,(evidence,conversation,history)):
            if tab.open:
                with tab: render(record)
page()
