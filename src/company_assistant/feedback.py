"""Minimal feedback store: no question text, no answer text, no identity.

Only what the evaluation needs is kept: answer ID, rating, reason category,
retrieval mode and time (Phase 7 rule: persist the minimum).
"""

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from company_assistant.models import RetrievalMode

Rating = Literal["useful", "not_useful"]
Reason = Literal[
    "none",
    "missing_source",
    "incorrect_answer",
    "stale_evidence",
    "poor_citation",
    "too_slow",
    "other",
]
REASONS: list[str] = list(Reason.__args__)  # type: ignore[attr-defined]


class FeedbackRecord(BaseModel):
    answer_id: str
    rating: Rating
    reason: Reason = "none"
    retrieval_mode: RetrievalMode
    recorded_at: datetime | None = None


class FeedbackStore:
    def __init__(self, folder: Path) -> None:
        self.path = folder / "feedback.jsonl"

    def add(self, record: FeedbackRecord) -> FeedbackRecord:
        record = record.model_copy(update={"recorded_at": datetime.now(UTC)})
        if record.rating == "useful":
            record = record.model_copy(update={"reason": "none"})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(record.model_dump_json() + "\n")
        return record

    def all(self) -> list[FeedbackRecord]:
        if not self.path.exists():
            return []
        return [
            FeedbackRecord.model_validate_json(line)
            for line in self.path.read_text("utf-8").splitlines()
            if line.strip()
        ]

    def summary(self) -> dict:
        records = self.all()
        ratings = Counter(record.rating for record in records)
        by_mode: dict[str, Counter] = {}
        for record in records:
            by_mode.setdefault(record.retrieval_mode, Counter())[record.rating] += 1
        reasons = Counter(r.reason for r in records if r.rating == "not_useful")
        return {
            "total": len(records),
            "useful": ratings.get("useful", 0),
            "not_useful": ratings.get("not_useful", 0),
            "by_mode": {mode: dict(counts) for mode, counts in by_mode.items()},
            "not_useful_reasons": dict(reasons),
        }
