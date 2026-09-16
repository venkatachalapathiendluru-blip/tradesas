"""
Session coverage ledger — expected vs observed tape minutes per session.

For each (index, IST session date) we record how many of the expected
9:15–15:30 IST minutes actually have captured tape rows (OrderFlowBar /
OISnapshot). Expected minutes come from the canonical market-hours calendar
(marketdata.market_utils), NOT from the presence of rows — so a day where
capture vanished entirely still appears in the ledger as MISSING.

This is the authoritative completeness record for the CAI data-collection
foundation: it makes silent session holes visible (producer down, Daphne not
running, Redis expiry) instead of letting them look like normal days.

Only REAL provenance rows count toward observed minutes; synthetic chains are
rejected at capture time and are never counted.
"""

from __future__ import annotations

import datetime
from typing import Dict, List, Optional

import pytz
from django.utils import timezone

from marketdata.market_utils import IST, is_trading_day

# Canonical session bounds: 9:15 AM – 3:30 PM IST, 375 trading minutes.
SESSION_OPEN = datetime.time(9, 15)
SESSION_CLOSE = datetime.time(15, 30)
EXPECTED_MINUTES = 375


def _ist(tsp: datetime.datetime) -> datetime.datetime:
    """Normalize an aware datetime to IST, or attach IST to a naive one."""
    if tsp.tzinfo is None:
        return tsp.replace(tzinfo=IST)
    return tsp.astimezone(IST)


def _minute_key(tsp: datetime.datetime) -> str:
    """Return IST HH:MM bucket for a timestamp."""
    return _ist(tsp).strftime("%H:%M")


def _session_window_utc(session_date: datetime.date) -> tuple[datetime.datetime, datetime.datetime]:
    """Return (start_utc, end_utc) for the 9:15–15:31 IST session window."""
    start_ist = datetime.datetime.combine(session_date, SESSION_OPEN, tzinfo=IST)
    end_ist = datetime.datetime.combine(session_date, datetime.time(15, 31), tzinfo=IST)
    return start_ist.astimezone(datetime.timezone.utc), end_ist.astimezone(datetime.timezone.utc)


def expected_minutes(session_date: datetime.date) -> int:
    """Expected trading minutes for a session (0 on non-trading days)."""
    if not is_trading_day(session_date):
        return 0
    return EXPECTED_MINUTES


def observed_minute_keys(index: str, session_date: datetime.date) -> set:
    """Distinct IST minute buckets with captured tape rows for the session.

    Counts only rows whose provenance is REAL (never SYNTHETIC/PLACEHOLDER).
    Empty set when the session date is not a trading day or has no rows.
    """
    from .models import OrderFlowBar, OISnapshot

    if expected_minutes(session_date) == 0:
        return set()

    start_utc, end_utc = _session_window_utc(session_date)
    keys: set = set()
    for model in (OrderFlowBar, OISnapshot):
        qs = model.objects.filter(
            index=index.upper(),
            timestamp__gte=start_utc,
            timestamp__lt=end_utc,
        )
        if "provenance" in [f.name for f in model._meta.fields]:
            qs = qs.exclude(provenance__in=["SYNTHETIC", "PLACEHOLDER"])
        keys.update(_minute_key(t) for t in qs.values_list("timestamp", flat=True))
    return keys


def compute_coverage(index: str, session_date: datetime.date) -> Dict:
    """Compute expected/observed/missing/gaps for one session (no DB write)."""
    idx = index.upper()
    exp = expected_minutes(session_date)
    if exp == 0:
        return {
            "index": idx,
            "session_date": str(session_date),
            "expected_minutes": 0,
            "observed_minutes": 0,
            "missing_minutes": 0,
            "completeness_pct": 0.0,
            "status": "MISSING",
            "gaps": [],
            "first_capture": None,
            "last_capture": None,
            "is_trading_day": False,
        }

    keys = observed_minute_keys(idx, session_date)
    observed = len(keys)
    missing = max(0, exp - observed)
    pct = round(observed / exp * 100.0, 2)

    # Gaps: contiguous missing minute windows in IST HH:MM.
    all_minutes = [
        f"{h:02d}:{m:02d}"
        for h in range(9, 16)
        for m in (range(15, 60) if h == 9 else
                  range(0, 60) if h < 15 else range(0, 31))
    ]
    missing_set = set(all_minutes) - keys
    gaps: List[Dict] = []
    run: Optional[str] = None
    prev: Optional[str] = None
    for mm in all_minutes:
        if mm in missing_set:
            if run is None:
                run = prev = mm
            else:
                prev = mm
        else:
            if run is not None:
                gaps.append({"start": run, "end": prev})
                run = None
    if run is not None:
        gaps.append({"start": run, "end": prev})

    # First/last capture from real tape rows.
    from .models import OrderFlowBar, OISnapshot

    start_utc, end_utc = _session_window_utc(session_date)
    first = last = None
    for model in (OrderFlowBar, OISnapshot):
        qs = model.objects.filter(
            index=idx, timestamp__gte=start_utc, timestamp__lt=end_utc
        ).exclude(provenance__in=["SYNTHETIC", "PLACEHOLDER"])
        f = qs.order_by("timestamp").values_list("timestamp", flat=True).first()
        l = qs.order_by("-timestamp").values_list("timestamp", flat=True).first()
        if f and (first is None or f < first):
            first = f
        if l and (last is None or l > last):
            last = l

    status = "COMPLETE" if observed >= exp else ("PARTIAL" if observed else "MISSING")

    return {
        "index": idx,
        "session_date": str(session_date),
        "expected_minutes": exp,
        "observed_minutes": observed,
        "missing_minutes": missing,
        "completeness_pct": pct,
        "status": status,
        "gaps": gaps,
        "first_capture": first.isoformat() if first else None,
        "last_capture": last.isoformat() if last else None,
        "is_trading_day": True,
    }


def upsert_coverage(index: str, session_date: datetime.date) -> Dict:
    """Compute and persist the CaptureSession row for a session."""
    from .models import CaptureSession

    data = compute_coverage(index, session_date)
    obj, _ = CaptureSession.objects.update_or_create(
        index=data["index"],
        session_date=datetime.date.fromisoformat(data["session_date"]),
        defaults={
            "status": data["status"],
            "expected_minutes": data["expected_minutes"],
            "observed_minutes": data["observed_minutes"],
            "missing_minutes": data["missing_minutes"],
            "completeness_pct": data["completeness_pct"],
            "gaps": data["gaps"],
            "first_capture": (
                datetime.datetime.fromisoformat(data["first_capture"])
                if data["first_capture"]
                else None
            ),
            "last_capture": (
                datetime.datetime.fromisoformat(data["last_capture"])
                if data["last_capture"]
                else None
            ),
        },
    )
    return data


def coverage_report(
    index: Optional[str] = None, days: int = 30
) -> List[Dict]:
    """Recent session coverage from the DB ledger.

    ``index`` filters to one index; None returns all. Days back from today
    (IST). Sessions with no row (never captured) are reported as MISSING so
    silent holes are visible even when no CaptureSession row exists.
    """
    from .models import CaptureSession

    today = timezone.now().astimezone(IST).date()
    start = today - datetime.timedelta(days=days)

    indices = (index,) if index else ("NIFTY", "BANKNIFTY", "SENSEX")

    ledger = {
        (r.index, r.session_date): r
        for r in CaptureSession.objects.filter(
            session_date__gte=start, session_date__lte=today
        )
    }

    out: List[Dict] = []
    d = start
    while d <= today:
        for idx in indices:
            row = ledger.get((idx, d))
            exp = expected_minutes(d)
            if row:
                out.append(
                    {
                        "index": idx,
                        "session_date": str(d),
                        "expected_minutes": row.expected_minutes,
                        "observed_minutes": row.observed_minutes,
                        "missing_minutes": row.missing_minutes,
                        "completeness_pct": row.completeness_pct,
                        "status": row.status,
                        "gaps": row.gaps,
                        "is_trading_day": is_trading_day(d),
                    }
                )
            elif exp > 0:
                # Trading day with no ledger row → capture must have been
                # entirely absent; report as MISSING so the hole is visible
                # even without a persisted CaptureSession row.
                observed = observed_minute_keys(idx, d)
                out.append(
                    {
                        "index": idx,
                        "session_date": str(d),
                        "expected_minutes": exp,
                        "observed_minutes": len(observed),
                        "missing_minutes": exp,
                        "completeness_pct": 0.0,
                        "status": "MISSING",
                        "gaps": [{"start": "09:15", "end": "15:30"}],
                        "is_trading_day": True,
                    }
                )
        d += datetime.timedelta(days=1)
    return out