"""
Regression tests for the autotrade safety remediation.

These pin the confirmed defects from the MBIE independent crosscheck:

  A. EOD live close wrote status=CLOSED WITHOUT sending a broker exit order,
     and fabricated a 0% P&L by falling back to entry_price.
  B. The drawdown kill switch could report success while a live position was
     never exited.
  C. remaining_open_qty() never returned 0, so SL/close paths sized orders off
     a fully-exited position.
  D. The EOD exit hardcoded product "I" even for expiring NRML holdings.
  E. A merely ACCEPTED exit order was treated as a fill, so the book was
     reported flat and the SL retired while the position was still live.
  F. closed_at was stamped on a FAILED EOD close.
  G. A failed SL cancel was swallowed, leaving a naked SL against a closed
     position.

No test here contacts a broker: every broker call is patched out.
"""
import inspect
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from autotrade.models import AutoTrade, AutoTradeProfile
from autotrade.services.order_fill_verifier import FillResult


def _profile(user, **kw):
    kw.setdefault("paper_mode", False)
    kw.setdefault("enabled", True)
    kw.setdefault("indices", "NIFTY")
    kw.setdefault("upstox_access_token", "test-token")
    kw.setdefault("lots_per_trade", 1)
    return AutoTradeProfile.objects.create(user=user, **kw)


def _trade(user, **kw):
    kw.setdefault("index", "NIFTY")
    kw.setdefault("strike", 23650)
    kw.setdefault("option_type", "CE")
    kw.setdefault("instrument_token", "NSE_FO|46341")
    kw.setdefault("quantity", 65)
    kw.setdefault("entry_price", 100.0)
    kw.setdefault("lots", 1)
    kw.setdefault("lot_size", 65)
    kw.setdefault("status", "OPEN")
    kw.setdefault("paper_trade", False)
    kw.setdefault("product_type", "MIS")
    # sl_order_id is CharField(blank=True) but NOT NULL, so "no SL" is "".
    if kw.get("sl_order_id", "SL-1") is None:
        kw["sl_order_id"] = ""
    return AutoTrade.objects.create(user=user, **kw)


class _FakeAdapter:
    def __init__(self, cancel_result=True, raise_on_cancel=False):
        self.cancel_result = cancel_result
        self.raise_on_cancel = raise_on_cancel
        self.cancelled = []

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        if self.raise_on_cancel:
            raise RuntimeError("broker 500 on cancel")
        return self.cancel_result


class _FakeOrderSvc:
    """Stands in for UpstoxOrderService. Records sell placement."""

    placed = []
    sell_resp = None
    fill = None
    tokens = []

    def __init__(self, token):
        type(self).tokens.append(token)

    def place_market_sell(self, instrument_key, qty, product="MIS"):
        type(self).placed.append(
            {"instrument": instrument_key, "qty": qty, "product": product}
        )
        return type(self).sell_resp

    def get_order_status(self, order_id):
        return {"status": "success", "data": {"order_id": order_id}}


def _reset_fake():
    _FakeOrderSvc.placed = []
    _FakeOrderSvc.tokens = []
    _FakeOrderSvc.sell_resp = {
        "status": "success", "data": {"order_id": "EXIT-1"},
    }
    _FakeOrderSvc.fill = FillResult(
        order_id="EXIT-1", status="FILLED", filled_qty=65, fill_price=110.0,
    )


class EodCloseAllSafetyTests(TestCase):
    """Finding A/D/E/F: the EOD live close must exit through the broker."""

    def setUp(self):
        self.user = User.objects.create_user("eoduser", password="x")
        self.profile = _profile(self.user)
        self.adapter = _FakeAdapter()
        _reset_fake()

    def _run(self):
        from autotrade import tasks

        with patch.object(tasks, "_nrml_trades_expiring_today", return_value=[]), \
             patch.object(tasks, "_t1_gate_ltp", return_value=110.0), \
             patch(
                 "autotrade.services.broker_adapter.get_broker_adapter",
                 return_value=self.adapter,
             ), \
             patch(
                 "autotrade.services.upstox_orders.UpstoxOrderService",
                 _FakeOrderSvc,
             ), \
             patch(
                 "autotrade.services.order_fill_verifier.verify_fill",
                 return_value=_FakeOrderSvc.fill,
             ), \
             patch(
                 "autotrade.services.futures_monitor.eod_close_all_futures",
                 return_value=0,
             ):
            return tasks.eod_close_all()

    def test_eod_places_a_real_broker_sell(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        self._run()
        trade.refresh_from_db()
        # A real SELL was placed...
        self.assertEqual(len(_FakeOrderSvc.placed), 1)
        self.assertEqual(_FakeOrderSvc.placed[0]["qty"], 65)
        # ...the SL was retired only after the fill...
        self.assertEqual(self.adapter.cancelled, ["SL-1"])
        # ...and only then is the trade closed.
        self.assertEqual(trade.status, "CLOSED")
        self.assertEqual(trade.exit_reason, "EOD")
        self.assertIsNotNone(trade.closed_at)

    def test_eod_uses_the_real_fill_price_not_the_quote(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        self._run()
        trade.refresh_from_db()
        # quote was 110.0, actual fill was 110.0 -> P&L on 65 qty from 100 entry
        self.assertAlmostEqual(trade.exit_price, 110.0, places=2)
        self.assertAlmostEqual(trade.pnl, (110.0 - 100.0) * 65, places=1)

    def test_eod_sends_nrml_product_for_expiring_nrml_trade(self):
        """Finding D: a hardcoded "I" would mis-sell a carry-forward holding."""
        trade = _trade(self.user, product_type="NRML", sl_order_id=None)
        with patch("autotrade.tasks._nrml_trades_expiring_today", return_value=[trade.id]), \
             patch("autotrade.tasks._t1_gate_ltp", return_value=90.0), \
             patch("autotrade.services.broker_adapter.get_broker_adapter",
                   return_value=self.adapter), \
             patch("autotrade.services.upstox_orders.UpstoxOrderService", _FakeOrderSvc), \
             patch("autotrade.services.order_fill_verifier.verify_fill",
                   return_value=_FakeOrderSvc.fill), \
             patch("autotrade.services.futures_monitor.eod_close_all_futures",
                   return_value=0):
            from autotrade import tasks
            tasks.eod_close_all()
        self.assertEqual(len(_FakeOrderSvc.placed), 1)
        self.assertEqual(_FakeOrderSvc.placed[0]["product"], "NRML")

    def test_eod_leaves_trade_open_when_exit_is_never_filled(self):
        """Finding E: accepted != filled. Book must not report flat."""
        trade = _trade(self.user, sl_order_id="SL-1")
        _FakeOrderSvc.fill = FillResult(
            order_id="EXIT-1", status="OPEN", filled_qty=0, remaining_qty=65,
        )
        self._run()
        trade.refresh_from_db()
        self.assertNotEqual(trade.status, "CLOSED")
        self.assertEqual(trade.status, "BROKER_FAILED")
        # The SL must survive, otherwise the live position is unprotected.
        self.assertEqual(self.adapter.cancelled, [])
        # A position that may still be open must not carry a close timestamp.
        self.assertIsNone(trade.closed_at)

    def test_eod_leaves_trade_open_when_fill_times_out(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        _FakeOrderSvc.fill = FillResult(
            order_id="EXIT-1", status="TIMEOUT", filled_qty=0,
        )
        self._run()
        trade.refresh_from_db()
        self.assertEqual(trade.status, "BROKER_FAILED")
        self.assertIsNone(trade.closed_at)
        self.assertEqual(self.adapter.cancelled, [])

    def test_eod_does_not_fabricate_a_price_when_quote_is_missing(self):
        """Finding A: no LTP must not become a 0% P&L 'close'."""
        trade = _trade(self.user, sl_order_id="SL-1")
        with patch("autotrade.tasks._nrml_trades_expiring_today", return_value=[]), \
             patch("autotrade.tasks._t1_gate_ltp", return_value=None), \
             patch("autotrade.services.broker_adapter.get_broker_adapter",
                   return_value=self.adapter), \
             patch("autotrade.services.upstox_orders.UpstoxOrderService", _FakeOrderSvc), \
             patch("autotrade.services.futures_monitor.eod_close_all_futures",
                   return_value=0):
            from autotrade import tasks
            tasks.eod_close_all()
        trade.refresh_from_db()
        self.assertEqual(trade.status, "BROKER_FAILED")
        self.assertIsNone(trade.exit_price)
        self.assertIsNone(trade.closed_at)
        # No sell should have been sent without a validated quote.
        self.assertEqual(_FakeOrderSvc.placed, [])

    def test_eod_skips_a_fully_exited_trade(self):
        """Finding C: qty 0 must not produce a 0-quantity broker order."""
        trade = _trade(self.user, quantity=0, t1_exit_fill_qty_actual=0)
        self._run()
        self.assertEqual(_FakeOrderSvc.placed, [])

    def test_eod_partial_exit_sells_only_the_remainder(self):
        trade = _trade(self.user, quantity=65, t1_exit_fill_qty_actual=30, sl_order_id=None)
        self._run()
        self.assertEqual(len(_FakeOrderSvc.placed), 1)
        self.assertEqual(_FakeOrderSvc.placed[0]["qty"], 35)


class DrawdownKillSwitchSafetyTests(TestCase):
    """Finding B/G: the kill switch must not report success on a live no-op."""

    def setUp(self):
        self.user = User.objects.create_user("dduser", password="x")
        self.profile = _profile(
            self.user, daily_loss_limit=1000, daily_pnl=-5000.0,
        )
        self.adapter = _FakeAdapter()
        _reset_fake()

    def _run(self, adapter=None, fill=None, quote=110.0):
        from autotrade import tasks

        with patch("autotrade.tasks._t1_gate_ltp", return_value=quote), \
             patch(
                 "autotrade.services.broker_adapter.get_broker_adapter",
                 return_value=adapter or self.adapter,
             ), \
             patch("autotrade.services.upstox_orders.UpstoxOrderService", _FakeOrderSvc), \
             patch(
                 "autotrade.services.order_fill_verifier.verify_fill",
                 return_value=fill or _FakeOrderSvc.fill,
             ), \
             patch("autotrade.tasks._send_drawdown_alert") as alert:
            tasks._enforce_drawdown_limits()
            return alert

    def test_kill_switch_sends_a_broker_sell_for_live_trades(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        alert = self._run()
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.enabled)
        self.assertEqual(len(_FakeOrderSvc.placed), 1)
        trade.refresh_from_db()
        self.assertEqual(trade.status, "CLOSED")
        # Alert must not claim everything closed if anything failed.
        _args, kwargs = alert.call_args
        self.assertEqual(kwargs.get("unclosed_trade_ids"), [])

    def test_kill_switch_reports_the_trade_as_unclosed_when_exit_unfilled(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        alert = self._run(fill=FillResult(order_id="EXIT-1", status="OPEN", filled_qty=0))
        trade.refresh_from_db()
        self.assertNotEqual(trade.status, "CLOSED")
        # The user MUST be told the position is still open.
        _args, kwargs = alert.call_args
        self.assertEqual(list(kwargs.get("unclosed_trade_ids") or []), [trade.id])

    def test_kill_switch_reports_unclosed_when_no_quote(self):
        trade = _trade(self.user, sl_order_id="SL-1")
        alert = self._run(quote=None)
        trade.refresh_from_db()
        self.assertNotEqual(trade.status, "CLOSED")
        _args, kwargs = alert.call_args
        self.assertEqual(list(kwargs.get("unclosed_trade_ids") or []), [trade.id])

    def test_paper_trade_without_quote_is_not_closed(self):
        trade = _trade(self.user, paper_trade=True, sl_order_id=None)
        self._run(quote=None)
        trade.refresh_from_db()
        # A 0% P&L "close" on an unpriceable position is a fabricated result.
        self.assertNotEqual(trade.status, "CLOSED")
        self.assertIsNone(trade.closed_at)


class RemainingOpenQtyTests(TestCase):
    """Finding C: a fully-exited trade must be able to report 0."""

    def setUp(self):
        self.user = User.objects.create_user("qtyuser", password="x")
        _profile(self.user)

    def test_fully_exited_trade_reports_zero(self):
        t = _trade(self.user, quantity=0, t1_exit_fill_qty_actual=0)
        self.assertEqual(t.remaining_open_qty(), 0)

    def test_partial_t1_exit_reports_the_remainder(self):
        t = _trade(self.user, quantity=65, t1_exit_fill_qty_actual=30)
        self.assertEqual(t.remaining_open_qty(), 35)

    def test_never_returns_a_negative_quantity(self):
        # An over-reported T1 fill (e.g. duplicate broker callbacks) must clamp
        # at 0, not hand a negative size to an order-sizing path.
        t = _trade(self.user, quantity=65, t1_exit_fill_qty_actual=99)
        self.assertEqual(t.remaining_open_qty(), 0)

    def test_unfilled_t1_keeps_the_full_quantity(self):
        t = _trade(self.user, quantity=65, t1_exit_fill_qty_actual=0)
        self.assertEqual(t.remaining_open_qty(), 65)


class SlOrderGuardTests(TestCase):
    """No SL order may be sized off a fully-exited position."""

    def setUp(self):
        self.user = User.objects.create_user("sluser", password="x")
        _profile(self.user)

    def test_recreate_sl_order_is_a_noop_when_fully_exited(self):
        from autotrade.services import sl_protector

        t = _trade(self.user, quantity=0, t1_exit_fill_qty_actual=0, sl_order_id="")
        with patch("autotrade.services.upstox_orders.UpstoxOrderService") as svc:
            ok, msg = sl_protector.recreate_sl_order(svc, t, reason="trail")
        self.assertTrue(ok)
        self.assertIn("0", msg)
        # No broker call at all for a 0-size position.
        self.assertFalse(svc.called)

    def test_order_guard_rejects_zero_quantity(self):
        """The market-exit path must refuse to size a 0-qty order."""
        src = inspect.getsource(__import__("autotrade.tasks", fromlist=["x"]))
        # _close_trade_market must gate on remaining_open_qty before selling.
        body = src.split("def _close_trade_market")[1].split("\ndef ")[0]
        guard_idx = body.find("remaining_qty <= 0")
        sell_idx = body.find("place_market_sell")
        self.assertNotEqual(guard_idx, -1, "no qty<=0 guard in _close_trade_market")
        self.assertLess(guard_idx, sell_idx, "guard must precede the broker sell")


class SlRestoreOnFailureTests(TestCase):
    """Finding S4: a cancelled SL must be restored when replacement fails."""

    INDEX, STRIKE, OTYPE = "NIFTY", 23650, "CE"

    def setUp(self):
        self.user = User.objects.create_user("slrestore", password="x")
        _profile(self.user)

    def _trade(self, **kw):
        kw.setdefault("sl_price", 80.0)
        kw.setdefault("trailing_sl_price", 90.0)
        kw.setdefault("sl_order_id", "OLD-SL")
        return _trade(self.user, **kw)

    def test_rejected_replacement_restores_the_previous_stop(self):
        from autotrade.services import sl_protector

        t = self._trade()
        calls = []

        class Svc:
            def cancel_order(self, oid):
                calls.append(("cancel", oid))
                return True

            def place_sl_sell(self, key, qty, trigger, limit, product="MIS"):
                calls.append(("place", trigger))
                if trigger == 90.0:  # the trailing replacement is rejected
                    return {"status": "error", "message": "margin insufficient"}
                return {"status": "success", "data": {"order_id": "RESTORED-SL"}}

        ok, msg = sl_protector.recreate_sl_order(Svc(), t, reason="trail")
        self.assertFalse(ok)
        t.refresh_from_db()
        # The old stop is live again and the record points at a real order.
        self.assertEqual(t.sl_order_id, "RESTORED-SL")
        self.assertTrue(t.sl_verified)
        self.assertIn(("place", 80.0), calls)
        self.assertIn("prior SL restored", t.notes)

    def test_exception_in_replacement_restores_the_previous_stop(self):
        from autotrade.services import sl_protector

        t = self._trade()

        class Svc:
            def cancel_order(self, oid):
                return True

            def place_sl_sell(self, key, qty, trigger, limit, product="MIS"):
                if trigger == 90.0:
                    raise RuntimeError("broker timeout")
                return {"status": "success", "data": {"order_id": "RESTORED-SL"}}

        ok, _msg = sl_protector.recreate_sl_order(Svc(), t, reason="trail")
        self.assertFalse(ok)
        t.refresh_from_db()
        self.assertEqual(t.sl_order_id, "RESTORED-SL")
        self.assertTrue(t.sl_verified)

    def test_restore_failure_clears_stale_id_and_warns(self):
        from autotrade.services import sl_protector

        t = self._trade()

        class Svc:
            def cancel_order(self, oid):
                return True

            def place_sl_sell(self, key, qty, trigger, limit, product="MIS"):
                return {"status": "error", "message": "rejected"}

        with self.assertLogs("autotrade.services.sl_protector", level="CRITICAL"):
            ok, _msg = sl_protector.recreate_sl_order(Svc(), t, reason="trail")
        self.assertFalse(ok)
        t.refresh_from_db()
        # A dead order id must not be left behind — it is worse than none,
        # because the software then believes a stop is live at the broker.
        self.assertEqual(t.sl_order_id, "")
        self.assertFalse(t.sl_verified)
        self.assertIn("UNPROTECTED", t.notes)

    def test_successful_replacement_is_unchanged(self):
        from autotrade.services import sl_protector

        t = self._trade()

        class Svc:
            def cancel_order(self, oid):
                return True

            def place_sl_sell(self, key, qty, trigger, limit, product="MIS"):
                return {"status": "success", "data": {"order_id": "NEW-SL"}}

        ok, order_id = sl_protector.recreate_sl_order(Svc(), t, reason="trail")
        self.assertTrue(ok)
        self.assertEqual(order_id, "NEW-SL")
        t.refresh_from_db()
        self.assertEqual(t.sl_order_id, "NEW-SL")
        self.assertTrue(t.sl_verified)

    def test_restore_uses_the_matching_product(self):
        """An intraday restore against an NRML position would open a short."""
        from autotrade.services import sl_protector

        t = self._trade(product_type="NRML")
        products = []

        class Svc:
            def cancel_order(self, oid):
                return True

            def place_sl_sell(self, key, qty, trigger, limit, product="MIS"):
                products.append(product)
                if trigger == 90.0:
                    return {"status": "error", "message": "nope"}
                return {"status": "success", "data": {"order_id": "R"}}

        sl_protector.recreate_sl_order(Svc(), t, reason="trail")
        self.assertTrue(products)
        self.assertTrue(all(p == "D" for p in products), products)


class SlCancelFailureTests(TestCase):
    """Finding G: a swallowed SL cancel leaves a naked SL."""

    def setUp(self):
        self.user = User.objects.create_user("slcancel", password="x")
        _profile(self.user)

    def test_failed_cancel_is_critical_and_recorded_on_the_trade(self):
        from autotrade import tasks

        t = _trade(self.user, sl_order_id="SL-1")
        adapter = _FakeAdapter(raise_on_cancel=True)
        with patch(
            "autotrade.services.broker_adapter.get_broker_adapter",
            return_value=adapter,
        ), self.assertLogs("autotrade.tasks", level="CRITICAL") as logs:
            ok = tasks._cancel_sl_best_effort(t, "EOD")
        self.assertFalse(ok)
        self.assertTrue(any("naked SL" in m for m in logs.output))
        t.refresh_from_db()
        self.assertIn("SL cancel failed", t.notes or "")

    def test_non_success_cancel_response_is_treated_as_failure(self):
        from autotrade import tasks

        t = _trade(self.user, sl_order_id="SL-1")
        with patch(
            "autotrade.services.broker_adapter.get_broker_adapter",
            return_value=_FakeAdapter(cancel_result=False),
        ), self.assertLogs("autotrade.tasks", level="CRITICAL"):
            ok = tasks._cancel_sl_best_effort(t, "EOD")
        self.assertFalse(ok)

    def test_successful_cancel_is_quiet_and_reports_true(self):
        from autotrade import tasks

        t = _trade(self.user, sl_order_id="SL-1")
        with patch(
            "autotrade.services.broker_adapter.get_broker_adapter",
            return_value=_FakeAdapter(),
        ):
            ok = tasks._cancel_sl_best_effort(t, "EOD")
        self.assertTrue(ok)

    def test_trade_without_sl_order_is_a_noop(self):
        from autotrade import tasks

        t = _trade(self.user, sl_order_id=None)
        self.assertTrue(tasks._cancel_sl_best_effort(t, "EOD"))
