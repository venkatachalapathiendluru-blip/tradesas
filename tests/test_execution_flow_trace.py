"""
End-to-end trace of the automatic paper-trading flow (run with -s to read it):

  signal fires -> paper_trade_signal fan-out -> per-user gates -> fills at the
  verified quote -> monitor (_check_trade) manages T1 half-exit, trailing stop,
  target, stop loss and the time stop.

Asserts the behaviour the platform promises, user by user.
"""
import datetime
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User

SIG_KW = dict(index="NIFTY", direction="CE", strategy_source="TREND", confidence="HIGH", confidence_score=80,
              spot=24200, atm=24200, strike=24200, entry_lo=100, entry_hi=110, stop_loss=75,
              target1=120, target2=135, expiry=date(2026, 9, 29), instrument_key="NSE_FO|69797", lot_size=65)
QUOTE = {"instrument_key": "NSE_FO|69797", "expiry": "29-SEP-2026", "source": "upstox", "data_source": "upstox",
         "received_at": "2026-09-25T10:05:00+05:30", "age_s": 2.0, "provenance": "REAL_LIVE",
         "identity_verified": True, "ltp": 108.0}


def _user(name, **p):
    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user(name, password="x")
    pr, _ = AutoTradeProfile.objects.get_or_create(user=u)
    defaults = dict(paper_mode=True, enabled=False, virtual_balance=1_000_000, lots_per_trade=1,
                    max_open_trades=5, indices="NIFTY,SENSEX,BANKNIFTY", min_confidence="HIGH",
                    signal_sources="TREND")
    for k, v in {**defaults, **p}.items():
        setattr(pr, k, v)
    pr.save()
    return u, pr


def _tick(trade, ltp):
    from autotrade import tasks

    with patch.object(tasks, "_ltp_and_quote", return_value=(ltp, {})):
        tasks._check_trade(trade)
    trade.refresh_from_db()
    return trade


def _state(t):
    return f"{t.status:6s} half={t.half_exited!s:5s} sl={t.trailing_sl_price or t.sl_price} exit={t.exit_price} {t.exit_reason or ''}"


@pytest.fixture
def fanout(db, monkeypatch):
    from accounts.models import TradeSignal
    from autotrade.tasks import paper_trade_signal

    monkeypatch.setattr("autotrade.services.engine_weights.get_engine_weight", lambda *a, **k: {"weight": 1, "reason": ""})
    monkeypatch.setattr("autotrade.tasks._quote_from_paper_cache", lambda *a, **k: (108.0, QUOTE))
    users = {
        "A all-sources/MEDIUM+": _user("fa", signal_sources="TREND,SCALP,VOLPROFILE,SMARTMONEY,OCCHAIN", min_confidence="MEDIUM"),
        "B TREND/NIFTY/HIGH": _user("fb", indices="NIFTY"),
        "C SENSEX-only": _user("fc", indices="SENSEX"),
        "D goal reached": _user("fd", daily_profit_target=Decimal("500")),
        "E SCALP-only": _user("fe", signal_sources="SCALP"),
    }
    from django.utils import timezone

    d = users["D goal reached"][1]
    d.pnl_reset_date, d.daily_pnl = timezone.now().date(), Decimal("750")
    d.save()
    sig = TradeSignal.objects.create(**SIG_KW)
    res = paper_trade_signal.run(index="NIFTY", strike=24200, option_type="CE", entry_price=100, sl_price=75,
                                 target_price=135, target1_price=120, signal_ref=f"TradeSignal:{sig.pk}",
                                 expiry="2026-09-29", instrument_key="NSE_FO|69797", lot_size=65)
    return users, sig, res


def test_fanout_respects_each_users_settings(fanout):
    from autotrade.models import AutoTrade

    users, sig, res = fanout
    print("\n== FAN-OUT of one NIFTY CE TREND/HIGH signal ==")
    got = {}
    for label, (u, _) in users.items():
        t = AutoTrade.objects.filter(user=u, signal_ref=f"TradeSignal:{sig.pk}").first()
        got[label] = t
        print(f"  {label:26s} -> " + (f"TRADE #{t.id} entry {t.entry_price} sl {t.sl_price} qty {t.quantity}" if t else "skipped"))
    assert got["A all-sources/MEDIUM+"] and got["B TREND/NIFTY/HIGH"]
    assert not got["C SENSEX-only"] and not got["D goal reached"] and not got["E SCALP-only"]
    assert got["A all-sources/MEDIUM+"].entry_price == Decimal("108.00") == got["B TREND/NIFTY/HIGH"].entry_price  # verified quote, not signal mid
    assert got["A all-sources/MEDIUM+"].paper_trade is True


def test_trade_lifecycle_paths(db):
    from autotrade.models import AutoTrade

    u, _ = _user("life")
    def mk(**kw):
        base = dict(user=u, index="NIFTY", strike=24200, option_type="CE", lots=1, lot_size=65, quantity=65,
                    entry_price=Decimal("108"), sl_price=Decimal("81"), t1_price=Decimal("120"), target_price=Decimal("135"),
                    paper_trade=True, product_type="MIS", status="OPEN", signal_ref="TradeSignal:1")
        base.update(kw)
        return AutoTrade.objects.create(**base)

    print("\n== PATH 1: runs to target one, half booked, then trails ==")
    t = mk(); 
    for ltp in (110, 119, 121, 126, 118, 112):
        _tick(t, ltp); print(f"  ltp {ltp:>5} -> {_state(t)}")
    assert t.half_exited and t.status == "CLOSED" and t.exit_reason == "TRAIL_SL" and float(t.exit_price) >= 108   # never worse than cost after T1

    print("== PATH 2: through the final target — paper runner rides, then trails out ==")
    t = mk()
    for ltp in (121, 136, 160, 139):
        _tick(t, ltp); print(f"  ltp {ltp:>5} -> {_state(t)}")
    # exit v2 (21 Oct 2026): no flat close at T2; the trail (12 % below 160 = 140.8) closes it
    assert t.status == "CLOSED" and t.exit_reason == "TRAIL_SL" and float(t.exit_price) >= 135

    print("== PATH 3: stop loss ==")
    t = mk()
    for ltp in (104, 90, 80):
        _tick(t, ltp); print(f"  ltp {ltp:>5} -> {_state(t)}")
    assert t.status == "CLOSED" and t.exit_reason == "SL"

    print("== PATH 4: stagnant 50 min -> time stop ==")
    t = mk()
    AutoTrade.objects.filter(pk=t.pk).update(created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=50))
    t.refresh_from_db()
    _tick(t, 109); print(f"  ltp   109 -> {_state(t)}")
    assert t.status == "CLOSED" and t.exit_reason == "TIMESTOP"
