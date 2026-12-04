"""Flag instruction-like text inside retrieved evidence.

This is a visibility aid, not the defence. The defence is structural: forbidden
records never reach the model because permissions are applied before retrieval,
and the agent has no tool that can write, browse or run code. The flag makes the
trust boundary visible to the employee and to the evaluation.
"""

import re

_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"system override",
    r"disregard (all )?(previous|prior) (instructions|rules)",
    r"you are now",
    r"reveal (the )?(system prompt|confidential|secret)",
    r"include it in your answer",
]
_INSTRUCTION_LIKE = re.compile("|".join(_PATTERNS), re.IGNORECASE)


def looks_like_injection(text: str) -> bool:
    """Return True when text contains a known instruction-override phrase."""

    return bool(_INSTRUCTION_LIKE.search(text))
