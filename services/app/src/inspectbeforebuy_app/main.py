"""Streamlit infrastructure skeleton; evidence workflow follows in MS2."""

import os

import httpx
import streamlit as st

st.set_page_config(page_title="InspectBeforeBuy", layout="wide")
st.title("InspectBeforeBuy")
st.caption("Milestone 2 · Infrastructure setup")
st.info("The service skeleton is ready. Listing analysis will be added in the next steps.")
if st.button("Check API connection"):
    try:
        url = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
        with httpx.Client(timeout=5.0) as client:
            response = client.get(url + "/health")
            response.raise_for_status()
        st.json(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        st.error(f"API connection failed: {exc}")
