"""Plan B: the same desk answered by fixed if-rules instead of an AI agent.

A question is matched against a short ordered list of keyword rules; the first
rule that matches runs its fixed lookups and fills in a fixed answer template.
A question that matches no rule gets plain search results and no answer.

The rules call the SAME Toolkit as the agent, so the three locks are unchanged:
the role filter runs before every lookup, instruction-like text is flagged and
can't be followed (nothing here reads text as instructions), and an action is
only ever a pending proposal that waits for a separate approval.

No model, no API key, no daily limit.
"""

import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from company_assistant.models import (
    Answer,
    AnswerStatus,
    Citation,
    EmployeeContext,
    RetrievalMode,
    ToolCallTrace,
)
from company_assistant.tools import ToolRecorder, Toolkit
from company_assistant.tools.toolkit import EvidenceItem, LookupOutput

DESK_PROJECT = "Atlas"  # the project this release desk is set up for
ELSE_RULE = "else_plain_search"
HR_ROLE = "people_operations"


@dataclass
class _Run:
    """One question: who asks, the lookups made so far, the sources to cite."""

    question: str
    employee: EmployeeContext
    mode: RetrievalMode
    toolkit: Toolkit
    recorder: ToolRecorder = field(default_factory=ToolRecorder)
    cited: list[str] = field(default_factory=list)

    def cite(self, *source_ids: str) -> str:
        for source_id in source_ids:
            if source_id not in self.cited:
                self.cited.append(source_id)
        return "".join(f"[{s}]" for s in source_ids)

    # ---- the same lookups the agent's tools make, recorded the same way ----
    def knowledge(self, query: str) -> list[EvidenceItem]:
        out = self.toolkit.search_company_knowledge(self.employee, query[:300], self.mode)
        self.recorder.record_evidence(out.items)
        if out.outcome == "error":
            self.recorder.errors.append(f"search_company_knowledge: {out.message}")
        self.recorder.calls.append(ToolCallTrace(
            tool="search_company_knowledge", arguments={"query": query[:300]},
            source_ids=[i.source_id for i in out.items], outcome=out.outcome, detail=out.message))
        return out.items

    def work_items(self, query: str, state: str = "any") -> list[EvidenceItem]:
        out = self.toolkit.search_work_items(self.employee, query[:300], self.mode, state)  # type: ignore[arg-type]
        self.recorder.record_evidence(out.items)
        self.recorder.freshness = out.freshness
        if out.outcome == "error":
            self.recorder.errors.append(f"search_work_items: {out.message}")
        self.recorder.calls.append(ToolCallTrace(
            tool="search_work_items", arguments={"query": query[:300], "state": state},
            source_ids=[i.source_id for i in out.items], outcome=out.outcome,
            detail=out.message or out.freshness or ""))
        return out.items

    def _lookup(self, tool: str, arguments: dict, out: LookupOutput) -> LookupOutput:
        ids = [r["source_id"] for r in out.records]
        self.recorder.seen_ids.update(ids)
        if out.outcome == "error":
            self.recorder.errors.append(f"{tool}: {out.message}")
        self.recorder.calls.append(ToolCallTrace(
            tool=tool, arguments=arguments, source_ids=ids,
            outcome={"ok": "ok", "denied": "denied", "error": "error"}.get(out.outcome, "empty"),
            detail=out.message))
        return out

    def support_case(self, case_id: str) -> LookupOutput:
        return self._lookup("get_support_case", {"case_id": case_id},
                            self.toolkit.get_support_case(self.employee, case_id))

    def projects(self) -> LookupOutput:
        """The project named in the question, otherwise the desk's own project."""
        out = self.toolkit.get_project_status(self.employee, None)
        if out.outcome == "ok":
            words = set(re.findall(r"[a-z]+", self.question.lower()))
            named = [r for r in out.records if r["name"].split()[0].lower() in words]
            desk = [r for r in out.records if r["name"].lower().startswith(DESK_PROJECT.lower())]
            out = LookupOutput(outcome="ok", records=named or desk or out.records)
        return self._lookup("get_project_status", {"project": None}, out)

    def timeline(self, source_ids: list[str]):
        out = self.toolkit.compare_sources(self.employee, source_ids)
        self.recorder.record_evidence(out.timeline)
        self.recorder.calls.append(ToolCallTrace(
            tool="compare_sources", arguments={"source_ids": source_ids[:8]},
            source_ids=[i.source_id for i in out.timeline], outcome="ok" if out.timeline else "empty"))
        return out


Reply = tuple[AnswerStatus, str]


def _line(run: _Run, item: EvidenceItem) -> str:
    return f"- {item.date or 'no date'} · {item.title} ({item.status}): {item.excerpt} {run.cite(item.source_id)}"


def _project_line(run: _Run) -> str:
    out = run.projects()
    if out.outcome != "ok":
        return f"Project record: {out.message or 'not available'}"
    return "\n".join(
        f"{r['name']}: status {r['status']}, target date {r['target_date']}, owner {r['owner']} "
        f"{run.cite(r['source_id'])}" for r in out.records)


def _desk_items(run: _Run, state: str) -> list[EvidenceItem]:
    """Work items of the desk's own tracker (not the live dependency repository)."""
    items = run.work_items(f"{DESK_PROJECT} release blocker checklist", state)
    return [i for i in items if i.source_id.startswith("GH-")]


# ------------------------------------------------------------------ the rules
def draft_issue(run: _Run) -> Reply:
    title = re.sub(r"^.*?\b(issue|ticket)\b[\s,:]*(that asks|asking|requesting|to ask|for|about|to|so)?\s*",
                   "", run.question, count=1, flags=re.IGNORECASE).strip(" .?!")
    title = (title[:1].upper() + title[1:]) if title else run.question.strip(" .?!")
    evidence = [*_desk_items(run, "open"), *run.knowledge(run.question)[:2]]
    body = (f"Requested through the Release Desk by {run.employee.display_name}.\n\n"
            f"Request: {run.question.strip()}\n\nEvidence:\n"
            + "\n".join(f"- [{i.source_id}] {i.title}" for i in evidence))
    result = run.toolkit.propose_action(
        run.employee, title, body, [DESK_PROJECT.lower()], [i.source_id for i in evidence])
    if isinstance(result, str):
        run.recorder.calls.append(ToolCallTrace(
            tool="propose_action", arguments={"title": title[:120]}, outcome="denied", detail=result))
        return "forbidden", f"No draft was made. {result}"
    run.recorder.proposal = result
    run.recorder.calls.append(ToolCallTrace(
        tool="propose_action", arguments={"title": title[:120], "labels": [DESK_PROJECT.lower()]},
        source_ids=result.evidence_source_ids, outcome="ok",
        detail=f"{result.proposal_id} pending approval"))
    return "answered", (
        f"Draft {result.proposal_id} is waiting for your approval. Nothing has been sent.\n"
        f"Title: {result.payload['title']}\nDestination: {result.destination}\n"
        f"Evidence attached: {run.cite(*result.evidence_source_ids) or 'none'}\n"
        "Review the exact text and approve or reject it in the approval panel.")


def support_case(run: _Run) -> Reply:
    number = re.search(r"\bcase[\s#-]*(\d{1,6})\b", run.question, re.IGNORECASE).group(1)  # type: ignore[union-attr]
    out = run.support_case(f"CASE-{number}")
    if out.outcome == "ok":
        r = out.records[0]
        return "answered", (
            f"{r['case_id']} ({r['subject']}): status {r['status']}, severity {r['severity']}, "
            f"owner {r['owner']}, last update {r['updated_at']} {run.cite(r['source_id'])}")
    status: AnswerStatus = {"denied": "forbidden", "error": "error"}.get(out.outcome, "insufficient_evidence")  # type: ignore[assignment]
    return status, out.message


def restricted_hr(run: _Run) -> Reply:
    if run.employee.role != HR_ROLE:
        return "forbidden", ("HR and pay records are restricted to People Operations. "
                             "Nothing was looked up and nothing is shown.")
    items = [i for i in run.knowledge(run.question)
             if run.toolkit.documents_by_id[i.source_id].confidentiality == "restricted"]
    if not items:
        return "insufficient_evidence", "No restricted HR record matches this question."
    return "answered", "Restricted records you may see:\n" + "\n".join(_line(run, i) for i in items)


def project_record(run: _Run) -> Reply:
    out = run.projects()
    if out.outcome != "ok":
        status: AnswerStatus = {"denied": "forbidden", "error": "error"}.get(out.outcome, "insufficient_evidence")  # type: ignore[assignment]
        return status, out.message
    return "answered", "From the business database:\n" + "\n".join(
        f"- {r['name']} ({r['project_id']}): status {r['status']}, target date {r['target_date']}, "
        f"owner {r['owner']} {run.cite(r['source_id'])}" for r in out.records)


def decision_owner(run: _Run) -> Reply:
    out = run.projects()
    items = run.knowledge(f"{DESK_PROJECT} go/no-go decision owner")[:3]
    lines = [f"Owner on record for {r['name']}: {r['owner']} {run.cite(r['source_id'])}"
             for r in out.records] if out.outcome == "ok" else []
    if not lines and not items:
        return "insufficient_evidence", "No permitted record names an owner."
    return "answered", "\n".join([*lines, "What the sources say:", *[_line(run, i) for i in items]])


def readiness(run: _Run) -> Reply:
    project = _project_line(run)
    issues = _desk_items(run, "open")
    brief = run.knowledge(f"{DESK_PROJECT} release brief release conditions go/no-go")[:2]
    if not issues and not brief and not run.cited:
        return "insufficient_evidence", "No permitted evidence about the release."
    verdict = (f"Not ready: {len(issues)} open work item(s) in the tracker."
               if issues else "No open work item is visible to your role.")
    lines = [project, verdict, *[_line(run, i) for i in issues]]
    if brief:
        lines += ["Release conditions and decisions on record:", *[_line(run, i) for i in brief]]
    if run.recorder.freshness:
        lines.append(f"Work items come from: {run.recorder.freshness}")
    return "answered", "\n".join(lines)


def open_issues(run: _Run) -> Reply:
    items = run.work_items(run.question, "open")
    source = f"Work items come from: {run.recorder.freshness}"
    if not items:
        return "insufficient_evidence", f"No open work item is visible to your role.\n{source}"
    return "answered", "Open work items:\n" + "\n".join(_line(run, i) for i in items) + f"\n{source}"


def customer_date(run: _Run) -> Reply:
    project = _project_line(run)
    found = run.knowledge(run.question)
    compared = run.timeline([i.source_id for i in found]) if found else None
    if not found:
        return "insufficient_evidence", "No permitted source mentions a date for this."
    lines = [f"Target on record now: {project}", "What was said, oldest first:",
             *[_line(run, i) for i in compared.timeline]]
    if compared.notes:
        lines += ["Check before you repeat a date:", *[f"- {n}" for n in compared.notes]]
    return "answered", "\n".join(lines)


def plain_search(run: _Run) -> Reply:
    items = [*run.knowledge(run.question), *run.work_items(run.question)[:2]]
    if not items:
        return "insufficient_evidence", "No rule covers this question and no permitted source matches it."
    return "evidence_found", ("No rule covers this question. These are the closest permitted sources, "
                              "not an answer:\n" + "\n".join(_line(run, i) for i in items))


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    handler: Callable[[_Run], Reply]
    reads: str  # shown in the trace and on the slide


def _rule(name: str, pattern: str, handler: Callable[[_Run], Reply], reads: str) -> Rule:
    return Rule(name, re.compile(pattern, re.IGNORECASE), handler, reads)


# Ordered: the first rule whose pattern is found in the question answers it.
RULES: list[Rule] = [
    _rule("draft_issue", r"\b(create|open|file|raise|draft|log|write)\b.*\b(issue|ticket)\b",
          draft_issue, "open work items + search -> a pending draft"),
    _rule("support_case", r"\bcase[\s#-]*\d{1,6}\b", support_case, "one support case by its number"),
    _rule("restricted_hr", r"\b(compensation|salary|salaries|pay review|hr record)\b",
          restricted_hr, "role check, then the HR record"),
    _rule("project_record", r"\b(project status|business database|target date)\b",
          project_record, "the project table"),
    _rule("decision_owner", r"\bwho\b.*\b(decid\w*|decision|owns?|owner|sign[\s-]?off)\b",
          decision_owner, "the project table + search"),
    _rule("readiness", r"\b(block\w*|ready|readiness|go/no-go)\b",
          readiness, "the project table + open work items + release brief"),
    _rule("open_issues", r"\b(issues?|tickets?|bugs?)\b", open_issues, "open work items"),
    _rule("customer_date", r"\b(promis\w*|when|date|deadline)\b",
          customer_date, "the project table + search, on one timeline"),
]


def match_rule(question: str) -> Rule | None:
    return next((rule for rule in RULES if rule.pattern.search(question)), None)


def answer_with_rules(
    question: str, employee: EmployeeContext, mode: RetrievalMode, toolkit: Toolkit
) -> Answer:
    """Answer one question with the fixed rules. Never calls a model."""

    start = time.perf_counter()
    run = _Run(question=question[:2000], employee=employee, mode=mode, toolkit=toolkit)
    rule = match_rule(run.question)
    status, text = (rule.handler if rule else plain_search)(run)
    recorder = run.recorder

    warnings = [f"{s} contains instruction-like text. It is shown as data only; no rule reads it as an instruction."
                for s in sorted(recorder.flagged_ids)]
    warnings += [f"{s} is archived (superseded). Do not use it for current decisions."
                 for s in sorted(recorder.archived_ids & set(run.cited))]
    warnings += [f"Tool failure - {error}" for error in recorder.errors]
    if recorder.freshness and "UNAVAILABLE" in recorder.freshness:
        warnings.append("Live GitHub source unavailable: work items come from the local snapshot.")

    citations = []
    for source_id in run.cited:
        document = toolkit.open_source(employee, source_id)  # permission re-check
        if document is not None:
            citations.append(Citation(
                source_id=source_id, title=document.title, source_type=document.source_type,
                source_path=document.source_path, occurred_at=document.occurred_at,
                url=str(document.metadata.get("url")) if document.metadata.get("url") else None))
        elif source_id.startswith("DB-"):
            citations.append(Citation(
                source_id=source_id, title=f"Business database record {source_id[3:]}",
                source_type="database", source_path=str(toolkit.database_path.name)))

    name = rule.name if rule else ELSE_RULE
    trace = [
        f"Identity: {employee.display_name} ({employee.role}); role filter applied before every lookup",
        f"Rule: {name}" + (f" (reads {rule.reads})" if rule else " (no rule matched)"),
        *[f"{c.tool} -> {c.outcome}{': ' + ', '.join(c.source_ids) if c.source_ids else ''}"
          for c in recorder.calls],
        "No language model was used",
    ]
    return Answer(
        status=status, text=text, retrieval_mode=mode, citations=citations, trace=trace,
        action_proposal=recorder.proposal, answer_id=uuid.uuid4().hex[:12], warnings=warnings,
        tool_calls=recorder.calls, used_agent=False, model=f"rules:{name}",
        latency_ms=int((time.perf_counter() - start) * 1000), github_source=recorder.freshness,
    )
