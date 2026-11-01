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
    from inspectbeforebuy_app.agent_panel import evidence_form
    run=call('GET','/agent/trackers/'+record['tracker_id'])
    messaging=call('GET','/messaging/trackers/'+record['tracker_id'])
    if messaging['mode'] in ('mock','live'):
        live=messaging['mode']=='live'
        st.caption('eBay Message API · real seller conversation' if live else 'Automatic simulated message API · no real seller contact')
        for event in messaging.get('events',[]):
            if event.get('text'):
                sent=event['kind'] in ('simulated_api_send','ebay_api_send')
                with st.chat_message('assistant' if sent else 'user'):
                    label=('Agent → seller' if sent else 'Seller → agent') if live else ('Agent → simulated seller' if sent else 'Simulated seller → agent')
                    st.caption(label+' · '+event['at'])
                    st.write(event['text'])
    else:
        st.caption('eBay automatic messaging is not connected. Saved messages and added evidence appear below.')
        for request in record['requests']:
            if request.get('sent_at') and request['text']:
                st.write('Sent request · '+request.get('mode','manual'))
                st.text(request['text'])
        for reply in record['replies']:
            st.write('Seller reply · '+reply['received_at'])
            st.text(reply['message'])
    if run and run['lifecycle']=='OPEN':
        with st.expander('Add extra seller evidence'):
            evidence_form(run,record,prefix='conversation')
