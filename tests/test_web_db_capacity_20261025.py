"""
Web → PostgreSQL connection capacity (25 Oct 2026).

Production refused 1,197 connections on 24 Oct 18:01–18:07 IST ("too many
clients", max_connections=100) and /health/ answered 503. Locally a burst of
80 concurrent requests reproduced it; capping in-flight HTTP requests AND
closing connections at request end (CONN_MAX_AGE=0) kept the peak at 29.
"""

import asyncio

import pytest

from trading_assistant.asgi_limits import HttpConcurrencyLimit


def _app_tracking(state, hold=0.05):
    async def app(scope, receive, send):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        try:
            await asyncio.sleep(hold)
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})
        finally:
            state["now"] -= 1
    return app


async def _call(app, scope_type="http"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(msg):
        sent.append(msg)

    await app({"type": scope_type, "path": "/x/"}, receive, send)
    return sent


def test_in_flight_http_requests_never_exceed_the_limit():
    state = {"now": 0, "peak": 0}
    app = HttpConcurrencyLimit(_app_tracking(state), limit=5, queue_timeout=10)

    async def main():
        return await asyncio.gather(*[_call(app) for _ in range(40)])

    results = asyncio.run(main())
    assert state["peak"] == 5
    assert all(r[0]["status"] == 200 for r in results)   # queued, not refused


def test_request_waiting_past_the_queue_timeout_gets_503_retry_after():
    state = {"now": 0, "peak": 0}
    app = HttpConcurrencyLimit(_app_tracking(state, hold=0.5), limit=1, queue_timeout=0.05)

    async def main():
        return await asyncio.gather(_call(app), _call(app))

    a, b = asyncio.run(main())
    statuses = sorted([a[0]["status"], b[0]["status"]])
    assert statuses == [200, 503]
    busy = a if a[0]["status"] == 503 else b
    assert (b"retry-after", b"5") in busy[0]["headers"]


def test_slot_is_released_when_the_view_raises():
    async def boom(scope, receive, send):
        raise RuntimeError("view failed")

    app = HttpConcurrencyLimit(boom, limit=1, queue_timeout=0.05)

    async def main():
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await _call(app)

    asyncio.run(main())   # a leaked slot would turn calls 2–3 into a 503, not the error


@pytest.mark.parametrize("scope_type", ["websocket", "lifespan"])
def test_non_http_scopes_are_not_limited(scope_type):
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    app = HttpConcurrencyLimit(inner, limit=1, queue_timeout=0.01)
    app._sem = asyncio.Semaphore(0)   # no slot free: an http call would 503

    asyncio.run(_call(app, scope_type))
    assert seen == [scope_type]


def test_limit_zero_disables_the_cap():
    state = {"now": 0, "peak": 0}
    app = HttpConcurrencyLimit(_app_tracking(state), limit=0)

    async def main():
        await asyncio.gather(*[_call(app) for _ in range(20)])

    asyncio.run(main())
    assert state["peak"] == 20


def test_env_configures_the_limit(monkeypatch):
    monkeypatch.setenv("WEB_MAX_CONCURRENT_REQUESTS", "12")
    monkeypatch.setenv("WEB_QUEUE_TIMEOUT_S", "7")
    app = HttpConcurrencyLimit(lambda *a: None)
    assert (app.limit, app.queue_timeout) == (12, 7)
    monkeypatch.setenv("WEB_MAX_CONCURRENT_REQUESTS", "junk")
    assert HttpConcurrencyLimit(lambda *a: None).limit == 40


def test_asgi_application_wraps_http_with_the_limit():
    from trading_assistant import asgi

    assert isinstance(asgi.application.application_mapping["http"], HttpConcurrencyLimit)


def test_database_connections_close_at_request_end_by_default(monkeypatch):
    import importlib

    import dj_database_url

    monkeypatch.delenv("DB_CONN_MAX_AGE", raising=False)
    src = importlib.util.find_spec("trading_assistant.settings").origin
    text = open(src, encoding="utf-8").read()
    assert 'conn_max_age=int(os.getenv("DB_CONN_MAX_AGE", "0"))' in text
    assert dj_database_url.config(default="postgres://u:p@h/db", conn_max_age=0)["CONN_MAX_AGE"] == 0


def test_effective_database_setting_closes_connections_after_each_request():
    from django.conf import settings

    assert settings.DATABASES["default"]["CONN_MAX_AGE"] == 0


def test_no_slot_leaks_when_many_requests_time_out_in_the_queue():
    """Python 3.10 (prod 3.10.14): wait_for() cancelling Semaphore.acquire must not lose slots."""
    import random

    async def inner(scope, receive, send):
        await asyncio.sleep(random.random() * 0.003)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def main():
        for _ in range(10):
            app = HttpConcurrencyLimit(inner, limit=3, queue_timeout=random.random() * 0.002)
            await asyncio.gather(*[_call(app) for _ in range(200)])
            assert app._sem._value == 3

    asyncio.run(main())


def test_overload_logs_one_line_per_window_with_a_count(caplog):
    import logging

    state = {"now": 0, "peak": 0}
    app = HttpConcurrencyLimit(_app_tracking(state, hold=0.2), limit=1, queue_timeout=0.01)

    async def main():
        await asyncio.gather(*[_call(app) for _ in range(30)])

    with caplog.at_level(logging.WARNING, logger="trading_assistant.asgi_limits"):
        asyncio.run(main())
    lines = [r for r in caplog.records if "HTTP queue full" in r.getMessage()]
    assert len(lines) == 1                         # 29 rejections, one log line
    assert app._busy == 28                         # the rest are counted for the next line


# ── end to end through the real ASGI application (Django + Channels router) ──

def _asgi_get(path):
    from asgiref.testing import ApplicationCommunicator

    from trading_assistant.asgi import application

    async def go():
        comm = ApplicationCommunicator(application, {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 50000), "server": ("testserver", 80)})
        await comm.send_input({"type": "http.request", "body": b"", "more_body": False})
        start = await comm.receive_output(timeout=30)
        body = b""
        while True:
            msg = await comm.receive_output(timeout=30)
            body += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        return start["status"], body
    return go


@pytest.mark.django_db(transaction=True)
def test_normal_request_through_the_real_asgi_stack_is_unchanged(settings):
    settings.ALLOWED_HOSTS = ["testserver"]
    status, body = asyncio.run(_asgi_get("/login/")())
    assert status == 200 and b"<form" in body.lower()


@pytest.mark.django_db(transaction=True)
def test_concurrent_requests_through_the_real_stack_queue_and_all_succeed(settings, monkeypatch):
    from trading_assistant import asgi

    settings.ALLOWED_HOSTS = ["testserver"]
    limiter = asgi.application.application_mapping["http"]
    monkeypatch.setattr(limiter, "limit", 2)
    monkeypatch.setattr(limiter, "_sem", None)
    monkeypatch.setattr(limiter, "queue_timeout", 60)

    async def main():
        return await asyncio.gather(*[_asgi_get("/login/")() for _ in range(8)])

    results = asyncio.run(main())
    assert [s for s, _ in results] == [200] * 8
    assert limiter._sem._value == 2                # every slot returned
