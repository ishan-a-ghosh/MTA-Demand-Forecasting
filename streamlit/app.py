"""Streamlit entry point. Keep the final boundary outside data and UI imports."""

from pathlib import Path

from resilience import Context, boundary

import streamlit as st


def main():
    from presentation import arrival, stylesheet

    mark = Path(__file__).parent / "assets" / "pulse.svg"
    st.set_page_config(
        page_title="Subway Pulse | NYC", page_icon=str(mark) if mark.is_file() else None, layout="wide"
    )
    initial_mode = st.context.theme.type or "light"
    st.html(stylesheet(initial_mode))
    # Keep the same slot on reruns. Deliver the scene before loading pandas.
    boot = st.empty()
    if "_arrival_sent" not in st.session_state:
        boot.html(arrival(), unsafe_allow_javascript=True)
        st.session_state["_arrival_sent"] = True

    from dashboard import render

    render(initial_mode)


st.set_option("client.showErrorDetails", "none")
with boundary("app", lambda: st.session_state.get("_diagnostics", Context())) as application:
    main()
if application.issue:
    with st.container(key="interruption"):
        st.html(f'<div role="alert" class="service-note block">{application.issue.message}</div>')
        st.button("Try again", key="retry_app")
