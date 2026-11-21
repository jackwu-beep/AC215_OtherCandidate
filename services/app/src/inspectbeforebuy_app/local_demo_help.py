from pathlib import Path

import streamlit as st


def render():
    with st.expander('Try the local demo'):
        st.markdown('''1. Enter **iPhone 13 at most USD 200 before tax** below, then select
**Review new purchase** and **Apply confirmed instruction**.
2. Open **Meets conditions**, select **Review investigation**, then expand
**Questions and evidence** → **Inspect a phone screen photo**.
3. Download a sample photo below, upload it under **Photo of the offered unit**,
and select **Check screen photo** to run the local model.
4. Open **Reference guidance** on the purchase board to read the retrieved sources.
Saved purchases and uploaded photos remain available after restarting the app.''')
        assets = Path(__file__).resolve().parent / 'demo_assets'
        for label, name in [('Download cracked-screen sample', 'screen_cracked.jpg'),
                ('Download intact-screen sample', 'screen_intact.jpeg')]:
            st.download_button(label, (assets / name).read_bytes(), file_name=name,
                mime='image/jpeg', key='local_demo_' + name, on_click='ignore')
        st.caption('These are sample photos for trying the image checker. A screen finding alone '
            'does not establish the condition of a real item. Listings and planning responses are fixed '
            'demo data; photo analysis and reference retrieval use the running local services.')
