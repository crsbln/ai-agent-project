"""Streamlit entry point: ``uv run streamlit run app.py``.

All agent, retrieval and permission logic lives in ``src/company_assistant``;
these pages only call the shared application service.
"""

import streamlit as st

st.set_page_config(page_title="Northstar Release Desk", page_icon=":material/rocket_launch:",
                   layout="wide")

navigation = st.navigation(
    [
        st.Page("ui/chat_page.py", title="Assistant", icon=":material/forum:", default=True),
        st.Page("ui/approvals_page.py", title="Approvals", icon=":material/approval:"),
        st.Page("ui/evaluation_page.py", title="Evaluation", icon=":material/monitoring:"),
    ]
)
navigation.run()
