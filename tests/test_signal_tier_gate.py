"""Confidence-tier gate: pause a tier whose own history is clearly bad; fail open otherwise."""
import datetime

import pytest
from django.core.cache import cache
from django.utils import timezone

from accounts.models import TradeSignal
from marketdata import signal_tier_gate as g


def _mk(source, conf, outcome, n, days_ago=5):
    for _ in range(n):
        TradeSignal.objects.create(
            index="NIFTY", direction="CE", confidence=conf, strategy_source=source, outcome=outcome,
            spot=22000, atm=22000, strike=22000, entry_lo=100, entry_hi=105, target1=120, target2=140,
            stop_loss=80, valid_until=timezone.now(),
        )
    TradeSignal.objects.filter(strategy_source=source, confidence=conf).update(
        generated_at=timezone.now() - datetime.timedelta(days=days_ago))


@pytest.fixture(autouse=True)
def _clean(db):
    cache.clear()


def test_bad_tier_is_blocked_good_tier_is_not(db):
    _mk("SCALP", "MEDIUM", "WIN_T1", 2); _mk("SCALP", "MEDIUM", "LOSS", 6); _mk("SCALP", "MEDIUM", "EXPIRED", 8)
    _mk("SCALP", "HIGH", "WIN_T1", 7); _mk("SCALP", "HIGH", "LOSS", 7); _mk("SCALP", "HIGH", "EXPIRED", 3)
    assert g.tier_blocked("SCALP", "MEDIUM")[0] is True          # 2/16 = 12%
    assert g.tier_blocked("SCALP", "HIGH")[0] is False           # 7/17 = 41%


def test_small_sample_fails_open(db):
    _mk("OCCHAIN", "MEDIUM", "LOSS", 8)                          # 0 wins but only 8 resolved
    assert g.tier_blocked("OCCHAIN", "MEDIUM")[0] is False


def test_old_rows_age_out_so_the_tier_reopens(db):
    _mk("SMARTMONEY", "MEDIUM", "LOSS", 14, days_ago=90)         # outside the 60-day window
    assert g.tier_blocked("SMARTMONEY", "MEDIUM")[0] is False


def test_pending_and_other_engines_do_not_count(db):
    _mk("VOLPROFILE", "MEDIUM", "PENDING", 20)
    _mk("SCALP", "MEDIUM", "LOSS", 20)
    assert g.tier_blocked("VOLPROFILE", "MEDIUM")[0] is False


def test_kill_switch_and_errors_fail_open(db, monkeypatch):
    _mk("SCALP", "MEDIUM", "LOSS", 20)
    monkeypatch.setenv("SIGNAL_TIER_GATE", "false")
    assert g.tier_blocked("SCALP", "MEDIUM")[0] is False
    monkeypatch.delenv("SIGNAL_TIER_GATE")
    cache.clear()
    monkeypatch.setattr(g, "tier_stats", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    assert g.tier_blocked("SCALP", "MEDIUM")[0] is False


def test_gated_create_skips_blocked_tier(db, monkeypatch):
    from marketdata import secondary_signal_tasks as t

    _mk("SCALP", "MEDIUM", "LOSS", 20)
    monkeypatch.setattr(t, "gate_allows_signal", lambda *a: True)
    before = TradeSignal.objects.count()
    ok = t._gated_create("NIFTY", "CE", 22000, 100, 99, 101, 80, 120, 140, 14, 1.0, 22000, 22000,
                         "MEDIUM", 60, "x", "SCALP", "Scalp", "r")
    assert ok is False and TradeSignal.objects.count() == before
