"""Build the per-client exception report from invoices and GSTR-2B."""

from __future__ import annotations

from decimal import Decimal

from ..models import Invoice, ReviewIssue
from . import rules


def build_report(
    sales: list[Invoice],
    purchases: list[Invoice] | None = None,
    gstr2b: list[Invoice] | None = None,
) -> tuple[list[ReviewIssue], Decimal]:
    """Run all deterministic checks; return (issues, itc_mismatch_amount)."""
    issues: list[ReviewIssue] = []
    issues.extend(rules.check_invoices(sales))

    itc_diff = Decimal("0")
    if purchases is not None and gstr2b is not None:
        issues.extend(rules.check_invoices(purchases))
        itc_issues = rules.check_itc(purchases, gstr2b)
        issues.extend(itc_issues)
        if itc_issues and itc_issues[0].amount is not None:
            itc_diff = itc_issues[0].amount

    return issues, itc_diff
