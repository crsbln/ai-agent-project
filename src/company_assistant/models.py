"""Shared application contracts."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

EmployeeRole = Literal[
    "customer_success",
    "engineering",
    "people_operations",
    "finance",
]
AnswerStatus = Literal[
    "evidence_found",
    "answered",
    "insufficient_evidence",
    "forbidden",
    "error",
]
RetrievalMode = Literal["lexical", "semantic", "hybrid"]
ActionStatus = Literal[
    "pending_approval",
    "approved",
    "rejected",
    "executed",
    "failed",
]
SourceType = Literal["slack", "email", "document", "github"]


class EmployeeContext(BaseModel):
    """Identity information propagated into retrieval and tools."""

    employee_id: str
    display_name: str
    role: EmployeeRole


class CompanyDocument(BaseModel):
    """Normalized record shared by all unstructured-source connectors."""

    source_id: str
    source_type: SourceType
    title: str
    content: str
    source_path: str
    allowed_roles: frozenset[EmployeeRole]
    confidentiality: Literal["internal", "restricted"] = "internal"
    author: str | None = None
    occurred_at: datetime | None = None
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class SearchResult(BaseModel):
    """Permission-approved search result returned by any retriever.

    ``snippet`` holds the best matching chunk for semantic and hybrid search, so
    the agent receives the relevant passage instead of the whole record.
    """

    document: CompanyDocument
    score: float
    snippet: str | None = None
    chunk_id: str | None = None


class Citation(BaseModel):
    """Stable reference to one retrieved company source."""

    source_id: str
    title: str
    source_type: str
    source_path: str
    occurred_at: datetime | None = None
    url: str | None = None


class ActionProposal(BaseModel):
    """Exact operation that remains inert until a separate approval step."""

    proposal_id: str
    action_type: str
    destination: str
    payload: dict[str, str | int | float | bool | None]
    requested_by: str
    status: ActionStatus = "pending_approval"
    expected_effect: str = ""
    evidence_source_ids: list[str] = Field(default_factory=list)
    payload_sha256: str = ""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    decided_by: str | None = None
    result: str | None = None


class ToolCallTrace(BaseModel):
    """One tool call made while answering, kept small enough to show in the UI."""

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    source_ids: list[str] = Field(default_factory=list)
    outcome: Literal["ok", "empty", "denied", "error", "blocked"] = "ok"
    detail: str = ""


class Answer(BaseModel):
    """Interface-independent answer contract."""

    status: AnswerStatus
    text: str
    retrieval_mode: RetrievalMode = "lexical"
    citations: list[Citation] = Field(default_factory=list)
    trace: list[str] = Field(default_factory=list)
    action_proposal: ActionProposal | None = None
    answer_id: str | None = None
    warnings: list[str] = Field(default_factory=list)
    tool_calls: list[ToolCallTrace] = Field(default_factory=list)
    used_agent: bool = False
    model: str | None = None
    latency_ms: int | None = None
    github_source: str | None = None
