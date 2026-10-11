"""Exit v2: tighter post-T1 trail + protect-winner (autotrade/services/trailing_sl.py)."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.test import override_settings

from autotrade.services import trailing_sl as ts


def _trade(paper=True, **kw):
    t = SimpleNamespace(id=1, paper_trade=paper, half_exited=False, entry_price=Decimal("100"),
                        sl_price=Decimal("75"), trailing_sl_price=None, trail_high_water=None,
                        max_favorable_ltp=None, notes="", user=None)
    t.__dict__.update(kw)
    t.save = lambda update_fields=None: None
    return t


def test_protect_moves_stop_to_entry_after_15pct():
    t = _trade(max_favorable_ltp=Decimal("116"))
    ok, _ = ts.protect_winner(t, 108)
    assert ok and float(t.trailing_sl_price) == 105.0 and "PROTECT" in t.notes


def test_protect_waits_until_up_15pct():
    t = _trade(max_favorable_ltp=Decimal("110"))
    assert ts.protect_winner(t, 108)[0] is False and t.trailing_sl_price is None


def test_protect_never_lowers_a_higher_stop_or_runs_after_t1():
    t = _trade(max_favorable_ltp=Decimal("130"), trailing_sl_price=Decimal("105"))
    assert ts.protect_winner(t, 120)[0] is False and float(t.trailing_sl_price) == 105
    t2 = _trade(max_favorable_ltp=Decimal("130"), half_exited=True)
    assert ts.protect_winner(t2, 120)[0] is False


@override_settings(EXIT_V2_LIVE=False)
def test_live_trades_keep_v1_until_enabled():
    live = _trade(paper=False, max_favorable_ltp=Decimal("130"))
    assert ts.protect_winner(live, 120)[0] is False
    live.half_exited, live.trailing_sl_price = True, Decimal("105")
    assert ts.update_trailing_sl(live, 125)[0] is False        # v1: no trail below +50%


@override_settings(EXIT_V2_LIVE=True)
def test_live_trades_use_v2_when_enabled():
    live = _trade(paper=False, half_exited=True, trailing_sl_price=Decimal("105"))
    with patch.object(ts, "_promote_on_broker") as promote:
        assert ts.update_trailing_sl(live, 125)[0] is True
    assert float(live.trailing_sl_price) == 110.0 and promote.called
