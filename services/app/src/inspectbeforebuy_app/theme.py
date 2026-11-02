import os

import streamlit as st


def apply_theme():
    if os.getenv('IBB_GOALS_UI') == '1':
        from .goal_design import apply_theme as goal_theme
        goal_theme()
        return
    st.markdown('''<style>
      .block-container{max-width:1120px;padding:1.8rem 2rem 3rem}
      [data-testid="stAppViewContainer"]{background:light-dark(#f7f8fa,#10171d)}
      [data-testid="stHeader"]{background:transparent}
      [data-testid="stSidebar"]{display:none}
      [data-testid="stToolbar"]{display:none}
      [data-testid="stVerticalBlockBorderWrapper"]>div{border-radius:12px}
      .st-key-purchase_recommendation,.st-key-purchase_action{background:light-dark(#fff,#1a222a);border-radius:12px}
      h1{font-size:1.75rem!important;font-weight:600!important;letter-spacing:-.04em}
      h2{font-size:1.4rem!important;font-weight:600!important;letter-spacing:-.025em}
      h3{font-size:1.05rem!important;font-weight:600!important}
      button[kind="primary"],button[kind="primaryFormSubmit"]{background:#176c63;border-color:#176c63;color:white;border-radius:8px}
      button[kind="secondary"]{border-radius:8px}
      [data-testid="stMetricValue"]{font-size:1.65rem}
      .st-key-app_navigation{padding-bottom:12px;border-bottom:1px solid light-dark(#e5eaf0,#303c47);margin-bottom:18px}
      [data-testid="stCode"]{border-radius:8px}
      @media(max-width:700px){.block-container{padding:1rem}.st-key-app_navigation button{font-size:12px}}
    </style>''', unsafe_allow_html=True)
