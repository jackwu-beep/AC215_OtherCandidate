import html
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from .goal_board import display_label, image_source


def apply_theme():
    st.markdown('''<style>
    :root{--buy-ink:#19342e;--buy-muted:#63706d;--buy-green:#186a52;--buy-line:#dce5df;--buy-paper:#f4f7f5}
    .stApp,[data-testid="stAppViewContainer"]{background:var(--buy-paper);color:var(--buy-ink);font-family:"Avenir Next","Segoe UI",sans-serif}
    .block-container{max-width:1370px;padding:2.2rem 2.6rem 4rem}
    [data-testid="stHeader"]{background:transparent}
    [data-testid="stToolbar"]{display:none}
    [data-testid="stSidebar"]{display:block;background:#edf2ee;border-right:1px solid var(--buy-line)}
    [data-testid="stSidebarContent"]{padding-top:1.4rem}
    [data-testid="stSidebar"] button{font-size:.84rem;text-align:left;justify-content:flex-start}
    .buy-brand{font-size:1.22rem;font-weight:750;letter-spacing:-.06em;color:var(--buy-ink);padding:0 0 1.6rem}
    .buy-brand span{color:var(--buy-green)}
    .buy-title{font-size:2rem;font-weight:650;line-height:1.18;letter-spacing:-.05em;margin:.15rem 0 .6rem}
    .buy-description{color:var(--buy-muted);font-size:.95rem;line-height:1.5;max-width:760px;margin-bottom:1rem}
    .buy-chips{display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:1.3rem}
    .buy-chip{display:inline-flex;background:white;border:1px solid var(--buy-line);border-radius:6px;padding:.28rem .65rem;font-size:.76rem;color:#41564e}
    .buy-section-title{font-size:1.18rem;font-weight:650;margin:1.1rem 0 .1rem;letter-spacing:-.025em}
    .buy-section-note{font-size:.83rem;color:var(--buy-muted);margin-bottom:1.1rem}
    [class*="st-key-candidate_card_"]{background:#fff;border:1px solid var(--buy-line);border-radius:14px;padding:1rem;box-shadow:0 2px 5px rgba(25,52,46,.025)}
    [class*="st-key-candidate_card_"][data-stale="true"],[class*="st-key-candidate_card_"] [data-stale="true"]{opacity:1!important;transition:none!important}
    .buy-summary{height:304px;display:grid;grid-template-rows:22px 44px 110px 68px 28px;gap:8px}
    .buy-summary .buy-status{justify-self:start;align-self:start;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:0}
    .buy-summary .buy-product-title{margin:0;min-height:0}
    .buy-product-main{display:grid;grid-template-columns:110px minmax(0,1fr);gap:16px;align-items:center}
    .buy-product-main img{height:110px;width:110px;object-fit:contain;border-radius:8px;background:#f7f8f7}
    .buy-product-main .buy-placeholder{height:110px}
    .buy-summary .buy-facts{margin:0;padding:7px 0;overflow:hidden}
    .buy-attention{font-size:.76rem;color:#805f12;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;border-top:1px solid #edf1ed;padding-top:7px}
    .buy-attention.ready{color:#32614d}.buy-attention.rejected{color:#8c4635}
    .buy-price{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    [role="dialog"]{max-height:90vh;overflow-y:auto}
    [role="dialog"]>button[aria-label="Close"]{position:sticky;top:.5rem;float:right;z-index:20;background:#fff;width:2rem;height:2rem;min-height:2rem;padding:0}
    .buy-product-title{font-size:1.02rem;line-height:1.38;font-weight:650;letter-spacing:-.02em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:2.8em;margin:.15rem 0 .55rem}
    .buy-price{font-size:1.8rem;font-weight:650;letter-spacing:-.05em;line-height:1.1;font-variant-numeric:tabular-nums}
    .buy-price-note{font-size:.73rem;color:var(--buy-muted);line-height:1.4;margin:.4rem 0}
    .buy-status{display:inline-block;font-size:.7rem;font-weight:600;padding:.22rem .5rem;border-radius:5px;background:#edf4ef;color:#32614d;margin-bottom:.75rem}
    .buy-status.pending{background:#f6f0df;color:#805f12}.buy-status.rejected{background:#f5e9e5;color:#8c4635}
    .buy-facts{display:grid;grid-template-columns:1fr 1fr;gap:.6rem;padding:.8rem 0;border-top:1px solid #edf1ed;margin-top:.3rem}
    .buy-fact-label{font-size:.71rem;color:var(--buy-muted);line-height:1.3}
    .buy-fact-value{font-size:.96rem;font-weight:600;color:var(--buy-ink);margin:.15rem 0;line-height:1.3}
    .buy-fact-source{font-size:.68rem;color:var(--buy-muted);line-height:1.3}
    .buy-risk{border-left:3px solid #c69232;background:#fcf7eb;color:#805f12;font-size:.76rem;padding:.45rem .65rem;margin:.3rem 0;border-radius:0 5px 5px 0}
    .buy-placeholder{height:150px;display:flex;align-items:center;justify-content:center;background:#f2f5f2;color:#84928b;font-size:.8rem;border-radius:9px;text-align:center}
    .stButton button,.stLinkButton a{border-radius:7px;font-weight:550;min-height:2.45rem;font-size:.82rem}
    button[kind="primary"],button[kind="primaryFormSubmit"],.stLinkButton a[kind="primary"]{background:var(--buy-green);border-color:var(--buy-green);color:white}
    .stButton button:focus-visible,.stLinkButton a:focus-visible{outline:3px solid #83b8a2;outline-offset:2px}
    [data-testid="stMetricValue"]{font-size:1.3rem}
    .stTabs [data-baseweb="tab-list"]{gap:1.5rem;border-bottom:1px solid var(--buy-line);margin-bottom:1rem}
    .stTabs [data-baseweb="tab"]{font-size:.85rem;color:var(--buy-muted)}
    .stTabs [aria-selected="true"]{color:var(--buy-green)}
    .stTabs [data-baseweb="tab-highlight"]{background:var(--buy-green)}
    h1,h2,h3{color:var(--buy-ink);font-family:"Avenir Next","Segoe UI",sans-serif}
    [data-testid="stExpander"]{background:transparent;border-color:var(--buy-line);border-radius:8px}
    @media(max-width:800px){.block-container{padding:1.5rem 1rem 3rem}.buy-title{font-size:1.65rem}[class*="st-key-candidate_card_"]{padding:.9rem}}
    @media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;animation:none!important;transition:none!important}}
    </style>''', unsafe_allow_html=True)


def header(goal):
    title = goal.get('title') or 'Your next purchase'
    if title == 'A phone':
        title = 'Your next phone'
    requirements = (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))
    attributes={r['attribute'] for r in requirements}
    requirements=[*requirements,*[r for r in goal.get('search_conditions',[]) if r['attribute'] not in attributes]]
    chips = []
    for row in requirements:
        from .goal_filters import condition_text
        unit=row.get('unit') or ('GB' if row['attribute'].endswith('_gb') else '%' if row['attribute'].endswith('_pct') else 'USD' if row['attribute']=='total_price_usd' else '')
        chips.append(display_label(row['attribute'])+' '+condition_text(row)+(' '+unit if unit else ''))
    if goal.get('deadline_at'):
        deadline = datetime.fromisoformat(goal['deadline_at']).astimezone(ZoneInfo(st.context.timezone or 'America/New_York'))
        chips.append('Decide by ' + deadline.strftime('%b %d'))
    description=goal.get('purchase_notes','') if goal.get('conditions_confirmed') else goal['request']
    st.markdown('<div class="buy-title">'+html.escape(title)+'</div>'
        + ('<div class="buy-description">'+html.escape(description)+'</div>' if description else '')
        + '<div class="buy-chips">'+''.join('<span class="buy-chip">'+html.escape(c)+'</span>' for c in chips)+'</div>',unsafe_allow_html=True)


def product_heading(candidate, card):
    css = 'rejected' if card['rejected'] else '' if card['recommended'] else 'pending'
    st.markdown('<span class="buy-status ' + css + '">' + html.escape(card['label']) + '</span>', unsafe_allow_html=True)
    st.markdown('<div class="buy-product-title" title="' + html.escape(candidate['title'], quote=True) + '">' + html.escape(candidate['title']) + '</div>', unsafe_allow_html=True)


def facts(card):
    st.markdown('<div class="buy-facts">' + ''.join('<div><div class="buy-fact-label">' + label + '</div><div class="buy-fact-value">' + html.escape(value[0])
        + '</div><div class="buy-fact-source">' + html.escape(value[1]) + '</div></div>' for label, value in [('Storage', card['storage']), ('Battery health', card['battery'])]) + '</div>', unsafe_allow_html=True)
    for risk in card['risks']:
        st.markdown('<div class="buy-risk">' + html.escape(risk['label']) + '</div>', unsafe_allow_html=True)


def summary(candidate, card):
    css = 'rejected' if card['rejected'] else 'ready' if card['recommended'] else 'pending'
    item = candidate.get('display_item') or (candidate.get('snapshot') or {}).get('item', {})
    gallery = item.get('gallery', [])
    image = image_source(gallery)
    photo = '<img src="' + html.escape(image, quote=True) + '" alt="Listing photo" loading="lazy">' if image else '<div class="buy-placeholder">No photo</div>'
    rows = card['facts'][:2]
    facts_html = ''.join('<div><div class="buy-fact-label">' + html.escape(row['label']) + '</div><div class="buy-fact-value">' + html.escape(row['value'][0])
        + '</div><div class="buy-fact-source">' + html.escape(row['value'][1]) + '</div></div>' for row in rows)
    if not rows:
        facts_html = '<div class="buy-fact-source">' + html.escape(item.get('condition') or 'Condition not stated') + '<br>Listing claims · unit condition still needs review</div>'
    st.markdown('<div class="buy-summary"><span class="buy-status ' + css + '">' + html.escape(card['label']) + '</span>'
        + '<div class="buy-product-title" title="' + html.escape(candidate['title'], quote=True) + '">' + html.escape(candidate['title']) + '</div>'
        + '<div class="buy-product-main">' + photo + '<div><div class="buy-price">' + html.escape(card['price']) + '</div><div class="buy-price-note">'
        + html.escape(card['price_note']) + '<br>before tax</div></div></div><div class="buy-facts">' + facts_html + '</div>'
        + '<div class="buy-attention ' + css + '" title="' + html.escape(card['attention'], quote=True) + '">' + html.escape(card['attention']) + '</div></div>', unsafe_allow_html=True)
