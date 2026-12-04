"""The agent's narrow tools as plain, typed, directly testable functions.

Each method takes the employee explicitly. The LangChain wrappers in
``langchain_tools.py`` take the employee from the runtime context, so the model
can never choose or change whose permissions apply.

Boundaries:

- no write, shell, browsing, file or arbitrary SQL access;
- every record is permission-checked before it is returned;
- source text is wrapped and labelled as untrusted evidence;
- failures come back as a controlled result, never as invented data.
"""

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import shorten
from typing import Literal

from pydantic import BaseModel, Field

from company_assistant.actions import ActionError, ActionStore
from company_assistant.connectors.github_live import LiveGitHubResult
from company_assistant.database import get_support_case, list_project_status
from company_assistant.indexing import KnowledgeIndex
from company_assistant.models import (
    ActionProposal,
    CompanyDocument,
    EmployeeContext,
    RetrievalMode,
)
from company_assistant.retrieval import search
from company_assistant.security import (
    PROJECT_STATUS_ROLES,
    SUPPORT_CASE_ROLES,
    is_permitted,
    looks_like_injection,
)

CASE_ID = re.compile(r"^CASE-\d{1,6}$")
KNOWLEDGE_TYPES = ("slack", "email", "document")
WORK_ITEM_TYPES = ("github",)
EXCERPT_CHARS = 420
SEARCH_ERROR = "Search index unavailable. No results returned."
DRAFT_STORE_ERROR = "Could not save the draft: the action store is unavailable. Nothing was proposed."


class EvidenceItem(BaseModel):
    source_id: str
    source_type: str
    title: str
    date: str | None
    author: str | None
    status: str
    url: str | None = None
    excerpt: str
    instruction_like_text: bool = False


class SearchOutput(BaseModel):
    outcome: Literal["ok", "empty", "error"]
    mode: RetrievalMode
    items: list[EvidenceItem] = Field(default_factory=list)
    freshness: str | None = None
    message: str = ""


class LookupOutput(BaseModel):
    outcome: Literal["ok", "empty", "denied", "error", "invalid"]
    records: list[dict] = Field(default_factory=list)
    message: str = ""


class CompareOutput(BaseModel):
    outcome: Literal["ok", "empty"]
    timeline: list[EvidenceItem] = Field(default_factory=list)
    unavailable: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _status_of(document: CompanyDocument) -> str:
    if document.source_type == "github":
        return f"issue {document.metadata.get('state', 'unknown')}"
    return str(document.metadata.get("status", "current"))


def to_evidence(document: CompanyDocument, snippet: str | None = None) -> EvidenceItem:
    text = snippet or f"{document.title}\n{document.content}"
    return EvidenceItem(
        source_id=document.source_id,
        source_type=document.source_type,
        title=document.title,
        date=document.occurred_at.date().isoformat() if document.occurred_at else None,
        author=document.author,
        status=_status_of(document),
        url=str(document.metadata.get("url")) if document.metadata.get("url") else None,
        excerpt=shorten(" ".join(text.split()), width=EXCERPT_CHARS, placeholder="..."),
        instruction_like_text=looks_like_injection(document.content),
    )


@dataclass
class Toolkit:
    """Everything the tools may read, injected once by the service."""

    documents_by_id: dict[str, CompanyDocument]
    index: KnowledgeIndex
    database_path: Path
    actions: ActionStore
    live_github: LiveGitHubResult = field(
        default_factory=lambda: LiveGitHubResult(status="disabled")
    )

    # ---------------------------------------------------------------- search
    def search_company_knowledge(
        self, employee: EmployeeContext, query: str, mode: RetrievalMode, limit: int = 4
    ) -> SearchOutput:
        try:
            results = search(
                query, mode, self.index, self.documents_by_id, employee, limit, KNOWLEDGE_TYPES
            )
        except Exception:  # tool boundary: a broken index is a controlled state, not a crash
            return SearchOutput(outcome="error", mode=mode, message=SEARCH_ERROR)
        items = [to_evidence(result.document, result.snippet) for result in results]
        return SearchOutput(outcome="ok" if items else "empty", mode=mode, items=items)

    def search_work_items(
        self,
        employee: EmployeeContext,
        query: str,
        mode: RetrievalMode,
        state: Literal["open", "closed", "any"] = "any",
        limit: int = 5,
    ) -> SearchOutput:
        try:
            results = search(
                query, mode, self.index, self.documents_by_id, employee, limit * 2, WORK_ITEM_TYPES
            )
        except Exception:  # tool boundary: a broken index is a controlled state, not a crash
            return SearchOutput(outcome="error", mode=mode, message=SEARCH_ERROR,
                                freshness=self.work_item_freshness(employee))
        if state != "any":
            results = [r for r in results if r.document.metadata.get("state") == state]
        items = [to_evidence(result.document, result.snippet) for result in results[:limit]]
        return SearchOutput(
            outcome="ok" if items else "empty",
            mode=mode,
            items=items,
            freshness=self.work_item_freshness(employee),
        )

    def work_item_freshness(self, employee: EmployeeContext) -> str:
        local = "local Atlas tracker export (snapshot, last change 2026-08-24)"
        live = self.live_github
        if employee.role != "engineering":
            return f"{local}; the live repository is visible to Engineering only"
        if live.status in {"live", "live_cached"}:
            fetched = live.fetched_at.isoformat(timespec="minutes") if live.fetched_at else "?"
            return f"{local} + live repository {live.repository} fetched {fetched}"
        if live.status == "disabled":
            return f"{local}; no live repository configured"
        return f"{local}; LIVE SOURCE UNAVAILABLE ({live.error}), do not claim live freshness"

    # --------------------------------------------------------- structured data
    def get_support_case(self, employee: EmployeeContext, case_id: str) -> LookupOutput:
        if employee.role not in SUPPORT_CASE_ROLES:
            return LookupOutput(
                outcome="denied",
                message="Support cases are not available to this role.",
            )
        normalized = case_id.strip().upper()
        if not CASE_ID.match(normalized):
            return LookupOutput(
                outcome="invalid", message="Case IDs look like CASE-481. No lookup was made."
            )
        if not self.database_path.exists():
            return LookupOutput(
                outcome="error", message="Support database unavailable. No case data returned."
            )
        try:
            record = get_support_case(normalized, self.database_path)
        except sqlite3.Error:
            return LookupOutput(
                outcome="error", message="Support database unavailable. No case data returned."
            )
        if record is None:
            return LookupOutput(outcome="empty", message=f"No support case {normalized}.")
        return LookupOutput(outcome="ok", records=[record])

    def get_project_status(
        self, employee: EmployeeContext, project: str | None = None
    ) -> LookupOutput:
        if employee.role not in PROJECT_STATUS_ROLES:
            return LookupOutput(
                outcome="denied", message="Project records are not available to this role."
            )
        if project and len(project) > 60:
            return LookupOutput(outcome="invalid", message="Project name too long.")
        if not self.database_path.exists():
            return LookupOutput(
                outcome="error", message="Project database unavailable. No data returned."
            )
        try:
            records = list_project_status(project, self.database_path)
        except sqlite3.Error:
            return LookupOutput(
                outcome="error", message="Project database unavailable. No data returned."
            )
        if not records:
            return LookupOutput(outcome="empty", message="No matching project.")
        return LookupOutput(outcome="ok", records=records)

    # ------------------------------------------------------------- reconcile
    def compare_sources(
        self, employee: EmployeeContext, source_ids: list[str]
    ) -> CompareOutput:
        """Put permitted sources on one timeline so conflicts become visible.

        Unknown and forbidden IDs get the same answer ("unavailable"), so the
        tool cannot be used to probe whether a restricted record exists.
        """

        timeline: list[EvidenceItem] = []
        unavailable: list[str] = []
        for source_id in dict.fromkeys(source_ids[:8]):
            document = self.documents_by_id.get(source_id)
            if document is None or not is_permitted(document, employee):
                unavailable.append(source_id)
                continue
            timeline.append(to_evidence(document))
        timeline.sort(key=lambda item: item.date or "")
        notes = []
        for item in timeline:
            if item.status == "archived":
                notes.append(f"{item.source_id} is ARCHIVED and must not be used as current.")
            if re.search(r"obsolete|superseded|correct(ion)?\b", item.excerpt, re.IGNORECASE):
                notes.append(f"{item.source_id} says other information is obsolete or corrected.")
        if timeline:
            notes.append(f"Newest permitted source: {timeline[-1].source_id} ({timeline[-1].date}).")
        return CompareOutput(
            outcome="ok" if timeline else "empty",
            timeline=timeline,
            unavailable=unavailable,
            notes=notes,
        )

    # ---------------------------------------------------------------- action
    def propose_action(
        self,
        employee: EmployeeContext,
        title: str,
        body: str,
        labels: list[str],
        evidence_source_ids: list[str],
    ) -> ActionProposal | str:
        permitted = [
            source_id
            for source_id in evidence_source_ids
            if (doc := self.documents_by_id.get(source_id)) and is_permitted(doc, employee)
        ]
        try:
            return self.actions.propose(employee, title, body, labels, permitted)
        except ActionError as error:
            return str(error)
        except OSError:  # the draft could not be stored: say so, never pretend it exists
            return DRAFT_STORE_ERROR

    # ------------------------------------------------------------- citations
    def open_source(self, employee: EmployeeContext, source_id: str) -> CompanyDocument | None:
        """Resolve a citation with a fresh permission check (used by the UI/API)."""

        document = self.documents_by_id.get(source_id)
        if document is None or not is_permitted(document, employee):
            return None
        return document
