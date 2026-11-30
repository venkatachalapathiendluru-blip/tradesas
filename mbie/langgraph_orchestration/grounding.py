"""
mbie.langgraph_orchestration.grounding — numerical grounding checks for LLM output.

Why this exists
---------------
The prompt tells the model it may not state numerical truth it has not been
given, and the boundary in ``reason`` genuinely prevents LLM text from reaching
orders.  But a *sentence* is not fenced: before this module, ``response_validation``
type-checked and enum-checked the structured response and stopped there, so a
response containing ``historical_context: ["win rate was 87% over 200 trades"]``
validated perfectly while neither figure existed anywhere in the evidence
package.  The prohibition lived only in prompt text.

This module makes the check mechanical: every number in the LLM's free-text
fields is compared against the numbers actually present in the assembled
evidence package, and anything that does not trace is reported with its field,
the exact string, and the value that was claimed.

What is and is not treated as a claim
-------------------------------------
Grounded (not reported):

* exact or within-tolerance matches to any evidence number;
* rounded references to one — ``23,081`` / ``23.1k`` for ``23081.65``;
* clock times (``09:15``) and calendar years, which are labels, not
  measurements (``allow_labels=True``, the default);
* a percent claim that matches an evidence fraction scaled by 100.

Reported as ungrounded: everything else.  Reported, not silently dropped — a
consumer decides what to do with it.

Separation of concerns
----------------------
``check_response_grounding`` is pure: it takes a response dict and an evidence
dict and returns a report.  ``response_validation`` in ``graph.py`` decides
whether a report with ungrounded numbers is *fatal* (``strict_grounding=True``)
or *surfaced* (default).  The result is written to ``state.metadata`` either
way, so it reaches ``to_dict()`` and the API response.

This module never mutates a response, never calls a provider and never touches
the database.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

#: Relative tolerance when matching a claim to an evidence value.
REL_TOLERANCE = 0.005

#: Absolute tolerance, for values small enough that a relative band is silly.
ABS_TOLERANCE = 1e-9

#: Magnitude suffixes an LLM may use when abbreviating an evidence value.
MAGNITUDES: Tuple[Tuple[str, float], ...] = (
    ("cr", 1e7),
    ("lakh", 1e5),
    ("k", 1e3),
)

_NUMBER_RE = re.compile(
    r"(?<![\w.])"                      # not preceded by a word char or dot
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\s*(%|percent|cr|lakh|k\b|x\b)?",
    re.IGNORECASE,
)

# The lookarounds, not \b: an ISO-8601 stamp is ``2026-09-28T10:30`` and ``T``
# is a word character, so \b found no boundary after ``28`` and none before
# ``10`` -- the date and the clock both survived, and the day and month leaked
# out as invented numeric claims.  ``(?!\d)``/``(?<![\d:])`` match on the digit
# run itself, which is what the stripper actually cares about.
_CLOCK_RE = re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?![\d:])")

#: ISO / slashed calendar dates. These are labels; the day-of-month and month
#: would otherwise be read as measurements (2026-09-25 -> 09 and 25).
_DATE_RE = re.compile(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}(?!\d)")

#: Plausible calendar years. A bare 4-digit token inside this band is treated as
#: a year label; anything else is a numeric claim that has to be grounded.
_YEAR_MIN = 1900
_YEAR_MAX = 2099

#: Fields whose contents are free text the model authored. ``confidence`` and
#: ``setup_status`` are enums, already checked, and carry no numbers.
NUMERIC_CLAIM_FIELDS: Tuple[str, ...] = (
    "headline",
    "what_changed",
    "why_it_matters",
    "historical_context",
    "trap_context",
    "contradictions",
    "risk_context",
    "evidence",
    "limitations",
)


def _as_float(text: str) -> float:
    return float(text.replace(",", ""))


def collect_evidence_numbers(node: Any, out: Optional[Set[float]] = None) -> Set[float]:
    """Every int/float reachable in the evidence package.

    ``bool`` is excluded on purpose: ``True`` is not a measurement.  Numbers
    nested in lists/dicts/tuples are collected; keys are not, because a key is
    a label rather than a value.
    """
    if out is None:
        out = set()
    if isinstance(node, bool):
        return out
    if isinstance(node, (int, float)):
        value = float(node)
        if value == value and value not in (float("inf"), float("-inf")):
            out.add(value)
        return out
    if isinstance(node, dict):
        for value in node.values():
            collect_evidence_numbers(value, out)
        return out
    if isinstance(node, (list, tuple, set)):
        for value in node:
            collect_evidence_numbers(value, out)
        return out
    return out


def _iter_strings(node: Any, path: str) -> Iterable[Tuple[str, str]]:
    """Yield ``(path, text)`` for every string in a response fragment."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _iter_strings(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, (list, tuple)):
        for position, value in enumerate(node):
            yield from _iter_strings(value, f"{path}[{position}]")


def _matches(value: float, evidence: Set[float]) -> Optional[float]:
    """The evidence number a claim traces to, or ``None``.

    A claim matches on three forms: itself (within tolerance), the evidence
    value scaled by 100 (a fraction quoted as a percent), and the claim's
    significant figures (a rounded reference such as ``23,081`` to
    ``23081.65``).
    """
    for candidate in evidence:
        if abs(candidate - value) <= max(ABS_TOLERANCE, REL_TOLERANCE * abs(candidate)):
            return candidate
    for candidate in evidence:
        if abs(candidate * 100.0 - value) <= max(ABS_TOLERANCE, REL_TOLERANCE * abs(candidate)):
            return candidate * 100.0
    if value == 0:
        for candidate in evidence:
            if abs(candidate) <= 1.0:
                return candidate
        return None
    digits = len(f"{abs(value):.10f}".rstrip("0").split(".")[-1]) or 1
    magnitude = 10.0 ** digits
    rounded = round(value / magnitude) * magnitude
    if rounded != value:
        for candidate in evidence:
            if abs(candidate - rounded) <= max(ABS_TOLERANCE, REL_TOLERANCE * abs(candidate)):
                return candidate
    return None


def extract_numeric_claims(
    text: str,
    *,
    allow_labels: bool = True,
) -> List[Tuple[str, float, str]]:
    """Every numeric claim in one string as ``(raw, value, suffix)``."""
    cleaned = _DATE_RE.sub(" ", _CLOCK_RE.sub(" ", text))
    claims: List[Tuple[str, float, str]] = []
    for match in _NUMBER_RE.finditer(cleaned):
        raw = match.group(1)
        suffix = (match.group(2) or "").lower().strip()
        try:
            value = _as_float(raw)
        except ValueError:
            continue
        # A bare 4-digit token is a year label ("since 2024"), not a claim.  This
        # has to be a *range* test, not a shape test: matching on "4 digits" alone
        # silently swallowed real claims such as "over 5000 trades" or a 1234-lot
        # count, which is precisely the invented-number case this check exists to
        # catch.
        if allow_labels and suffix not in ("%", "percent") and _YEAR_MIN <= value <= _YEAR_MAX:
            continue
        for unit, factor in MAGNITUDES:
            if suffix.startswith(unit):
                value *= factor
                break
        claims.append((raw, value, suffix))
    return claims


def check_response_grounding(
    response: Optional[Dict[str, Any]],
    evidence: Optional[Dict[str, Any]],
    *,
    fields: Tuple[str, ...] = NUMERIC_CLAIM_FIELDS,
    allow_labels: bool = True,
    strict: bool = False,
) -> Dict[str, Any]:
    """Check the response's numbers against the evidence package's numbers.

    ``strict`` only changes the ``grounded_ok`` verdict; the ``ungrounded`` list
    is identical either way, so a caller can surface a warning without
    rejecting a response.
    """
    evidence_values = collect_evidence_numbers(evidence or {})
    report: Dict[str, Any] = {
        "checked": 0,
        "grounded": 0,
        "ungrounded": [],
        "evidence_values": len(evidence_values),
        "fields_examined": [],
        "allow_labels": bool(allow_labels),
        "strict": bool(strict),
    }

    if not isinstance(response, dict):
        report["grounded_ok"] = False
        report["note"] = "No structured response to ground."
        return report
    if not evidence_values:
        report["grounded_ok"] = False
        report["note"] = (
            "Evidence package carries no numbers; every numeric claim would be "
            "ungroundable, so no claim is reported."
        )
        return report

    for field_name in fields:
        if field_name not in response:
            continue
        report["fields_examined"].append(field_name)
        for path, text in _iter_strings(response[field_name], field_name):
            for raw, value, suffix in extract_numeric_claims(text, allow_labels=allow_labels):
                report["checked"] += 1
                traced = _matches(value, evidence_values)
                if traced is None:
                    report["ungrounded"].append({
                        "field": path,
                        "text": text,
                        "claimed": raw,
                        "value": value,
                        "suffix": suffix,
                        "reason": "NO_EVIDENCE_NUMBER_MATCHES",
                    })
                else:
                    report["grounded"] += 1

    report["grounded_ok"] = not report["ungrounded"]
    if not report["grounded_ok"] and strict:
        report["note"] = (
            f"{len(report['ungrounded'])} numeric claim(s) do not trace to the "
            f"evidence package."
        )
    return report


__all__ = [
    "ABS_TOLERANCE",
    "MAGNITUDES",
    "NUMERIC_CLAIM_FIELDS",
    "REL_TOLERANCE",
    "check_response_grounding",
    "collect_evidence_numbers",
    "extract_numeric_claims",
]
