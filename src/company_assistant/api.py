"""FastAPI boundary for the internal assistant application layer.

Answers and actions have separate contracts: ``/ask`` can at most return a
pending proposal; only ``/actions/{id}/approve`` (a separate request carrying
the payload hash the employee saw) can execute it.
"""

from typing import Literal

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from company_assistant.actions import ActionError
from company_assistant.feedback import FeedbackRecord, Reason
from company_assistant.models import (
    ActionProposal,
    Answer,
    EmployeeContext,
    EmployeeRole,
    RetrievalMode,
)
from company_assistant.service import EMPLOYEES, get_service

app = FastAPI(title="Northstar Internal Assistant", version="1.0.0")

__all__ = ["EMPLOYEES", "app"]


def _employee(employee_id: str) -> EmployeeContext:
    employee = EMPLOYEES.get(employee_id)
    if employee is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unknown employee profile.")
    return employee


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    employee_id: str
    conversation_id: str | None = None
    retrieval_mode: RetrievalMode | None = None
    use_agent: bool = True
    history: list[Turn] = Field(default_factory=list, max_length=12)


class HealthResponse(BaseModel):
    status: str
    employee_roles: list[EmployeeRole]


class ApproveRequest(BaseModel):
    employee_id: str
    payload_sha256: str = Field(min_length=64, max_length=64)


class RejectRequest(BaseModel):
    employee_id: str
    reason: str = Field(default="", max_length=200)


class EditRequest(BaseModel):
    employee_id: str
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(default="", max_length=4000)
    labels: str = Field(default="", max_length=200)


class FeedbackRequest(BaseModel):
    answer_id: str = Field(min_length=4, max_length=40)
    rating: Literal["useful", "not_useful"]
    reason: Reason = "none"
    retrieval_mode: RetrievalMode


@app.get("/health")
def health() -> HealthResponse:
    """Return a small readiness response without calling a model or loading the index."""

    return HealthResponse(
        status="ok",
        employee_roles=["customer_success", "engineering", "people_operations", "finance"],
    )


@app.get("/status")
def system_status() -> dict:
    """Index freshness, live GitHub state and model configuration (no secrets)."""

    return get_service().status()


@app.post("/ask", response_model=Answer)
def ask(request: AskRequest) -> Answer:
    """Answer one question for one known fictional employee."""

    employee = _employee(request.employee_id)
    return get_service().ask(
        request.question,
        employee,
        mode=request.retrieval_mode,
        history=[turn.model_dump() for turn in request.history],
        use_agent=request.use_agent,
    )


@app.get("/sources/{source_id}")
def open_source(source_id: str, employee_id: str) -> dict:
    """Resolve a citation. Unknown and forbidden IDs give the same 404."""

    document = get_service().open_source(source_id, _employee(employee_id))
    if document is None:
        raise HTTPException(status_code=404, detail="Source not available for this employee.")
    return document.model_dump(mode="json", exclude={"allowed_roles"})


@app.post("/index/sync")
def sync_index(employee_id: str, full_rebuild: bool = False, refresh_live: bool = False) -> dict:
    _employee(employee_id)
    report = get_service().refresh_sources(force_live=refresh_live, full_rebuild=full_rebuild)
    return report.model_dump(mode="json")


@app.get("/actions/{proposal_id}", response_model=ActionProposal)
def get_action(proposal_id: str, employee_id: str) -> ActionProposal:
    proposal = get_service().actions.get(proposal_id)
    if proposal is None or proposal.requested_by != _employee(employee_id).employee_id:
        raise HTTPException(status_code=404, detail="Unknown proposal.")
    return proposal


def _decide(fn, *args) -> ActionProposal:
    try:
        return fn(*args)
    except ActionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/actions/{proposal_id}/approve", response_model=ActionProposal)
def approve_action(proposal_id: str, request: ApproveRequest) -> ActionProposal:
    """Separate human step: approve exactly the payload with this hash."""

    return _decide(
        get_service().actions.approve, proposal_id, _employee(request.employee_id),
        request.payload_sha256,
    )


@app.post("/actions/{proposal_id}/reject", response_model=ActionProposal)
def reject_action(proposal_id: str, request: RejectRequest) -> ActionProposal:
    return _decide(
        get_service().actions.reject, proposal_id, _employee(request.employee_id), request.reason
    )


@app.post("/actions/{proposal_id}/edit", response_model=ActionProposal)
def edit_action(proposal_id: str, request: EditRequest) -> ActionProposal:
    return _decide(
        get_service().actions.edit,
        proposal_id,
        _employee(request.employee_id),
        {"title": request.title, "body": request.body, "labels": request.labels},
    )


@app.post("/feedback")
def feedback(request: FeedbackRequest) -> dict:
    record = get_service().feedback.add(FeedbackRecord(**request.model_dump()))
    return record.model_dump(mode="json")


@app.get("/feedback/summary")
def feedback_summary() -> dict:
    return get_service().feedback.summary()
