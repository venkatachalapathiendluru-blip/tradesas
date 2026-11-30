"""Regression cases for the 2026-09-18 forensic safe defect remediation.

Covers only the defects that were safe to fix without a product decision:
  - Defect 1 (paper path): max_open_trades enforcement in paper_trade_signal.
  - Defect 2: branch-aware EOD LOSS note (no unconditional "Stop-loss hit").

quick_execute max_open and the SENSEX post-close freeze policy are
BLOCKED_NEEDS_DECISION and therefore intentionally have NO tests here.
"""
from datetime import timedelta
from unittest.mock import patch

import pytest


def _tracker_profile(user, vbal=1_000_000, max_open=2):
    from autotrade.models import AutoTradeProfile

    profile, _ = AutoTradeProfile.objects.get_or_create(
        user=user,
        defaults={
            "virtual_balance": vbal,
            "max_open_trades": max_open,
            "enabled": True,
        },
    )
    return profile


@pytest.mark.django_db
def test_paper_trade_signal_opens_within_max_slots():
    """0 and 1 open positions (max=2): paper_trade_signal still opens a trade."""
    from django.contrib.auth.models import User
    from autotrade.tasks import paper_trade_signal
    from autotrade.models import AutoTrade

    u0 = User.objects.create_user("p0")
    _tracker_profile(u0, max_open=2)
    u1 = User.objects.create_user("p1")
    _tracker_profile(u1, max_open=2)
    AutoTrade.objects.create(user=u1, index="NIFTY", strike=23100,
                             option_type="CE", paper_trade=True, status="OPEN",
                             instrument_token="NSE_FO|100", product_type="MIS")

    with patch("autotrade.services.engine_weights.get_engine_weight",
               return_value={"weight": 1, "reason": ""}), \
         patch("autotrade.tasks._get_live_ltp", return_value=105.0):
        result = paper_trade_signal.run(
            index="NIFTY", strike=23250, option_type="CE",
            entry_price=105, sl_price=78, target_price=140,
        )

    assert "created 2" in str(result)
    assert AutoTrade.objects.filter(user=u0, strike=23250).count() == 1
    assert AutoTrade.objects.filter(user=u1, strike=23250).count() == 1


@pytest.mark.django_db
def test_paper_trade_signal_blocks_at_max_open_including_nrml():
    """max_open=2 with 2 OPEN positions (incl. an NRML overnight slot):
    paper_trade_signal must NOT open a third — NRML counts toward the limit."""
    from django.contrib.auth.models import User
    from autotrade.tasks import paper_trade_signal
    from autotrade.models import AutoTrade

    u_full = User.objects.create_user("pfull")
    _tracker_profile(u_full, max_open=2)
    AutoTrade.objects.create(user=u_full, index="NIFTY", strike=23100,
                             option_type="CE", paper_trade=True, status="OPEN",
                             instrument_token="NSE_FO|100", product_type="MIS")
    AutoTrade.objects.create(user=u_full, index="NIFTY", strike=23350,
                             option_type="PE", paper_trade=True, status="OPEN",
                             instrument_token="NSE_FO|101", product_type="NRML")

    # A second user below the limit proves the gate is per-user, not global.
    u_ok = User.objects.create_user("pok")
    _tracker_profile(u_ok, max_open=2)

    with patch("autotrade.services.engine_weights.get_engine_weight",
               return_value={"weight": 1, "reason": ""}), \
         patch("autotrade.tasks._get_live_ltp", return_value=105.0):
        result = paper_trade_signal.run(
            index="NIFTY", strike=23250, option_type="CE",
            entry_price=105, sl_price=78, target_price=140,
        )

    assert "created 1" in str(result)
    # Full user got NO new trade; under-limit user did.
    assert AutoTrade.objects.filter(user=u_full).count() == 2
    assert AutoTrade.objects.filter(user=u_ok, strike=23250).count() == 1


@pytest.mark.django_db
def test_paper_trade_signal_existing_dedupe_still_holds():
    """Same strike+type+day dedupe still blocks even when slots are free."""
    from django.contrib.auth.models import User
    from autotrade.tasks import paper_trade_signal
    from autotrade.models import AutoTrade

    u = User.objects.create_user("pdedupe")
    _tracker_profile(u, max_open=2)
    AutoTrade.objects.create(user=u, index="NIFTY", strike=23250,
                             option_type="CE", paper_trade=True, status="OPEN",
                             instrument_token="NSE_FO|100", product_type="MIS")

    with patch("autotrade.services.engine_weights.get_engine_weight",
               return_value={"weight": 1, "reason": ""}), \
         patch("autotrade.tasks._get_live_ltp", return_value=105.0):
        result = paper_trade_signal.run(
            index="NIFTY", strike=23250, option_type="CE",
            entry_price=105, sl_price=78, target_price=140,
        )

    assert "created 0" in str(result)
    assert AutoTrade.objects.filter(user=u, strike=23250).count() == 1


def _pending_signal(entry_lo=100, entry_hi=110, sl=80, t1=140, t2=170):
    from accounts.models import TradeSignal
    from django.utils import timezone

    return TradeSignal.objects.create(
        index="NIFTY", direction="CE", outcome="PENDING",
        strategy_source="SCALP", confidence="HIGH", confidence_score=70,
        spot=23000, atm=23000, strike=23000,
        expiry=timezone.localdate() + timedelta(days=5),
        instrument_key="NSE_FO|23000",
        entry_lo=entry_lo, entry_hi=entry_hi, stop_loss=sl,
        target1=t1, target2=t2, vix=13, pcr=0.9,
        generated_at=timezone.now(),
    )


@pytest.mark.django_db
def test_loss_note_below_entry_low_not_stop_loss_hit():
    """EOD close between SL and entry_lo → LOSS, but the note must say
    'closed below entry zone', never 'Stop-loss hit' (signals 43/52 class)."""
    from accounts.tasks import resolve_signal_outcomes
    from datetime import date

    # SL 95 sits inside the 12% intraday cap (mid 105 → ≥92.4); close 97 is
    # between SL and entry_lo
    sig = _pending_signal(entry_lo=100, entry_hi=110, sl=95, t1=140, t2=170)
    future_exp = date(2026, 10, 5)

    with patch("optionchain.services._fetch_live_spot_and_vix",
               return_value=(23000.0, 13.0)), \
         patch("optionchain.services._next_expiry", return_value=future_exp), \
         patch("accounts.tasks._check_intraday_sl_hit", return_value=(False, None)), \
         patch("accounts.tasks._live_strike_ltp", return_value=97.0):
        resolve_signal_outcomes()

    sig.refresh_from_db()
    assert sig.outcome == "LOSS"  # classification/schema unchanged
    assert "Stop-loss hit" not in sig.resolution_note
    assert "below entry zone" in sig.resolution_note
    assert "not hit" in sig.resolution_note


@pytest.mark.django_db
def test_loss_note_genuine_sl_breach_keeps_wording():
    """EOD close ≤ SL → LOSS and the note still says 'Stop-loss hit'."""
    from accounts.tasks import resolve_signal_outcomes
    from datetime import date

    sig = _pending_signal(entry_lo=100, entry_hi=110, sl=80, t1=140, t2=170)
    future_exp = date(2026, 10, 5)

    with patch("optionchain.services._fetch_live_spot_and_vix",
               return_value=(23000.0, 13.0)), \
         patch("optionchain.services._next_expiry", return_value=future_exp), \
         patch("accounts.tasks._check_intraday_sl_hit", return_value=(False, None)), \
         patch("accounts.tasks._live_strike_ltp", return_value=70.0):
        resolve_signal_outcomes()

    sig.refresh_from_db()
    assert sig.outcome == "LOSS"
    assert "Stop-loss hit" in sig.resolution_note


@pytest.mark.django_db
def test_loss_note_stop_hunt_intraday_keeps_sl_wording():
    """Intraday stop-hunt (SL hit then market reversed) → LOSS, SL wording kept."""
    from accounts.tasks import resolve_signal_outcomes
    from datetime import date

    sig = _pending_signal(entry_lo=100, entry_hi=110, sl=80, t1=140, t2=170)
    future_exp = date(2026, 10, 5)

    with patch("optionchain.services._fetch_live_spot_and_vix",
               return_value=(23000.0, 13.0)), \
         patch("optionchain.services._next_expiry", return_value=future_exp), \
         patch("accounts.tasks._check_intraday_sl_hit",
               return_value=(True, 60.0)), \
         patch("accounts.tasks._live_strike_ltp", return_value=160.0):
        resolve_signal_outcomes()

    sig.refresh_from_db()
    assert sig.outcome == "LOSS"
    assert sig.failure_reason == "STOP_HUNT"
    assert "Stop-loss hit" in sig.resolution_note or "Stop-hunt" in sig.resolution_note