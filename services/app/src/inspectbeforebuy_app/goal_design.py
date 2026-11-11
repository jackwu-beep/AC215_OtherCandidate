import html
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from .goal_board import display_label, image_source


def apply_theme():
    st.markdown('''<style>
    :root{
      --buy-ink:#243d35;--buy-muted:#5f7169;--buy-green:#216b53;
      --buy-paper:#f4f6f5;--buy-recessed:#edf0ee;--buy-surface:#fafcfb;--buy-raised:#ffffff;
      --buy-line:#e3e9e5;--buy-hover:#e9f0ec;
      --buy-shadow:0 2px 5px rgba(35,62,48,.025),0 12px 32px rgba(35,62,48,.045);
      --buy-focus:0 0 0 2px #f4f6f5,0 0 0 5px rgba(33,107,83,.32);
    }
    .stApp,[data-testid="stAppViewContainer"]{background:var(--buy-paper);color:var(--buy-ink);font-family:"Avenir Next","Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
    .block-container{max-width:1370px;padding:2.5rem 2.8rem 4rem}
    [data-testid="stHeader"]{background:transparent}
    /* Streamlit places the sidebar reopen button in its toolbar. Keep it visible. */
    [data-testid="stSidebar"]{display:block;background:var(--buy-recessed);border-right:0;box-shadow:1px 0 0 rgba(35,62,48,.035)}
    [data-testid="stSidebarContent"]{padding-top:1.4rem}
    [data-testid="stSidebar"] button{font-size:.84rem;text-align:left;justify-content:flex-start}
    [data-testid="stMarkdownContainer"] p{line-height:1.65;text-wrap:pretty}
    [data-testid="stCaptionContainer"]{color:var(--buy-muted)}
    .buy-brand{font-size:1.22rem;font-weight:640;letter-spacing:-.055em;color:var(--buy-ink);padding:0 0 1.6rem}
    .buy-brand span{color:var(--buy-green)}
    .buy-title{font-size:2.1rem;font-weight:600;line-height:1.22;letter-spacing:-.045em;margin:.15rem 0 .6rem;text-wrap:balance}
    .buy-description{color:var(--buy-muted);font-size:.95rem;line-height:1.65;max-width:760px;margin-bottom:1rem;text-wrap:pretty}
    .buy-chips{display:flex;gap:.5rem;flex-wrap:wrap;margin-bottom:1.3rem}
    .buy-chip{display:inline-flex;background:var(--buy-hover);border:0;border-radius:20px;padding:.35rem .75rem;font-size:.76rem;color:#405e4f;line-height:1.4}
    .buy-section-title{font-size:1.22rem;font-weight:590;margin:1.1rem 0 .2rem;letter-spacing:-.025em}
    .buy-section-note{font-size:.85rem;color:var(--buy-muted);line-height:1.6;margin-bottom:1.1rem;text-wrap:pretty}
    [class*="st-key-candidate_card_"]{background:var(--buy-raised);border:0!important;border-radius:20px;padding:1.1rem;box-shadow:var(--buy-shadow);transition:box-shadow 160ms ease}
    [class*="st-key-candidate_card_"]:hover{box-shadow:0 3px 8px rgba(35,62,48,.035),0 16px 36px rgba(35,62,48,.075)}
    [class*="st-key-candidate_card_"][data-stale="true"],[class*="st-key-candidate_card_"] [data-stale="true"]{opacity:1!important;transition:none!important}
    .buy-summary{height:304px;display:grid;grid-template-rows:22px 44px 110px 68px 28px;gap:8px}
    .buy-summary .buy-status{justify-self:start;align-self:start;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:0}
    .buy-summary .buy-product-title{margin:0;min-height:0}
    .buy-product-main{display:grid;grid-template-columns:110px minmax(0,1fr);gap:16px;align-items:center}
    .buy-product-main img{height:110px;width:110px;object-fit:contain;border-radius:12px;background:var(--buy-surface)}
    .buy-product-main .buy-placeholder{height:110px}
    .buy-summary .buy-facts{margin:0;padding:7px 0;overflow:hidden}
    .buy-attention{font-size:.76rem;color:#7d601f;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;border-top:1px solid var(--buy-line);padding-top:7px;text-wrap:pretty}
    .buy-attention.ready{color:#32614d}.buy-attention.rejected{color:#8c4635}
    .buy-price{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    [role="dialog"]{max-height:90vh;overflow-y:auto;background:var(--buy-surface);border:0;border-radius:22px;box-shadow:0 24px 80px rgba(35,62,48,.18)}
    [role="dialog"]>button[aria-label="Close"]{position:sticky;top:.5rem;float:right;z-index:20;background:var(--buy-raised);width:2rem;height:2rem;min-height:2rem;padding:0}
    .buy-product-title{font-size:1.02rem;line-height:1.38;font-weight:590;letter-spacing:-.02em;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:2.8em;margin:.15rem 0 .55rem}
    .buy-price{font-size:1.8rem;font-weight:590;letter-spacing:-.045em;line-height:1.1;font-variant-numeric:tabular-nums}
    .buy-price-note{font-size:.73rem;color:var(--buy-muted);line-height:1.4;margin:.4rem 0}
    .buy-status{display:inline-block;font-size:.7rem;font-weight:550;padding:.22rem .6rem;border-radius:20px;background:#eaf3ed;color:#32614d;margin-bottom:.75rem}
    .buy-status.pending{background:#f6f0df;color:#7d601f}.buy-status.rejected{background:#f5e9e5;color:#8c4635}
    .buy-facts{display:grid;grid-template-columns:1fr 1fr;gap:.6rem;padding:.8rem 0;border-top:1px solid var(--buy-line);margin-top:.3rem}
    .buy-fact-label{font-size:.71rem;color:var(--buy-muted);line-height:1.3}
    .buy-fact-value{font-size:.96rem;font-weight:550;color:var(--buy-ink);margin:.15rem 0;line-height:1.3}
    .buy-fact-source{font-size:.68rem;color:var(--buy-muted);line-height:1.3}
    .buy-risk{border:0;background:#faf4e7;color:#7d601f;font-size:.76rem;line-height:1.5;padding:.55rem .7rem;margin:.3rem 0;border-radius:10px;text-wrap:pretty}
    .buy-placeholder{height:150px;display:flex;align-items:center;justify-content:center;background:var(--buy-paper);color:var(--buy-muted);font-size:.8rem;border-radius:12px;text-align:center}
    .stButton button,.stLinkButton a,[data-testid="stPopover"]>button,.stFormSubmitButton button{border-radius:11px;font-weight:510;min-height:2.55rem;font-size:.84rem;border:1px solid transparent;transition:background-color 120ms ease,box-shadow 120ms ease,color 120ms ease}
    button[kind="secondary"],button[kind="secondaryFormSubmit"],.stLinkButton a[kind="secondary"],[data-testid="stPopover"]>button{background:var(--buy-raised);color:var(--buy-ink);box-shadow:0 2px 6px rgba(35,62,48,.045)}
    button[kind="secondary"]:hover:not(:disabled),.stLinkButton a[kind="secondary"]:hover,[data-testid="stPopover"]>button:hover{background:var(--buy-hover);border-color:transparent;color:var(--buy-green)}
    button[kind="primary"],button[kind="primaryFormSubmit"],.stLinkButton a[kind="primary"]{background:var(--buy-green);border-color:transparent;color:#fff;box-shadow:0 3px 8px rgba(33,107,83,.12)}
    button[kind="primary"]:hover:not(:disabled),button[kind="primaryFormSubmit"]:hover:not(:disabled){background:#1b5d48;border-color:transparent;color:#fff}
    .stButton button:disabled{background:var(--buy-recessed);color:#7b8881;box-shadow:none}
    .stButton button:focus-visible,.stLinkButton a:focus-visible,.stFormSubmitButton button:focus-visible,[data-testid="stPopover"]>button:focus-visible{outline:none;box-shadow:var(--buy-focus)}
    [data-testid="stTextInput"] [data-baseweb="input"],[data-testid="stTextArea"] [data-baseweb="textarea"],[data-testid="stNumberInput"] [data-baseweb="input"],[data-testid="stSelectbox"] [data-baseweb="select"]>div,[data-testid="stMultiSelect"] [data-baseweb="select"]>div{background:var(--buy-surface);border:1px solid transparent;border-radius:11px;box-shadow:inset 0 1px 3px rgba(35,62,48,.035);transition:box-shadow 120ms ease,background-color 120ms ease}
    [data-testid="stTextInput"] [data-baseweb="input"]:focus-within,[data-testid="stTextArea"] [data-baseweb="textarea"]:focus-within,[data-testid="stNumberInput"] [data-baseweb="input"]:focus-within,[data-testid="stSelectbox"] [data-baseweb="select"]>div:focus-within,[data-testid="stMultiSelect"] [data-baseweb="select"]>div:focus-within{border-color:transparent;outline:none;background:var(--buy-raised);box-shadow:var(--buy-focus)}
    [data-testid="stTextInput"] input:focus,[data-testid="stTextArea"] textarea:focus,[data-testid="stNumberInput"] input:focus{outline:none;box-shadow:none}
    [data-testid="stMetricValue"]{font-size:1.35rem;font-weight:560;font-variant-numeric:tabular-nums}
    .stTabs [data-baseweb="tab-list"]{gap:.3rem;padding:.3rem;background:var(--buy-recessed);border:0;border-radius:12px;margin-bottom:1.2rem}
    .stTabs [data-baseweb="tab"]{font-size:.85rem;color:var(--buy-muted);padding:.55rem 1rem;border-radius:9px;transition:background-color 120ms ease,color 120ms ease}
    .stTabs [aria-selected="true"]{color:var(--buy-green);background:var(--buy-raised);box-shadow:0 2px 5px rgba(35,62,48,.055)}
    .stTabs [data-baseweb="tab"]:focus-visible{outline:none;box-shadow:inset 0 0 0 2px rgba(33,107,83,.45)}
    .stTabs [data-baseweb="tab-highlight"],.stTabs [data-baseweb="tab-border"]{background:transparent}
    h1,h2,h3,h4{color:var(--buy-ink);font-family:"Avenir Next","Segoe UI",sans-serif;font-weight:590!important;letter-spacing:-.025em}
    [data-testid="stExpander"] details{background:var(--buy-surface);border:0!important;border-radius:13px;box-shadow:0 2px 6px rgba(35,62,48,.025);overflow:hidden}
    [data-testid="stExpander"] summary{font-weight:510;border:0!important;padding:.8rem 1rem;transition:background-color 120ms ease}
    [data-testid="stExpander"] summary:hover{background:var(--buy-hover)}
    [data-testid="stExpander"] summary:focus-visible{outline:none;box-shadow:inset 0 0 0 2px rgba(33,107,83,.45)}
    [data-testid="stExpander"] details[open]>div{border-top:1px solid var(--buy-line)}
    [data-testid="stAlert"]>div{border:0;border-radius:13px;line-height:1.6}
    [data-testid="stAlert"]:has([data-testid="stAlertContentInfo"])>div{background:#eaf0ed;color:#3b5b4d}
    [data-testid="stDataFrame"],[data-testid="stCode"]{border-radius:12px;overflow:hidden}
    .stButton svg,.stLinkButton svg{vertical-align:-.125em}
    @media(max-width:800px){.block-container{padding:1.5rem 1rem 3rem}.buy-title{font-size:1.7rem}[class*="st-key-candidate_card_"]{padding:1rem}.stTabs [data-baseweb="tab"]{padding:.5rem .7rem}}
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
