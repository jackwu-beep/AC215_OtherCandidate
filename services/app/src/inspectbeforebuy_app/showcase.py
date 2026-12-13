"""Guest listing snapshots and read-only inspection examples."""
from pathlib import Path
from urllib.parse import urlsplit

import streamlit as st

from . import goal_design


# Public listings checked on 13 Dec 2026. Prices in cents. No seller messages
# or battery readings are attributed to the accounts behind these listings.
OFFERS = {
    'iPhone 15 Pro': (
        ('296106949542', 'Apple iPhone 15 Pro 512GB Unlocked AT&T T-Mobile Verizon Excellent Condition', 54995, 'tV0AAeSwJZ9qKGOJ rrQAAeSwXfpqKGOK 2WEAAeSwJMZqKGOK'),
        ('296106949477', 'Apple iPhone 15 Pro 512GB Unlocked AT&T T-Mobile Verizon Very Good Condition', 49995, 'GSEAAeSwM6tqKGOY 694AAeSwpetqKGOW DZQAAeSwefxqKZJa'),
        ('285625687443', 'Apple iPhone 15 Pro 512GB Unlocked Fair Condition - All Colors', 47900, 'U6kAAOSw~4hli1i-'),
    ),
    'iPhone 18 Pro': (
        ('900088907430', 'Apple iPhone 18 Pro 512GB Unlocked Excellent Condition - All Colors', 134900, 'dpUAAeSw50dq92WS'),
        ('287791390868', 'Apple iPhone 18 Pro 512GB Unlocked Good Condition - All Colors', 129900, 'lUkAAeSwoqxrGtqj'),
        ('237246607266', 'Apple iPhone 18 Pro Black 512GB UNLOCKED- Excellent Condition OPEN BOX', 120000, 'p0wAAeSwlgRrHwfi wtYAAeSwUNNrHwgp 0qkAAeSwj6FrHwgp'),
    ),
}
NOTICE = 'eBay listings and prices saved Dec 13, 2026. Battery checks and messages are simulated. No seller was contacted.'


def photos(gallery, key):
    images = [url for url in gallery if isinstance(url, str) and url.startswith('https://i.ebayimg.com/')
              and urlsplit(url).hostname == 'i.ebayimg.com']
    if not images:
        st.caption('No listing photo available.')
        return
    index = 0
    if len(images) > 1:
        index = st.selectbox('Listing photos', range(len(images)), key='gallery_' + key,
                             format_func=lambda i: f'Photo {i + 1} of {len(images)}')
    st.image(images[index], width='stretch')
    st.link_button('Open full-size photo', images[index], key='photo_' + key)


def examples(model, minimum, proof):
    rows = []
    for name, battery, offer in zip('ABC', (93, 92 if proof else None, 87), OFFERS[model]):
        identity, title, cents, photoset = offer
        passed = battery is not None and battery >= minimum
        status = 'Needs evidence' if battery is None else 'Meets target' if passed else 'Below target'
        reason = ('96% claimed for a different phone. Request a current screenshot.' if battery is None else
                  f'Current screenshot confirms {battery}%. ' + ('Target met.' if passed else f'Below your {minimum}% minimum.'))
        rows.append(dict(name=name, title=title, cents=cents, price=f'${cents / 100:,.2f}',
                         url='https://www.ebay.com/itm/' + identity, model=model, battery=battery,
                         health='Unknown' if battery is None else f'{battery}%', passed=passed, status=status,
                         reason=reason, gallery=['https://i.ebayimg.com/images/g/' + token + '/s-l1600.webp'
                                                 for token in photoset.split()]))
    return rows


def history(row):
    st.markdown('#### Evidence & message history')
    st.caption('Simulated conversation · No message was sent to this eBay seller.')
    with st.chat_message('user'):
        st.caption('Buyer · example message')
        st.write('Can you confirm this is the 512 GB model and share a current Battery Health screenshot for this phone?')
    if row['name'] == 'B':
        with st.chat_message('assistant'):
            st.caption('Seller · example reply')
            st.write('It’s 512 GB. I have a screenshot showing 96%, but that was from another phone.')
        st.warning('Excluded the 96% reading because the screenshot belongs to another device.')
        with st.chat_message('user'):
            st.caption('Buyer · follow-up')
            st.write('Please open Settings → Battery → Battery Health on the phone for sale and send its maximum capacity.')
    if row['battery'] is None:
        st.info('Waiting for this phone’s screenshot. Close this panel and turn on the Phone B screenshot to see the reply.')
        return
    with st.chat_message('assistant'):
        st.caption('Seller · example reply with attachment')
        st.write(f"Here is the 512 GB phone in the listing. Maximum capacity is {row['health']}.")
        asset = Path(__file__).with_name('demo_assets') / f"battery_{row['battery']}.png"
        if asset.is_file():
            st.image(str(asset), width=260, caption='Demo attachment · Battery settings')
    st.caption('Read maximum capacity. The charge shown in the status bar is temporary.')


@st.dialog('Listing preview', width='large')
def preview(row, evidence_first):
    st.subheader('Phone ' + row['name'] + ' · ' + row['model'] + ' · 512 GB')
    columns = st.columns([1.2, 1] if evidence_first else [1, 1.2])
    left, right = reversed(columns) if evidence_first else columns
    with left:
        st.markdown('**' + row['price'] + ' · ' + row['status'] + '**')
        st.link_button('View on eBay', row['url'], type='primary', width='stretch', key='preview_ebay')
        photos(row['gallery'], 'example_' + row['name'])
        st.write(row['title'])
        st.caption('Saved listing price before shipping and tax. Check current price and availability on eBay.')
    with right:
        st.caption(NOTICE)
        if not evidence_first:
            st.markdown('#### Inspection summary')
            st.write('Storage · 512 GB from the listing')
            st.write('Battery health · ' + row['health'] + ' in this example')
        st.info(row['reason'])
        history(row)


@st.dialog('Compare investigation results', width='large')
def comparison(rows, minimum, headline):
    st.subheader(rows[0]['model'] + f' · 512 GB · Battery ≥ {minimum}%')
    st.caption(NOTICE)
    st.info(headline)
    st.table([{'Phone': r['name'], 'Price': r['price'], 'Battery': r['health'],
               'Evidence': 'Other device' if r['battery'] is None else 'Current screenshot',
               'Decision': r['status']} for r in rows], hide_index=True)
    for column, row in zip(st.columns(3), rows):
        with column:
            st.markdown('**Phone ' + row['name'] + ' · ' + row['price'] + '**')
            st.image(row['gallery'][0], width=135)
            st.link_button('View on eBay', row['url'], width='stretch', key='compare_ebay_' + row['name'])
            with st.expander('Evidence · ' + row['name']):
                st.write(row['reason'])
                history(row)


def showcase_examples(owner_scope):
    st.markdown('''<style>
    .st-key-booth_grid .buy-summary{height:318px;display:grid;grid-template-rows:24px 42px 116px 67px 37px;gap:8px}
    .st-key-booth_grid .buy-product-main{grid-template-columns:min(40%,116px) minmax(0,1fr);gap:10px}
    .st-key-booth_grid .buy-product-main img{width:100%;height:116px;object-fit:contain}
    .st-key-booth_grid .buy-product-title{font-size:1rem;line-height:1.25;overflow:hidden}
    .st-key-booth_grid .buy-price{font-size:clamp(1.2rem,1.9vw,1.65rem)}
    .st-key-booth_grid .buy-attention{padding-top:3px;line-height:1.32}
    .st-key-booth_grid .buy-facts{grid-template-columns:0.9fr 1.1fr}
    .st-key-booth_grid [class*="st-key-candidate_card_"]{height:100%;box-sizing:border-box}
    .st-key-booth_grid button,.st-key-booth_grid a{min-height:44px}
    @media (max-width:1100px){
      .st-key-booth_grid [data-testid="stHorizontalBlock"]{flex-wrap:wrap}
      .st-key-booth_grid [data-testid="stColumn"]{min-width:100%!important;width:100%!important}
    }
    </style>''', unsafe_allow_html=True)
    left, right, actions = st.columns([1.35, 1.1, 1], vertical_alignment='bottom')
    model = left.radio('Saved search', list(OFFERS), horizontal=True, key='goal_example_model_' + owner_scope)
    minimum = right.radio('Minimum battery health', [85, 90, 95], index=1, format_func=lambda n: f'{n}%',
                          horizontal=True, key='goal_example_min_' + owner_scope)
    compare = actions.button('Compare all 3', type='primary', width='stretch')
    st.subheader(f'{model} · 512 GB · Battery ≥ {minimum}%')
    st.caption(NOTICE)
    proof = st.toggle('Add a current battery screenshot for phone B', key='goal_proof_' + model + owner_scope)
    rows = examples(model, minimum, proof)
    best = min((r for r in rows if r['passed']), key=lambda r: r['cents'], default=None)
    if best:
        headline = f"Best match · Phone {best['name']} at {best['price']} meets your target at the lowest listed price."
        st.success(headline)
    else:
        headline = 'No verified match. Keep looking or lower the minimum battery health.'
        st.warning(headline)
    if compare:
        comparison(rows, minimum, headline)
    with st.container(key='booth_grid'):
        for column, row in zip(st.columns(3), rows):
            name = row['name']
            with column.container(key='candidate_card_example_' + name, border=False, gap='small'):
                card = dict(label=row['status'], price=row['price'], price_note='Saved price',
                            rejected=row['status'] == 'Below target', recommended=row['passed'],
                            facts=[{'label': 'Storage', 'value': ('512 GB', 'eBay listing')},
                                   {'label': 'Battery health', 'value': (row['health'], 'Demo evidence')}],
                            attention=row['reason'])
                goal_design.summary({'title': 'Phone ' + name + ' · ' + model + ' · 512 GB',
                                     'display_item': {'gallery': row['gallery']}}, card)
                if st.button('Listing preview', key='preview_' + name, width='stretch'):
                    preview(row, False)
                if st.button('Evidence & messages', key='evidence_' + name, type='primary', width='stretch'):
                    preview(row, True)
                st.link_button('View on eBay', row['url'], width='stretch', key='example_ebay_' + name)
    if minimum == 90:
        saving = (rows[0]['cents'] - rows[1]['cents']) / 100
        if proof:
            st.caption(f'The new screenshot confirms 92%. Phone B now qualifies and saves USD {saving:.2f}.')
        else:
            st.caption(f'Try adding the screenshot above. Phone B costs USD {saving:.2f} less than A.')
