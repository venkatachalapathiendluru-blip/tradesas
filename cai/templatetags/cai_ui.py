"""
cai_ui — presentation-only template helpers for the CAI Loop UI.

These helpers translate backend enums into human-readable labels WITHOUT
touching the stored values.  The raw backend code is always available as a
secondary label so operators can still see the canonical state.
"""
from django import template

register = template.Library()

# Human-readable labels for ValidationRequest statuses + finding statuses.
# Fallback: title-cased raw code (identical to get_*_display').
HUMAN_STATUS = {
    # ValidationRequest lifecycle
    "PENDING": "Needs Review",
    "BACKTEST_IN_PROGRESS": "Validation Running",
    "BACKTEST_FAILED": "Validation Failed",
    "BASELINE_COMPARISON": "Comparing Baseline",
    "HUMAN_REVIEW": "Human Review",
    "PAPER_VALIDATION": "Paper Validation",
    "VALIDATED": "Validated",
    "REJECTED": "Rejected",
    "BLOCKED": "Blocked",
    # AIFinding lifecycle
    "NEW": "New",
    "RESEARCH": "In Research",
    "VALIDATING": "Validating",
    "ENGINEERING_REVIEW": "Engineering Review",
    "APPROVED": "Approved",
    "IMPLEMENTED": "Implemented",
    "MONITORING": "Monitoring",
    "DISMISSED": "Dismissed",
    "CLOSED": "Closed",
    # ActionItem statuses
    "OPEN": "Open",
    "IN_PROGRESS": "In Progress",
    "DONE": "Done",
    "ABANDONED": "Abandoned",
    "CANCELLED": "Cancelled",
    # AIAuditRun statuses
    "RUNNING": "Running",
    "FAILED": "Failed",
    # LiveAI observation evaluations
    "USEFUL": "Useful",
    "PARTIALLY_USEFUL": "Partially Useful",
    "FALSE_ALERT": "False Alert",
    "MISSED_EVENT": "Missed Event",
    "INSUFFICIENT_EVIDENCE": "Insufficient Evidence",
}

# Which states are "needs attention" (human action / decision required).
NEEDS_ATTENTION = {
    "PENDING", "BACKTEST_IN_PROGRESS", "BACKTEST_FAILED", "BASELINE_COMPARISON",
    "HUMAN_REVIEW", "PAPER_VALIDATION", "NEW", "RESEARCH", "VALIDATING",
    "ENGINEERING_REVIEW", "OPEN", "IN_PROGRESS",
}


@register.filter
def human_status(code):
    """Map a backend status code to a human-readable label."""
    if not code:
        return "—"
    code = str(code).upper()
    if code in HUMAN_STATUS:
        return HUMAN_STATUS[code]
    return code.replace("_", " ").title()


@register.filter
def needs_attention(status):
    """True if the status is an active state requiring human attention."""
    return str(status or "").upper() in NEEDS_ATTENTION


NOT_STATED = "Not stated"


@register.filter
def format_confidence(finding_obj):
    """Confidence label: "Not stated" for the Phase 2C sentinel, else "N%"."""
    if not finding_obj:
        return NOT_STATED
    if hasattr(finding_obj, "is_confidence_unspecified") and finding_obj.is_confidence_unspecified():
        return NOT_STATED
    return f"{int(round(float(finding_obj.confidence or 0.0)))}%"
