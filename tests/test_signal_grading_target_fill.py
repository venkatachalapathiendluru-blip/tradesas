"""T2 wins are booked at T2 — the same resting-order assumption as stops (2026-10-16).

Stops were already booked at the stop price (a resting stop order fills there),
but T2 wins were booked at whatever later price the tracker or the close saw.
15 Oct 2026 #457 SENSEX 73600 CE: T2 ₹328 booked at ₹529 → +141.8 %; a resting
T2 order fills at ~₹328. Published win P&L was inflated while losses were
capped — biased statistics for a product that shows them to users.
"""
import datetime
from unittest.mock import patch

import pytest
import pytz

from accounts.models import TradeSignal
from accounts.signal_pnl import signal_pnl_pct

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
AT = IST.localize(datetime.datetime(2026, 10, 15, 10, 5))
LEVELS = dict(entry_lo=212.1, entry_hi=225.3, target1=266.8, target2=328.0, stop_loss=192.5)   # #457


def _signal(**kw):
    base = dict(index="SENSEX", direction="CE", confidence="HIGH", confidence_score=65, spot=73600,
                atm=73600, strike=73600, signal_type="SCALP", strategy_source="VOLPROFILE",
                outcome="PENDING", expiry=datetime.date(2026, 10, 15), instrument_key="BSE_FO|73600CE",
                **LEVELS)
    base.update(kw)
    s = TradeSignal.objects.create(**base)
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=AT)
    s.refresh_from_db()
    return s


@pytest.fixture
def clock(monkeypatch):
    state = {"now": IST.localize(datetime.datetime(2026, 10, 15, 14, 30))}
    monkeypatch.setattr("django.utils.timezone.now", lambda: state["now"])
    return state


def _track(ltp):
    from accounts.tasks import track_live_signal_outcomes

    with patch("accounts.tasks._live_strike_ltp", return_value=ltp):
        track_live_signal_outcomes()


# ── live tracker ────────────────────────────────────────────────────────────

def test_live_t2_overshoot_is_booked_at_t2(clock):
    s = _signal()
    _track(528.8)                                   # #457's observed LTP at 14:30
    s.refresh_from_db()
    assert s.outcome == "WIN_T2"
    assert s.exit_price == 328.0
    assert s.pnl_pct == signal_pnl_pct(212.1, 225.3, 328.0)
    assert s.pnl_pct < 60                           # was +141.8 %
    assert "Booked at T2" in s.resolution_note and "LTP ₹529" in s.resolution_note   # observation kept


def test_live_t1_between_targets_unchanged(clock):
    s = _signal()
    _track(300.0)
    s.refresh_from_db()
    assert s.outcome == "WIN_T1" and s.exit_price == 300.0


def test_live_stop_still_booked_at_the_stop(clock):
    s = _signal()
    _track(150.0)
    s.refresh_from_db()
    assert s.outcome == "LOSS" and s.exit_price == 192.5


# ── end-of-day resolver (close-based path) ──────────────────────────────────

def _resolve(close):
    from accounts import tasks

    with patch.object(tasks, "_record_event_move"), \
         patch("accounts.tasks._live_strike_ltp", return_value=close), \
         patch("accounts.signal_replay.replay_signal", return_value=None), \
         patch.object(tasks, "_check_intraday_sl_hit", return_value=(False, None)):
        tasks.resolve_signal_outcomes()


def test_eod_close_above_t2_is_booked_at_t2(clock):
    clock["now"] = IST.localize(datetime.datetime(2026, 10, 15, 15, 45))
    s = _signal()
    _resolve(528.8)
    s.refresh_from_db()
    assert s.outcome == "WIN_T2" and s.exit_price == 328.0
    assert s.pnl_pct == signal_pnl_pct(212.1, 225.3, 328.0)


def test_eod_close_between_targets_unchanged(clock):
    clock["now"] = IST.localize(datetime.datetime(2026, 10, 15, 15, 45))
    s = _signal()
    _resolve(300.0)
    s.refresh_from_db()
    assert s.outcome == "WIN_T1" and s.exit_price == 300.0
