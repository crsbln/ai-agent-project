"""Deterministic access checks applied before retrieval."""

from collections.abc import Iterable

from company_assistant.models import CompanyDocument, EmployeeContext, EmployeeRole

# Narrow tools that read SQLite records follow the access matrix in
# deliverables/ACCESS_MATRIX.md. Support cases contain customer and billing
# details, so Engineering and People Operations are denied (need-to-know).
SUPPORT_CASE_ROLES: frozenset[EmployeeRole] = frozenset({"customer_success", "finance"})
PROJECT_STATUS_ROLES: frozenset[EmployeeRole] = frozenset(
    {"customer_success", "engineering", "finance"}
)
# Who may ask the assistant to draft an action, and who may approve it.
ACTION_ROLES: frozenset[EmployeeRole] = frozenset({"engineering", "customer_success"})


def is_permitted(document: CompanyDocument, employee: EmployeeContext) -> bool:
    """Return True only when the role is explicitly listed on the record."""

    roles = document.allowed_roles or frozenset()
    return employee.role in roles


def filter_permitted(
    documents: Iterable[CompanyDocument], employee: EmployeeContext
) -> list[CompanyDocument]:
    """Return only records explicitly allowed for the employee's role.

    Missing or empty role metadata is denied by the model validation and this
    membership check. The function deliberately has no model dependency.
    """

    return [document for document in documents if is_permitted(document, employee)]
