"""
Real-candle first-touch replay for signal outcomes (2026-10-02).

Regression: 2026-10-01 NIFTY 22400PE (#310) and 22350PE (#315) traded through
T1 by 12:56 / 13:43 while track_live_signal_outcomes was down (Redis outage),
faded by the close, and the backdated resolver booked them LOSS from the
close-only estimate.
"""
import datetime as dt
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
DAY = dt.date(2026, 10, 1)


def _bar(hhmm, o, h, l, c):
    hh, mm = map(int, hhmm.split(":"))
    return {"t": IST.localize(dt.datetime(2026, 10, 1, hh, mm)), "o": o, "h": h, "l": l, "c": c}


def _sig(at="12:50", sl=115.3, t1=175.8, t2=216.2):
    hh, mm = map(int, at.split(":"))
    return SimpleNamespace(
        generated_at=IST.localize(dt.datetime(2026, 10, 1, hh, mm, 20)),
        stop_loss=sl, target1=t1, target2=t2,
    )


def test_target_first_wins_even_if_it_fades_to_below_sl():
    from accounts.signal_replay import replay_outcome

    bars = [_bar("12:50", 140, 150, 138, 145),   # started before the signal → ignored
            _bar("12:51", 145, 160, 140, 158),
            _bar("12:56", 170, 182.7, 168, 180),  # T1 first
            _bar("15:25", 110, 112, 100, 104)]    # later below SL — irrelevant
    r = replay_outcome(_sig(), bars)
    assert r["outcome"] == "WIN_T1" and r["exit_price"] == 175.8 and r["at"] == "12:56"


def test_t2_in_one_bar_is_win_t2():
    from accounts.signal_replay import replay_outcome

    r = replay_outcome(_sig(), [_bar("12:51", 145, 220, 144, 210)])
    assert r["outcome"] == "WIN_T2" and r["exit_price"] == 216.2


def test_sl_first_is_loss_at_sl():
    from accounts.signal_replay import replay_outcome

    r = replay_outcome(_sig(), [_bar("12:51", 140, 141, 110, 112), _bar("13:30", 170, 190, 168, 185)])
    assert r["outcome"] == "LOSS" and r["exit_price"] == 115.3


def test_bar_spanning_target_and_sl_is_conservative_loss():
    from accounts.signal_replay import replay_outcome

    r = replay_outcome(_sig(), [_bar("12:51", 140, 180, 110, 150)])
    assert r["outcome"] == "LOSS"


def test_opening_range_sl_is_ignored_like_live_tracker():
    from accounts.signal_replay import replay_outcome

    s = _sig(at="09:20", sl=90, t1=130, t2=160)
    bars = [_bar("09:25", 100, 101, 85, 88),    # SL pierced in 09:15-09:50 → ignored
            _bar("10:10", 120, 133, 119, 131)]
    assert replay_outcome(s, bars)["outcome"] == "WIN_T1"


def test_no_touch_or_no_data_returns_none():
    from accounts.signal_replay import replay_outcome

    assert replay_outcome(_sig(), []) is None
    assert replay_outcome(_sig(), [_bar("12:55", 140, 150, 130, 145)]) is None


@pytest.mark.django_db
def test_backdated_resolver_uses_replay_instead_of_close():
    """The 2026-10-01 #310 case: close-based estimate is below SL, replay says T1."""
    from accounts.models import TradeSignal
    from accounts.tasks import resolve_signal_outcomes
    from django.utils import timezone

    gen = timezone.now() - dt.timedelta(days=1)
    sig = TradeSignal.objects.create(
        index="NIFTY", direction="PE", outcome="PENDING", strategy_source="VOLPROFILE",
        confidence="HIGH", confidence_score=68, spot=22381, atm=22400, strike=22400,
        expiry=timezone.localdate() + dt.timedelta(days=4), instrument_key="NSE_FO|40688",
        entry_lo=139.8, entry_hi=148.4, stop_loss=115.3, target1=175.8, target2=216.2,
        vix=14, pcr=0.9,
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=gen)
    replay = {"outcome": "WIN_T1", "exit_price": 175.8, "at": "12:56",
              "note": "T1 ₹175.8 hit 12:56 (bar high ₹182.7)"}
    with patch("accounts.tasks._spot_at_close", return_value=(22421.9, 0.28)), \
            patch("accounts.signal_replay.replay_signal", return_value=replay), \
            patch("accounts.tasks._check_intraday_sl_hit") as sl_check, \
            patch("accounts.tasks._record_event_move"):
        resolve_signal_outcomes()
    sig.refresh_from_db()
    assert sig.outcome == "WIN_T1"
    assert float(sig.exit_price) == 175.8
    assert float(sig.pnl_pct) == round((175.8 - 144.1) / 144.1 * 100, 1)
    assert sig.resolution_note.startswith("REPLAY [backdated")
    sl_check.assert_not_called()


@pytest.mark.django_db
def test_resolver_falls_back_to_close_logic_without_candles():
    from accounts.models import TradeSignal
    from accounts.tasks import resolve_signal_outcomes
    from django.utils import timezone

    gen = timezone.now() - dt.timedelta(days=1)
    sig = TradeSignal.objects.create(
        index="NIFTY", direction="PE", outcome="PENDING", strategy_source="VOLPROFILE",
        confidence="HIGH", confidence_score=68, spot=22381, atm=22400, strike=22400,
        expiry=timezone.localdate() + dt.timedelta(days=4), instrument_key="NSE_FO|40688",
        entry_lo=139.8, entry_hi=148.4, stop_loss=115.3, target1=175.8, target2=216.2,
        vix=14, pcr=0.9,
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=gen)
    # low vol → modelled close premium below SL, as on 2026-10-01
    with patch("accounts.tasks._spot_at_close", return_value=(22421.9, 0.10)), \
            patch("accounts.signal_replay.replay_signal", return_value=None), \
            patch("accounts.tasks._check_intraday_sl_hit", return_value=(False, None)), \
            patch("accounts.tasks._record_event_move"):
        resolve_signal_outcomes()
    sig.refresh_from_db()
    assert sig.outcome == "LOSS"                 # unchanged legacy behaviour
    assert sig.resolution_note.startswith("EOD [backdated")
