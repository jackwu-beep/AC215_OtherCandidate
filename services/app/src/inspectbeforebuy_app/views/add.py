from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "add"

@guarded
def page():
    st.header('Add listing')
    st.caption('Paste a listing link, or try the automatic message loop with a simulated seller.')
    source=choice('Listing source',['eBay URL','Automatic demo','Manual entry','Demo'],'add_source')
    if source=='eBay URL':
        caps=call('GET','/capabilities')
        ready=caps.get('ebay_configured')
        if not ready: st.info('Configure eBay credentials in the API environment to enable import. Manual entry and demos remain available.')
        with st.form('ebay_listing_link'):
            url=st.text_input('eBay listing URL',value=st.session_state.get('drafts',{}).get('ebay_url',''),key='ebay_link_input')
            fetch=st.form_submit_button('Fetch listing preview',disabled=not ready,type='primary')
        with st.expander('Your purchase requirements'):
            req=requirements('ebay_')
        goals=req.get('goals',{})
        st.caption('Battery minimum: '+str(goals.get('minimum_battery') if goals.get('minimum_battery') is not None else 'Not required')+
            ' · Evidence: '+('Photo support' if goals.get('evidence')=='observable_artifact' else 'Seller statement'))
        if fetch:
            if not url.strip():
                st.warning('Paste a full eBay listing link first.')
            else:
                st.session_state.setdefault('drafts',{})['ebay_url']=url.strip()
                start_preview(call('POST','/ebay/previews',{'url':url.strip(),**req}))
    elif source=='Automatic demo':
        scenario=st.selectbox('Try a complete purchase path',['purchase','decline','conflict'],
            format_func=lambda s:{'purchase':'Qualified evidence → purchase','decline':'Battery below minimum → do not buy',
                'conflict':'Conflicting readings → automatic clarification → continue'}[s])
        st.info('Simulated listing, message API and seller replies. The agent sends and receives automatically; no real seller is contacted.')
        if st.button('Start automatic demo',type='primary'):
            saved=st.session_state.setdefault('automatic_demo_submission',{})
            if saved.get('scenario')!=scenario:
                saved.update(scenario=scenario,event_id=uuid4().hex)
            result=call('POST','/messaging/demos',{'event_id':saved['event_id'],'scenario':scenario})
            st.session_state.pop('automatic_demo_submission',None)
            open_created(result['tracker'])
    elif source=='Demo':
        sid=choice('Demo listing',[s['id'] for s in DEMO_LISTINGS],'demo_preset',format_func=lambda v:next(s['label'] for s in DEMO_LISTINGS if s['id']==v))
        sample=next(s for s in DEMO_LISTINGS if s['id']==sid)
        st.write(sample['description'])
        if st.button('Add demo listing',type='primary'): open_created(add_demo(sample))
        with st.expander('Screen crack model preview'):
            st.caption('Provisional image-level signal. Screen condition still needs human review.')
            file=st.file_uploader('Screen photo to inspect',type=['png','jpg','jpeg'])
            view=st.selectbox('Photo view',['front_screen','back','other'])
            if st.button('Run screen crack model',disabled=not file):
                result=call('POST','/vision/predict',{'data_base64':base64.b64encode(file.getvalue()).decode(),'view_type':view,'image_id':file.name})
                st.write('Finding:',result['finding']);st.json(result)
    else:
        listing_id=text('Listing ID','manual_id')
        seller=text('Seller','manual_seller')
        title=text('Title','manual_title')
        description=text('Description / item specifics','manual_description',area=True)
        url=text('Listing URL (reference only)','manual_url')
        variant=text('Selected option / variant','manual_variant')
        req=requirements('manual_')
        files=st.file_uploader('Existing listing images (up to four)',type=['png','jpg','jpeg'],accept_multiple_files=True,key='manual_upload')
        # Uploaded bytes are application drafts, independent of Streamlit widget cleanup.
        drafts=st.session_state.setdefault('drafts',{})
        if files: drafts['manual_images']=[{'data_base64':base64.b64encode(f.getvalue()).decode(),'view':'other','association':'unknown'} for f in files]
        st.caption(str(len(drafts.get('manual_images',[])))+' saved photo(s). Types will be suggested during inspection.')
        if st.button('Clear saved photos'): drafts.pop('manual_images',None);st.rerun()
        simulated=check('This is simulated/demo data','manual_simulated')
        if st.button('Analyze and track',type='primary'):
            if not all(v.strip() for v in (listing_id,seller,title)) or len(drafts.get('manual_images',[]))>4:
                st.error('Provide listing ID, seller and title; at most four existing images.')
                return
            # Stable in-session token blocks double-click creation; a fresh completed draft gets a new token.
            submission=st.session_state.setdefault('manual_submission',{})
            digest=json.dumps([listing_id,seller,title,description,url,variant,req,drafts.get('manual_images',[])],sort_keys=True)
            if submission.get('body')==digest and submission.get('tracker_id'):
                go('workspace',tracker_id=submission['tracker_id'],section='Overview')
            if submission.get('body') != digest: submission.update(body=digest, creation_id=uuid4().hex)
            record=call('POST','/trackers',dict(creation_id=submission['creation_id'],listing_id=listing_id,seller=seller,title=title,description=description,url=url,variant=variant,
                        **req,images=drafts.get('manual_images',[]),is_simulated=simulated,use_llm=False))
            submission.update(body=digest,tracker_id=record['tracker_id'])
            open_created(record)
page()
