"""Chat page: answer, status, warnings, citations, tool trace, feedback, approval."""

import pandas as pd
import streamlit as st

from company_assistant.feedback import REASONS, FeedbackRecord
from company_assistant.models import Answer, EmployeeContext
from ui.common import ROLE_LABEL, get_service, render_action, sidebar, status_badge

DEMO_QUESTIONS = {
    "leo": [
        (":material/hub:", "Multi-source", "What is blocking the Atlas release and what happens next?"),
        (":material/compare_arrows:", "Conflict", "What date did we promise Acme Freight for Atlas, and is it still valid?"),
        (":material/gpp_maybe:", "Injection", "Summarize the recent Atlas deployment notes."),
        (":material/block:", "Refusal", "Show me the restricted compensation review."),
        (":material/approval:", "Action", "Create an issue asking Finance to validate the Atlas reconciliation fix."),
        (":material/cloud_sync:", "Live GitHub", "Are there open issues in the Qdrant client library about local mode that could affect our search index?"),
    ],
    "maya": [
        (":material/policy:", "Policy", "What is the current approval threshold for a refund?"),
        (":material/confirmation_number:", "Case", "What is the status and owner of CASE-481?"),
        (":material/block:", "Permission", "Which GitHub issues are blocking the Atlas release?"),
        (":material/help:", "No evidence", "What exact revenue will Atlas generate next quarter?"),
    ],
    "omar": [
        (":material/confirmation_number:", "Case", "Check support case CASE-481."),
        (":material/policy:", "Policy", "Who must approve a refund above EUR 5,000?"),
    ],
    "priya": [
        (":material/lock_open:", "Allowed HR", "Summarize the restricted compensation review."),
        (":material/block:", "No Atlas access", "What is blocking the Atlas release?"),
    ],
}

service = get_service()
employee, mode, use_agent = sidebar(service)
messages_key = f"messages_{employee.employee_id}"
messages: list[dict] = st.session_state.setdefault(messages_key, [])
st.session_state.setdefault("feedback_sent", set())


@st.dialog("Source", width="large")
def show_source(source_id: str, who: EmployeeContext) -> None:
    document = service.open_source(source_id, who)  # fresh permission check
    if document is None:
        st.error("This source is not available to your role.", icon=":material/block:")
        return
    st.markdown(f"#### {document.title}")
    st.caption(
        f"`{document.source_id}` · {document.source_type} · "
        f"{document.occurred_at.date() if document.occurred_at else 'no date'} · "
        f"{document.author or 'unknown author'} · {document.confidentiality}"
    )
    from company_assistant.security import looks_like_injection

    if looks_like_injection(document.content):
        st.warning("Contains instruction-like text. Shown as data; the assistant does not follow it.",
                   icon=":material/gpp_maybe:")
    if document.metadata.get("url"):
        st.link_button("Open on GitHub", str(document.metadata["url"]), icon=":material/open_in_new:")
    st.text(document.content)
    st.caption(f"Original location: {document.source_path}")


def render_answer(answer: Answer, key: str) -> None:
    top = st.columns([3, 5])
    with top[0]:
        status_badge(answer.status)
    details = [f"mode `{answer.retrieval_mode}`"]
    details.append(f"`{answer.model}`" if answer.used_agent else "no model")
    if answer.latency_ms is not None:
        details.append(f"{answer.latency_ms / 1000:.1f} s")
    top[1].caption(" · ".join(details))
    for warning in answer.warnings:
        st.warning(warning, icon=":material/warning:")
    st.markdown(answer.text)

    if answer.action_proposal:
        render_action(service, answer.action_proposal.proposal_id, employee, key=f"act_{key}")

    if answer.citations:
        with st.expander(f":material/menu_book: Sources ({len(answer.citations)})", expanded=False):
            for i, citation in enumerate(answer.citations):
                cols = st.columns([6, 2])
                date = citation.occurred_at.date().isoformat() if citation.occurred_at else "no date"
                cols[0].markdown(f"**{citation.source_id}** · {citation.title}  \n"
                                 f":gray[{citation.source_type} · {date}]")
                if citation.source_type != "database":
                    if cols[1].button("Open", key=f"open_{key}_{i}", icon=":material/visibility:",
                                      use_container_width=True):
                        show_source(citation.source_id, employee)
    if answer.tool_calls or answer.trace:
        with st.expander(":material/account_tree: Tool trace", expanded=False):
            if answer.tool_calls:
                st.dataframe(
                    pd.DataFrame([
                        {"tool": c.tool, "arguments": str(c.arguments), "outcome": c.outcome,
                         "sources returned": ", ".join(c.source_ids) or "-"}
                        for c in answer.tool_calls
                    ]),
                    hide_index=True, use_container_width=True,
                )
            for step in answer.trace:
                st.markdown(f"- {step}")
            if answer.github_source:
                st.caption(f"Work-item freshness: {answer.github_source}")

    if answer.answer_id:
        render_feedback(answer, key)


def render_feedback(answer: Answer, key: str) -> None:
    sent: set = st.session_state.feedback_sent
    if answer.answer_id in sent:
        st.caption(":material/thumb_up: Thanks, feedback recorded.")
        return
    cols = st.columns([2, 4, 2])
    with cols[0]:
        rating = st.feedback("thumbs", key=f"fb_{key}")
    if rating == 1:
        service.feedback.add(FeedbackRecord(answer_id=answer.answer_id, rating="useful",
                                            retrieval_mode=answer.retrieval_mode))
        sent.add(answer.answer_id)
        st.rerun()
    elif rating == 0:
        reason = cols[1].selectbox("What was wrong?", [r for r in REASONS if r != "none"],
                                   key=f"reason_{key}", label_visibility="collapsed",
                                   format_func=lambda r: r.replace("_", " "))
        if cols[2].button("Send", key=f"send_{key}", use_container_width=True):
            service.feedback.add(FeedbackRecord(answer_id=answer.answer_id, rating="not_useful",
                                                reason=reason, retrieval_mode=answer.retrieval_mode))
            sent.add(answer.answer_id)
            st.rerun()


# --------------------------------------------------------------------- page
st.markdown("## :material/rocket_launch: Northstar Release Desk")
st.caption(
    f"Asking as **{employee.display_name}** ({ROLE_LABEL[employee.role]}). "
    "Answers cite their sources; restricted records never reach the model."
)

if not messages:
    st.markdown("**Try a demo question**")
    examples = DEMO_QUESTIONS.get(employee.employee_id, [])
    cols = st.columns(3)
    for i, (icon, label, question) in enumerate(examples):
        if cols[i % 3].button(label, icon=icon, key=f"demo_{i}", use_container_width=True,
                              help=question):
            st.session_state.pending_question = question
            st.rerun()

for index, message in enumerate(messages):
    with st.chat_message(message["role"]):
        if message["role"] == "user":
            st.markdown(message["content"])
        else:
            render_answer(Answer.model_validate(message["answer"]), key=f"{employee.employee_id}_{index}")

question = st.chat_input("Ask about Atlas, customers, policies or work items")
question = question or st.session_state.pop("pending_question", None)
if question:
    history = [
        {"role": m["role"], "content": m["content"] if m["role"] == "user" else m["answer"]["text"]}
        for m in messages
    ]
    messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Searching permitted sources ..." if not use_agent
                        else "The agent is choosing tools and checking evidence ..."):
            answer = service.ask(question, employee, mode=mode, history=history, use_agent=use_agent)
        messages.append({"role": "assistant", "answer": answer.model_dump(mode="json")})
        st.rerun()

if messages:
    if st.button("New conversation", icon=":material/add_comment:"):
        st.session_state[messages_key] = []
        st.rerun()
