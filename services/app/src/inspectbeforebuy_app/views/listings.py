from inspectbeforebuy_app.ui import *
from inspectbeforebuy_app.purchase_view import presentation, money
st.session_state["current_page"] = "listings"

@guarded
def page():
    st.header('My listings')
    st.caption('Your purchase decisions, in one place.')
    if st.button('Investigate a product'):
        go('investigate')
    investigations = call('GET', '/investigations')
    linked = {r['legacy_source']['tracker_id']: r for r in investigations if r.get('legacy_source')}
    from inspectbeforebuy_app.investigation_view import presentation as investigation_presentation
    for record in investigations:
        with st.container(border=True):
            if st.button(record['product']['title'], key='purchase_' + record['case_id']):
                go('investigate', case_id=record['case_id'])
            st.write(investigation_presentation(record)['recommendation'])
    records=call('GET','/trackers')
    if st.button('Refresh tracking list'): st.rerun()
    if not records and not investigations:
        st.info('No tracked listings yet. Add an eBay listing, a manual entry or a demo.')
        return
    runs={r['tracker_id']:r for r in call('GET','/agent/trackers')}
    for record in records:
        if record['tracker_id'] in linked:
            continue
        messaging=call('GET','/messaging/trackers/'+record['tracker_id'])
        shown=presentation(record,runs.get(record['tracker_id']),messaging)
        with st.container(border=True):
            product,recommendation,next_step=st.columns([2.1,1.3,1.5],gap='medium')
            if product.button(record['title'],key='open_'+record['tracker_id'],width='stretch'):
                go('workspace',tracker_id=record['tracker_id'],section='Overview')
            product.caption(money(record.get('listing_facts',{}).get('item_price'))+' · '+('Demo' if record['is_simulated'] else 'eBay' if record.get('ebay_source') else 'Manual'))
            recommendation.write(shown['recommendation'])
            next_step.write(shown['next_step'])
page()
