"""H-2: a signal's exit_price follows its grade; the replaced values stay in the note."""
import datetime as dt

import pytest
from django.utils import timezone

pytestmark = [pytest.mark.django_db]


def _sig(**kw):
    from accounts.models import TradeSignal

    base = dict(index="NIFTY", direction="CE", confidence="HIGH", strike=22500, spot=22500, atm=22500,
                pcr=1.0, vix=14, entry_lo=100, entry_hi=104, stop_loss=90, target1=120, target2=140)
    base.update(kw)
    return TradeSignal.objects.create(**base)


def test_regrade_replaces_stale_exit_price_and_keeps_it_in_the_note():
    from accounts.signal_grading import apply_grade

    s = _sig(outcome="LOSS", pnl_pct=-11.8, exit_price=90.0, resolved_at=timezone.now())
    apply_grade(s, {"outcome": "EXPIRED", "pnl_pct": 2.5, "exit_price": 104.55, "note": "[graded on recorded prices: x]"})
    s.refresh_from_db()
    assert (s.outcome, s.pnl_pct, s.exit_price) == ("EXPIRED", 2.5, 104.55)
    assert "(was LOSS -11.8 exit ₹90)" in s.resolution_note


def test_grade_without_exit_price_leaves_exit_price_untouched():
    from accounts.signal_grading import apply_grade

    s = _sig(outcome="PENDING", exit_price=None)
    apply_grade(s, {"outcome": "WIN_T1", "pnl_pct": 17.6, "note": "n"})
    s.refresh_from_db()
    assert s.exit_price is None and s.outcome == "WIN_T1"


def test_every_grade_constructor_reports_its_exit_price(monkeypatch):
    from types import SimpleNamespace

    from accounts import signal_grading as g

    sig = SimpleNamespace(target2=140, entry_lo=100, entry_hi=104, stop_loss=90, target1=120, direction="CE",
                          index="NIFTY", strike=22500, expiry=dt.date(2026, 10, 14), strategy_source="TREND",
                          generated_at=timezone.now() - dt.timedelta(days=1))
    trade = SimpleNamespace(id=1, entry_price=102, quantity=65, pnl=65 * -12, exit_price=90, exit_reason="SL",
                            half_exited=False)
    assert g.grade_from_trade(sig, trade)["exit_price"] == 90

    t0 = sig.generated_at.astimezone(g.IST)
    end = g.IST.localize(dt.datetime.combine(t0.date(), g.INTRADAY_EXIT))
    for prices, outcome, exit_px in (([101, 95, 89], "LOSS", 90), ([101, 121, 141], "WIN_T2", 140),
                                     ([101, 121, 118], "WIN_T1", 120), ([101, 103, 105], "EXPIRED", 105)):
        marks = [(end - dt.timedelta(minutes=10 * (len(prices) - i)), p) for i, p in enumerate(prices)]
        monkeypatch.setattr(g, "_path", lambda *a, _m=marks: _m)
        out = g.grade_from_path(sig, now=end + dt.timedelta(minutes=1))
        assert (out["outcome"], out["exit_price"]) == (outcome, exit_px)
