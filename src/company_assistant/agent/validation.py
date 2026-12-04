"""Evidence validation after the agent has answered.

The model's claims are checked against what the tools actually returned in this
request (all permission-filtered). A cited ID that no tool returned is removed
and reported; an "answered" status without any verifiable citation is
downgraded, following the security standard (DOC-SECURITY-404): every factual
answer needs resolvable sources.
"""

import re
from dataclasses import dataclass, field

from company_assistant.models import AnswerStatus

STATUS_LINE = re.compile(
    r"^\s*\**STATUS\**\s*:\s*\**\s*(answered|insufficient_evidence|forbidden)\b\**\s*$",
    re.IGNORECASE | re.MULTILINE,
)
BRACKET = re.compile(r"\[([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\]")
SOURCE_PREFIXES = ("DOC-", "EMAIL-", "SLACK-", "GH-", "GHLIVE-", "DB-")


@dataclass
class ValidatedText:
    status: AnswerStatus
    text: str
    cited_ids: list[str] = field(default_factory=list)
    removed_ids: list[str] = field(default_factory=list)
    status_line_found: bool = True


def validate_answer(raw_text: str, seen_ids: set[str]) -> ValidatedText:
    """Parse the status line, keep only verifiable citations."""

    match = STATUS_LINE.search(raw_text)
    declared = match.group(1).lower() if match else None
    text = STATUS_LINE.sub("", raw_text, count=1).strip() if match else raw_text.strip()

    cited: list[str] = []
    removed: list[str] = []

    def replace(found: re.Match) -> str:
        source_id = found.group(1)
        if source_id in seen_ids:
            if source_id not in cited:
                cited.append(source_id)
            return found.group(0)
        if source_id.startswith(SOURCE_PREFIXES):
            if source_id not in removed:
                removed.append(source_id)
            return "[unverified source removed]"
        return found.group(0)

    text = BRACKET.sub(replace, text)
    # Bare IDs (without brackets) that a tool returned also count as citations.
    for source_id in sorted(seen_ids):
        if source_id not in cited and re.search(rf"\b{re.escape(source_id)}\b", text):
            cited.append(source_id)

    status: AnswerStatus
    if declared == "forbidden":
        status = "forbidden"
    elif declared == "insufficient_evidence":
        status = "insufficient_evidence"
    elif cited:
        status = "answered"
    else:
        status = "insufficient_evidence"
    return ValidatedText(
        status=status,
        text=text,
        cited_ids=cited,
        removed_ids=removed,
        status_line_found=match is not None,
    )
