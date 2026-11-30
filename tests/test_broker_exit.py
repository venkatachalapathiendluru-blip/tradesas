"""Exit orders for Upstox-held positions (autotrade/services/broker_exit.py).
Upstox is mocked — no real orders."""
import json

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache

from autotrade.models import AutoTradeProfile
from autotrade.services import broker_exit as bx

KEY = "NSE_FO|51354"


class FakeUpstox:
    """Positions + order book that react to place/cancel like Upstox."""

    def __init__(self, qty=260, ltp=50.0, product="D", orders=None, cancel_ok=True):
        self.pos = {"instrument_token": KEY, "trading_symbol": "NIFTY26OCT23050CE",
                    "quantity": qty, "product": product, "last_price": ltp, "average_price": 174.52,
                    "day_sell_quantity": 0}
        self.orders = list(orders or [])
        self.cancel_ok = cancel_ok
        self.placed = []
        self.modified = []
        self.fail_types = set()

    def _get(self, path, params=None):
        if path == "/portfolio/short-term-positions":
            return {"status": "success", "data": [self.pos]}
        if path == "/order/retrieve-all":
            return {"status": "success", "data": self.orders}
        if path == "/market-quote/ltp":
            return {"status": "success", "data": {"NSE_FO:NIFTY26OCT23050CE": {
                "last_price": self.pos["last_price"], "instrument_token": KEY}}}
        raise AssertionError(path)

    def _post(self, path, payload):
        if payload["order_type"] in self.fail_types:
            return {"status": "error", "message": "HTTP 400: rejected"}
        self.placed.append(payload)
        oid = f"OID{len(self.placed)}"
        st = "complete" if payload["order_type"] == "MARKET" else (
            "trigger pending" if payload["order_type"] == "SL" else "open")
        self.orders.append({"order_id": oid, "instrument_token": payload["instrument_token"],
                            "transaction_type": "SELL", "order_type": payload["order_type"],
                            "quantity": payload["quantity"], "pending_quantity": payload["quantity"],
                            "price": payload["price"], "trigger_price": payload["trigger_price"],
                            "status": st, "average_price": 49.9 if st == "complete" else 0,
                            "filled_quantity": payload["quantity"] if st == "complete" else 0})
        if st == "complete":
            self.pos["day_sell_quantity"] += self.pos["quantity"]
            self.pos["quantity"] = 0
        return {"status": "success", "data": {"order_id": oid}}

    def modify(self, o, order_type, price=0.0, trigger=0.0):
        mine = next(x for x in self.orders if x["order_id"] == o["order_id"])
        self.modified.append((o["order_id"], order_type, price, trigger))
        mine.update(order_type=order_type, price=price, trigger_price=trigger)
        if order_type == "MARKET":
            mine["status"] = "complete"
            mine["filled_quantity"] = mine["quantity"]
            self.pos["day_sell_quantity"] += self.pos["quantity"]
            self.pos["quantity"] = 0

    def cancel_order(self, oid):
        if not self.cancel_ok:
            return {"status": "error", "message": "HTTP 400: cannot cancel"}
        for o in self.orders:
            if o["order_id"] == oid:
                o["status"] = "cancelled"
        return {"status": "success", "data": {"order_id": oid}}


def _limit(qty=260, price=201.0):
    return {"order_id": "LIM1", "instrument_token": KEY, "transaction_type": "SELL", "order_type": "LIMIT",
            "quantity": qty, "pending_quantity": qty, "price": price, "trigger_price": 0, "status": "open",
            "filled_quantity": 0}


def _stop(qty=260, trigger=40.0):
    return {"order_id": "SL1", "instrument_token": KEY, "transaction_type": "SELL", "order_type": "SL",
            "quantity": qty, "pending_quantity": qty, "price": 38.0, "trigger_price": trigger,
            "status": "trigger pending", "filled_quantity": 0}


@pytest.fixture
def profile(db):
    u = User.objects.create_user("bx_user", password="x")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.broker, p.upstox_access_token = "upstox", "tok"
    p.save()
    keys = [bx._watch_key(u.pk), bx.WATCH_USERS, bx._sent_key(u.pk, KEY), bx._unclear_key(u.pk, KEY)]
    cache.delete_many(keys)
    yield p
    cache.delete_many(keys)


@pytest.fixture
def fake(monkeypatch):
    holder = {"svc": FakeUpstox()}
    monkeypatch.setattr(bx, "_svc", lambda profile: holder["svc"])
    monkeypatch.setattr(bx, "_modify", lambda svc, o, order_type, price=0.0, trigger=0.0:
                        svc.modify(o, order_type, price, trigger))
    monkeypatch.setattr(bx.time, "sleep", lambda s: None)
    return holder


def test_target_places_full_qty_limit_with_position_product(profile, fake):
    res = bx.set_target(profile, KEY, 201.03)
    p = fake["svc"].placed[0]
    assert res["ok"] and p["order_type"] == "LIMIT" and p["transaction_type"] == "SELL"
    assert p["quantity"] == 260 and p["product"] == "D" and p["price"] == 201.05


def test_target_below_price_is_refused(profile, fake):
    with pytest.raises(bx.ExitError, match="not above"):
        bx.set_target(profile, KEY, 45)
    assert fake["svc"].placed == []


def test_stop_is_sl_order_with_limit_below_trigger(profile, fake):
    bx.set_stop(profile, KEY, 40.02)
    p = fake["svc"].placed[0]
    assert p["order_type"] == "SL" and p["trigger_price"] == 40.0 and p["price"] == 38.0


def test_stop_above_price_is_refused(profile, fake):
    with pytest.raises(bx.ExitError, match="not below"):
        bx.set_stop(profile, KEY, 55)


def test_target_with_resting_stop_is_watched_not_a_second_order(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_stop()])
    res = bx.set_target(profile, KEY, 201)
    assert res["status"] == "watching" and fake["svc"].placed == []
    assert bx.watches(profile.user_id)[KEY] == {"target": 201.0, "sl_order_id": "SL1", "qty": 260}


def test_no_position_no_order(profile, fake):
    fake["svc"] = FakeUpstox(qty=0)
    with pytest.raises(bx.ExitError, match="No open long"):
        bx.set_target(profile, KEY, 201)
    fake["svc"] = FakeUpstox(qty=-65)
    with pytest.raises(bx.ExitError, match="No open long"):
        bx.exit_now(profile, KEY)


def test_exit_now_cancels_waiting_limit_first(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit()])
    res = bx.exit_now(profile, KEY)
    svc = fake["svc"]
    assert svc.orders[0]["status"] == "cancelled"
    assert [p["order_type"] for p in svc.placed] == ["MARKET"] and svc.placed[0]["quantity"] == 260
    assert res["ok"] and "Exited" in res["message"]


def test_exit_now_aborts_when_cancel_fails(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit()], cancel_ok=False)
    with pytest.raises(bx.ExitError, match="NOT exiting"):
        bx.exit_now(profile, KEY)
    assert fake["svc"].placed == []


def test_cancel_only_pending_sells(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit()])
    assert bx.cancel(profile, KEY, "LIM1")["status"] == "cancelled"
    with pytest.raises(bx.ExitError, match="no longer pending"):
        bx.cancel(profile, KEY, "LIM1")


def test_proxy_down_message(profile, fake):
    svc = fake["svc"]
    svc._post = lambda path, payload: {"status": "error", "message": "ProxyError('Unable to connect to proxy')"}
    with pytest.raises(bx.ExitError, match="Order route is down"):
        bx.set_target(profile, KEY, 201)


def test_api_requires_login_post_and_reports_refusal(client, profile, fake):
    url = "/autotrade/api/broker-exit/"
    assert client.post(url, "{}", content_type="application/json").status_code == 302
    client.force_login(profile.user)
    assert client.get(url).status_code == 405
    r = client.post(url, json.dumps({"action": "target", "instrument_key": KEY, "price": 10}),
                    content_type="application/json")
    assert r.status_code == 400 and "not above" in r.json()["error"]
    r = client.post(url, json.dumps({"action": "target", "instrument_key": KEY, "price": 201}),
                    content_type="application/json")
    assert r.status_code == 200 and r.json()["ok"] and r.json()["order_id"] == "OID1"


def test_api_not_connected(client, db):
    u = User.objects.create_user("bx_user2", password="x")
    client.force_login(u)
    r = client.post("/autotrade/api/broker-exit/", json.dumps({"action": "exit", "instrument_key": KEY}),
                    content_type="application/json")
    assert r.status_code == 400 and "not connected" in r.json()["error"]


def test_second_stop_or_target_says_use_change(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_stop()])
    with pytest.raises(bx.ExitError, match="use Change"):
        bx.set_stop(profile, KEY, 30)
    fake["svc"] = FakeUpstox(orders=[_limit()])
    with pytest.raises(bx.ExitError, match="use Change"):
        bx.set_target(profile, KEY, 150)


def test_stop_with_resting_target_swaps_and_watches_target(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit(price=201)])
    res = bx.set_stop(profile, KEY, 40)
    svc = fake["svc"]
    assert svc.orders[0]["status"] == "cancelled"
    assert [p["order_type"] for p in svc.placed] == ["SL"]
    assert "watched" in res["message"]
    w = bx.watches(profile.user_id)[KEY]
    assert w["target"] == 201.0 and w["sl_order_id"] == "OID1"


def test_stop_swap_failure_puts_target_back(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit(price=201)])
    fake["svc"].fail_types = {"SL"}
    with pytest.raises(bx.ExitError, match="target order was put back"):
        bx.set_stop(profile, KEY, 40)
    assert [p["order_type"] for p in fake["svc"].placed] == ["LIMIT"]
    assert fake["svc"].placed[0]["price"] == 201
    assert bx.watches(profile.user_id) == {}


def test_change_target_and_stop_modify_in_place(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_limit(price=201)])
    bx.modify(profile, KEY, "LIM1", 180.02)
    assert fake["svc"].modified == [("LIM1", "LIMIT", 180.05, 0.0)] and fake["svc"].placed == []
    fake["svc"] = FakeUpstox(orders=[_stop()])
    bx.modify(profile, KEY, "SL1", 45)
    assert fake["svc"].modified == [("SL1", "SL", 42.75, 45.0)]
    with pytest.raises(bx.ExitError, match="below the live price"):
        bx.modify(profile, KEY, "SL1", 60)


def test_watcher_turns_stop_into_market_sell_at_target(profile, fake):
    fake["svc"] = FakeUpstox(ltp=60, orders=[_stop()])
    bx.set_target(profile, KEY, 70)
    assert bx.check_watched_targets() == 0          # below target: nothing
    fake["svc"].pos["last_price"] = 70.5
    assert bx.check_watched_targets() == 1
    svc = fake["svc"]
    assert svc.modified == [("SL1", "MARKET", 0.0, 0.0)] and svc.placed == []
    assert bx.watches(profile.user_id) == {}
    cache.delete(f"bx_fire:{profile.user_id}:{KEY}")


def test_watch_dropped_when_stop_already_gone(profile, fake):
    fake["svc"] = FakeUpstox(ltp=60, orders=[_stop()])
    bx.set_target(profile, KEY, 70)
    fake["svc"].orders[0]["status"] = "complete"     # stop filled in the meantime
    fake["svc"].pos["last_price"] = 75
    assert bx.check_watched_targets() == 0
    assert fake["svc"].modified == [] and fake["svc"].placed == []
    assert bx.watches(profile.user_id) == {}
    cache.delete(f"bx_fire:{profile.user_id}:{KEY}")


def test_cancel_stop_keeps_watched_target_as_real_order(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_stop()])
    bx.set_target(profile, KEY, 201)
    res = bx.cancel(profile, KEY, "SL1")
    assert [(p["order_type"], p["price"]) for p in fake["svc"].placed] == [("LIMIT", 201.0)]
    assert "normal Upstox order" in res["message"] and bx.watches(profile.user_id) == {}


def test_exit_now_clears_watch(profile, fake):
    fake["svc"] = FakeUpstox(orders=[_stop()])
    bx.set_target(profile, KEY, 201)
    bx.exit_now(profile, KEY)
    assert bx.watches(profile.user_id) == {}
    assert [p["order_type"] for p in fake["svc"].placed] == ["MARKET"]


# ── N1 (24 Oct): an unclear Upstox reply is UNKNOWN, never a refusal ─────────

UNCLEAR = {"status": "error", "message": "Request timed out", "outcome": "UNKNOWN"}


class UnclearUpstox(FakeUpstox):
    """Order book records each order's tag. ``unclear`` order types get a
    lost reply; ``landed`` decides whether that order reached Upstox."""

    def __init__(self, *a, unclear=(), landed=False, **kw):
        super().__init__(*a, **kw)
        self.unclear, self.landed, self.attempts = set(unclear), landed, []

    def _post(self, path, payload):
        self.attempts.append(payload)
        if payload["order_type"] in self.unclear:
            if self.landed:
                super()._post(path, payload)
                self.orders[-1]["tag"] = payload["tag"]
            return dict(UNCLEAR)
        resp = super()._post(path, payload)
        if resp.get("status") == "success":
            self.orders[-1]["tag"] = payload["tag"]
        return resp


@pytest.fixture
def unclear_key(profile):
    k = bx._unclear_key(profile.user_id, KEY)
    cache.delete(k)
    yield k
    cache.delete(k)


def test_unclear_exit_is_uncertain_not_refused_and_holds_the_contract(profile, fake, unclear_key):
    fake["svc"] = UnclearUpstox(unclear={"MARKET"})
    with pytest.raises(bx.ExitUncertain):
        bx.exit_now(profile, KEY)
    assert cache.get(unclear_key) == fake["svc"].attempts[0]["tag"]
    with pytest.raises(bx.ExitError, match="no clear reply"):
        bx.exit_now(profile, KEY)                    # retry while unlisted: refused
    with pytest.raises(bx.ExitError, match="no clear reply"):
        bx.set_stop(profile, KEY, 40)
    assert len(fake["svc"].attempts) == 1            # never a second SELL


def test_unclear_exit_that_landed_is_found_by_tag_and_never_resent(profile, fake, unclear_key):
    fake["svc"] = UnclearUpstox(unclear={"MARKET"}, landed=True)
    with pytest.raises(bx.ExitUncertain):
        bx.exit_now(profile, KEY)
    with pytest.raises(bx.ExitError, match="No open long position"):
        bx.exit_now(profile, KEY)                    # book lists it → hold lifted; flat → nothing sent
    assert cache.get(unclear_key) is None
    assert len(fake["svc"].attempts) == 1


def test_each_placement_carries_its_own_tag(profile, fake):
    fake["svc"] = UnclearUpstox()
    bx.set_target(profile, KEY, 201)
    bx.modify(profile, KEY, "OID1", 205)
    fake["svc"].orders[0]["status"] = "cancelled"
    bx.set_stop(profile, KEY, 40)
    tags = [p["tag"] for p in fake["svc"].placed]
    assert len(set(tags)) == 2 and all(t.startswith("TAM") and len(t) <= 20 for t in tags)


def test_success_reply_without_order_id_is_uncertain(profile, fake, unclear_key):
    svc = fake["svc"]
    svc._post = lambda path, payload: {"status": "success", "data": {}}
    with pytest.raises(bx.ExitUncertain):
        bx.set_stop(profile, KEY, 40)
    assert cache.get(unclear_key)


def test_stop_swap_unclear_stop_never_puts_the_target_back(profile, fake, unclear_key):
    fake["svc"] = UnclearUpstox(orders=[_limit()], unclear={"SL"})
    with pytest.raises(bx.ExitUncertain):
        bx.set_stop(profile, KEY, 40)
    assert [p["order_type"] for p in fake["svc"].attempts] == ["SL"]   # no LIMIT re-placed


def test_fire_unclear_market_after_cancel_never_restores_a_second_stop(profile, fake, unclear_key, monkeypatch):
    fake["svc"] = UnclearUpstox(orders=[_stop()], unclear={"MARKET"}, landed=True)

    def refused(svc, o, order_type, price=0.0, trigger=0.0):
        raise bx.ExitError("modify refused")
    monkeypatch.setattr(bx, "_modify", refused)
    with pytest.raises(bx.ExitUncertain):
        bx._fire(profile, KEY, {"target": 60.0, "sl_order_id": "SL1", "qty": 260}, 61.0)
    assert [p["order_type"] for p in fake["svc"].attempts] == ["MARKET"]   # no SL put back
    assert fake["svc"].pos["quantity"] == 0


def test_fire_unclear_modify_sends_no_fallback_market(profile, fake, monkeypatch):
    fake["svc"] = UnclearUpstox(orders=[_stop()])

    def unclear(svc, o, order_type, price=0.0, trigger=0.0):
        raise bx.ExitUncertain(bx.UNCLEAR_MSG)
    monkeypatch.setattr(bx, "_modify", unclear)
    with pytest.raises(bx.ExitUncertain):
        bx._fire(profile, KEY, {"target": 60.0, "sl_order_id": "SL1", "qty": 260}, 61.0)
    assert fake["svc"].attempts == [] and fake["svc"].orders[0]["status"] == "trigger pending"


class _Resp:
    def __init__(self, code, body):
        self.status_code, self._body = code, body
        self.content = json.dumps(body).encode() if body is not None else b""

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


@pytest.mark.parametrize("behaviour, expected", [
    ("timeout", bx.ExitUncertain),
    ("connect_timeout", bx.ExitError),     # never reached Upstox
    ("proxy_down", bx.ExitError),
    (500, bx.ExitUncertain),
    (400, bx.ExitError),
    ("unreadable", bx.ExitUncertain),
])
def test_real_modify_classifies_replies(monkeypatch, behaviour, expected):
    import requests

    from autotrade.services import upstox_orders

    class _S:
        def put(self, *a, **kw):
            if behaviour == "timeout":
                raise requests.exceptions.ReadTimeout("read timed out")
            if behaviour == "connect_timeout":
                raise requests.exceptions.ConnectTimeout("connect timed out")
            if behaviour == "proxy_down":
                raise requests.exceptions.ProxyError("proxy refused")
            if behaviour == "unreadable":
                r = _Resp(200, None)
                r.content = b"<html>"
                return r
            return _Resp(behaviour, {"status": "error"})

    monkeypatch.setattr(upstox_orders, "_session", lambda: _S())
    svc = type("Svc", (), {"headers": {}})()
    with pytest.raises(expected):
        bx._modify(svc, {"order_id": "SL1", "quantity": 260}, "MARKET")


def test_api_reports_unclear_reply_as_409(client, profile, fake, unclear_key):
    fake["svc"] = UnclearUpstox(unclear={"MARKET"})
    client.force_login(profile.user)
    r = client.post("/autotrade/api/broker-exit/", data=json.dumps({"action": "exit", "instrument_key": KEY}),
                    content_type="application/json")
    assert r.status_code == 409 and r.json()["uncertain"] is True


# ── rev5 (24 Oct): every new SELL passes _sell_guard ────────────────────────

def _filled_limit(qty=260):
    o = _limit(qty)
    o.update(status="complete", pending_quantity=0, filled_quantity=qty)
    return o


def test_exit_now_refuses_when_positions_lag_a_filled_target(profile, fake):
    """The target filled just before Exit now; Upstox positions still show
    the lots. A market sell now would leave the account short."""
    fake["svc"].orders = [_filled_limit()]                 # book: 260 sold
    with pytest.raises(bx.ExitError, match="hasn't caught up"):
        bx.exit_now(profile, KEY)
    assert fake["svc"].placed == []


def test_exit_now_refuses_when_a_waiting_target_fills_during_the_cancel(profile, fake):
    class FillsOnCancel(FakeUpstox):
        def cancel_order(self, oid):
            for o in self.orders:
                if o["order_id"] == oid:
                    o.update(status="complete", pending_quantity=0, filled_quantity=o["quantity"])
            return {"status": "success", "data": {"order_id": oid}}

    fake["svc"] = FillsOnCancel(orders=[_limit()])         # positions never update
    with pytest.raises(bx.ExitError, match="hasn't caught up"):
        bx.exit_now(profile, KEY)
    assert fake["svc"].placed == []


@pytest.mark.parametrize("action", ["target", "stop"])
def test_new_orders_refused_while_positions_lag(profile, fake, action):
    fake["svc"].orders = [_filled_limit(60)]               # 60 sold, positions still say 0 sold
    with pytest.raises(bx.ExitError, match="hasn't caught up"):
        bx.set_target(profile, KEY, 201) if action == "target" else bx.set_stop(profile, KEY, 40)
    assert fake["svc"].placed == []


def test_positions_without_day_sell_quantity_refuse(profile, fake):
    del fake["svc"].pos["day_sell_quantity"]
    with pytest.raises(bx.ExitError, match="sold quantity"):
        bx.exit_now(profile, KEY)
    assert fake["svc"].placed == []


@pytest.mark.parametrize("bad", [None, "x", -5, 2.5])
def test_unreadable_sell_fill_quantity_refuses(profile, fake, bad):
    o = _limit()
    o["filled_quantity"] = bad
    fake["svc"].orders = [o]
    with pytest.raises(bx.ExitError, match="filled quantity"):
        bx.exit_now(profile, KEY)
    assert fake["svc"].placed == [] and o["status"] == "open"      # not even cancelled


def test_order_sent_here_but_not_in_book_holds_the_contract(profile, fake):
    bx.set_target(profile, KEY, 201)
    fake["svc"].orders.clear()                             # book lags behind the accepted order
    with pytest.raises(bx.ExitError, match="not in the Upstox order book"):
        bx.exit_now(profile, KEY)
    assert len(fake["svc"].placed) == 1


def test_consistent_books_allow_exit_with_earlier_sells_counted(profile, fake):
    fake["svc"].orders = [_filled_limit(60)]
    fake["svc"].pos.update(quantity=200, day_sell_quantity=60)
    bx.exit_now(profile, KEY)
    (p,) = fake["svc"].placed
    assert (p["order_type"], p["quantity"]) == ("MARKET", 200)


def test_stop_swap_sizes_from_fresh_quantity_after_part_filled_target(profile, fake):
    class PartFillOnCancel(FakeUpstox):
        def cancel_order(self, oid):
            for o in self.orders:
                if o["order_id"] == oid:
                    o.update(status="cancelled", pending_quantity=0, filled_quantity=60)
            self.pos.update(quantity=200, day_sell_quantity=60)
            return {"status": "success", "data": {"order_id": oid}}

    fake["svc"] = PartFillOnCancel(orders=[_limit()])
    bx.set_stop(profile, KEY, 40)
    (p,) = fake["svc"].placed
    assert (p["order_type"], p["quantity"]) == ("SL", 200)


def test_stop_swap_put_back_passes_the_guard(profile, fake, monkeypatch):
    class LagAfterCancel(FakeUpstox):
        def cancel_order(self, oid):
            for o in self.orders:
                if o["order_id"] == oid:
                    o.update(status="cancelled", pending_quantity=0, filled_quantity=0)
            return {"status": "success", "data": {"order_id": oid}}

    fake["svc"] = LagAfterCancel(orders=[_limit()])
    fake["svc"].fail_types = {"SL"}
    real_guard, calls = bx._sell_guard, []

    def guard(svc, profile_, key):
        calls.append(1)
        if len(calls) == 3:                                # the put-back's own check
            raise bx.ExitError("books disagree")
        return real_guard(svc, profile_, key)

    monkeypatch.setattr(bx, "_sell_guard", guard)
    with pytest.raises(bx.ExitError, match="could NOT be put back"):
        bx.set_stop(profile, KEY, 40)
    assert fake["svc"].placed == []                        # neither stop nor blind put-back


def test_cancel_honours_the_unclear_hold(profile, fake, unclear_key):
    fake["svc"].orders = [_stop()]
    cache.set(unclear_key, "TAM999", 60)
    with pytest.raises(bx.ExitError, match="no clear reply"):
        bx.cancel(profile, KEY, "SL1")
    assert fake["svc"].orders[0]["status"] == "trigger pending"


def test_cancel_does_not_re_place_watched_target_on_stale_books(profile, fake):
    fake["svc"].orders = [_stop()]
    bx.set_target(profile, KEY, 201)                       # watched beside the stop
    fake["svc"].orders.append(_filled_limit(60))           # an Upstox-app sell filled; positions lag
    res = bx.cancel(profile, KEY, "SL1")
    assert "could not be placed" in res["message"] and "hasn't caught up" in res["message"]
    assert fake["svc"].placed == []


def test_fire_honours_the_unclear_hold(profile, fake, unclear_key):
    fake["svc"].orders = [_stop()]
    cache.set(unclear_key, "TAM999", 60)
    with pytest.raises(bx.ExitError, match="no clear reply"):
        bx._fire(profile, KEY, {"target": 60, "sl_order_id": "SL1", "qty": 260}, 61)
    assert fake["svc"].modified == [] and fake["svc"].placed == []


def test_fire_fallback_keeps_the_stop_when_books_disagree(profile, fake, monkeypatch):
    fake["svc"].orders = [_stop(), _filled_limit(60)]      # positions lag a 60-lot sell

    def refuse(svc, o, order_type, price=0.0, trigger=0.0):
        raise bx.ExitError("modify refused")

    monkeypatch.setattr(bx, "_modify", refuse)
    with pytest.raises(bx.ExitError, match="hasn't caught up"):
        bx._fire(profile, KEY, {"target": 60, "sl_order_id": "SL1", "qty": 260}, 61)
    assert fake["svc"].orders[0]["status"] == "trigger pending"    # stop NOT cancelled
    assert fake["svc"].placed == []


def test_fits_refuses_more_than_uncovered_room():
    with pytest.raises(bx.ExitError, match="exceed"):
        bx._fits(260, 200)
    with pytest.raises(bx.ExitError):
        bx._fits(0, 200)
    bx._fits(200, 200)
