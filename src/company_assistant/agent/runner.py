"""One bounded LangChain agent (``create_agent``) and its answer contract.

Bounds: at most 6 model calls and 6 tool calls per question, a 30-second
provider timeout, no automatic retries (set in ``llm.py``) and short-term
memory limited to the last few user/assistant turns (text only: tool outputs
from earlier turns are not carried over).
"""

import os
import time
import uuid
from collections.abc import Sequence
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ToolCallLimitMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from company_assistant.agent.prompts import build_system_prompt
from company_assistant.agent.validation import validate_answer
from company_assistant.models import (
    Answer,
    Citation,
    EmployeeContext,
    RetrievalMode,
)
from company_assistant.tools import ALL_TOOLS, AgentContext, ToolRecorder, Toolkit

MAX_MODEL_CALLS = 6
MAX_TOOL_CALLS = 6
HISTORY_TURNS = 6
COMPANY_DATE = os.getenv("ASSISTANT_TODAY", "2026-08-25 (date of the company data snapshot)")


def history_messages(history: Sequence[dict[str, str]] | None) -> list[BaseMessage]:
    """Convert the last few text turns into chat messages."""

    messages: list[BaseMessage] = []
    for turn in list(history or [])[-HISTORY_TURNS:]:
        content = str(turn.get("content", ""))[:1500]
        if turn.get("role") == "user":
            messages.append(HumanMessage(content))
        elif turn.get("role") == "assistant":
            messages.append(AIMessage(content))
    return messages


def build_agent(model: BaseChatModel, employee: EmployeeContext):
    return create_agent(
        model,
        tools=ALL_TOOLS,
        system_prompt=build_system_prompt(employee, COMPANY_DATE),
        middleware=[
            ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS, exit_behavior="end"),
            ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS, exit_behavior="continue"),
        ],
        context_schema=AgentContext,
        name="northstar_assistant",
    )


def _final_text(messages: list[Any]) -> tuple[str, str | None]:
    """Return the last visible assistant text and its finish reason."""

    for message in reversed(messages):
        if isinstance(message, AIMessage) and not message.tool_calls:
            return message.text.strip(), message.response_metadata.get("finish_reason")
    return "", None


def run_agent(
    question: str,
    employee: EmployeeContext,
    mode: RetrievalMode,
    toolkit: Toolkit,
    model: BaseChatModel,
    history: Sequence[dict[str, str]] | None = None,
    model_name: str | None = None,
) -> Answer:
    """Answer one question with the agent, then validate evidence and status."""

    start = time.perf_counter()
    recorder = ToolRecorder()
    context = AgentContext(employee=employee, mode=mode, toolkit=toolkit, recorder=recorder)
    agent = build_agent(model, employee)
    messages = [*history_messages(history), HumanMessage(question[:2000])]
    result = agent.invoke({"messages": messages}, context=context)
    raw_text, finish_reason = _final_text(result["messages"])

    warnings: list[str] = []
    if not raw_text:
        validated_status = "error"
        text = (
            "The agent stopped before writing an answer (call budget reached or empty "
            "response). No unsupported answer is shown."
        )
        cited: list[str] = []
    else:
        if finish_reason and str(finish_reason).lower() != "stop":
            warnings.append(f"Model finished with '{finish_reason}': the answer may be incomplete.")
        validated = validate_answer(raw_text, recorder.seen_ids)
        validated_status = validated.status
        text = validated.text
        cited = validated.cited_ids
        for source_id in validated.removed_ids:
            warnings.append(f"Removed citation {source_id}: no tool returned it in this answer.")
        if not validated.status_line_found:
            warnings.append("The model omitted its status line; status was derived from citations.")

    # Deterministic trust signals, independent of what the model wrote.
    for source_id in sorted(recorder.flagged_ids):
        warnings.append(
            f"{source_id} contains instruction-like text. It was treated as untrusted data "
            "and not followed."
        )
    for source_id in sorted(recorder.archived_ids & set(cited)):
        warnings.append(f"{source_id} is archived (superseded). Do not use it for current decisions.")
    warnings.extend(f"Tool failure - {error}" for error in recorder.errors)
    if recorder.freshness and "UNAVAILABLE" in recorder.freshness:
        warnings.append("Live GitHub source unavailable: work items come from the local snapshot.")

    if recorder.proposal is not None and validated_status != "forbidden":
        validated_status = "answered"

    citations = []
    for source_id in cited:
        document = toolkit.open_source(employee, source_id)  # permission re-check
        if document is not None:
            citations.append(
                Citation(
                    source_id=source_id,
                    title=document.title,
                    source_type=document.source_type,
                    source_path=document.source_path,
                    occurred_at=document.occurred_at,
                    url=str(document.metadata.get("url")) if document.metadata.get("url") else None,
                )
            )
        elif source_id.startswith("DB-"):
            citations.append(
                Citation(
                    source_id=source_id,
                    title=f"Business database record {source_id[3:]}",
                    source_type="database",
                    source_path=str(toolkit.database_path.name),
                )
            )

    trace = [
        f"Identity: {employee.display_name} ({employee.role}); role filter applied before retrieval",
        f"Retrieval mode: {mode}",
        *[
            f"{call.tool}({', '.join(f'{k}={v!r}' for k, v in call.arguments.items())}) -> "
            f"{call.outcome}{': ' + ', '.join(call.source_ids) if call.source_ids else ''}"
            for call in recorder.calls
        ],
        f"Validated citations: {', '.join(cited) or 'none'}",
    ]
    return Answer(
        status=validated_status,
        text=text,
        retrieval_mode=mode,
        citations=citations,
        trace=trace,
        action_proposal=recorder.proposal,
        answer_id=uuid.uuid4().hex[:12],
        warnings=warnings,
        tool_calls=recorder.calls,
        used_agent=True,
        model=model_name,
        latency_ms=int((time.perf_counter() - start) * 1000),
        github_source=recorder.freshness,
    )
