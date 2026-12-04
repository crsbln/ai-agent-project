"""Approval inbox: every proposal, its decision controls and the audit log."""

import json

import pandas as pd
import streamlit as st

from ui.common import ACTION_STYLE, get_service, render_action, sidebar

service = get_service()
employee, _, _ = sidebar(service)

st.markdown("## :material/approval: Approvals")
st.caption(
    "Proposals drafted by the agent wait here until a person approves, edits or rejects them. "
    "Only the employee who asked can decide, and identity is checked again at that moment."
)

proposals = service.actions.all_proposals()
mine = [p for p in proposals if p.requested_by == employee.employee_id]
pending = [p for p in mine if p.status == "pending_approval"]

cols = st.columns(4)
cols[0].metric("Pending (you)", len(pending))
cols[1].metric("Executed", sum(p.status == "executed" for p in proposals))
cols[2].metric("Rejected", sum(p.status == "rejected" for p in proposals))
cols[3].metric("Failed", sum(p.status == "failed" for p in proposals))

if not mine:
    st.info(f"{employee.display_name} has no proposals yet. Ask the agent to create an issue.",
            icon=":material/inbox:")
for proposal in mine:
    render_action(service, proposal.proposal_id, employee, key=f"inbox_{proposal.proposal_id}")

st.markdown("### :material/history: Audit log")
log = service.actions.audit_log(100)
if log:
    st.dataframe(
        pd.DataFrame(log)[["at", "proposal_id", "event", "actor", "status", "payload_sha256", "detail"]],
        hide_index=True, use_container_width=True,
        column_config={"payload_sha256": st.column_config.TextColumn("payload hash", width="small")},
    )
else:
    st.caption("No events yet.")

st.markdown("### :material/outbox: Simulated outbox")
st.caption("What 'executed' means in this prototype: a local file, never a real GitHub write.")
if service.actions.outbox_path.exists():
    rows = [json.loads(line) for line in service.actions.outbox_path.read_text("utf-8").splitlines()]
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
else:
    st.caption("Empty.")
st.caption("Legend: " + " · ".join(f":{c}[{label}]" for c, label in ACTION_STYLE.values()))
