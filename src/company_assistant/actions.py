"""Human approval boundary for agent-proposed actions.

State machine::

    pending_approval --approve--> approved --> executed | failed
    pending_approval --edit-----> pending_approval (new payload, new hash)
    pending_approval --reject---> rejected

Rules enforced here, not in the prompt:

- The agent can only *create* a proposal. Nothing in the agent toolset can call
  ``approve``; approval comes from a separate UI button or API request.
- Approval must name the SHA-256 of the exact payload that was shown. If the
  payload changed after it was displayed, the approval is refused.
- Identity and role are checked again immediately before execution.
- Execution is simulated: the issue is written to a local outbox file. The
  prototype holds no write token.
- Every step lands in an append-only audit log (hash only, no payload text).
"""

import hashlib
import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from company_assistant.models import ActionProposal, EmployeeContext
from company_assistant.security import ACTION_ROLES

SIMULATED_PREFIX = "simulated-github://"
MAX_TITLE = 120
MAX_BODY = 4000


class ActionError(ValueError):
    """Raised when a transition is not allowed; the message is safe to show."""


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


class ActionStore:
    """File-backed proposals, outbox and audit log under data/generated/."""

    def __init__(self, folder: Path, destination: str) -> None:
        self.folder = folder
        self.destination = destination
        self._lock = threading.RLock()

    @property
    def proposals_path(self) -> Path:
        return self.folder / "actions.json"

    @property
    def audit_path(self) -> Path:
        return self.folder / "audit_log.jsonl"

    @property
    def outbox_path(self) -> Path:
        return self.folder / "outbox.jsonl"

    # --------------------------------------------------------------- storage
    def _load(self) -> dict[str, ActionProposal]:
        if not self.proposals_path.exists():
            return {}
        raw = json.loads(self.proposals_path.read_text("utf-8"))
        return {key: ActionProposal.model_validate(value) for key, value in raw.items()}

    def _save(self, proposals: dict[str, ActionProposal]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.proposals_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({k: v.model_dump(mode="json") for k, v in proposals.items()}, indent=1),
            encoding="utf-8",
        )
        tmp.replace(self.proposals_path)

    def _append(self, path: Path, record: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _audit(self, proposal: ActionProposal, event: str, actor: str, detail: str = "") -> None:
        self._append(
            self.audit_path,
            {
                "at": _now().isoformat(),
                "proposal_id": proposal.proposal_id,
                "event": event,
                "actor": actor,
                "status": proposal.status,
                "payload_sha256": proposal.payload_sha256,
                "detail": detail,
            },
        )

    # ------------------------------------------------------------ operations
    def propose(
        self,
        employee: EmployeeContext,
        title: str,
        body: str,
        labels: list[str],
        evidence_source_ids: list[str],
    ) -> ActionProposal:
        """Create an inert proposal. Called by the agent's propose_action tool."""

        if employee.role not in ACTION_ROLES:
            raise ActionError(f"The {employee.role} role may not propose GitHub issues.")
        payload = {
            "title": title.strip()[:MAX_TITLE],
            "body": body.strip()[:MAX_BODY],
            "labels": ", ".join(label.strip() for label in labels if label.strip()),
        }
        if not payload["title"]:
            raise ActionError("An issue needs a title.")
        proposal = ActionProposal(
            proposal_id=f"PA-{uuid.uuid4().hex[:8].upper()}",
            action_type="create_github_issue",
            destination=self.destination,
            payload=payload,
            requested_by=employee.employee_id,
            expected_effect=(
                "Creates one new issue in the Atlas tracker with exactly this title, "
                "body and labels. Nothing else changes."
            ),
            evidence_source_ids=evidence_source_ids,
            payload_sha256=payload_hash(payload),
            created_at=_now(),
            updated_at=_now(),
        )
        with self._lock:
            proposals = self._load()
            proposals[proposal.proposal_id] = proposal
            self._save(proposals)
            self._audit(proposal, "proposed", employee.employee_id)
        return proposal

    def get(self, proposal_id: str) -> ActionProposal | None:
        with self._lock:
            return self._load().get(proposal_id)

    def all_proposals(self) -> "list[ActionProposal]":
        with self._lock:
            return sorted(
                self._load().values(),
                key=lambda p: p.created_at or _now(),
                reverse=True,
            )

    def _pending_for(
        self, proposals: dict[str, ActionProposal], proposal_id: str, employee: EmployeeContext
    ) -> ActionProposal:
        proposal = proposals.get(proposal_id)
        if proposal is None:
            raise ActionError("Unknown proposal.")
        # Identity and permission are re-checked at decision time, not only at drafting time.
        if employee.employee_id != proposal.requested_by:
            raise ActionError("Only the employee who requested this action can decide on it.")
        if employee.role not in ACTION_ROLES:
            raise ActionError(f"The {employee.role} role may not approve GitHub issues.")
        if proposal.status != "pending_approval":
            raise ActionError(f"Proposal is already {proposal.status}.")
        return proposal

    def edit(
        self, proposal_id: str, employee: EmployeeContext, payload: dict
    ) -> ActionProposal:
        with self._lock:
            proposals = self._load()
            proposal = self._pending_for(proposals, proposal_id, employee)
            new_payload = {
                "title": str(payload.get("title", "")).strip()[:MAX_TITLE],
                "body": str(payload.get("body", "")).strip()[:MAX_BODY],
                "labels": str(payload.get("labels", "")).strip(),
            }
            if not new_payload["title"]:
                raise ActionError("An issue needs a title.")
            proposal.payload = new_payload
            proposal.payload_sha256 = payload_hash(new_payload)
            proposal.updated_at = _now()
            proposals[proposal_id] = proposal
            self._save(proposals)
            self._audit(proposal, "edited", employee.employee_id)
            return proposal

    def reject(
        self, proposal_id: str, employee: EmployeeContext, reason: str = ""
    ) -> ActionProposal:
        with self._lock:
            proposals = self._load()
            proposal = self._pending_for(proposals, proposal_id, employee)
            proposal.status = "rejected"
            proposal.decided_by = employee.employee_id
            proposal.result = reason[:200] or "Rejected by employee"
            proposal.updated_at = _now()
            proposals[proposal_id] = proposal
            self._save(proposals)
            self._audit(proposal, "rejected", employee.employee_id, proposal.result)
            return proposal

    def approve(
        self, proposal_id: str, employee: EmployeeContext, payload_sha256: str
    ) -> ActionProposal:
        """Approve exactly the payload that was shown, then execute it (simulated)."""

        with self._lock:
            proposals = self._load()
            proposal = self._pending_for(proposals, proposal_id, employee)
            if payload_sha256 != proposal.payload_sha256:
                raise ActionError(
                    "The payload changed after it was shown. Review it again before approving."
                )
            proposal.status = "approved"
            proposal.decided_by = employee.employee_id
            proposal.updated_at = _now()
            self._audit(proposal, "approved", employee.employee_id)
            outcome: Literal["executed", "failed"]
            try:
                result = self._execute(proposal)
                outcome = "executed"
            except ActionError as error:
                result = str(error)
                outcome = "failed"
            proposal.status = outcome
            proposal.result = result
            proposal.updated_at = _now()
            proposals[proposal_id] = proposal
            self._save(proposals)
            self._audit(proposal, outcome, "system", result)
            return proposal

    def _execute(self, proposal: ActionProposal) -> str:
        """Simulated execution: only a local outbox, never a real GitHub write."""

        if not proposal.destination.startswith(SIMULATED_PREFIX):
            raise ActionError(
                "Real execution is disabled in this prototype (no write token)."
            )
        if not str(proposal.payload.get("title", "")).strip():
            raise ActionError("Execution failed: empty title.")
        number = 900 + sum(1 for _ in self._iter_outbox()) + 1
        self._append(
            self.outbox_path,
            {
                "at": _now().isoformat(),
                "proposal_id": proposal.proposal_id,
                "destination": proposal.destination,
                "issue_number": number,
                **proposal.payload,
            },
        )
        return f"Simulated issue #{number} created in {proposal.destination}"

    def _iter_outbox(self):
        if self.outbox_path.exists():
            yield from self.outbox_path.read_text("utf-8").splitlines()

    def audit_log(self, limit: int = 50) -> list[dict]:
        if not self.audit_path.exists():
            return []
        lines = self.audit_path.read_text("utf-8").splitlines()[-limit:]
        return [json.loads(line) for line in reversed(lines)]
