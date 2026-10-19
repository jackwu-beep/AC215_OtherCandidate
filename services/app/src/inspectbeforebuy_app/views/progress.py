from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "progress"

@st.fragment(run_every=1)
@guarded
def progress():
    rid=st.query_params.get('run_id')
    if not rid: go('listings')
    try: run=call('GET','/inspections/'+rid)
    except httpx.HTTPStatusError as e:
        if e.response.status_code!=404: raise
        st.session_state['notice']='This inspection is no longer available.';go('listings')
    if run.get('tracker_id'):
        try: call('GET','/trackers/'+run['tracker_id'])
        except httpx.HTTPStatusError as e:
            if e.response.status_code!=404: raise
            st.session_state['notice']='This listing was removed; its inspection was cancelled.';go('listings')
    st.header('Inspection progress')
    show_requirement_reference(run.get('buyer_requirements'))
    st.caption('Photo extraction records supported readings. Qualification and buyer thresholds are applied when the listing is assessed.')
    st.write(run['message'])
    st.progress(min(1.0,run['processed']/max(1,run['total'])))
    st.caption(f"{run['processed']} / {run['total']} photos · {run['status']}")
    for image in run['images']:
        st.write('Photo '+str(image.get('gallery_index',0)+1)+' · '+image['view'].replace('_',' '))
        photo_readings(image)
    for failure in run['failures']: st.warning(f"Photo {failure['photo']}: {failure['message']}")
    # This fragment only exists on this page. No background callback can redirect another page.
    if run['status'] in ('completed','partial'):
        consumed=st.session_state.setdefault('completed_redirects',[])
        if rid not in consumed and st.session_state.get('current_page')=='progress':
            consumed.append(rid)
            if run.get('tracker_id'): go('workspace',tracker_id=run['tracker_id'],section='Evidence' if run['input']['image_ids'] else 'Overview')
            go('review',preview_id=run['preview_id'],run_id=rid)
        if st.button('Continue to results'):
            if run.get('tracker_id'): go('workspace',tracker_id=run['tracker_id'],section='Evidence')
            go('review',preview_id=run['preview_id'],run_id=rid)
    elif run['status'] not in ('queued','running'):
        st.warning('No stale or late result will replace a newer listing revision.')
        if st.button('Retry inspection'):
            body=dict(run['input'],event_id=uuid4().hex)
            if run.get('tracker_id'): body['expected_revision']=call('GET','/trackers/'+run['tracker_id'])['revision']
            retry=call('POST','/inspections',body);go('progress',run_id=retry['run_id'])
        if run.get('preview_id') and st.button('Review listing without photo results'): go('review',preview_id=run['preview_id'])
    if st.button('Back'):
        if run.get('tracker_id'): go('workspace',tracker_id=run['tracker_id'],section='Evidence')
        go('review',preview_id=run['preview_id'],run_id=rid)
progress()
