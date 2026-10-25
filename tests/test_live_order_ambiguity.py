"""Live-order ambiguity: lost replies, unknown broker state, duplicate orders.

Blockers B1 / B2 / B6 of the 22 Oct 2026 live-readiness audit, plus the five
defects found reviewing the first fix:
  1  a missing positions row was read as flat (only a listed 0 row is flat);
  2  a cancelled order with a partial fill was booked unfilled;
  3  SUBMITTING rows did not block a second manual entry (and no lock);
  4  stop replacement could leave two working stops after an unclear reply;
  5  UNKNOWN BUYs were looked up on an endpoint Upstox does not have.
and the close-state rule: a live trade is CLOSED only on broker evidence
(a confirmed fill, or a listed zero position), never on "SELL accepted".

Mock-only. ``FakeUpstox`` replaces ``upstox_orders._session`` and answers
only DOCUMENTED Upstox v2 endpoints (22 Oct 2026 docs): POST /order/place,
DELETE /order/cancel, GET /order/details, /order/retrieve-all,
/portfolio/short-term-positions, /user/get-funds-and-margin. Anything else is
a 404, so no test can lean on an endpoint that does not exist. It keeps an
order book and net positions so lost replies, late listings, partial fills
and both reply shapes (wrapped / bare list) can be played out. Any
non-loopback socket connect raises: nothing can reach a real broker.
"""
from __future__ import annotations

import json
import socket
import threading
import uuid
from types import SimpleNamespace

import pytest
import requests
import urllib3

from autotrade.services import upstox_orders

FAKE_TOKEN = "FAKE-TOKEN-do-not-log-7f3a"
KEY = "NSE_FO|1"
DOCUMENTED_GETS = {
    "/order/details", "/order/retrieve-all", "/portfolio/short-term-positions",
    "/user/get-funds-and-margin",
}


# ── fake broker ──────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body

    @property
    def text(self):
        return self._body if isinstance(self._body, str) else json.dumps(self._body)


def _ok(data):
    return (200, {"status": "success", "data": data})


class Lost:
    """The broker creates the order, then the reply is lost (``exc`` raised).
    ``hidden``: the order is not listed (book / details) until ``reveal()``."""

    def __init__(self, exc=None, hidden=False):
        self.exc = exc or requests.exceptions.ReadTimeout("read timed out")
        self.hidden = hidden


TERMINAL = {"complete", "rejected", "cancelled"}


class FakeUpstox:
    """Stands in for the requests.Session used by UpstoxOrderService."""

    def __init__(self):
        self.proxies = {}
        self.calls = []                  # (method, path, payload/params)
        self.post_effects = []           # per POST: spec / exception / Lost; then success
        self.on_post = None              # hook(payload) before answering
        self.orders_by_id = {}           # order_id → documented order fields
        self.hidden = set()
        self.held = {}                   # instrument → net qty (listed rows)
        self.positions_reply = None      # override, e.g. (500, {...})
        self.book_reply = None           # override for /order/retrieve-all
        self.book_shape = "wrapped"      # or "bare" (both shapes are documented)
        self.fill_price = 120.0
        self.next_fills = []             # per created order: (status, filled_qty)
        self.cancel_effects = []         # per DELETE: spec answered, state unchanged
        self.funds = _ok({"equity": {"available_margin": 1e7, "used_margin": 0}})
        self._n = 0
        self._lock = threading.Lock()

    def mount(self, *a, **k):
        pass

    @staticmethod
    def _answer(spec):
        if isinstance(spec, BaseException):
            raise spec
        return _Resp(*spec)

    # orders / positions
    def _default_fill(self, payload):
        if payload.get("order_type") == "MARKET":
            return "complete", int(payload["quantity"])
        if payload.get("order_type") in ("SL", "SL-M"):
            return "trigger pending", 0
        return "open", 0

    def add_order(self, order_id=None, *, side="BUY", qty=65, status="complete", filled=None,
                  order_type="MARKET", tag="", key=KEY, price=None, hidden=False):
        with self._lock:
            if order_id is None:
                self._n += 1
                order_id = f"ORD-{self._n}"
        filled = (qty if status == "complete" else 0) if filled is None else filled
        row = {
            "order_id": order_id, "instrument_token": key, "transaction_type": side,
            "order_type": order_type, "quantity": qty, "filled_quantity": filled,
            "pending_quantity": 0 if status in TERMINAL else qty - filled,
            "status": status, "tag": tag, "product": "I",
            "average_price": (self.fill_price if price is None else price) if filled else 0,
        }
        self.orders_by_id[order_id] = row
        if hidden:
            self.hidden.add(order_id)
        if filled:
            self.held[key] = self.held.get(key, 0) + (filled if side == "BUY" else -filled)
        return row

    def fill(self, order_id, qty=None, status="complete"):
        """An existing working order fills (fully or partly)."""
        o = self.orders_by_id[order_id]
        qty = o["quantity"] - o["filled_quantity"] if qty is None else qty
        o["filled_quantity"] += qty
        o["average_price"] = o["average_price"] or self.fill_price
        o["status"] = status
        o["pending_quantity"] = 0 if status in TERMINAL else o["quantity"] - o["filled_quantity"]
        self.held[o["instrument_token"]] = self.held.get(o["instrument_token"], 0) + (
            qty if o["transaction_type"] == "BUY" else -qty)

    def reveal(self):
        self.hidden.clear()

    def post(self, url, json=None, **kw):
        path = url.replace(upstox_orders.BASE, "")
        self.calls.append(("POST", path, json))
        if self.on_post:
            self.on_post(json)
        if path != "/order/place":
            return _Resp(404, {"status": "error"})
        effect = self.post_effects.pop(0) if self.post_effects else None
        if effect is not None and not isinstance(effect, Lost):
            return self._answer(effect)
        status, filled = self.next_fills.pop(0) if self.next_fills else self._default_fill(json)
        row = self.add_order(side=json["transaction_type"], qty=int(json["quantity"]), status=status,
                             filled=filled, order_type=json["order_type"], tag=json.get("tag", ""),
                             key=json["instrument_token"],
                             hidden=isinstance(effect, Lost) and effect.hidden)
        if isinstance(effect, Lost):
            raise effect.exc
        return _Resp(200, {"status": "success", "data": {"order_id": row["order_id"]}})

    def _book(self):
        return [dict(o) for oid, o in self.orders_by_id.items() if oid not in self.hidden]

    def get(self, url, params=None, **kw):
        path = url.replace(upstox_orders.BASE, "")
        self.calls.append(("GET", path, params))
        if path not in DOCUMENTED_GETS:
            return _Resp(404, {"status": "error", "message": "no such endpoint"})
        if path == "/portfolio/short-term-positions":
            if self.positions_reply is not None:
                return self._answer(self.positions_reply)
            return _Resp(*_ok([{"instrument_token": k, "quantity": q, "product": "I"}
                               for k, q in self.held.items()]))
        if path == "/order/retrieve-all":
            if self.book_reply is not None:
                return self._answer(self.book_reply)
            rows = self._book()
            return _Resp(200, rows) if self.book_shape == "bare" else _Resp(*_ok(rows))
        if path == "/order/details":
            oid = (params or {}).get("order_id")
            if oid not in self.orders_by_id or oid in self.hidden:
                return _Resp(404, {"status": "error", "message": "order not found"})
            return _Resp(*_ok(dict(self.orders_by_id[oid])))
        return self._answer(self.funds)

    def delete(self, url, params=None, **kw):
        path = url.replace(upstox_orders.BASE, "")
        self.calls.append(("DELETE", path, params))
        if self.cancel_effects:
            return self._answer(self.cancel_effects.pop(0))
        oid = (params or {}).get("order_id")
        o = self.orders_by_id.get(oid)
        if o is None or o["status"] in TERMINAL:
            return _Resp(400, {"status": "error", "message": "order not open"})
        o["status"], o["pending_quantity"] = "cancelled", 0
        return _Resp(*_ok({"order_id": oid}))

    # views over recorded calls
    def orders(self, side=None, order_type=None):
        return [
            c[2] for c in self.calls
            if c[0] == "POST" and c[1] == "/order/place"
            and (side is None or c[2].get("transaction_type") == side)
            and (order_type is None or c[2].get("order_type") == order_type)
        ]

    def deletes(self):
        return [c for c in self.calls if c[0] == "DELETE"]

    def working(self, side="SELL", order_type=None):
        return [o for o in self.orders_by_id.values()
                if o["status"] not in TERMINAL and o["transaction_type"] == side
                and (order_type is None or o["order_type"] == order_type)]


@pytest.fixture
def broker(monkeypatch):
    from autotrade.services import order_fill_verifier

    fake = FakeUpstox()
    monkeypatch.setattr(upstox_orders, "_session", lambda: fake)
    monkeypatch.setattr(order_fill_verifier, "POLL_INTERVAL_S", 0)   # no real sleeps
    real_connect = socket.socket.connect

    def loopback_only(sock, address):
        if isinstance(address, tuple) and not str(address[0]).startswith("127."):
            raise ConnectionRefusedError(f"test blocked non-loopback connect to {address[0]}")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    return fake


def _reset():
    return requests.exceptions.ConnectionError(
        urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError(104, "reset"))
    )


def _adapter():
    from autotrade.services.broker_adapter import UpstoxAdapter

    return UpstoxAdapter(SimpleNamespace(upstox_access_token=FAKE_TOKEN, broker="upstox"))


def _place(adapter):
    """Adapter call → ("id", value) or ("raised", exception class name)."""
    try:
        return "id", adapter.place_market_buy(KEY, 65)
    except Exception as exc:  # noqa: BLE001 - classification under test
        return "raised", type(exc).__name__


# ── pure helpers: reply shapes, identifiers, missing vs zero rows ───────────

@pytest.mark.parametrize("reply, ok, n", [
    pytest.param({"status": "success", "data": [{"order_id": "1"}]}, True, 1, id="wrapped"),
    pytest.param([{"order_id": "1"}, {"order_id": "2"}], True, 2, id="bare-list"),
    pytest.param({"status": "success", "data": []}, True, 0, id="wrapped-empty"),
    pytest.param([], True, 0, id="bare-empty"),
    pytest.param({"status": "error", "message": "x"}, False, 0, id="error"),
    pytest.param({"status": "success", "data": None}, False, 0, id="data-none"),
    pytest.param({"status": "success", "data": {"order_id": "1"}}, False, 0, id="data-object"),
    pytest.param([{"order_id": "1"}, "junk"], False, 0, id="non-object-row"),
    pytest.param("<html>", False, 0, id="text"),
    pytest.param(None, False, 0, id="none"),
])
def test_list_reply_shapes_fail_closed(reply, ok, n):
    from autotrade.services.order_outcome import rows_from_reply

    got_ok, rows = rows_from_reply(reply)
    assert (got_ok, len(rows)) == (ok, n)


@pytest.mark.parametrize("shape", ["wrapped", "bare"])
def test_order_book_read_accepts_both_documented_shapes(broker, shape):
    broker.book_shape = shape
    broker.add_order("A1", status="open", order_type="LIMIT")
    ok, rows = upstox_orders.UpstoxOrderService(FAKE_TOKEN).get_order_book_checked()
    assert ok and [r["order_id"] for r in rows] == ["A1"]


def test_order_book_unreadable_is_not_an_empty_book(broker):
    broker.book_reply = (500, {"status": "error"})
    assert upstox_orders.UpstoxOrderService(FAKE_TOKEN).get_order_book_checked() == (False, [])


def test_contract_identity_keeps_the_exchange():
    from autotrade.services.order_outcome import contract_id, held_quantity, same_contract

    assert contract_id("nse_fo|123") == "NSE_FO|123"
    assert contract_id("123") == ""                       # bare token: unattributable
    assert not same_contract({"instrument_token": "BSE_FO|123"}, "NSE_FO|123")
    assert not same_contract({"instrument_token": "123"}, "NSE_FO|123")
    rows = [{"instrument_token": "BSE_FO|123", "quantity": 0}]
    assert held_quantity(rows, "NSE_FO|123") is None      # other exchange: not listed
    assert held_quantity(rows, "BSE_FO|123") == 0         # listed zero row: flat
    assert held_quantity([], "NSE_FO|123") is None


def test_order_tags_are_per_trade_and_kind():
    from autotrade.services.order_outcome import order_tag

    assert order_tag("B", 42) == "TAB42" and order_tag("S", 42) == "TAS42"
    assert len(order_tag("X", 10**9)) <= 20   # the docs give no tag limit — kept short


def test_fake_broker_has_no_date_range_endpoint(broker):
    """The old fix read /order/history/date-range, which Upstox doesn't have."""
    svc = upstox_orders.UpstoxOrderService(FAKE_TOKEN)
    assert svc._get("/order/history/date-range")["status"] == "error"
    broker.add_order("A1")
    assert [r["order_id"] for r in svc.get_order_history_recent()] == ["A1"]
    assert ("GET", "/order/retrieve-all", None) in broker.calls


# ── B1: the real adapter must not turn an ambiguous submit into "" ───────────

AMBIGUOUS = [
    pytest.param(requests.exceptions.ReadTimeout("read timed out"), id="read-timeout"),
    pytest.param(_reset(), id="connection-reset-after-send"),
    pytest.param(requests.exceptions.ChunkedEncodingError("cut"), id="truncated-body"),
    pytest.param((500, {"status": "error"}), id="http-500"),
    pytest.param((503, "<html>bad gateway</html>"), id="http-503-html"),
    pytest.param((200, "<html>not json</html>"), id="200-unparseable"),
    pytest.param((200, {"status": "success", "data": {}}), id="200-success-no-order-id"),
]


@pytest.mark.parametrize("effect", AMBIGUOUS)
def test_ambiguous_buy_raises_submission_uncertain(broker, effect):
    broker.post_effects = [effect]
    assert _place(_adapter()) == ("raised", "SubmissionUncertain")
    assert len(broker.orders("BUY")) == 1                       # never retried


DEFINITE = [
    pytest.param(requests.exceptions.ConnectTimeout("connect timed out"), id="connect-timeout-not-sent"),
    pytest.param(requests.exceptions.ProxyError("proxy refused"), id="proxy-down-not-sent"),
    pytest.param((400, {"status": "error", "errors": [{"errorCode": "UDAPI100010"}]}), id="http-400"),
    pytest.param((401, {"status": "error"}), id="http-401"),
    pytest.param((429, {"status": "error"}), id="http-429"),
]


@pytest.mark.parametrize("effect", DEFINITE)
def test_definite_failure_stays_a_rejection(broker, effect):
    broker.post_effects = [effect]
    assert _place(_adapter()) == ("id", "")


def test_accepted_buy_returns_order_id(broker):
    assert _place(_adapter()) == ("id", "ORD-1")


def test_fast_engine_result_classifies_outcomes():
    from autotrade.services.fast_orders import _order_result
    from autotrade.services.order_outcome import ACCEPTED, REJECTED, UNKNOWN

    assert _order_result({"status": "success", "data": {"order_id": "F1"}}, 1).outcome == ACCEPTED
    assert _order_result({"status": "success", "data": {}}, 1).outcome == UNKNOWN
    assert _order_result({"status": "error", "message": "timeout", "outcome": UNKNOWN}, 1).outcome == UNKNOWN
    assert _order_result({"status": "error", "message": "bad"}, 1).outcome == REJECTED
    assert _order_result({"status": "error", "outcome": UNKNOWN}, 1).success is False


# ── fixtures: live profile in the test DB, gates opened ──────────────────────

@pytest.fixture
def live_profile(db):
    from django.contrib.auth import get_user_model

    from autotrade.models import AutoTradeProfile

    user = get_user_model().objects.create_user(f"amb_{uuid.uuid4().hex[:8]}", password="pw")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(pk=profile.pk).update(       # test DB only
        broker="upstox", upstox_access_token=FAKE_TOKEN, paper_mode=False, enabled=True,
        indices="NIFTY", max_open_trades=3, lots_per_trade=1, daily_loss_limit=100000,
        min_confidence="MEDIUM", kill_switch=False,
    )
    profile.refresh_from_db()
    return profile


@pytest.fixture
def claims(monkeypatch):
    """In-memory idempotency claims (the db15 test cache outlives a run)."""
    held = set()
    lock = threading.Lock()

    def claim(scope, key):
        with lock:
            if (scope, key) in held:
                return False
            held.add((scope, key))
            return True

    monkeypatch.setattr("autotrade.services.quote_gate.claim_idempotency", claim)
    return held


def _quote(ltp=100.0):
    return SimpleNamespace(allowed=True, ltp=ltp, received_at=None, age_s=0.1, source="upstox", reason="")


@pytest.fixture
def auto_gates(monkeypatch, broker, claims):
    ok = (True, "")
    monkeypatch.setattr("autotrade.services.buyer_protection.event_entry_gate", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.tasks._live_entry_window_open", lambda *a, **k: True)
    monkeypatch.setattr("autotrade.services.execution_guard.pre_trade_gate", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.buyer_protection.risk_based_lots", lambda *a, **k: 1)
    monkeypatch.setattr("autotrade.services.buyer_protection.configured_lots", lambda *a, **k: 1)
    monkeypatch.setattr("autotrade.services.quote_gate.claim_daily_contract", lambda *a, **k: True)
    monkeypatch.setattr("autotrade.services.live_readiness.live_readiness", lambda *a, **k: (True, []))
    monkeypatch.setattr("autotrade.services.quote_gate.get_live_quote", lambda *a, **k: _quote())
    return broker


def _run_auto(profile, ref="TradeSignal:9001"):
    from autotrade.tasks import _execute_for_user

    _execute_for_user(profile, KEY, 65, "NIFTY", 24000, "CE", 100.0, 90.0, 135.0, "HIGH", ref)


def _trades(profile):
    from autotrade.models import AutoTrade

    return list(AutoTrade.objects.filter(user=profile.user, paper_trade=False).order_by("id"))


def _only_trade(profile):
    trades = _trades(profile)
    assert len(trades) == 1, f"expected exactly one live trade record, found {len(trades)}"
    return trades[0]


# ── B1: automatic live entry end to end (real adapter, fake broker) ──────────

def test_auto_live_buy_timeout_is_unknown_not_rejected(live_profile, auto_gates):
    auto_gates.post_effects = [Lost()]
    _run_auto(live_profile)
    t = _only_trade(live_profile)
    assert (t.execution_state, t.status) == ("UNKNOWN", "BROKER_FAILED")
    assert len(auto_gates.orders("BUY")) == 1
    assert auto_gates.orders("SELL") == []                        # no stop on an unknown entry


def test_auto_live_buy_carries_tag_recorded_before_submit(live_profile, auto_gates):
    seen = []
    auto_gates.on_post = lambda p: seen.append(
        [t.notes for t in _trades(live_profile)]) if p["transaction_type"] == "BUY" else None
    _run_auto(live_profile)
    t = _only_trade(live_profile)
    (buy,) = auto_gates.orders("BUY")
    assert buy["tag"] == f"TAB{t.id}"
    assert len(seen) == 1 and f"tag=TAB{t.id}" in seen[0][0]     # on record before the order
    (sl,) = auto_gates.orders("SELL", "SL")
    assert sl["tag"] == f"TAS{t.id}" and t.sl_order_id


def test_auto_live_retry_never_resubmits_after_ambiguous_buy(live_profile, auto_gates):
    auto_gates.post_effects = [Lost()]
    _run_auto(live_profile)
    _run_auto(live_profile)
    assert len(auto_gates.orders("BUY")) == 1
    assert len(_trades(live_profile)) == 1


def test_auto_live_buy_http_400_is_rejected(live_profile, auto_gates):
    auto_gates.post_effects = [(400, {"status": "error"})]
    _run_auto(live_profile)
    t = _only_trade(live_profile)
    assert (t.execution_state, t.status) == ("REJECTED", "FAILED")


# ── defect 5: UNKNOWN BUY reconciled from documented broker reads ───────────

def _unknown_trade(profile, minutes_ago=1, days_ago=0, tagged=True):
    import datetime as dt

    from django.utils import timezone

    from autotrade.models import AutoTrade

    t = AutoTrade.objects.create(
        user=profile.user, index="NIFTY", strike=24000, option_type="CE",
        instrument_token=KEY, lots=1, lot_size=65, quantity=65, product_type="MIS",
        entry_price=100, sl_price=90, target_price=135, paper_trade=False,
        status="BROKER_FAILED", execution_state="UNKNOWN",
        idempotency_key=f"k-{uuid.uuid4().hex}", notes="uncertain_submission",
    )
    AutoTrade.objects.filter(pk=t.pk).update(
        created_at=timezone.now() - dt.timedelta(days=days_ago, minutes=minutes_ago),
        # Every entry path records its BUY tag before submitting (as these do).
        notes=f"uncertain_submission | tag=TAB{t.pk}" if tagged else "uncertain_submission")
    t.refresh_from_db()
    return t


def _reconcile():
    from autotrade.services.order_reconciliation import reconcile_unknown_submissions

    return reconcile_unknown_submissions()


def test_unknown_filled_buy_found_by_tag_is_recovered_and_protected(live_profile, broker):
    t = _unknown_trade(live_profile)
    broker.add_order("B-77", tag=f"TAB{t.id}")                   # filled 65; broker now long 65
    assert _reconcile() == 1
    t.refresh_from_db()
    assert (t.status, t.execution_state, t.buy_order_id) == ("OPEN", "ACCEPTED", "B-77")
    (sl,) = broker.orders("SELL", "SL")                            # stop placed at once
    assert (sl["quantity"], sl["trigger_price"], sl["tag"]) == (65, 90.0, f"TAS{t.id}")
    assert t.sl_order_id
    assert broker.orders("BUY") == []                              # never re-submitted


@pytest.mark.parametrize("shape", ["wrapped", "bare"])
def test_unknown_recovery_reads_either_book_shape(live_profile, broker, shape):
    broker.book_shape = shape
    t = _unknown_trade(live_profile)
    broker.add_order("B-1", status="open", filled=0, order_type="LIMIT", tag=f"TAB{t.id}")
    _reconcile()
    t.refresh_from_db()
    assert (t.status, t.execution_state, t.buy_order_id) == ("OPEN", "ACCEPTED", "B-1")
    assert broker.orders() == []                                   # nothing filled → no stop yet


def test_unknown_tagged_buy_rejected_with_nothing_filled_is_failed(live_profile, broker):
    t = _unknown_trade(live_profile)
    broker.add_order("B-9", status="rejected", filled=0, tag=f"TAB{t.id}")
    _reconcile()
    t.refresh_from_db()
    assert (t.status, t.execution_state, t.buy_order_id) == ("FAILED", "REJECTED", "B-9")
    assert broker.orders() == []


def test_unknown_tagged_buy_cancelled_after_partial_fill_is_open(live_profile, broker):
    """Defect 2: cancelled ≠ unfilled when filled_quantity > 0."""
    t = _unknown_trade(live_profile)
    broker.add_order("B-5", status="cancelled", filled=20, tag=f"TAB{t.id}")
    _reconcile()
    t.refresh_from_db()
    assert (t.status, t.execution_state) == ("OPEN", "ACCEPTED")
    assert (t.is_partial_fill, t.fill_qty_actual) == (True, 20)
    (sl,) = broker.orders("SELL", "SL")
    assert sl["quantity"] == 20                                    # stop sized to what is held


def test_unknown_with_two_tagged_buys_stays_unknown(live_profile, broker):
    t = _unknown_trade(live_profile)
    broker.add_order("B-1", tag=f"TAB{t.id}")
    broker.add_order("B-2", tag=f"TAB{t.id}")
    _reconcile()
    t.refresh_from_db()
    assert t.execution_state == "UNKNOWN" and t.buy_order_id == ""
    assert broker.orders() == []


def test_unknown_untagged_trade_is_never_adopted_by_quantity(live_profile, broker):
    """rev3: a single untagged same-size BUY may be the user's own manual
    order — an untagged trade with no recorded id stays for manual review."""
    t = _unknown_trade(live_profile, minutes_ago=30, tagged=False)
    broker.add_order("OLD-1", status="open", filled=0, order_type="LIMIT", tag="TA_AUTO")
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.buy_order_id, t.status) == ("UNKNOWN", "", "BROKER_FAILED")
    assert broker.orders() == []


def test_unknown_tagged_trade_ignores_untagged_same_size_buy(live_profile, broker):
    """A tagged-era trade never adopts an untagged BUY of the same quantity."""
    t = _unknown_trade(live_profile, minutes_ago=1)
    broker.add_order("MANUAL-1", status="open", filled=0, order_type="LIMIT", tag="")
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.buy_order_id) == ("UNKNOWN", "")


def test_unknown_buy_with_malformed_filled_quantity_stays_unknown(live_profile, broker):
    t = _unknown_trade(live_profile)
    row = broker.add_order("B-1", status="cancelled", filled=0, tag=f"TAB{t.id}")
    row["filled_quantity"] = None                                   # malformed, not "nothing filled"
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.status) == ("UNKNOWN", "BROKER_FAILED")


def test_match_buy_recorded_id_fails_closed_when_owners_unloadable(monkeypatch):
    from autotrade.services import order_reconciliation as rec

    def boom(trade):
        raise RuntimeError("db down")

    monkeypatch.setattr("autotrade.models.AutoTrade.objects.filter", lambda *a, **k: boom(None))
    trade = SimpleNamespace(id=7, pk=7, user_id=1, instrument_token=KEY, buy_order_id="B-9", notes="")
    book = [{"order_id": "B-9", "instrument_token": KEY, "transaction_type": "BUY", "tag": ""}]
    assert rec._taken_buy_ids(trade) is None
    row, how = rec.match_buy(book, trade)
    assert row is None and how.startswith("ambiguous")


def test_unknown_stays_unknown_while_order_book_unreadable(live_profile, broker):
    broker.book_reply = (500, {"status": "error"})
    t = _unknown_trade(live_profile, minutes_ago=30)
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.status) == ("UNKNOWN", "BROKER_FAILED")
    assert broker.orders() == []


def test_unknown_stays_unknown_while_positions_unreadable(live_profile, broker):
    broker.positions_reply = (500, {"status": "error"})
    t = _unknown_trade(live_profile, minutes_ago=30)
    _reconcile()
    t.refresh_from_db()
    assert t.execution_state == "UNKNOWN"


def test_unknown_resolves_to_not_filled_only_on_positive_evidence(live_profile, broker):
    t = _unknown_trade(live_profile, minutes_ago=30)
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.status) == ("REJECTED", "FAILED")
    assert broker.orders() == []


def test_unknown_not_resolved_inside_the_listing_window(live_profile, broker):
    t = _unknown_trade(live_profile, minutes_ago=1)
    _reconcile()
    t.refresh_from_db()
    assert t.execution_state == "UNKNOWN"


def test_unknown_with_unexplained_position_is_not_resolved(live_profile, broker):
    broker.held[KEY] = 65
    t = _unknown_trade(live_profile, minutes_ago=30)
    _reconcile()
    t.refresh_from_db()
    assert t.execution_state == "UNKNOWN"
    assert broker.orders() == []


def test_prior_day_unknown_is_never_resolved_against_todays_book(live_profile, broker):
    """Today's empty book says nothing about yesterday's order."""
    t = _unknown_trade(live_profile, days_ago=1)
    _reconcile()
    t.refresh_from_db()
    assert (t.execution_state, t.status) == ("UNKNOWN", "BROKER_FAILED")
    assert broker.orders() == []


def test_reconciler_reports_broker_position_without_local_trade(live_profile, broker):
    from autotrade.services.position_reconciler import reconcile_all_live_users

    broker.held["NSE_FO|9"] = 65
    result = reconcile_all_live_users()
    assert any("NSE_FO|9" in a for a in result.get("alerts", []))
    assert broker.orders() == []                              # alert only, never trades


# ── B2 / defect 3: manual quick-execute, live ────────────────────────────────

def _qe_gates(monkeypatch):
    ok = (True, "")
    # check_exit_monitor is already patched alive by conftest; re-patching it
    # here would restore conftest's Mock after its teardown (leaks into later tests).
    monkeypatch.setattr("autotrade.api_views._entries_allowed_now", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.buyer_protection.event_entry_gate", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.buyer_protection.pre_trade_checks", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.live_readiness.live_readiness", lambda *a, **k: (True, []))
    monkeypatch.setattr("autotrade.services.execution_guard.pre_trade_gate", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.instrument_lookup.get_instrument_key", lambda *a, **k: (KEY, 65))
    monkeypatch.setattr("autotrade.services.quote_gate.get_live_quote", lambda *a, **k: _quote())


def _qe_post(client, **over):
    body = {"index": "NIFTY", "strike": 24000, "option_type": "CE", "entry_price": 100,
            "sl_pct": 10, "target_pct": 35, "paper": False, "lots": 1,
            "idempotency_key": uuid.uuid4().hex}
    body.update(over)
    body = {k: v for k, v in body.items() if v is not None}
    return client.post("/autotrade/api/quick-execute/", json.dumps(body), content_type="application/json")


@pytest.fixture
def qe(live_profile, broker, claims, monkeypatch):
    from django.test import Client

    _qe_gates(monkeypatch)
    c = Client()
    c.force_login(live_profile.user)
    return SimpleNamespace(post=lambda **o: _qe_post(c, **o), broker=broker, profile=live_profile)


def test_manual_live_buy_timeout_records_unknown(qe):
    qe.broker.post_effects = [Lost()]
    r = qe.post()
    assert r.status_code == 502
    t = _only_trade(qe.profile)
    assert (t.execution_state, t.status) == ("UNKNOWN", "BROKER_FAILED")
    assert qe.broker.orders("SELL") == []


def test_manual_live_intent_and_tag_recorded_before_broker_call(qe):
    seen = []
    qe.broker.on_post = lambda p: seen.append(
        [(t.execution_state, t.notes) for t in _trades(qe.profile)]) if p["transaction_type"] == "BUY" else None
    qe.post()
    assert len(seen) == 1 and len(seen[0]) == 1
    state, notes = seen[0][0]
    t = _only_trade(qe.profile)
    assert state == "SUBMITTING" and f"tag=TAB{t.id}" in notes
    (buy,) = qe.broker.orders("BUY")
    assert buy["tag"] == f"TAB{t.id}"


def test_manual_live_same_key_retry_is_blocked(qe):
    key = uuid.uuid4().hex
    assert qe.post(idempotency_key=key).status_code == 200
    assert qe.post(idempotency_key=key).status_code == 409
    assert len(qe.broker.orders("BUY")) == 1


def test_manual_live_new_key_blocked_while_contract_unknown(qe):
    qe.broker.post_effects = [Lost()]
    qe.post()
    assert qe.post().status_code == 409
    assert len(qe.broker.orders("BUY")) == 1


@pytest.mark.parametrize("status, state", [
    ("PENDING", "SUBMITTING"), ("PENDING", "VALIDATING"), ("BROKER_FAILED", "UNKNOWN"),
    ("OPEN", "UNKNOWN"),
])
def test_manual_live_new_key_blocked_while_earlier_request_unresolved(qe, status, state):
    from autotrade.models import AutoTrade

    AutoTrade.objects.create(
        user=qe.profile.user, index="NIFTY", strike=24000, option_type="CE",
        instrument_token=KEY, lots=1, lot_size=65, quantity=65, entry_price=100,
        sl_price=90, target_price=135, paper_trade=False, status=status, execution_state=state,
        idempotency_key=f"k-{uuid.uuid4().hex}",
    )
    r = qe.post()
    assert r.status_code == 409
    assert qe.broker.orders() == []


def test_manual_live_other_contract_settled_trade_not_blocked(qe):
    from autotrade.models import AutoTrade

    AutoTrade.objects.create(
        user=qe.profile.user, index="NIFTY", strike=24100, option_type="CE",
        instrument_token="NSE_FO|2", lots=1, lot_size=65, quantity=65, entry_price=100,
        sl_price=90, target_price=135, paper_trade=False, status="OPEN",
        execution_state="FILLED", idempotency_key=f"k-{uuid.uuid4().hex}",
        sl_order_id="SL-OTHER", sl_verified=True,      # protected: a broker-confirmed working stop
    )
    assert qe.post().status_code == 200
    assert len(qe.broker.orders("BUY")) == 1


def test_manual_live_unresolved_trade_on_other_contract_blocks_all_entries(qe):
    """rev3: an unresolved live trade anywhere has unknown risk — no new
    live entry on any contract until it is reconciled."""
    from autotrade.models import AutoTrade

    AutoTrade.objects.create(
        user=qe.profile.user, index="NIFTY", strike=24100, option_type="CE",
        instrument_token="NSE_FO|2", lots=1, lot_size=65, quantity=65, entry_price=100,
        sl_price=90, target_price=135, paper_trade=False, status="PENDING",
        execution_state="SUBMITTING", idempotency_key=f"k-{uuid.uuid4().hex}",
    )
    r = qe.post()
    assert r.status_code == 409 and "unresolved" in r.json()["error"]
    assert qe.broker.orders() == []


def test_manual_live_reservation_takes_a_row_lock(qe):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as ctx:
        assert qe.post().status_code == 200
    assert any("FOR UPDATE" in q["sql"].upper() for q in ctx.captured_queries)


@pytest.mark.django_db(transaction=True)
def test_concurrent_manual_submissions_reach_the_broker_once(transactional_db, broker, claims, monkeypatch):
    """Two requests with different keys at the same moment: the profile row
    lock serializes the unresolved-check + intent write, so one gets 409."""
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.test import Client

    from autotrade.models import AutoTrade, AutoTradeProfile

    user = get_user_model().objects.create_user(f"amb_c_{uuid.uuid4().hex[:8]}", password="pw")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(pk=profile.pk).update(
        broker="upstox", upstox_access_token=FAKE_TOKEN, paper_mode=False, enabled=True,
        indices="NIFTY", max_open_trades=3, lots_per_trade=1, daily_loss_limit=100000,
        min_confidence="MEDIUM", kill_switch=False,
    )
    _qe_gates(monkeypatch)

    # Widen the race: pause between the unresolved-row check and the intent
    # write. Without the lock both requests pass the check → two BUYs.
    real_create = AutoTrade.objects.create
    import time as _time

    def slow_create(*a, **k):
        _time.sleep(0.4)
        return real_create(*a, **k)

    monkeypatch.setattr(AutoTrade.objects, "create", slow_create)

    barrier = threading.Barrier(2)
    codes = []

    def worker():
        try:
            c = Client()
            c.force_login(user)
            barrier.wait(timeout=10)
            codes.append(_qe_post(c).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=60)
    assert sorted(codes) == [200, 409], codes
    assert len(broker.orders("BUY")) == 1
    assert AutoTrade.objects.filter(user=user, paper_trade=False).count() == 1


def test_manual_live_places_broker_stop_after_accepted_buy(qe):
    r = qe.post()
    assert r.status_code == 200, r.content
    t = _only_trade(qe.profile)
    stops = qe.broker.orders("SELL", "SL")
    assert len(stops) == 1, stops
    assert (stops[0]["trigger_price"], stops[0]["quantity"], stops[0]["tag"]) == (90.0, 65, f"TAS{t.id}")
    assert t.sl_order_id and t.sl_verified is True              # verified: the book lists it trigger-pending


def test_manual_live_stop_rejected_flattens_once_with_broker_price(qe):
    qe.broker.post_effects = [None, (400, {"status": "error"})]   # BUY ok, stop refused
    qe.broker.fill_price = 97.5
    qe.post()
    sells = qe.broker.orders("SELL", "MARKET")
    assert len(sells) == 1
    t = _only_trade(qe.profile)
    assert sells[0]["tag"] == f"TAF{t.id}" and sells[0]["quantity"] == 65
    assert (t.status, t.exit_reason, float(t.exit_price)) == ("CLOSED", "SL_FAIL", 97.5)


@pytest.mark.parametrize("hidden, book_reply, adopted", [
    pytest.param(False, None, True, id="stop-listed-adopted"),
    pytest.param(True, None, False, id="stop-not-listed-hold-and-flag"),
    pytest.param(False, (500, {"status": "error"}), False, id="book-unreadable-hold-and-flag"),
])
def test_manual_live_stop_timeout_is_never_doubled_or_flattened(qe, hidden, book_reply, adopted):
    qe.broker.post_effects = [None, Lost(hidden=hidden)]
    if book_reply:
        qe.broker.on_post = lambda p: setattr(qe.broker, "book_reply", book_reply) \
            if p["order_type"] == "SL" else None
    qe.post()
    t = _only_trade(qe.profile)
    assert len(qe.broker.orders("SELL", "SL")) == 1               # never a second stop
    assert qe.broker.orders("SELL", "MARKET") == []               # not flattened on an unknown
    assert t.status == "OPEN"
    assert bool(t.sl_order_id) is adopted
    if not adopted:
        assert "STOP UNKNOWN" in t.notes


def test_manual_live_requires_explicit_stop(qe):
    r = qe.post(sl_pct=None)
    assert r.status_code == 400
    assert qe.broker.orders() == []


def test_manual_live_stop_beyond_cap_is_rejected(qe):
    r = qe.post(sl_pct=25)
    assert r.status_code == 400
    assert qe.broker.orders() == []


def test_manual_live_runs_entry_checks(qe, monkeypatch):
    monkeypatch.setattr("autotrade.services.buyer_protection.pre_trade_checks",
                        lambda *a, **k: (False, "premium above entry zone"))
    r = qe.post()
    assert r.status_code in (400, 409)
    assert qe.broker.orders() == []


def test_manual_live_funds_unavailable_is_not_zero_balance(qe):
    qe.broker.funds = (500, {"status": "error"})
    r = qe.post()
    assert r.status_code >= 400 and "₹0" not in r.json()["error"]
    assert qe.broker.orders() == []


# ── B6 / defect 1 / close-state: final exit ──────────────────────────────────

@pytest.fixture
def open_live_trade(live_profile, broker, monkeypatch):
    from autotrade.models import AutoTrade
    from autotrade.services.broker_adapter import UpstoxAdapter

    monkeypatch.setattr("autotrade.services.broker_adapter.get_broker_adapter",
                        lambda profile: UpstoxAdapter(profile))

    def make(stop=True, held=65, qty=65):
        t = AutoTrade.objects.create(
            user=live_profile.user, index="NIFTY", strike=24000, option_type="CE",
            instrument_token=KEY, lots=1, lot_size=65, quantity=qty, product_type="MIS",
            entry_price=100, sl_price=90, target_price=135, paper_trade=False,
            status="OPEN", execution_state="FILLED", buy_order_id="BUY-1",
            fill_verified=True, idempotency_key=f"k-{uuid.uuid4().hex}",
        )
        if held is not None:
            broker.held[KEY] = held
        if stop:
            o = broker.add_order(f"SL-{t.id}", side="SELL", qty=min(qty, held or qty),
                                 status="trigger pending", order_type="SL", tag=f"TAS{t.id}")
            t.sl_order_id = o["order_id"]
            t.save(update_fields=["sl_order_id"])
        return t

    return make


def _exit(trade):
    """→ ("closed", exit_price) or ("open", ExitResult.state); never raises
    anything but ExitNotConfirmed."""
    from autotrade.services.live_exit import ExitNotConfirmed
    from autotrade.tasks import _execute_live_market_exit

    try:
        res = _execute_live_market_exit(trade, 125.0)
    except ExitNotConfirmed as exc:
        return "open", exc.result.state
    return "closed", res.exit_price


def _stop_working(broker, trade):
    o = broker.orders_by_id.get(trade.sl_order_id or f"SL-{trade.id}")
    return o is not None and o["status"] not in TERMINAL


def test_exit_confirmed_fill_closes_at_broker_price(broker, open_live_trade):
    t = open_live_trade()
    broker.fill_price = 131.25
    assert _exit(t) == ("closed", 131.25)                        # broker average, not the 125 LTP
    (sell,) = broker.orders("SELL", "MARKET")
    assert (sell["quantity"], sell["tag"]) == (65, f"TAX{t.id}")
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"


def test_exit_missing_position_row_blocks_without_touching_stop(broker, open_live_trade):
    t = open_live_trade()
    del broker.held[KEY]
    broker.held["NSE_FO|2"] = 65                                   # listed rows, not this contract
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.deletes() == [] and broker.orders("SELL", "MARKET") == []
    t.refresh_from_db()
    assert (t.status, t.sl_order_id) == ("OPEN", f"SL-{t.id}")
    assert _stop_working(broker, t)


def test_exit_other_exchange_row_is_not_this_contract(broker, open_live_trade):
    t = open_live_trade()
    del broker.held[KEY]
    broker.held["BSE_FO|1"] = 0                                    # same token, other exchange, flat
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.deletes() == []
    t.refresh_from_db()
    assert t.status == "OPEN"


def test_exit_positions_unreadable_blocks(broker, open_live_trade):
    t = open_live_trade()
    broker.positions_reply = (500, {"status": "error"})
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.deletes() == [] and broker.orders("SELL", "MARKET") == []


def test_exit_order_book_unreadable_blocks(broker, open_live_trade):
    t = open_live_trade()
    broker.book_reply = (500, {"status": "error"})
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.deletes() == [] and broker.orders("SELL", "MARKET") == []


def test_exit_listed_zero_row_closes_without_selling(broker, open_live_trade):
    """Flat at the broker with no fills of ours: price unresolved, not invented."""
    t = open_live_trade(held=0)
    assert _exit(t) == ("closed", None)
    assert broker.orders("SELL", "MARKET") == []
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"   # no stop left on flat


def test_exit_listed_zero_row_books_our_tagged_fill_price(broker, open_live_trade):
    t = open_live_trade(stop=False, held=65)
    broker.add_order("X-OLD", side="SELL", qty=65, status="complete", tag=f"TAX{t.id}", price=128.0)
    assert broker.held[KEY] == 0
    assert _exit(t) == ("closed", 128.0)
    assert broker.orders() == []


def test_exit_accepted_but_unfilled_sell_is_not_closed(broker, open_live_trade):
    t = open_live_trade()
    broker.next_fills = [("open", 0)]                               # SELL accepted, resting
    assert _exit(t) == ("open", "PENDING")
    t.refresh_from_db()
    assert t.status == "OPEN"
    assert _exit(t) == ("open", "PENDING")                          # working SELL → no second
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_exit_sell_lost_after_fill_never_sells_twice(broker, open_live_trade):
    t = open_live_trade()
    broker.post_effects = [Lost()]                                  # SELL filled, reply lost
    assert _exit(t) == ("open", "PENDING")
    t.refresh_from_db()
    assert _exit(t) == ("closed", 120.0)                            # flat; our tagged fill price
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_exit_sell_lost_and_not_listed_is_never_resent(broker, open_live_trade):
    """How long Upstox may take to list an order after a lost reply is not
    documented, so an unlisted lost SELL blocks re-sending (owner decision)."""
    t = open_live_trade()
    broker.post_effects = [Lost(hidden=True)]
    broker.next_fills = [("open", 0)]                               # reached the broker, resting, unlisted
    assert _exit(t) == ("open", "PENDING")
    t.refresh_from_db()
    assert _exit(t) == ("open", "PENDING")                          # still unlisted → no re-send
    assert len(broker.orders("SELL", "MARKET")) == 1
    broker.reveal()                                                 # listed, still working
    t.refresh_from_db()
    assert _exit(t) == ("open", "PENDING")
    broker.fill(broker.working("SELL", "MARKET")[0]["order_id"])
    assert _exit(t) == ("closed", 120.0)
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_exit_lost_unlisted_sell_that_filled_closes_unpriced(broker, open_live_trade):
    """Filled but not (yet) listed: positions prove flat — CLOSED, price unresolved."""
    t = open_live_trade()
    broker.post_effects = [Lost(hidden=True)]
    _exit(t)
    t.refresh_from_db()
    assert _exit(t) == ("closed", None)
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_exit_sell_lost_listed_cancelled_allows_one_new_sell(broker, open_live_trade):
    t = open_live_trade()
    broker.post_effects = [Lost()]
    broker.next_fills = [("cancelled", 0)]                          # reached the broker, never filled
    _exit(t)
    t.refresh_from_db()
    assert _exit(t) == ("closed", 120.0)
    assert len(broker.orders("SELL", "MARKET")) == 2


def test_exit_never_sells_more_than_broker_holds(broker, open_live_trade):
    t = open_live_trade(held=30)
    assert _exit(t)[0] == "closed"
    (sell,) = broker.orders("SELL", "MARKET")
    assert sell["quantity"] == 30


def test_exit_partial_fill_terminal_reprotects_remainder(broker, open_live_trade):
    t = open_live_trade()
    broker.next_fills = [("cancelled", 25)]
    assert _exit(t) == ("open", "PARTIAL")
    t.refresh_from_db()
    assert t.status == "OPEN" and broker.held[KEY] == 40
    new_stops = [o for o in broker.orders("SELL", "SL")]
    assert len(new_stops) == 1 and new_stops[0]["quantity"] == 40   # remainder protected
    assert t.sl_order_id


def test_exit_partial_fill_still_working_places_no_stop(broker, open_live_trade):
    t = open_live_trade()
    broker.next_fills = [("open", 25)]
    assert _exit(t) == ("open", "PENDING")
    assert broker.orders("SELL", "SL") == []                        # two SELLs could both fill
    assert _exit(t) == ("open", "PENDING")
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_exit_refused_sell_restores_the_stop(broker, open_live_trade):
    t = open_live_trade()
    broker.post_effects = [(400, {"status": "error"})]
    assert _exit(t) == ("open", "REJECTED")
    t.refresh_from_db()
    (stop,) = broker.orders("SELL", "SL")
    assert (stop["quantity"], stop["trigger_price"]) == (65, 90.0)
    assert t.status == "OPEN" and t.sl_order_id


def test_exit_withheld_when_stop_still_working(broker, open_live_trade):
    t = open_live_trade()
    broker.cancel_effects = [(500, {"status": "error"})]           # cancel unclear; stop still live
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.orders("SELL", "MARKET") == []


def test_exit_withheld_when_stop_already_executed(broker, open_live_trade):
    t = open_live_trade()
    broker.fill(f"SL-{t.id}")                                       # the stop filled first → flat
    assert _exit(t) == ("closed", 120.0)                            # the stop's own fill price
    assert broker.orders("SELL", "MARKET") == []


def test_exit_stop_executed_but_positions_lag_closes_from_tagged_fill(broker, open_live_trade):
    """rev3: the book shows this trade's own stop sold the remainder while
    positions still show 65 — closed from that fill, never a second SELL."""
    t = open_live_trade()
    broker.cancel_effects = [(400, {"status": "error"})]
    broker.fill(f"SL-{t.id}")
    broker.held[KEY] = 65                                           # positions not updated yet
    assert _exit(t) == ("closed", 120.0)
    assert broker.orders("SELL", "MARKET") == []


def test_exit_blocked_by_foreign_working_sell(broker, open_live_trade):
    t = open_live_trade(stop=False)
    broker.add_order("MAN-1", side="SELL", status="open", filled=0, order_type="LIMIT", tag="")
    assert _exit(t) == ("open", "PENDING")
    assert broker.orders() == []


# ── close paths: no CLOSED without broker evidence ──────────────────────────

def test_target_path_keeps_trade_open_until_fill_confirmed(broker, open_live_trade):
    from autotrade.tasks import _exit_trade_for_target

    t = open_live_trade()
    broker.next_fills = [("open", 0)]
    assert _exit_trade_for_target(t, 140.0) == (False, None)
    broker.fill(broker.working("SELL", "MARKET")[0]["order_id"])
    t.refresh_from_db()
    assert _exit_trade_for_target(t, 140.0) == (True, 120.0)
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_api_close_refuses_on_unconfirmed_exit(broker, open_live_trade, live_profile, monkeypatch):
    from django.test import Client

    t = open_live_trade()
    broker.next_fills = [("open", 0)]
    monkeypatch.setattr("autotrade.tasks._ltp_from_cache", lambda *a, **k: 140.0)
    c = Client()
    c.force_login(live_profile.user)
    r = c.post(f"/autotrade/api/close-trade/{t.id}/")
    assert r.status_code == 502
    t.refresh_from_db()
    assert t.status == "OPEN" and t.exit_price is None


def test_close_locally_books_broker_price_and_returns_pnl(broker, open_live_trade, monkeypatch):
    from autotrade.api_views import _close_trade_locally

    t = open_live_trade()
    broker.fill_price = 110.0
    monkeypatch.setattr("autotrade.tasks._ltp_from_cache", lambda *a, **k: 140.0)
    pnl = _close_trade_locally(t)
    t.refresh_from_db()
    assert (t.status, float(t.exit_price)) == ("CLOSED", 110.0)
    assert pnl == pytest.approx(float(t.pnl)) and float(t.pnl) == pytest.approx(650.0)


def test_unpriced_live_close_records_state_not_a_price(broker, open_live_trade):
    from autotrade.tasks import _close_trade

    t = open_live_trade(held=0)
    _close_trade(t, None, "MANUAL")
    t.refresh_from_db()
    assert (t.status, t.exit_price) == ("CLOSED", None)
    assert "EXIT PRICE UNRESOLVED" in t.notes


def test_drawdown_close_waits_for_fill(broker, open_live_trade, monkeypatch):
    from autotrade.tasks import _close_trade_market

    t = open_live_trade()
    monkeypatch.setattr("autotrade.tasks._t1_gate_ltp", lambda *a, **k: 95.0)
    broker.next_fills = [("open", 0)]
    assert _close_trade_market(t, "DRAWDOWN") is False
    t.refresh_from_db()
    assert t.status == "OPEN"
    assert _close_trade_market(t, "DRAWDOWN") is False              # no second SELL
    assert len(broker.orders("SELL", "MARKET")) == 1


def test_drawdown_close_on_fill_books_broker_price(broker, open_live_trade, monkeypatch):
    from autotrade.tasks import _close_trade_market

    t = open_live_trade()
    monkeypatch.setattr("autotrade.tasks._t1_gate_ltp", lambda *a, **k: 95.0)
    broker.fill_price = 93.0
    assert _close_trade_market(t, "DRAWDOWN") is True
    t.refresh_from_db()
    assert (t.status, float(t.exit_price)) == ("CLOSED", 93.0)


# ── defect 4: stop replacement (protector, trailing promotion, manual) ──────

def _svc():
    return upstox_orders.UpstoxOrderService(FAKE_TOKEN)


def _recreate(trade, reason="test"):
    from autotrade.services.sl_protector import recreate_sl_order

    return recreate_sl_order(_svc(), trade, reason)


def test_replace_stop_confirmed_cancel_places_exactly_one(broker, open_live_trade):
    t = open_live_trade()
    t.trailing_sl_price = 105
    ok, new_id = _recreate(t)
    assert ok
    (stop,) = broker.orders("SELL", "SL")
    assert (stop["trigger_price"], stop["quantity"], stop["tag"]) == (105.0, 65, f"TAS{t.id}")
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"
    assert len(broker.working("SELL", "SL")) == 1


def test_replace_stop_unconfirmed_cancel_keeps_old_and_places_nothing(broker, open_live_trade):
    t = open_live_trade()
    broker.cancel_effects = [(500, {"status": "error"})]
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("KEPT")
    assert broker.orders("SELL", "SL") == []
    t.refresh_from_db()
    assert t.sl_order_id == f"SL-{t.id}" and _stop_working(broker, t)


def test_replace_stop_unconfirmed_cancel_but_book_shows_cancelled(broker, open_live_trade):
    t = open_live_trade()
    broker.cancel_effects = [_reset()]
    broker.orders_by_id[f"SL-{t.id}"]["status"] = "cancelled"       # the cancel did go through
    ok, _ = _recreate(t)
    assert ok and len(broker.orders("SELL", "SL")) == 1


def test_replace_stop_old_stop_triggered_places_nothing(broker, open_live_trade):
    t = open_live_trade()
    broker.cancel_effects = [(400, {"status": "error"})]
    broker.fill(f"SL-{t.id}")
    broker.held[KEY] = 65                                           # positions read lags the fill
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("TRIGGERED")
    assert broker.orders("SELL", "SL") == []


def test_replace_stop_unknown_state_everywhere_keeps_old(broker, open_live_trade):
    """Order book unreadable: the stop guard refuses before any cancel."""
    t = open_live_trade()
    broker.cancel_effects = [_reset()]
    broker.book_reply = (500, {"status": "error"})
    broker.hidden.add(f"SL-{t.id}")                                  # details can't see it either
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("BLOCKED")
    assert broker.deletes() == [] and broker.orders("SELL", "SL") == []
    t.refresh_from_db()
    assert t.sl_order_id == f"SL-{t.id}"


def test_replace_stop_unconfirmed_cancel_with_book_listing_it_working_keeps_old(broker, open_live_trade):
    t = open_live_trade()
    broker.cancel_effects = [_reset()]
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("KEPT")
    assert broker.orders("SELL", "SL") == []


def test_replace_stop_lost_reply_listed_is_adopted(broker, open_live_trade):
    t = open_live_trade()
    broker.post_effects = [Lost()]
    ok, new_id = _recreate(t)
    assert ok and len(broker.orders("SELL", "SL")) == 1
    t.refresh_from_db()
    assert t.sl_order_id == new_id and new_id != f"SL-{t.id}"


def test_replace_stop_lost_reply_unlisted_never_doubles(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade()
    broker.post_effects = [Lost(hidden=True)]
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("UNKNOWN")
    t.refresh_from_db()
    assert t.sl_order_id == "" and "STOP UNKNOWN" in t.notes
    assert len(broker.orders("SELL", "SL")) == 1                      # no restore, no retry
    broker.reveal()                                                    # listed late
    result = protect_trade(_svc(), t)
    assert result.action == "VERIFIED" and "adopted" in result.detail
    assert len(broker.orders("SELL", "SL")) == 1
    assert len(broker.working("SELL", "SL")) == 1                     # one working stop, never two


def test_replace_stop_refused_restores_old_level(broker, open_live_trade):
    t = open_live_trade()
    t.trailing_sl_price = 105
    broker.post_effects = [(400, {"status": "error"})]
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("RESTORED")
    stops = broker.orders("SELL", "SL")
    assert [s["trigger_price"] for s in stops] == [105.0, 90.0]
    assert len(broker.working("SELL", "SL")) == 1


def test_replace_stop_sized_to_broker_held(broker, open_live_trade):
    t = open_live_trade(held=40)
    ok, _ = _recreate(t)
    (stop,) = broker.orders("SELL", "SL")
    assert ok and stop["quantity"] == 40


def test_protector_never_stops_flat_or_unlisted_position(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade(stop=False, held=0)
    assert protect_trade(_svc(), t).action == "SKIPPED"
    del broker.held[KEY]
    assert protect_trade(_svc(), t).action == "SKIPPED"
    broker.positions_reply = (500, {"status": "error"})
    assert protect_trade(_svc(), t).action == "SKIPPED"
    assert broker.orders() == []


def test_protector_skips_when_foreign_stop_working(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade(stop=False)
    broker.add_order("MAN-SL", side="SELL", status="trigger pending", filled=0, order_type="SL", tag="")
    result = protect_trade(_svc(), t)
    assert result.action == "SKIPPED" and "unattributed" in result.detail
    assert broker.orders() == []


def test_protector_resizes_oversized_working_stop(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade()
    broker.held[KEY] = 40                                            # e.g. a partial exit filled
    result = protect_trade(_svc(), t)
    assert result.action == "RECREATED"
    (stop,) = broker.orders("SELL", "SL")
    assert stop["quantity"] == 40 and len(broker.working("SELL", "SL")) == 1


def test_manual_update_sl_unconfirmed_cancel_changes_nothing(broker, open_live_trade, live_profile):
    from django.test import Client

    t = open_live_trade()
    broker.cancel_effects = [(500, {"status": "error"})]
    c = Client()
    c.force_login(live_profile.user)
    r = c.post(f"/autotrade/api/position/{t.id}/update-sl/", json.dumps({"sl": 95}),
               content_type="application/json")
    assert r.status_code == 502
    assert broker.orders("SELL", "SL") == []
    t.refresh_from_db()
    assert float(t.sl_price) == 90.0 and t.sl_order_id == f"SL-{t.id}"


# ── position reconciler ──────────────────────────────────────────────────────

def test_reconciler_zero_row_closes_through_exit_routine(broker, open_live_trade, live_profile):
    from autotrade.services.position_reconciler import reconcile_user

    t = open_live_trade()
    broker.fill(f"SL-{t.id}")                                        # broker stop filled → flat
    live_profile.refresh_from_db()
    reconcile_user(live_profile)
    t.refresh_from_db()
    assert (t.status, float(t.exit_price)) == ("CLOSED", 120.0)      # the stop's own fill price
    assert broker.orders() == []


def test_reconciler_unreadable_positions_change_nothing(broker, open_live_trade, live_profile):
    from autotrade.services.position_reconciler import reconcile_user

    t = open_live_trade()
    broker.positions_reply = (500, {"status": "error"})
    res = reconcile_user(live_profile)
    t.refresh_from_db()
    assert t.status == "OPEN" and res.errors
    assert broker.deletes() == [] and broker.orders() == []


def test_reconciler_cancelled_partial_buy_not_failed(broker, open_live_trade, live_profile):
    from autotrade.services.position_reconciler import reconcile_user

    t = open_live_trade(stop=False, held=None)                       # contract not listed
    broker.add_order("BUY-1", status="cancelled", filled=20)
    del broker.held[KEY]
    res = reconcile_user(live_profile)
    t.refresh_from_db()
    assert t.status == "OPEN"
    assert any("after filling 20" in a for a in res.alerts)


# ── partial entry fills: follow-up BUY once, after the original is final ─────

def _verify_fills(monkeypatch):
    from autotrade import execution_tasks as et

    monkeypatch.setattr(et, "_is_market_hours", lambda: True)
    monkeypatch.setattr(et, "_guard_enabled", lambda: True)
    monkeypatch.setattr("autotrade.services.order_reconciliation.reconcile_unknown_submissions", lambda: 0)
    monkeypatch.setattr("autotrade.tasks._verify_pending_t1_exits", lambda: {})
    et.verify_pending_fills()


@pytest.fixture
def partial_entry(broker, open_live_trade):
    def make(status):
        t = open_live_trade(stop=False, held=20)
        t.fill_verified = False
        t.execution_state = "ACCEPTED"
        t.save(update_fields=["fill_verified", "execution_state"])
        broker.orders_by_id.pop("BUY-1", None)
        broker.add_order("BUY-1", status=status, filled=20)
        broker.held[KEY] = 20
        return t
    return make


def test_partial_entry_still_working_sends_no_follow_up(broker, partial_entry, monkeypatch):
    t = partial_entry("open")
    _verify_fills(monkeypatch)
    _verify_fills(monkeypatch)
    assert broker.orders("BUY") == []
    t.refresh_from_db()
    assert (t.is_partial_fill, t.fill_qty_actual) == (True, 20)


def test_partial_entry_final_sends_no_top_up_and_keeps_confirmed_quantity(broker, partial_entry, monkeypatch):
    """rev5: the live top-up BUY is blocked (live_policy "partial_followup") —
    the position is the confirmed fill: quantity, exits and stop size from it."""
    t = partial_entry("cancelled")
    _verify_fills(monkeypatch)
    _verify_fills(monkeypatch)
    assert broker.orders("BUY") == []
    t.refresh_from_db()
    assert (t.quantity, t.fill_qty_actual, t.fill_verified) == (20, 20, True)
    assert t.remaining_open_qty() == 20
    assert "no top-up BUY" in t.notes and "PARTIAL_FOLLOWUP sent" not in t.notes


def test_partial_entry_final_unblocks_entries_still_working_blocks(broker, partial_entry, monkeypatch,
                                                                   live_profile):
    from autotrade.services.live_policy import account_entry_block

    t = partial_entry("open")
    _verify_fills(monkeypatch)
    assert f"#{t.id}" in account_entry_block(live_profile.user_id)      # not final yet
    broker.orders_by_id.pop("BUY-1", None)
    broker.add_order("BUY-1", status="cancelled", filled=20)
    _verify_fills(monkeypatch)
    t.refresh_from_db()
    assert t.fill_verified
    # rev6: this fixture holds the position without a stop — still blocked for that
    assert "working stop-loss" in account_entry_block(live_profile.user_id)
    t.sl_order_id, t.sl_verified = "SL-9", True
    t.save(update_fields=["sl_order_id", "sl_verified"])
    assert account_entry_block(live_profile.user_id) == ""


def test_partial_entry_oversized_stop_is_shrunk_by_protector(broker, partial_entry, monkeypatch):
    """The entry stop was sized for the full order; after the quantity is
    reconciled the protector resizes a stop selling more than is held."""
    from autotrade.services.sl_protector import _stop_oversized

    t = partial_entry("cancelled")
    broker.add_order("SL-1", side="SELL", qty=65, status="trigger pending", filled=0, order_type="SL")
    t.sl_order_id = "SL-1"
    t.save(update_fields=["sl_order_id"])
    _verify_fills(monkeypatch)
    t.refresh_from_db()
    assert "broker-held 20" in _stop_oversized(_svc(), t)


def test_partial_followup_is_a_blocked_live_path():
    from autotrade.services.live_policy import BLOCKED_LIVE_PATHS, live_path_block

    assert "partial_followup" in BLOCKED_LIVE_PATHS
    assert "top-up" in live_path_block("partial_followup")


def test_verify_task_never_calls_partial_fill_helper():
    import inspect

    from autotrade import execution_tasks as et

    assert "handle_partial_fill" not in inspect.getsource(et.verify_pending_fills)


def test_handle_partial_fill_raises_on_unclear_reply(broker):
    from autotrade.services.order_fill_verifier import handle_partial_fill
    from autotrade.services.order_outcome import SubmissionUncertain

    broker.post_effects = [Lost()]
    with pytest.raises(SubmissionUncertain):
        handle_partial_fill(_svc(), KEY, 45, tag="TAB1")
    broker.post_effects = [(400, {"status": "error"})]
    assert handle_partial_fill(_svc(), KEY, 45) is None


def test_verify_fill_cancelled_with_full_fill_is_filled(broker):
    from autotrade.services.order_fill_verifier import verify_fill

    broker.add_order("Z1", status="cancelled", filled=65)
    res = verify_fill(_svc(), "Z1", 65)
    assert (res.status, res.filled_qty) == ("FILLED", 65)


# ── averaging: only a confirmed fill is folded in ────────────────────────────

def test_live_average_position_is_blocked(broker, open_live_trade, live_profile, monkeypatch):
    """rev3: an unclear / partial add (tag TAA) has no reconciliation and the
    stop can't follow a confirmed broker quantity — live averaging is blocked
    before any broker call (paper averaging is unchanged)."""
    from django.test import Client

    t = open_live_trade()
    monkeypatch.setattr("autotrade.tasks._ltp_for_trade", lambda *a, **k: 100.0)
    c = Client()
    c.force_login(live_profile.user)
    r = c.post(f"/autotrade/api/position/{t.id}/average/", json.dumps({"lots": 1}),
               content_type="application/json")
    assert r.status_code == 409 and "averaging is blocked" in r.json()["error"]
    assert broker.calls == []
    t.refresh_from_db()
    assert t.quantity == 65 and t.sl_order_id == f"SL-{t.id}"


# ── rev3 (22 Oct): readiness-review follow-ups ──────────────────────────────

@pytest.mark.parametrize("qty", [None, "", "abc", "1.5", 1.5, float("nan"), float("inf"), True, [65], {"q": 1}])
def test_malformed_position_quantity_is_unreadable(qty):
    from autotrade.services.order_outcome import held_quantity

    assert held_quantity([{"instrument_token": KEY, "quantity": qty}], KEY) is None


def test_missing_position_quantity_is_unreadable():
    from autotrade.services.order_outcome import held_quantity

    assert held_quantity([{"instrument_token": KEY}], KEY) is None


@pytest.mark.parametrize("qty, held", [(0, 0), ("0", 0), (65, 65), (65.0, 65), ("-65", -65)])
def test_valid_position_quantity_is_read(qty, held):
    from autotrade.services.order_outcome import held_quantity

    assert held_quantity([{"instrument_token": KEY, "quantity": qty}], KEY) == held


def test_one_malformed_row_makes_the_contract_unreadable():
    from autotrade.services.order_outcome import held_quantity

    rows = [{"instrument_token": KEY, "quantity": 0}, {"instrument_token": KEY, "quantity": None}]
    assert held_quantity(rows, KEY) is None


@pytest.mark.parametrize("qty", [None, "x", float("nan")])
def test_exit_malformed_quantity_blocks_and_keeps_stop(broker, open_live_trade, qty):
    t = open_live_trade()
    broker.positions_reply = _ok([{"instrument_token": KEY, "quantity": qty}])
    assert _exit(t) == ("open", "BLOCKED")
    assert broker.deletes() == [] and broker.orders("SELL", "MARKET") == []
    t.refresh_from_db()
    assert t.status == "OPEN" and _stop_working(broker, t)


def test_protector_malformed_quantity_places_no_stop(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade(stop=False)
    broker.positions_reply = _ok([{"instrument_token": KEY}])
    assert protect_trade(_svc(), t).action == "SKIPPED"
    assert broker.orders() == []


# stale positions after this trade's own SELL filled

def test_exit_after_own_sell_filled_but_positions_lag_sends_no_second_sell(broker, open_live_trade):
    t = open_live_trade(stop=False)
    broker.add_order("X-1", side="SELL", qty=65, status="complete", tag=f"TAX{t.id}", price=127.0)
    broker.held[KEY] = 65                                           # positions haven't caught up
    assert _exit(t) == ("closed", 127.0)
    assert broker.orders() == []


def test_exit_sells_only_what_own_partial_sell_left(broker, open_live_trade):
    t = open_live_trade()
    broker.add_order("X-1", side="SELL", qty=65, status="cancelled", filled=25, tag=f"TAX{t.id}")
    broker.held[KEY] = 65                                           # lagging: still shows 65
    assert _exit(t)[0] == "closed"
    (sell,) = broker.orders("SELL", "MARKET")
    assert sell["quantity"] == 40
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"


def test_exit_own_sell_with_unreadable_filled_quantity_sends_nothing(broker, open_live_trade):
    t = open_live_trade()
    row = broker.add_order("X-1", side="SELL", qty=65, status="cancelled", filled=0, tag=f"TAX{t.id}")
    row["filled_quantity"] = "n/a"
    assert _exit(t) == ("open", "PENDING")
    assert broker.orders("SELL", "MARKET") == [] and broker.deletes() == []
    assert _stop_working(broker, t)


# flat position while this trade's BUY may still fill

def test_flat_reconciliation_blocked_while_own_buy_working(broker, open_live_trade):
    t = open_live_trade(held=0)
    broker.add_order("B-LATE", side="BUY", status="open", filled=0, order_type="LIMIT", tag=f"TAB{t.id}")
    assert _exit(t) == ("open", "BLOCKED")
    t.refresh_from_db()
    assert t.status == "OPEN" and broker.deletes() == []


def test_flat_reconciliation_blocked_while_entry_unresolved(broker, open_live_trade):
    t = open_live_trade(stop=False, held=0)
    t.execution_state = "UNKNOWN"
    t.save(update_fields=["execution_state"])
    assert _exit(t) == ("open", "BLOCKED")
    t.refresh_from_db()
    assert t.status == "OPEN"


def test_reconciler_zero_row_with_working_buy_keeps_trade_open(broker, open_live_trade, live_profile):
    from autotrade.services.position_reconciler import reconcile_user

    t = open_live_trade(held=0)
    broker.add_order("BUY-1", side="BUY", status="open", filled=0, order_type="LIMIT")
    reconcile_user(live_profile)
    t.refresh_from_db()
    assert t.status == "OPEN"
    assert broker.orders() == []


# stop placement with no recorded stop id

def test_recreate_without_stop_id_replaces_own_tagged_stop_never_doubles(broker, open_live_trade):
    t = open_live_trade()                                           # tagged stop working
    t.sl_order_id = ""
    t.save(update_fields=["sl_order_id"])
    ok, _ = _recreate(t)
    assert ok
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"
    assert len(broker.working("SELL", "SL")) == 1


def test_recreate_without_stop_id_refused_while_exit_sell_working(broker, open_live_trade):
    t = open_live_trade(stop=False)
    broker.add_order("X-1", side="SELL", qty=65, status="open", filled=0, tag=f"TAX{t.id}")
    ok, detail = _recreate(t)
    assert not ok and detail.startswith("BLOCKED")
    assert broker.orders() == []


def test_protector_places_no_stop_while_lost_exit_sell_unlisted(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade(stop=False)
    t.notes = f"EXIT_SELL_UNKNOWN TAX{t.id} (read timed out)"
    t.save(update_fields=["notes"])
    result = protect_trade(_svc(), t)
    assert result.action == "SKIPPED" and "outcome unknown" in result.detail
    assert broker.orders() == []
    # Listed later as cancelled with nothing filled → resolved: a stop may go back.
    broker.add_order("X-L", side="SELL", status="cancelled", filled=0, tag=f"TAX{t.id}")
    assert protect_trade(_svc(), t).action == "RECREATED"
    assert len(broker.working("SELL", "SL")) == 1


def test_trailing_promotion_without_stop_id_respects_lost_exit_marker(broker, open_live_trade):
    from autotrade.services.sl_protector import protect_trade

    t = open_live_trade(stop=False)
    t.half_exited, t.trailing_sl_price = True, 105
    t.notes = f"EXIT_SELL_UNKNOWN TAX{t.id} (read timed out)"
    t.save(update_fields=["half_exited", "trailing_sl_price", "notes"])
    assert protect_trade(_svc(), t).action == "SKIPPED"
    assert broker.orders() == []


def test_post_t1_resize_blocked_while_t1_sell_unresolved(broker, open_live_trade):
    from autotrade.tasks import _resize_sl_after_t1

    t = open_live_trade(stop=False)
    t.t1_exit_state = "UNKNOWN"
    t.save(update_fields=["t1_exit_state"])
    assert _resize_sl_after_t1(FAKE_TOKEN, t, "test") is False
    assert broker.orders() == []


def test_manual_update_sl_refused_while_exit_sell_working(broker, open_live_trade, live_profile):
    from django.test import Client

    t = open_live_trade()
    broker.add_order("X-1", side="SELL", qty=65, status="open", filled=0, tag=f"TAX{t.id}")
    c = Client()
    c.force_login(live_profile.user)
    r = c.post(f"/autotrade/api/position/{t.id}/update-sl/", json.dumps({"sl": 95}),
               content_type="application/json")
    assert r.status_code == 502 and "no change made" in r.json()["error"]
    assert broker.deletes() == [] and broker.orders("SELL", "SL") == []


# T1 half-exit goes through the shared exit checks

@pytest.fixture
def t1_gates(monkeypatch, claims):
    ok = (True, "")
    monkeypatch.setattr("autotrade.services.execution_guard.pre_trade_gate", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.live_readiness.live_readiness", lambda *a, **k: (True, []))
    monkeypatch.setattr("autotrade.services.quote_gate.validate_execution_context", lambda *a, **k: ok)
    monkeypatch.setattr("autotrade.services.quote_gate.check_execution_quote",
                        lambda *a, **k: SimpleNamespace(allowed=True, reason=""))
    monkeypatch.setattr("autotrade.tasks._cancel_fast_target_bracket", lambda *a, **k: True)


def test_t1_not_sent_while_exit_sell_unresolved(broker, open_live_trade, t1_gates):
    from autotrade.tasks import _handle_live_t1_exit

    t = open_live_trade()
    t.notes = f"EXIT_SELL_UNKNOWN TAX{t.id} (read timed out)"
    t.save(update_fields=["notes"])
    assert _handle_live_t1_exit(FAKE_TOKEN, t) == "SKIPPED"
    assert broker.orders("SELL", "MARKET") == []
    t.refresh_from_db()
    assert "T1 DEFERRED" in t.notes


def test_t1_not_sent_while_exit_sell_working(broker, open_live_trade, t1_gates):
    from autotrade.tasks import _handle_live_t1_exit

    t = open_live_trade()
    broker.add_order("X-1", side="SELL", qty=65, status="open", filled=0, tag=f"TAX{t.id}")
    assert _handle_live_t1_exit(FAKE_TOKEN, t) == "SKIPPED"
    assert broker.orders("SELL", "MARKET") == []


def test_t1_not_sent_after_exit_sell_filled(broker, open_live_trade, t1_gates):
    from autotrade.tasks import _handle_live_t1_exit

    t = open_live_trade(stop=False)
    broker.add_order("X-1", side="SELL", qty=65, status="complete", tag=f"TAX{t.id}")
    broker.held[KEY] = 65                                           # positions lag the fill
    assert _handle_live_t1_exit(FAKE_TOKEN, t) == "SKIPPED"
    assert broker.orders("SELL", "MARKET") == []


def test_t1_sends_one_tagged_sell_when_books_are_clear(broker, open_live_trade, t1_gates):
    from autotrade.tasks import _handle_live_t1_exit

    t = open_live_trade()
    _handle_live_t1_exit(FAKE_TOKEN, t)
    (sell,) = broker.orders("SELL", "MARKET")
    assert (sell["quantity"], sell["tag"]) == (32, f"TAT{t.id}")


def test_failed_time_stop_exit_ends_the_tick_before_t1(broker, open_live_trade, monkeypatch):
    import datetime as dt

    from django.utils import timezone

    from autotrade import tasks
    from autotrade.models import AutoTrade

    t = open_live_trade()
    AutoTrade.objects.filter(pk=t.pk).update(
        t1_price=96, created_at=timezone.now() - dt.timedelta(minutes=tasks.TIME_STOP_MINUTES + 5))
    t.refresh_from_db()
    monkeypatch.setattr(tasks, "_ltp_and_quote", lambda trade: (97.0, {}))
    monkeypatch.setattr(tasks, "_tape_supports", lambda trade: False)
    monkeypatch.setattr(tasks, "_mtf_tape", lambda index: "FLAT")
    monkeypatch.setattr("autotrade.services.trailing_sl.protect_winner", lambda *a, **k: None)
    monkeypatch.setattr("autotrade.position_publisher.publish_positions_for_user", lambda *a, **k: None)
    t1_calls = []
    monkeypatch.setattr(tasks, "_handle_live_t1_exit", lambda *a, **k: t1_calls.append(a) or "FILLED")
    broker.positions_reply = (500, {"status": "error"})            # time-stop exit → BLOCKED
    tasks._check_trade_inner(t)
    assert t1_calls == []                                           # no T1 SELL in the same tick
    t.refresh_from_db()
    assert t.status == "OPEN" and broker.orders("SELL", "MARKET") == []


# account-wide and cross-path entry rules

def _live_row(profile, **kw):
    from autotrade.models import AutoTrade

    # protected by default (a broker-confirmed working stop); tests that need an
    # unprotected position say so explicitly
    base = dict(user=profile.user, index="NIFTY", strike=24000, option_type="CE",
                instrument_token=KEY, lots=1, lot_size=65, quantity=65, entry_price=100,
                sl_price=90, target_price=135, paper_trade=False, status="OPEN",
                execution_state="FILLED", idempotency_key=f"k-{uuid.uuid4().hex}",
                sl_order_id=f"SL-{uuid.uuid4().hex[:6]}", sl_verified=True)
    base.update(kw)
    return AutoTrade.objects.create(**base)


def test_unpriced_close_blocks_new_manual_live_entries(qe):
    _live_row(qe.profile, strike=24100, instrument_token="NSE_FO|2", status="CLOSED", exit_price=None)
    r = qe.post()
    assert r.status_code == 409 and "exit price unresolved" in r.json()["error"]
    assert qe.broker.orders() == []


def test_unpriced_close_blocks_automatic_live_entries(live_profile, auto_gates):
    _live_row(live_profile, strike=24100, instrument_token="NSE_FO|2", status="CLOSED", exit_price=None)
    _run_auto(live_profile)
    assert auto_gates.orders() == []
    assert len(_trades(live_profile)) == 1


def test_priced_close_does_not_block(qe):
    # settled: priced exit AND broker-confirmed entry fill (rev5: P&L basis known)
    _live_row(qe.profile, strike=24100, instrument_token="NSE_FO|2", status="CLOSED", exit_price=110,
              fill_price_actual=101)
    assert qe.post().status_code == 200


def test_auto_entry_refused_while_manual_trade_holds_contract(live_profile, auto_gates):
    _live_row(live_profile)                                         # e.g. a quick-execute fill
    _run_auto(live_profile)
    assert auto_gates.orders() == []
    assert len(_trades(live_profile)) == 1


def test_manual_entry_refused_while_auto_trade_holds_contract(qe):
    _live_row(qe.profile)
    r = qe.post()
    assert r.status_code == 409 and "already holds" in r.json()["error"]
    assert qe.broker.orders() == []


def test_auto_entry_writes_its_row_under_the_shared_entry_lock(live_profile, auto_gates, monkeypatch):
    """The trade row is written in the same transaction, right after the
    shared lock_live_entry check (profile row lock + broker/account/contract)."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from autotrade.models import AutoTrade
    from autotrade.services import live_policy

    events = []
    real_lock, real_create = live_policy.lock_live_entry, AutoTrade.objects.create

    def lock(*a, **k):
        with CaptureQueriesContext(connection) as ctx:
            reason = real_lock(*a, **k)
        events.append(("lock", connection.in_atomic_block,
                       any("FOR UPDATE" in q["sql"].upper() and "autotradeprofile" in q["sql"].lower()
                           for q in ctx.captured_queries)))
        return reason

    def create(*a, **k):
        events.append(("create", connection.in_atomic_block, k.get("execution_state")))
        return real_create(*a, **k)

    monkeypatch.setattr(live_policy, "lock_live_entry", lock)
    monkeypatch.setattr(AutoTrade.objects, "create", create)
    _run_auto(live_profile)
    assert events == [("lock", True, True), ("create", True, "SUBMITTING")]
    assert len(auto_gates.orders("BUY")) == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_auto_and_manual_entries_reach_the_broker_once(transactional_db, auto_gates, monkeypatch):
    """The automatic engine and a manual quick-execute on the same contract at
    the same moment: the shared profile row lock lets exactly one through."""
    from django.contrib.auth import get_user_model
    from django.db import connection
    from django.test import Client

    from autotrade.models import AutoTrade, AutoTradeProfile

    user = get_user_model().objects.create_user(f"amb_x_{uuid.uuid4().hex[:8]}", password="pw")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(pk=profile.pk).update(
        broker="upstox", upstox_access_token=FAKE_TOKEN, paper_mode=False, enabled=True,
        indices="NIFTY", max_open_trades=3, lots_per_trade=1, daily_loss_limit=100000,
        min_confidence="MEDIUM", kill_switch=False,
    )
    profile.refresh_from_db()
    _qe_gates(monkeypatch)
    real_create = AutoTrade.objects.create
    import time as _time

    def slow_create(*a, **k):
        _time.sleep(0.4)
        return real_create(*a, **k)

    monkeypatch.setattr(AutoTrade.objects, "create", slow_create)
    # Widen the window between the entry check and the row write so the
    # manual request's check lands inside it (without the lock: two BUYs).
    import autotrade.services.live_policy as _lp

    real_contract_block = _lp.contract_entry_block

    def slow_contract_block(*a, **k):
        reason = real_contract_block(*a, **k)
        _time.sleep(1.5)
        return reason

    monkeypatch.setattr(_lp, "contract_entry_block", slow_contract_block)
    barrier = threading.Barrier(2)
    errors = []

    def auto():
        try:
            barrier.wait(timeout=10)
            _run_auto(AutoTradeProfile.objects.get(pk=profile.pk))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    def manual():
        try:
            c = Client()
            c.force_login(user)
            barrier.wait(timeout=10)
            _qe_post(c)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=auto), threading.Thread(target=manual)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=60)
    assert errors == []
    assert len(auto_gates.orders("BUY")) == 1
    assert AutoTrade.objects.filter(user=user, paper_trade=False).count() == 1


def test_live_entry_refused_without_row_locks(live_profile, monkeypatch):
    from django.db import connection, transaction

    from autotrade.services.live_policy import lock_live_entry

    monkeypatch.setattr(connection.features, "has_select_for_update", False)
    with transaction.atomic():
        assert "row locks" in lock_live_entry(live_profile, "NIFTY", 24000, "CE")


# live paths blocked when fills / protection can't be verified

def test_non_upstox_broker_manual_live_entry_refused(qe):
    from autotrade.models import AutoTradeProfile

    AutoTradeProfile.objects.filter(pk=qe.profile.pk).update(broker="kite")
    r = qe.post()
    assert r.status_code == 409 and "blocked for broker 'kite'" in r.json()["error"]
    assert qe.broker.orders() == []


def test_non_upstox_stop_refused_sends_no_unverifiable_flatten():
    from unittest.mock import MagicMock

    from autotrade.services.live_protection import UNPROTECTED, place_entry_stop

    adapter = MagicMock()
    adapter.place_sl_sell.return_value = ""                         # stop refused
    trade = SimpleNamespace(id=5, notes="", status="OPEN", save=lambda **k: None)
    assert place_entry_stop(adapter, trade, KEY, 65, 90.0) == UNPROTECTED
    adapter.place_market_sell.assert_not_called()
    assert trade.status == "OPEN" and "no flatten SELL sent" in trade.notes


def test_non_upstox_manual_stop_update_refused(broker, open_live_trade, live_profile, monkeypatch):
    from unittest.mock import MagicMock

    from django.test import Client

    from autotrade.models import AutoTradeProfile

    t = open_live_trade()
    AutoTradeProfile.objects.filter(pk=live_profile.pk).update(broker="kite")
    fake = MagicMock()
    monkeypatch.setattr("autotrade.services.broker_adapter.get_broker_adapter", lambda profile: fake)
    c = Client()
    c.force_login(live_profile.user)
    r = c.post(f"/autotrade/api/position/{t.id}/update-sl/", json.dumps({"sl": 95}),
               content_type="application/json")
    assert r.status_code == 409
    fake.cancel_order.assert_not_called()
    fake.place_sl_sell.assert_not_called()


# end-of-day through the shared routine (Upstox)

def test_eod_closes_only_on_confirmed_fill(broker, open_live_trade, monkeypatch):
    from autotrade import tasks

    t = open_live_trade()
    monkeypatch.setattr(tasks, "_nrml_trades_expiring_today", lambda: [])
    broker.fill_price = 111.0
    tasks.eod_close_all()
    t.refresh_from_db()
    assert (t.status, float(t.exit_price), t.exit_reason) == ("CLOSED", 111.0, "EOD")
    (sell,) = broker.orders("SELL", "MARKET")
    assert sell["tag"] == f"TAX{t.id}"
    assert broker.orders_by_id[f"SL-{t.id}"]["status"] == "cancelled"


def test_eod_unfilled_exit_is_not_closed_and_sends_once(broker, open_live_trade, monkeypatch):
    from autotrade import tasks

    t = open_live_trade()
    monkeypatch.setattr(tasks, "_nrml_trades_expiring_today", lambda: [])
    broker.next_fills = [("open", 0)]
    tasks.eod_close_all()
    t.refresh_from_db()
    assert t.status != "CLOSED" and t.closed_at is None
    assert len(broker.orders("SELL", "MARKET")) == 1


# ── rev5 (24 Oct): every unresolved live state blocks new live entries ──────

_OTHER = dict(strike=24100, instrument_token="NSE_FO|2")
REV5_BLOCKING = {
    "exit_sell_unknown": dict(fill_price_actual=100, notes=" | EXIT_SELL_UNKNOWN TAX7 — reconcile"),
    "t1_unknown": dict(fill_price_actual=100, t1_exit_state="UNKNOWN"),
    "t1_submitting": dict(fill_price_actual=100, t1_exit_state="SUBMITTING"),
    "topup_unknown": dict(fill_price_actual=100, notes=" | follow-up BUY outcome UNKNOWN (timeout)"),
    "topup_sent_legacy": dict(fill_price_actual=100, notes=" | PARTIAL_FOLLOWUP sent for 45"),
    "kill_unresolved": dict(fill_price_actual=100, notes=" | KILL_UNRESOLVED: not sold"),
    "entry_accepted_unconfirmed": dict(execution_state="ACCEPTED", fill_verified=False),
    "entry_partial_not_final": dict(execution_state="PARTIAL", fill_verified=False),
    "closed_without_entry_fill": dict(status="CLOSED", exit_price=110),
    "closed_with_zero_entry_fill": dict(status="CLOSED", exit_price=110, fill_price_actual=0),
    "t1_booked_without_entry_fill": dict(t1_exit_state="FILLED"),
    "pnl_basis_marked": dict(status="CLOSED", exit_price=110, fill_price_actual=101,
                             notes=" | PNL_BASIS_UNRESOLVED: booked from the decision quote"),
}


@pytest.mark.parametrize("state", sorted(REV5_BLOCKING))
def test_rev5_unresolved_state_blocks_account_entries(live_profile, state):
    from autotrade.services.live_policy import account_entry_block

    t = _live_row(live_profile, **_OTHER, **REV5_BLOCKING[state])
    reason = account_entry_block(live_profile.user_id)
    assert f"#{t.id}" in reason and "no new live entries" in reason


@pytest.mark.parametrize("state", sorted(REV5_BLOCKING))
def test_rev5_unresolved_state_blocks_manual_quick_execute(qe, state):
    _live_row(qe.profile, **_OTHER, **REV5_BLOCKING[state])
    r = qe.post()
    assert r.status_code == 409 and "no new live entries" in r.json()["error"]
    assert qe.broker.orders() == []


@pytest.mark.parametrize("state", sorted(REV5_BLOCKING))
def test_rev5_unresolved_state_blocks_automatic_entry(live_profile, auto_gates, state, monkeypatch):
    from autotrade.services import live_policy

    reasons, real = [], live_policy.lock_live_entry
    monkeypatch.setattr(live_policy, "lock_live_entry", lambda *a, **k: reasons.append(real(*a, **k)) or reasons[-1])
    # another index: the existing one-open-trade-per-index rule must not be what refuses
    _live_row(live_profile, index="BANKNIFTY", strike=50000, instrument_token="NSE_FO|3",
              **REV5_BLOCKING[state])
    _run_auto(live_profile)
    assert auto_gates.orders() == []
    assert len(_trades(live_profile)) == 1
    assert len(reasons) == 1 and "no new live entries" in reasons[0]     # refused by the shared policy


@pytest.mark.parametrize("kw", [
    dict(fill_price_actual=101, fill_verified=True),                                   # healthy open
    dict(status="CLOSED", exit_price=110, fill_price_actual=101),                      # settled close
    dict(status="CLOSED", exit_price=110, fill_price_actual=101,
         notes=" | EXIT_SELL_UNKNOWN TAX7 → later confirmed"),                         # closed = resolved
    dict(status="FAILED", execution_state="REJECTED", t1_exit_state="UNKNOWN"),       # terminal
], ids=["open_settled", "closed_settled", "closed_after_unknown", "failed"])
def test_rev5_settled_rows_do_not_block(live_profile, kw):
    from autotrade.services.live_policy import account_entry_block

    _live_row(live_profile, **_OTHER, **kw)
    assert account_entry_block(live_profile.user_id) == ""


@pytest.mark.parametrize("state", sorted(REV5_BLOCKING))
def test_rev5_paper_rows_never_block_live(live_profile, state):
    from autotrade.services.live_policy import account_entry_block

    _live_row(live_profile, **_OTHER, **{**REV5_BLOCKING[state], "paper_trade": True})
    assert account_entry_block(live_profile.user_id) == ""


def test_rev5_entry_check_error_fails_closed(qe, monkeypatch):
    from autotrade.services import live_policy

    def boom(*a, **k):
        raise RuntimeError("database went away")

    monkeypatch.setattr(live_policy, "account_entry_block", boom)
    r = qe.post()
    assert r.status_code == 409 and "fail-closed" in r.json()["error"]
    assert qe.broker.orders() == []


def test_rev5_entry_check_error_fails_closed_automatic(live_profile, auto_gates, monkeypatch):
    from autotrade.services import live_policy

    monkeypatch.setattr(live_policy, "contract_entry_block",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db error")))
    reasons, real = [], live_policy.lock_live_entry
    monkeypatch.setattr(live_policy, "lock_live_entry", lambda *a, **k: reasons.append(real(*a, **k)) or reasons[-1])
    _run_auto(live_profile)
    assert auto_gates.orders() == [] and _trades(live_profile) == []
    assert len(reasons) == 1 and "fail-closed" in reasons[0]         # a refusal, not a crash


def test_rev5_lock_refuses_while_kill_switch_set(live_profile):
    from django.db import transaction

    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import lock_live_entry

    AutoTradeProfile.objects.filter(pk=live_profile.pk).update(kill_switch=True)
    with transaction.atomic():
        assert "kill switch" in lock_live_entry(live_profile, "NIFTY", 24000, "CE")


# ── rev5: emergency stop ─────────────────────────────────────────────────────

@pytest.fixture
def kill(live_profile, broker, monkeypatch):
    from autotrade import tasks

    monkeypatch.setattr(tasks, "_ltp_and_quote", lambda trade: (110.0, {}))
    return live_profile


def _stop(profile):
    from autotrade.rms import run_emergency_stop

    profile.user.refresh_from_db()
    return run_emergency_stop(profile.user)


def test_rev5_kill_disables_entries_first_and_keeps_live_positions_open(kill, broker):
    from autotrade.models import AutoTrade, AutoTradeProfile

    live = _live_row(kill, fill_price_actual=100)
    stop = broker.add_order("SL-9", side="SELL", qty=65, status="trigger pending", order_type="SL",
                            tag=f"TAS{live.id}")
    res = _stop(kill)
    p = AutoTradeProfile.objects.get(pk=kill.pk)
    assert (p.enabled, p.kill_switch) == (False, True)
    live.refresh_from_db()
    assert live.status == "OPEN" and live.exit_price is None          # never marked CLOSED
    assert "KILL_UNRESOLVED" in live.notes and res["live_left_open"] == [live.id]
    assert stop["status"] == "trigger pending"                        # protective stop kept
    assert broker.orders() == []                                      # no liquidation SELL
    assert AutoTrade.objects.get(pk=live.pk).status == "OPEN"


def test_rev5_kill_cancels_only_app_buys_and_verifies(kill, broker):
    _live_row(kill, fill_price_actual=100, buy_order_id="BUY-7", status="PENDING",
              execution_state="ACCEPTED", **_OTHER)
    own = broker.add_order("BUY-7", side="BUY", qty=65, status="open", order_type="LIMIT", key="NSE_FO|2")
    tagged = broker.add_order("BUY-8", side="BUY", qty=65, status="open", order_type="LIMIT", tag="TAB55")
    foreign = broker.add_order("BUY-X", side="BUY", qty=10, status="open", order_type="LIMIT", tag="")
    res = _stop(kill)
    assert (own["status"], tagged["status"], foreign["status"]) == ("cancelled", "cancelled", "open")
    assert (res["broker_orders_attempted"], res["broker_orders_cancelled"]) == (2, 2)
    assert res["broker_cancel_verified"] is True and res["errors"] == []


def test_rev5_kill_reports_unverified_cancel(kill, broker):
    broker.add_order("BUY-8", side="BUY", qty=65, status="open", order_type="LIMIT", tag="TAB55")
    broker.cancel_effects = [(200, {"status": "success", "data": {"order_id": "BUY-8"}})]   # says ok, isn't
    res = _stop(kill)
    assert res["broker_cancel_verified"] is False
    assert any("still working" in e for e in res["errors"])


def test_rev5_kill_unreadable_book_cancels_nothing_and_says_so(kill, broker):
    broker.add_order("BUY-8", side="BUY", qty=65, status="open", order_type="LIMIT", tag="TAB55")
    broker.book_reply = (500, {"status": "error"})
    res = _stop(kill)
    assert broker.deletes() == [] and res["broker_cancel_verified"] is False
    assert any("unreadable" in e for e in res["errors"])
    from autotrade.models import AutoTradeProfile

    assert AutoTradeProfile.objects.get(pk=kill.pk).kill_switch is True    # entries still off


def test_rev5_kill_closes_paper_at_a_quote_and_never_without_one(kill, broker, monkeypatch):
    from autotrade import tasks

    paper = _live_row(kill, paper_trade=True)
    res = _stop(kill)
    paper.refresh_from_db()
    assert (paper.status, float(paper.exit_price)) == ("CLOSED", 110.0) and res["options_closed"] == 1

    monkeypatch.setattr(tasks, "_ltp_and_quote", lambda trade: (None, {}))
    paper2 = _live_row(kill, paper_trade=True, **_OTHER)
    res2 = _stop(kill)
    paper2.refresh_from_db()
    assert paper2.status == "OPEN" and res2["paper_left_open"] == [paper2.id]


def test_rev5_kill_blocks_live_entries_until_position_closed(kill, qe):
    _live_row(kill, fill_price_actual=100, **_OTHER)
    _stop(kill)
    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import account_entry_block

    assert "emergency stop" in account_entry_block(kill.user_id)
    AutoTradeProfile.objects.filter(pk=kill.pk).update(kill_switch=False)  # owner resets the switch
    r = qe.post()
    assert r.status_code == 409 and qe.broker.orders() == []          # still blocked by the open row


def test_rev5_kill_never_calls_missing_broker_methods():
    import inspect

    from autotrade import rms
    from autotrade.services.upstox_orders import UpstoxOrderService

    src = inspect.getsource(rms._cancel_broker_orders)
    for name in ("get_order_book_checked", "cancel_order"):
        assert name in src and hasattr(UpstoxOrderService, name)
    assert "get_open_orders" not in src


def test_rev5_kill_view_reports_real_result(kill, broker):
    from django.contrib.messages import get_messages
    from django.test import Client

    _live_row(kill, fill_price_actual=100)
    c = Client()
    c.force_login(kill.user)
    r = c.post("/strategy/kill-switch/")
    text = " ".join(str(m) for m in get_messages(r.wsgi_request))
    assert "LIVE positions NOT sold" in text and "new entries disabled" in text


# ── rev5: realized P&L measured from the broker's entry fill ─────────────────

def test_rev5_pnl_entry_price_basis(live_profile):
    t = _live_row(live_profile, fill_price_actual=104)
    assert t.pnl_entry_price() == 104.0
    assert _live_row(live_profile, **_OTHER).pnl_entry_price() == 100.0
    assert _live_row(live_profile, fill_price_actual=0, strike=24200).pnl_entry_price() == 100.0
    assert _live_row(live_profile, paper_trade=True, fill_price_actual=104).pnl_entry_price() == 100.0


def test_rev5_live_close_books_from_fill_and_daily_limit_sees_it(live_profile, monkeypatch):
    from autotrade import tasks
    from autotrade.models import AutoTradeProfile

    monkeypatch.setattr("autotrade.tasks._send_trade_alert", lambda *a, **k: None, raising=False)
    t = _live_row(live_profile, fill_price_actual=104)
    before = float(AutoTradeProfile.objects.get(pk=live_profile.pk).daily_pnl)
    tasks._close_trade(t, 120.0, "TARGET")
    t.refresh_from_db()
    assert float(t.pnl) == (120 - 104) * 65                         # not (120-100)*65
    after = float(AutoTradeProfile.objects.get(pk=live_profile.pk).daily_pnl)
    assert round(after - before, 2) == (120 - 104) * 65


def test_rev5_paper_close_still_books_from_entry_price(live_profile, monkeypatch):
    from autotrade import tasks

    monkeypatch.setattr("autotrade.services.paper_fill.exit_fill", lambda price, meta, reason: price)
    t = _live_row(live_profile, paper_trade=True, fill_price_actual=104)
    tasks._close_trade(t, 120.0, "TARGET")
    t.refresh_from_db()
    assert float(t.pnl) == (120 - 100) * 65


def test_rev5_t1_booked_before_entry_fill_is_marked(live_profile):
    from autotrade.tasks import _pnl_basis_note

    assert "PNL_BASIS_UNRESOLVED" in _pnl_basis_note(_live_row(live_profile))
    assert _pnl_basis_note(_live_row(live_profile, fill_price_actual=101, **_OTHER)) == ""
    assert _pnl_basis_note(_live_row(live_profile, paper_trade=True, strike=24200)) == ""


# ── rev6 (24 Oct 2026): confirmed stops, fail-closed kill switch, alerts ────

@pytest.fixture
def alerts(monkeypatch):
    """Record safety alerts instead of sending them (delivery is unit-tested)."""
    from autotrade.services import safety_alerts

    sent = []
    monkeypatch.setattr(safety_alerts, "safety_alert", lambda key, text, user=None: sent.append((key, text)) or True)
    return sent


@pytest.mark.parametrize("kw", [dict(sl_order_id=""), dict(sl_verified=False)],
                         ids=["no_stop_id", "stop_not_confirmed"])
def test_rev6_open_live_trade_without_confirmed_stop_blocks_entries(qe, kw):
    from autotrade.services.live_policy import account_entry_block

    t = _live_row(qe.profile, **_OTHER, fill_price_actual=101, **kw)
    assert "working stop-loss" in account_entry_block(qe.profile.user_id)
    r = qe.post()
    assert r.status_code == 409 and f"#{t.id}" in r.json()["error"]
    assert qe.broker.orders() == []


def test_rev6_unconfirmed_stop_blocks_automatic_entry(live_profile, auto_gates):
    _live_row(live_profile, index="BANKNIFTY", strike=50000, instrument_token="NSE_FO|3",
              fill_price_actual=101, sl_verified=False)
    _run_auto(live_profile)
    assert auto_gates.orders() == []


def test_rev6_closed_trade_with_unverified_stop_does_not_block(live_profile):
    from autotrade.services.live_policy import account_entry_block

    _live_row(live_profile, **_OTHER, status="CLOSED", exit_price=110, fill_price_actual=101,
              sl_order_id="", sl_verified=False)
    assert account_entry_block(live_profile.user_id) == ""


def _stub_ops(book_ok=True, book=None, place=("SL-1", "ACCEPTED"), raise_book=False):
    from autotrade.services.live_protection import StopOps

    def order_book():
        if raise_book:
            raise RuntimeError("timeout")
        return book_ok, list(book or [])

    return StopOps(KEY, cancel=lambda oid: True, place=lambda *a: place, order_book=order_book)


@pytest.mark.parametrize("book_ok,book,raise_book,verified", [
    (True, [{"order_id": "SL-1", "status": "trigger pending"}], False, True),
    (True, [{"order_id": "SL-1", "status": "open"}], False, True),
    (True, [{"order_id": "SL-1", "status": "rejected"}], False, False),
    (True, [], False, False),                       # accepted but not listed yet
    (False, [], False, False),                      # book unreadable
    (True, [], True, False),                        # book read raised
], ids=["trigger_pending", "open", "rejected", "not_listed", "unreadable", "raised"])
def test_rev6_stop_verified_only_on_broker_working_evidence(live_profile, book_ok, book, raise_book, verified):
    from autotrade.services.live_protection import _confirm_working

    t = _live_row(live_profile, sl_order_id="SL-1", sl_verified=False)
    assert _confirm_working(t, _stub_ops(book_ok, book, raise_book=raise_book), "SL-1") is verified
    t.refresh_from_db()
    assert t.sl_verified is verified


def test_rev6_entry_stop_unknown_raises_alert_and_blocks(live_profile, broker, alerts):
    from unittest.mock import MagicMock

    from autotrade.services.live_policy import account_entry_block
    from autotrade.services.live_protection import UNPROTECTED, place_entry_stop
    from autotrade.services.order_outcome import SubmissionUncertain

    t = _live_row(live_profile, sl_order_id="", sl_verified=False, fill_price_actual=100)
    adapter = MagicMock()
    adapter.place_sl_sell.side_effect = SubmissionUncertain("read timeout")
    adapter.order_book.return_value = (True, [])
    adapter._service = None
    assert place_entry_stop(adapter, t, KEY, 65, 90.0) == UNPROTECTED
    adapter.place_market_sell.assert_not_called()                   # never flattened on an unclear stop
    assert len(alerts) == 1 and f"TAS{t.id}" in alerts[0][1] and "NO working stop-loss" in alerts[0][1]
    assert "working stop-loss" in account_entry_block(live_profile.user_id)


def test_rev6_stop_refused_flatten_unconfirmed_alerts(live_profile, alerts):
    from unittest.mock import MagicMock

    from autotrade.services.live_protection import UNPROTECTED, place_entry_stop

    t = _live_row(live_profile, sl_order_id="", sl_verified=False)
    adapter = MagicMock()
    adapter.place_sl_sell.return_value = ""                         # refused; not Upstox → no flatten
    assert place_entry_stop(adapter, t, KEY, 65, 90.0) == UNPROTECTED
    assert len(alerts) == 1 and "can't be confirmed here" in alerts[0][1] and f"TAS{t.id}" in alerts[0][1]


def test_rev6_exit_sell_unknown_alerts(broker, open_live_trade, alerts):
    t = open_live_trade()
    broker.post_effects = [Lost()]                                  # the exit SELL reply is lost
    state = _exit(t)
    assert state[0] == "open"
    assert any(k.startswith(f"exit_unknown:{t.id}") for k, _ in alerts)


# kill switch: fail closed, serialized, re-checked before the BUY

def test_rev6_kill_db_write_failure_sets_fallback_alerts_and_blocks(kill, broker, alerts, monkeypatch):
    from django.core.cache import cache
    from django.db import transaction

    from autotrade import rms
    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import KILL_FALLBACK_KEY, kill_recheck, lock_live_entry

    key = KILL_FALLBACK_KEY.format(uid=kill.user_id)
    cache.delete(key)
    monkeypatch.setattr(rms._time if hasattr(rms, "_time") else __import__("time"), "sleep", lambda s: None)

    class Boom:
        def filter(self, *a, **k):
            raise RuntimeError("database is locked")

    real = AutoTradeProfile.objects
    monkeypatch.setattr(AutoTradeProfile, "objects", Boom())
    try:
        res = _stop(kill)
    finally:
        monkeypatch.setattr(AutoTradeProfile, "objects", real)
    try:
        assert res["entries_disabled"] is False
        assert any("cache fallback block set" in e for e in res["errors"])
        assert any(k.startswith(f"kill_failed:{kill.user_id}") for k, _ in alerts)
        assert AutoTradeProfile.objects.get(pk=kill.pk).kill_switch is False   # the DB write really failed
        with transaction.atomic():
            assert "kill switch" in lock_live_entry(kill, "NIFTY", 24000, "CE")   # fallback honoured
        assert "kill switch" in kill_recheck(kill.user_id)
    finally:
        cache.delete(key)


def test_rev6_kill_second_concurrent_run_only_reapplies_entry_block(kill, broker):
    from django.core.cache import cache

    from autotrade.models import AutoTradeProfile

    cache.set(f"kill_run:{kill.user_id}", 1, 60)                    # a run in progress
    try:
        paper = _live_row(kill, paper_trade=True)
        res = _stop(kill)
    finally:
        cache.delete(f"kill_run:{kill.user_id}")
    assert res["in_progress"] is True and res["entries_disabled"] is True
    p = AutoTradeProfile.objects.get(pk=kill.pk)
    assert (p.enabled, p.kill_switch) == (False, True)
    paper.refresh_from_db()
    assert paper.status == "OPEN"                                   # the other run owns steps 2–3
    assert broker.deletes() == []


def test_rev6_kill_run_lock_released_after_run(kill, broker):
    from django.core.cache import cache

    _stop(kill)
    assert cache.get(f"kill_run:{kill.user_id}") is None
    assert _stop(kill)["in_progress"] is False


def test_rev6_kill_reports_unprotected_live_positions_and_alerts(kill, broker, alerts):
    live = _live_row(kill, fill_price_actual=100, sl_order_id="", sl_verified=False)
    res = _stop(kill)
    assert res["live_left_open"] == [live.id] and res["live_unprotected"] == [live.id]
    assert any(k.startswith(f"kill_result:{kill.user_id}") for k, _ in alerts)


def test_rev6_kill_concurrent_threads_both_disable_entries(transactional_db, broker, monkeypatch):
    """Two kill requests at once: both return, entries end disabled, nothing raises."""
    from django.contrib.auth import get_user_model
    from django.db import connection

    from autotrade import tasks
    from autotrade.models import AutoTradeProfile
    from autotrade.rms import run_emergency_stop

    monkeypatch.setattr(tasks, "_ltp_and_quote", lambda trade: (110.0, {}))
    user = get_user_model().objects.create_user(f"kc_{uuid.uuid4().hex[:8]}", password="pw")
    AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(user=user).update(broker="upstox", upstox_access_token=FAKE_TOKEN,
                                                      paper_mode=False, enabled=True)
    results, errors = [], []

    def run():
        try:
            results.append(run_emergency_stop(user))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert errors == [] and len(results) == 2
    assert all(r["entries_disabled"] for r in results)
    p = AutoTradeProfile.objects.get(user=user)
    assert (p.enabled, p.kill_switch) == (False, True)


def _kill_after_lock(monkeypatch, profile):
    """Simulate the kill switch landing between the entry lock and the BUY."""
    from autotrade.models import AutoTradeProfile
    from autotrade.services import live_policy

    real = live_policy.lock_live_entry

    def lock_then_kill(*a, **k):
        reason = real(*a, **k)
        AutoTradeProfile.objects.filter(pk=profile.pk).update(kill_switch=True)
        return reason

    monkeypatch.setattr(live_policy, "lock_live_entry", lock_then_kill)


def test_rev6_kill_between_lock_and_buy_stops_manual_entry(qe, monkeypatch):
    _kill_after_lock(monkeypatch, qe.profile)
    r = qe.post()
    assert r.status_code == 409 and "kill switch" in r.json()["error"]
    assert qe.broker.orders() == []
    t = _only_trade(qe.profile)
    assert (t.status, t.execution_state) == ("FAILED", "CANCELLED")


def test_rev6_kill_between_lock_and_buy_stops_automatic_entry(live_profile, auto_gates, monkeypatch):
    _kill_after_lock(monkeypatch, live_profile)
    _run_auto(live_profile)
    assert auto_gates.orders() == []
    t = _only_trade(live_profile)
    assert (t.status, t.execution_state) == ("FAILED", "CANCELLED")


def test_rev6_kill_recheck_read_error_fails_closed(live_profile, monkeypatch):
    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import kill_recheck

    assert kill_recheck(live_profile.user_id) == ""

    class Boom:
        def filter(self, *a, **k):
            raise RuntimeError("connection reset")

    monkeypatch.setattr(AutoTradeProfile, "objects", Boom())
    assert "fail-closed" in kill_recheck(live_profile.user_id)


def test_rev6_strategy_kill_is_post_only_and_list_uses_a_form(live_profile):
    from pathlib import Path

    from django.test import Client

    c = Client()
    c.force_login(live_profile.user)
    assert c.get("/strategy/kill-switch/").status_code == 405
    html = Path("strategy/templates/strategy/list.html").read_text()
    i = html.index("{% url 'strategy:kill_switch' %}")
    assert 'method="post"' in html[max(0, i - 120):i] and "csrf_token" in html[i:i + 200]


def test_rev6_strategy_kill_view_reports_a_crash_instead_of_500(live_profile, alerts, monkeypatch):
    from django.test import Client

    def boom(user):
        raise RuntimeError("redis down")

    monkeypatch.setattr("autotrade.rms.run_emergency_stop", boom)
    c = Client()
    c.force_login(live_profile.user)
    r = c.post("/strategy/kill-switch/", follow=True)
    assert r.status_code == 200
    assert "KILL SWITCH FAILED" in r.content.decode()
    assert any(k.startswith("kill_crash:") for k, _ in alerts)


def test_rev6_kill_reset_clears_cache_fallback(live_profile):
    from django.core.cache import cache
    from django.test import Client

    from autotrade.services.live_policy import KILL_FALLBACK_KEY, kill_fallback_set

    cache.set(KILL_FALLBACK_KEY.format(uid=live_profile.user_id), 1, 60)
    c = Client()
    c.force_login(live_profile.user)
    c.post("/autotrade/kill-switch/", {"action": "reset"})
    assert kill_fallback_set(live_profile.user_id) is False


# safety_alert delivery rules

def test_rev6_safety_alert_never_raises_and_logs_when_undelivered(monkeypatch, caplog):
    from django.core.cache import cache

    from accounts import telegram_service
    from autotrade.services.safety_alerts import safety_alert

    key = f"t-{uuid.uuid4().hex}"
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "123")
    monkeypatch.setattr(telegram_service, "send", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    with caplog.at_level("CRITICAL"):
        assert safety_alert(key, "test") is False
    assert "NOT DELIVERED" in caplog.text
    cache.delete(f"safety_alert:{key}")


def test_rev6_safety_alert_throttles_but_sends_when_cache_unreachable(monkeypatch):
    from django.core.cache import cache

    from accounts import telegram_service
    from autotrade.services import safety_alerts

    sent = []
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "123")
    monkeypatch.setattr(telegram_service, "send", lambda chat, text, parse_mode=None: sent.append(text) or True)
    key = f"t-{uuid.uuid4().hex}"
    try:
        assert safety_alerts.safety_alert(key, "one") is True
        assert safety_alerts.safety_alert(key, "two") is False          # throttled
        assert len(sent) == 1
    finally:
        cache.delete(f"safety_alert:{key}")
    monkeypatch.setattr(cache, "add", lambda *a, **k: None)            # IGNORE_EXCEPTIONS → None
    assert safety_alerts.safety_alert(key, "three") is True and len(sent) == 2


# broker_exit: a SELL needs a working safety store

def test_rev6_broker_exit_refuses_sell_when_cache_cannot_store(monkeypatch):
    from unittest.mock import MagicMock

    from autotrade.services import broker_exit

    monkeypatch.setattr(broker_exit.cache, "get", lambda *a, **k: None)   # writes silently lost
    svc = MagicMock()
    with pytest.raises(broker_exit.ExitError, match="Redis"):
        broker_exit._sell_guard(svc, SimpleNamespace(user_id=1), KEY)
    assert svc.mock_calls == []                                     # not even a read


# settle_live_trade

def _settle(*args):
    from io import StringIO

    from django.core.management import call_command

    out = StringIO()
    call_command("settle_live_trade", *[str(a) for a in args], stdout=out)
    return out.getvalue()


def test_rev6_settle_dry_run_writes_nothing(live_profile):
    t = _live_row(live_profile, status="CLOSED", exit_price=None, fill_price_actual=100, pnl=0)
    out = _settle(t.id, "--exit-price", "110", "--evidence", "SELL 2410-1")
    assert "DRY RUN" in out
    t.refresh_from_db()
    assert t.exit_price is None and "SETTLED" not in (t.notes or "")


def test_rev6_settle_unpriced_close_books_pnl_and_unblocks(live_profile):
    from django.utils import timezone

    from accounts.models import UserAuditLog
    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_policy import account_entry_block

    t = _live_row(live_profile, status="CLOSED", exit_price=None, fill_price_actual=100, pnl=0,
                  closed_at=timezone.now())
    assert account_entry_block(live_profile.user_id)
    before = AutoTradeProfile.objects.get(pk=live_profile.pk)
    before.reset_daily_pnl_if_needed()
    before.save()
    before.refresh_from_db()
    out = _settle(t.id, "--exit-price", "110", "--evidence", "SELL 2410-1", "--apply")
    t.refresh_from_db()
    assert float(t.exit_price) == 110 and float(t.pnl) == 650.0          # (110-100) x 65
    assert "evidence: SELL 2410-1" in t.notes
    p = AutoTradeProfile.objects.get(pk=live_profile.pk)
    assert float(p.daily_pnl) == float(before.daily_pnl) + 650.0
    assert p.trades_today == before.trades_today + 1
    assert UserAuditLog.objects.filter(user=live_profile.user, action="ADMIN_ACTION").exists()
    assert account_entry_block(live_profile.user_id) == "" and "not blocked" in out


def test_rev6_settle_refuses_paper_missing_evidence_and_unknown_marker(live_profile):
    from django.core.management.base import CommandError

    paper = _live_row(live_profile, paper_trade=True, status="CLOSED", exit_price=None)
    with pytest.raises(CommandError, match="paper"):
        _settle(paper.id, "--exit-price", "110", "--evidence", "SELL 1234")
    live = _live_row(live_profile, **_OTHER)
    with pytest.raises(CommandError, match="evidence"):
        _settle(live.id, "--clear", "KILL_UNRESOLVED", "--evidence", "x")
    with pytest.raises(CommandError, match="not on this trade"):
        _settle(live.id, "--clear", "KILL_UNRESOLVED", "--evidence", "kill run 1")


def test_rev6_settle_clears_marker(live_profile):
    from autotrade.services.live_policy import account_entry_block

    t = _live_row(live_profile, fill_price_actual=100, notes=" | KILL_UNRESOLVED: not sold")
    assert account_entry_block(live_profile.user_id)
    _settle(t.id, "--clear", "KILL_UNRESOLVED", "--evidence", "position closed in app 14:02", "--apply")
    assert account_entry_block(live_profile.user_id) == ""


def test_rev6_service_health_reports_unsettled_live_trade(live_profile):
    from autotrade.service_health import check_live_safety

    assert check_live_safety()["ok"] is True or str(live_profile.user_id) not in check_live_safety()["detail"]
    t = _live_row(live_profile, sl_verified=False)
    row = check_live_safety()
    assert row["ok"] is False and f"#{t.id}" in row["detail"]


def test_rev6_settle_open_trade_closed_at_broker(live_profile):
    from autotrade.services.live_policy import account_entry_block

    t = _live_row(live_profile, fill_price_actual=100, pnl=0, notes=" | KILL_UNRESOLVED: not sold")
    _settle(t.id, "--exit-price", "95", "--clear", "KILL_UNRESOLVED",
            "--evidence", "SELL 2410-9 in Upstox app", "--apply")
    t.refresh_from_db()
    assert (t.status, t.exit_reason, float(t.pnl)) == ("CLOSED", "MANUAL", -325.0)
    assert account_entry_block(live_profile.user_id) == ""
