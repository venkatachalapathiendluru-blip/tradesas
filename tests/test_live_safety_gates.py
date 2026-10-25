"""Real-money safety gates added before first live day (2026-09-30)."""

from types import SimpleNamespace
from unittest import mock

import pytest

from autotrade import tasks


class _Adapter:
    def __init__(self, cancel_ok):
        self.cancel_ok = cancel_ok
        self.sells = 0

    def cancel_order(self, order_id):
        if isinstance(self.cancel_ok, Exception):
            raise self.cancel_ok
        return self.cancel_ok

    def place_market_sell(self, *a, **k):
        self.sells += 1
        return "SELL-1"


def _trade():
    return SimpleNamespace(
        id=1, paper_trade=False, sl_order_id="SL-1", instrument_token="NSE_FO|1",
        product_type="MIS", notes="", user=SimpleNamespace(autotrade_profile=object()),
        remaining_open_qty=lambda: 65, save=lambda **k: None,
    )


@pytest.mark.parametrize("cancel", [False, True, RuntimeError("order already complete")])
def test_non_upstox_exit_sends_nothing_and_never_closes(cancel):
    """A broker whose books this app can't read: no cancel, no SELL, the trade
    is never CLOSED on an accepted order (was: cancel → SELL → closed)."""
    from autotrade.services.live_exit import BLOCKED, ExitNotConfirmed

    ad = _Adapter(cancel)
    with mock.patch("autotrade.services.broker_adapter.get_broker_adapter", return_value=ad):
        with pytest.raises(ExitNotConfirmed) as exc:
            tasks._execute_live_market_exit(_trade(), 100.0)
    assert exc.value.result.state == BLOCKED
    assert ad.sells == 0


def test_fast_live_bracket_blocked_in_code():
    from autotrade.services.live_policy import live_path_block

    assert "fast-engine live bracket is blocked" in live_path_block("fast_engine")


@pytest.mark.parametrize(
    "hh,mm,wd,ok",
    [(9, 19, 2, False), (9, 20, 2, True), (14, 30, 2, True), (14, 31, 2, False),
     (15, 10, 2, False), (11, 0, 5, False)],
)
def test_live_entry_window(hh, mm, wd, ok):
    import datetime as dt
    import pytz

    base = dt.datetime(2026, 9, 28, hh, mm) + dt.timedelta(days=wd)  # 28 Sep = Monday
    ist = pytz.timezone("Asia/Kolkata").localize(base)
    with mock.patch("autotrade.tasks.timezone.now", return_value=ist):
        assert tasks._live_entry_window_open() is ok


def test_fast_live_bracket_off_by_default():
    from django.conf import settings

    assert settings.AUTOTRADE_FAST_LIVE_BRACKET is False


def test_one_lot_risk_above_daily_limit_is_skipped():
    """NIFTY CE ₹219.5 × 65 with SL 25% risks ₹3,567 > ₹3,000 limit → no trade."""
    profile = SimpleNamespace(
        user=SimpleNamespace(username="u"), paper_mode=True,
        can_trade=lambda: (True, ""), index_list=lambda: ["NIFTY"],
        min_confidence="HIGH", daily_loss_limit=3000, lots_per_trade=1,
    )
    with mock.patch("autotrade.services.buyer_protection.risk_based_lots") as sizer:
        tasks._execute_for_user(
            profile, "NSE_FO|1", 65, "NIFTY", 22700, "CE",
            219.5, 164.6, 302.9, "HIGH", "sig",
        )
    sizer.assert_not_called()  # returned before sizing / any order


def test_eod_close_runs_before_upstox_square_off_and_resolution_after_close():
    from django.conf import settings

    sched = {v["task"]: v["schedule"] for v in settings.CELERY_BEAT_SCHEDULE.values()}
    eod = sched["autotrade.eod_close_all"]
    assert eod.hour == {15} and max(eod.minute) < 25   # Upstox F&O square-off 15:25
    res = sched["accounts.resolve_signal_outcomes"]
    assert res.hour == {15} and min(res.minute) > 40   # NSE F&O close 15:40
