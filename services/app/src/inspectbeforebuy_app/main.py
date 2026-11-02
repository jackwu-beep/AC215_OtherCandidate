"""Streamlit router. Pages reconstruct durable resources from API identifiers."""
import sys
from pathlib import Path
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from inspectbeforebuy_app.ui import shell, PAGES

st.set_page_config(page_title='InspectBeforeBuy', layout='wide')
page = st.navigation([st.Page(path, title=title, url_path=slug, default=slug==next(iter(PAGES)))
                      for slug, (path, title) in PAGES.items()], position='hidden')
shell(page.url_path or 'listings')
page.run()
