"""Access-control helpers."""

from company_assistant.security.injection import looks_like_injection
from company_assistant.security.permissions import (
    ACTION_ROLES,
    PROJECT_STATUS_ROLES,
    SUPPORT_CASE_ROLES,
    filter_permitted,
    is_permitted,
)

__all__ = [
    "ACTION_ROLES",
    "PROJECT_STATUS_ROLES",
    "SUPPORT_CASE_ROLES",
    "filter_permitted",
    "is_permitted",
    "looks_like_injection",
]
