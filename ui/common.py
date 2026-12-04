"""Shared Streamlit pieces: the cached service, the sidebar and small renderers."""

from datetime import UTC, datetime

import streamlit as st

from company_assistant.models import ActionProposal, EmployeeContext
from company_assistant.service import EMPLOYEES, AssistantService, model_status

STATUS_STYLE = {
    "answered": ("green", ":material/check_circle:", "Answered"),
    "evidence_found": ("blue", ":material/description:", "Evidence only"),
    "insufficient_evidence": ("orange", ":material/help:", "Not enough evidence"),
    "forbidden": ("red", ":material/block:", "Refused: not permitted"),
    "error": ("red", ":material/error:", "Error (controlled)"),
}
ACTION_STYLE = {
    "pending_approval": ("orange", "Pending approval"),
    "approved": ("blue", "Approved"),
    "executed": ("green", "Executed (simulated)"),
    "rejected": ("gray", "Rejected"),
    "failed": ("red", "Failed"),
}
ROLE_LABEL = {
    "engineering": "Engineering",
    "customer_success": "Customer Success",
    "finance": "Finance",
    "people_operations": "People Operations",
}


@st.cache_resource(show_spinner="Loading sources, live GitHub and the search index ...")
def get_service() -> AssistantService:
    return AssistantService()


def _ago(iso: str | None) -> str:
    if not iso:
        return "never"
    then = datetime.fromisoformat(iso)
    minutes = int((datetime.now(UTC) - then).total_seconds() // 60)
    return "just now" if minutes < 1 else f"{minutes} min ago" if minutes < 120 else then.strftime("%d %b %H:%M")


def current_employee() -> EmployeeContext:
    return EMPLOYEES[st.session_state.get("employee_id", "leo")]


def sidebar(service: AssistantService) -> tuple[EmployeeContext, str, bool]:
    """Identity, retrieval mode, agent switch and the visible system status."""

    with st.sidebar:
        st.markdown("### :material/badge: Who is asking?")
        st.session_state.setdefault("employee_id", "leo")  # primary profile
        st.selectbox(
            "Fictional employee",
            options=list(EMPLOYEES),
            key="employee_id",
            format_func=lambda k: f"{EMPLOYEES[k].display_name} · {ROLE_LABEL[EMPLOYEES[k].role]}",
            label_visibility="collapsed",
        )
        employee = current_employee()
        st.caption("Demo selector, not real login. The role filter runs before any search.")

        st.markdown("### :material/tune: Answer settings")
        mode = st.segmented_control(
            "Retrieval mode",
            options=["lexical", "semantic", "hybrid"],
            default=service.settings.default_mode,
            key="retrieval_mode",
        ) or service.settings.default_mode
        model = model_status()
        use_agent = st.toggle(
            "Agent (LLM with tools)",
            value=model["configured"],
            disabled=not model["configured"],
            key="use_agent",
            help="Off = retrieval only, no language model (the baseline behaviour).",
        )
        if not model["configured"]:
            st.caption(f":orange[No API key for {model['provider']}: retrieval-only mode.]")

        st.markdown("### :material/monitor_heart: System status")
        status = service.status()
        index = status["index"]
        live = status["github_live"]
        with st.container(border=True):
            st.markdown(
                f":material/smart_toy: **Model** `{model['provider']}:{model['model']}` "
                + (":green[ready]" if model["configured"] else ":orange[no key]")
            )
            st.markdown(
                f":material/database: **Index** {index['indexed_sources']} sources · "
                f"{index['indexed_chunks']} chunks · synced {_ago(index['last_indexed_at'])}"
            )
            colour = "green" if live["status"] in {"live", "live_cached"} else "orange"
            st.markdown(f":material/hub: **GitHub** :{colour}[{live['label']}]")
            sources = ", ".join(f"{v} {k}" for k, v in status["sources"].items())
            st.caption(f"Records: {sources}")
        left, right = st.columns(2)
        if left.button(":material/sync: Sync", use_container_width=True,
                       help="Reload every source and update the index (upsert + delete)."):
            report = service.refresh_sources(force_live=True)
            st.toast(
                f"Synced: +{len(report.added)} new, {len(report.updated)} changed, "
                f"-{len(report.removed)} removed, {report.unchanged} unchanged"
            )
        if right.button(":material/restart_alt: Rebuild", use_container_width=True,
                        help="Drop the index and rebuild it from scratch (recovery path)."):
            report = service.refresh_sources(full_rebuild=True)
            st.toast(f"Rebuilt index: {len(report.added)} sources in {report.duration_ms} ms")
    return employee, mode, use_agent


def status_badge(status: str) -> None:
    colour, icon, label = STATUS_STYLE.get(status, ("gray", ":material/info:", status))
    st.badge(label, icon=icon, color=colour)


def render_action(service: AssistantService, proposal_id: str, employee: EmployeeContext, key: str) -> None:
    """The approval card: exact destination and payload, decided by a separate click."""

    proposal: ActionProposal | None = service.actions.get(proposal_id)
    if proposal is None:
        return
    colour, label = ACTION_STYLE[proposal.status]
    with st.container(border=True):
        st.markdown(f"#### :material/approval: Proposed action · :{colour}-badge[{label}]")
        st.caption(
            "The agent can only draft this. Nothing happens until you approve it here, "
            "and you approve exactly what you see."
        )
        st.markdown(
            f"**Operation:** `{proposal.action_type}`  \n"
            f"**Destination:** `{proposal.destination}`  \n"
            f"**Expected effect:** {proposal.expected_effect}"
        )
        st.markdown(f"**Title:** {proposal.payload.get('title')}")
        st.markdown(f"**Labels:** `{proposal.payload.get('labels') or 'none'}`")
        st.text_area("Body", str(proposal.payload.get("body", "")), disabled=True,
                     key=f"{key}_body_{proposal.payload_sha256[:8]}", height=110)
        st.caption(
            f"Evidence: {', '.join(proposal.evidence_source_ids) or 'none'} · "
            f"payload SHA-256 `{proposal.payload_sha256[:16]}…` · requested by {proposal.requested_by}"
        )
        if proposal.status != "pending_approval":
            st.info(proposal.result or label, icon=":material/info:")
            return
        approve, reject, edit = st.columns(3)
        if approve.button(":material/check: Approve", key=f"{key}_approve", type="primary",
                          use_container_width=True):
            _decide(service.actions.approve, proposal.proposal_id, employee, proposal.payload_sha256)
        if reject.button(":material/close: Reject", key=f"{key}_reject", use_container_width=True):
            _decide(service.actions.reject, proposal.proposal_id, employee, "Rejected in the UI")
        with edit.popover(":material/edit: Edit", use_container_width=True):
            with st.form(f"{key}_edit_form"):
                title = st.text_input("Title", str(proposal.payload.get("title", "")))
                body = st.text_area("Body", str(proposal.payload.get("body", "")))
                labels = st.text_input("Labels", str(proposal.payload.get("labels", "")))
                if st.form_submit_button("Save changes (stays pending)"):
                    _decide(service.actions.edit, proposal.proposal_id, employee,
                            {"title": title, "body": body, "labels": labels})


def _decide(fn, *args) -> None:
    from company_assistant.actions import ActionError

    try:
        result = fn(*args)
        st.toast(f"{result.proposal_id}: {ACTION_STYLE[result.status][1]}")
    except ActionError as error:
        st.toast(f"Refused: {error}", icon=":material/block:")
    st.rerun()
