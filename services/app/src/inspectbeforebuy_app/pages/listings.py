from inspectbeforebuy_app.ui import *
st.session_state["current_page"] = "listings"

@guarded
def page():
    st.header('Tracked listings')
    if st.button('Add listing',type='primary'): go('add')
    records=call('GET','/trackers')
    if st.button('Refresh tracking list'): st.rerun()
    if not records:
        st.info('No tracked listings yet. Add an eBay listing, a manual entry or a demo.')
        return
    statuses=st.multiselect('Show statuses',sorted({r['status'] for r in records}))
    visible=[r for r in records if not statuses or r['status'] in statuses]
    st.dataframe([{'Seller':r['seller'],'Listing':r['title'],'Status':r['status'],
        'Next action':'Review existing evidence' if any(i['association']=='unknown' for i in r['images']) else
                      'Record seller reply' if r['status']=='AWAITING_REPLY' else 'Review assessment',
        'Outstanding gaps':len(r['analysis']['gaps']),'Data':'Demo' if r['is_simulated'] else 'eBay' if r.get('ebay_source') else 'Manual'} for r in visible],hide_index=True,width='stretch')
    if visible:
        tid=st.selectbox('Open a tracked listing',[r['tracker_id'] for r in visible],
            format_func=lambda v: next(r['seller']+' · '+r['title']+' · '+v[-6:] for r in visible if r['tracker_id']==v))
        if st.button('Open listing workspace'): go('workspace',tracker_id=tid,section='Overview')
page()
