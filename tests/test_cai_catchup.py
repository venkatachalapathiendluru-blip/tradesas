"""Scheduled CAI audit catches up recent sessions that were never audited."""
import datetime as dt

import pytest


def _done(d, indexes=("NIFTY", "BANKNIFTY", "SENSEX"), status="DONE"):
    from cai.models import AIAuditRun

    for i in indexes:
        AIAuditRun.objects.create(session_date=d, index=i, status=status, trigger="SCHEDULED")


def _signal_on(d):
    from django.utils import timezone

    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", confidence_score=70,
                                   spot=22600, atm=22600, strike=22600, entry_lo=100, entry_hi=105,
                                   stop_loss=88, target1=115, target2=130)
    at = timezone.make_aware(dt.datetime.combine(d, dt.time(11, 0)))
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=at)


@pytest.mark.django_db
def test_days_without_signals_are_not_caught_up():
    from cai.analytics import missed_audit_sessions

    _signal_on(dt.date(2026, 10, 13))       # only 13 Oct still has signals
    assert missed_audit_sessions(dt.date(2026, 10, 15), limit=0) == [dt.date(2026, 10, 13)]


@pytest.mark.django_db
def test_missed_sessions_skip_weekends_holidays_and_complete_days():
    from cai.analytics import missed_audit_sessions

    today = dt.date(2026, 10, 15)                       # Thu
    for d in (dt.date(2026, 10, 7), dt.date(2026, 10, 9), dt.date(2026, 10, 12), dt.date(2026, 10, 14)):
        _done(d)
    _done(dt.date(2026, 10, 13), indexes=("NIFTY",))    # partial day counts as missed
    _done(dt.date(2026, 10, 8), status="PENDING")       # created at 15:55, audit never ran
    for d in (dt.date(2026, 10, 5), dt.date(2026, 10, 6), dt.date(2026, 10, 8), dt.date(2026, 10, 13)):
        _signal_on(d)
    # 10-day lookback = 5–14 Oct; 10/11 Oct are a weekend
    assert missed_audit_sessions(today, limit=0) == [dt.date(2026, 10, 5), dt.date(2026, 10, 6),
                                                     dt.date(2026, 10, 8), dt.date(2026, 10, 13)]
    assert missed_audit_sessions(today) == [dt.date(2026, 10, 6), dt.date(2026, 10, 8), dt.date(2026, 10, 13)]
    assert missed_audit_sessions(today, limit=2) == [dt.date(2026, 10, 8), dt.date(2026, 10, 13)]


@pytest.mark.django_db
def test_scheduled_task_runs_catchup_but_manual_does_not(monkeypatch):
    from types import SimpleNamespace

    from cai import analytics, tasks

    calls = []

    def fake_audit(session_date=None, index="ALL", trigger="SCHEDULED"):
        calls.append((session_date, trigger))
        d = session_date or dt.date(2026, 10, 15)
        return [SimpleNamespace(pk=len(calls), index="NIFTY", session_date=d, status="DONE",
                                findings_created=0, missed_opportunities_detected=0, provider="rules")]

    monkeypatch.setattr(analytics, "run_session_audit", fake_audit)
    monkeypatch.setattr(analytics, "missed_audit_sessions", lambda before: [dt.date(2026, 10, 13)])
    tasks.run_session_audit.run()
    assert calls == [(None, "SCHEDULED"), (dt.date(2026, 10, 13), "SCHEDULED")]
    calls.clear()
    tasks.run_session_audit.run(session_date="2026-10-14", trigger="MANUAL")
    assert calls == [("2026-10-14", "MANUAL")]
