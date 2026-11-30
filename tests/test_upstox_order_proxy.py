"""Static-IP order proxy (UPSTOX_ORDER_PROXY, 21 Oct 2026): Upstox accepts API
orders only from a registered static IP, so order calls — and only order
calls — can go through a proxy on a static-IP server."""
from unittest import mock

from autotrade.services import upstox_orders


def test_no_proxy_by_default(settings):
    settings.UPSTOX_ORDER_PROXY = ""
    assert upstox_orders.order_proxy() == ""
    assert not upstox_orders._session().proxies


def test_order_session_uses_the_proxy(settings):
    settings.UPSTOX_ORDER_PROXY = "http://u:p@203.0.113.10:8888"
    s = upstox_orders._session()
    assert s.proxies == {"https": "http://u:p@203.0.113.10:8888", "http": "http://u:p@203.0.113.10:8888"}


def test_order_post_goes_through_the_proxy(settings):
    import requests

    settings.UPSTOX_ORDER_PROXY = "http://u:p@203.0.113.10:8888"
    resp = mock.Mock(status_code=200)
    resp.json.return_value = {"status": "success", "data": {"order_id": "1"}}
    with mock.patch.object(requests.Session, "post", autospec=True, return_value=resp) as post:
        upstox_orders.UpstoxOrderService("tok")._post("/order/place", {"x": 1})
    session = post.call_args.args[0]                     # the Session the order was sent on
    assert session.proxies["https"] == "http://u:p@203.0.113.10:8888"


def test_fast_orders_pass_the_proxy_to_aiohttp(settings):
    import asyncio

    from autotrade.services import fast_orders

    settings.UPSTOX_ORDER_PROXY = "http://u:p@203.0.113.10:8888"
    seen = {}

    class _Resp:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def json(self, content_type=None):
            return {"status": "success"}

    class _Session:
        def post(self, url, **kw):
            seen.update(kw)
            return _Resp()

    svc = fast_orders.AsyncUpstoxClient.__new__(fast_orders.AsyncUpstoxClient)
    svc._headers = {}
    asyncio.run(svc._post(_Session(), "/order/place", {}))
    assert seen.get("proxy") == "http://u:p@203.0.113.10:8888"


# Fail closed: a dead proxy / tunnel must block order calls — never a silent
# direct connection to Upstox from the unregistered home IP.

def _dead_proxy(settings, monkeypatch):
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                            # nothing listens here now
    settings.UPSTOX_ORDER_PROXY = f"http://127.0.0.1:{port}"
    targets = []
    real_connect = socket.socket.connect

    def spy(sock, addr):
        targets.append(addr[:2])
        return real_connect(sock, addr)

    monkeypatch.setattr(socket.socket, "connect", spy)
    return port, targets


def test_dead_proxy_blocks_sync_order_calls(settings, monkeypatch):
    port, targets = _dead_proxy(settings, monkeypatch)
    svc = upstox_orders.UpstoxOrderService("tok")
    results = [
        svc._post("/order/place", {"x": 1}),
        svc._get("/user/get-funds-and-margin", {"segment": "SEC"}),
        svc.cancel_order("1"),
    ]
    assert all(r.get("status") == "error" for r in results)
    assert targets and set(targets) == {("127.0.0.1", port)}


def test_dead_proxy_blocks_fast_order_calls(settings, monkeypatch):
    import asyncio

    import aiohttp

    from autotrade.services import fast_orders

    port, targets = _dead_proxy(settings, monkeypatch)

    async def run():
        async with aiohttp.ClientSession() as session:
            return await fast_orders.AsyncUpstoxClient("tok")._post(session, "/order/place", {"x": 1})

    assert asyncio.run(run()).get("status") == "error"
    assert targets and set(targets) == {("127.0.0.1", port)}


FAKE_TOKEN = "FAKE-TOKEN-do-not-log-7f3a"


def _refuse_non_loopback(monkeypatch):
    """Record every connect; refuse anything off-box so no test can reach Upstox."""
    import socket

    targets = []
    real_connect = socket.socket.connect

    def guard(sock, addr):
        targets.append(addr[:2])
        if not str(addr[0]).startswith("127."):
            raise ConnectionRefusedError("test guard: off-box connect blocked")
        return real_connect(sock, addr)

    monkeypatch.setattr(socket.socket, "connect", guard)
    return targets


import pytest  # noqa: E402


@pytest.mark.parametrize("bad", ["not a url", "http://", "socks5://127.0.0.1:1", "http://127.0.0.1:0"])
def test_malformed_proxy_setting_fails_closed(settings, monkeypatch, bad):
    import asyncio

    import aiohttp

    from autotrade.services import fast_orders

    settings.UPSTOX_ORDER_PROXY = bad
    targets = _refuse_non_loopback(monkeypatch)
    assert upstox_orders.UpstoxOrderService(FAKE_TOKEN)._post("/order/place", {"x": 1})["status"] == "error"

    async def run():
        async with aiohttp.ClientSession() as session:
            return await fast_orders.AsyncUpstoxClient(FAKE_TOKEN)._post(session, "/order/place", {"x": 1})

    assert asyncio.run(run())["status"] == "error"
    assert all(str(ip).startswith("127.") for ip, _ in targets), targets   # never direct to Upstox


def test_order_post_is_never_retried_but_cancel_retry_is_bounded(settings, monkeypatch):
    import urllib3
    from urllib3.connectionpool import HTTPConnectionPool

    settings.UPSTOX_ORDER_PROXY = ""
    _refuse_non_loopback(monkeypatch)
    calls = []

    def dropped(self, conn, method, url, *a, **kw):
        calls.append(method)
        raise urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError())

    monkeypatch.setattr(HTTPConnectionPool, "_make_request", dropped)
    svc = upstox_orders.UpstoxOrderService(FAKE_TOKEN)
    assert svc._post("/order/place", {"x": 1})["status"] == "error"
    assert calls.count("POST") == 1                      # a sent order is never re-sent
    calls.clear()
    svc.cancel_order("1")
    assert 1 <= calls.count("DELETE") <= 3               # cancel: Retry(total=2) at most


def test_proxy_failure_does_not_leak_token(settings, monkeypatch, caplog):
    import asyncio
    import logging

    import aiohttp

    from autotrade.services import fast_orders

    _dead_proxy(settings, monkeypatch)
    caplog.set_level(logging.DEBUG)
    svc = upstox_orders.UpstoxOrderService(FAKE_TOKEN)
    out = [svc._post("/order/place", {"x": 1}), svc._get("/user/profile"), svc.cancel_order("1")]

    async def run():
        async with aiohttp.ClientSession() as session:
            return await fast_orders.AsyncUpstoxClient(FAKE_TOKEN)._post(session, "/order/place", {"x": 1})

    out.append(asyncio.run(run()))
    assert FAKE_TOKEN not in repr(out)
    assert FAKE_TOKEN not in caplog.text and "Bearer" not in caplog.text


def test_fast_order_makes_one_proxy_attempt(settings, monkeypatch):
    import asyncio

    import aiohttp

    from autotrade.services import fast_orders

    port, targets = _dead_proxy(settings, monkeypatch)

    async def run():
        async with aiohttp.ClientSession() as session:
            return await fast_orders.AsyncUpstoxClient(FAKE_TOKEN)._post(session, "/order/place", {"x": 1})

    assert asyncio.run(run())["status"] == "error"
    assert targets == [("127.0.0.1", port)]


# Proxy down ≠ ₹0 balance: the funds card and the broker health check must
# both tell a failed funds call apart from a real balance.

@pytest.fixture
def live_flagged_profile(db):
    from django.contrib.auth.models import User
    from django.core.cache import cache

    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user("proxy_down_user", password="x")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.broker, p.upstox_access_token, p.paper_mode, p.enabled = "upstox", FAKE_TOKEN, False, True
    p.save()                                             # test DB only
    cache.delete(f"broker_funds:{u.pk}")
    return p


def test_funds_card_reports_proxy_down_not_zero(settings, monkeypatch, live_flagged_profile):
    from autotrade.services import broker_account

    port, targets = _dead_proxy(settings, monkeypatch)
    out = broker_account.refresh_funds(live_flagged_profile, force=True)
    assert out["ok"] is False and out["available"] is None
    assert set(targets) == {("127.0.0.1", port)}


@pytest.fixture
def run_health_check(settings, live_flagged_profile):
    """Run the breaker probe; always close every breaker after (test Redis db 15)."""
    from autotrade.execution_tasks import check_circuit_breakers
    from autotrade.services.execution_guard import ALL_BREAKERS, is_circuit_open, reset_circuit_breaker

    settings.EXECUTION_GUARD_ENABLED = True
    for name in ALL_BREAKERS:
        reset_circuit_breaker(name)

    def run():
        results = check_circuit_breakers.run()
        return results, is_circuit_open("broker")

    yield run
    for name in ALL_BREAKERS:
        reset_circuit_breaker(name)


def test_broker_health_check_not_healthy_when_proxy_down(settings, monkeypatch, run_health_check):
    port, targets = _dead_proxy(settings, monkeypatch)
    results, (cb_open, reason) = run_health_check()
    assert set(targets) <= {("127.0.0.1", port)}
    assert results["broker"].startswith("FAILED") and cb_open
    assert FAKE_TOKEN not in reason and "HTTPSConnectionPool" not in reason


def _funds_reply(monkeypatch, reply):
    from autotrade.services.upstox_orders import UpstoxOrderService

    monkeypatch.setattr(UpstoxOrderService, "_get", lambda self, path, params=None: reply)


def test_broker_health_check_success(monkeypatch, run_health_check):
    _funds_reply(monkeypatch, {"status": "success", "data": {"equity": {"available_margin": 0, "used_margin": 0}}})
    results, (cb_open, _) = run_health_check()
    assert results["broker"] == "healthy" and not cb_open      # a real ₹0 balance is still a healthy reply


@pytest.mark.parametrize("reply, expect", [
    ({"status": "error", "message": f"HTTP 401: {{'token': '{FAKE_TOKEN}'}}", "http_status": 401}, "HTTP 401"),
    ({"status": "error", "message": "Rate limit exceeded", "http_status": 429}, "HTTP 429"),
    ({"status": "error", "message": "HTTPSConnectionPool(... ProxyError ...)"}, "network / proxy"),
    ({"status": "success", "data": {}}, "without equity"),
    ({"status": "success"}, "without equity"),
    ({}, "network / proxy"),
    (None, "malformed"),
    ([], "malformed"),
])
def test_broker_health_check_trips_on_unconfirmed_funds(monkeypatch, run_health_check, reply, expect):
    _funds_reply(monkeypatch, reply)
    results, (cb_open, reason) = run_health_check()
    assert results["broker"].startswith("FAILED") and expect in results["broker"]
    assert cb_open and expect in reason
    assert FAKE_TOKEN not in reason and FAKE_TOKEN not in results["broker"]


def test_broker_health_check_exception_is_sanitized(monkeypatch, run_health_check):
    from autotrade.services.upstox_orders import UpstoxOrderService

    def boom(self, path, params=None):
        raise RuntimeError(f"Authorization: Bearer {FAKE_TOKEN}")

    monkeypatch.setattr(UpstoxOrderService, "_get", boom)
    results, (cb_open, reason) = run_health_check()
    assert results["broker"] == "EXCEPTION: RuntimeError" and cb_open
    assert FAKE_TOKEN not in reason and "Bearer" not in reason


# Fast-path cancel (AsyncUpstoxClient.cancel_order) must use the proxy too.

def test_fast_cancel_passes_the_proxy(settings):
    import asyncio

    from autotrade.services import fast_orders

    settings.UPSTOX_ORDER_PROXY = "http://127.0.0.1:8888"
    seen = {}

    class _Resp:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def json(self, content_type=None):
            return {"status": "success"}

    class _Session:
        def delete(self, url, **kw):
            seen.update(kw, url=url)
            return _Resp()

    assert asyncio.run(fast_orders.AsyncUpstoxClient(FAKE_TOKEN).cancel_order(_Session(), "1")) is True
    assert seen["proxy"] == "http://127.0.0.1:8888" and seen["url"].endswith("/order/cancel")


def test_fast_cancel_fails_closed_when_proxy_down(settings, monkeypatch):
    import asyncio

    import aiohttp

    from autotrade.services import fast_orders

    port, targets = _dead_proxy(settings, monkeypatch)
    _refuse_non_loopback(monkeypatch)

    async def run():
        async with aiohttp.ClientSession() as session:
            return await fast_orders.AsyncUpstoxClient(FAKE_TOKEN).cancel_order(session, "1")

    assert asyncio.run(run()) is False
    assert targets == [("127.0.0.1", port)]
