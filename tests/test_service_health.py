"""C-3: read-only service health snapshot (autotrade/service_health.py).

Celery control/broker calls are faked: the test process uses the in-memory
broker (root conftest), which has no broadcast/inspect support.
"""
import json

import pytest

from autotrade import service_health as sh


class _Inspect:
    def __init__(self, active):
        self._active = active

    def active_queues(self):
        if isinstance(self._active, Exception):
            raise self._active
        return self._active


class _App:
    def __init__(self, active):
        self.control = type("C", (), {"inspect": lambda _s, timeout=2.0: _Inspect(active)})()


MAIN = {"celery@host": [{"name": "celery"}]}
BOTH = {"celery@host": [{"name": "celery"}], "exits@host": [{"name": "exits"}]}


def test_workers_ok_with_single_queue_when_exit_queue_off(monkeypatch):
    monkeypatch.delenv("CELERY_DEDICATED_EXIT_QUEUE", raising=False)
    assert sh.check_workers(_App(MAIN))["ok"]


def test_missing_exits_worker_is_reported_when_exit_queue_on(monkeypatch):
    monkeypatch.setenv("CELERY_DEDICATED_EXIT_QUEUE", "1")
    row = sh.check_workers(_App(MAIN))
    assert not row["ok"] and "exits" in row["detail"]
    assert sh.check_workers(_App(BOTH))["ok"]


def test_no_worker_answering_is_a_failure(monkeypatch):
    monkeypatch.delenv("CELERY_DEDICATED_EXIT_QUEUE", raising=False)
    assert not sh.check_workers(_App({}))["ok"]
    assert not sh.check_workers(_App(None))["ok"]
    row = sh.check_workers(_App(ConnectionError("broker down")))
    assert not row["ok"] and "inspect failed" in row["detail"]


def test_backlog_over_limit_fails(monkeypatch):
    monkeypatch.setattr(sh, "queue_depths", lambda app: {"celery": 3, "exits": 31})
    row = sh.check_backlog(None)
    assert not row["ok"] and "exits" in row["detail"]
    monkeypatch.setattr(sh, "queue_depths", lambda app: {"celery": 12, "exits": 0})
    assert sh.check_backlog(None)["ok"]


def test_backlog_broker_unreachable_fails(monkeypatch):
    def boom(app):
        raise ConnectionError("no broker")

    monkeypatch.setattr(sh, "queue_depths", boom)
    assert not sh.check_backlog(None)["ok"]


def test_queue_depths_reads_the_real_broker_connection():
    """Through the project app's (in-memory) broker: a published exit check
    shows up in the depth of its queue."""
    from trading_assistant.celery import app

    before = sh.queue_depths(app).get("celery") or 0
    app.send_task("autotrade.fast_exit_check", expires=2)
    assert sh.queue_depths(app)["celery"] == before + 1


@pytest.mark.django_db
def test_database_and_cache_checks_pass_on_the_test_services():
    assert sh.check_database()["ok"]
    assert sh.check_cache()["ok"]


def test_database_failure_is_reported(monkeypatch):
    from django.db import connection

    def boom():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(connection, "cursor", boom)
    row = sh.check_database()
    assert not row["ok"] and "connection refused" in row["detail"]


def test_web_check_uses_status_code(monkeypatch):
    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: type("R", (), {"status_code": 302})())
    assert sh.check_web("http://127.0.0.1:8002/")["ok"]
    monkeypatch.setattr(requests, "get", lambda *a, **k: type("R", (), {"status_code": 502})())
    assert not sh.check_web("http://127.0.0.1:8002/")["ok"]


def test_exit_task_drops_make_the_check_fail():
    from django.core.cache import cache

    from trading_assistant.celery import obs_key

    key = obs_key("autotrade.fast_exit_check", "expired")
    cache.delete(key)
    assert sh.check_exit_tasks()["ok"]
    cache.set(key, 4, 60)
    try:
        row = sh.check_exit_tasks()
        assert not row["ok"] and "expired" in row["detail"]
    finally:
        cache.delete(key)


@pytest.mark.django_db
def test_command_exit_code_and_json(monkeypatch, capsys):
    from django.core.management import call_command

    monkeypatch.setattr(sh, "check_workers", lambda app, timeout=2.0: sh._row("celery_workers", False, "none"))
    monkeypatch.setattr(sh, "check_backlog", lambda app: sh._row("queue_backlog", True, "{}"))
    monkeypatch.setattr(sh, "check_order_proxy", lambda: sh._row("order_proxy", True, "faked"))
    monkeypatch.setattr(sh, "check_fastapi", lambda: sh._row("fastapi", True, "faked"))
    with pytest.raises(SystemExit) as exc:
        call_command("service_health", "--json", "--no-web")
    assert exc.value.code == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert {c["name"] for c in out["checks"]} >= {"database", "redis_cache", "celery_workers",
                                                  "queue_backlog", "heartbeats", "exit_tasks",
                                                  "order_proxy", "fastapi"}


# ── order_proxy (21 Oct 2026: tunnel down for hours, every other check OK) ──

class _FakeProxy:
    """Loopback stand-in for the tunnel: answers CONNECT with `reply`, or is silent."""

    def __init__(self, reply):
        import socket
        import threading

        self.reply, self.received = reply, b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        import time

        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            self.received = conn.recv(4096)
            if self.reply == "silent":
                time.sleep(2)
                return
            conn.sendall(f"HTTP/1.1 {self.reply} x\r\n\r\n".encode())

    def close(self):
        self.sock.close()


def _closed_port():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _live_profile():
    from django.contrib.auth.models import User

    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user("live_owner", password="x")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.enabled, p.paper_mode = True, False
    p.save()


@pytest.mark.django_db
def test_order_proxy_refused_fails_even_when_every_profile_is_paper(monkeypatch):
    """21–22 Oct: down for a day, reported OK because all profiles were paper."""
    monkeypatch.setattr("autotrade.services.upstox_orders.order_proxy",
                        lambda: f"http://127.0.0.1:{_closed_port()}")
    row = sh.check_order_proxy()
    assert not row["ok"] and "nothing listening" in row["detail"] and "all profiles paper" in row["detail"]
    assert "upstox_proxy_allow_ip.sh" in row["detail"]
    _live_profile()
    row = sh.check_order_proxy()
    assert not row["ok"] and "1 LIVE profile" in row["detail"]


@pytest.mark.django_db
@pytest.mark.parametrize("reply, ok, phrase", [
    ("200", True, "tunnel up"),
    ("403", False, "HTTP 403"),
    ("silent", False, "tunnel STALE"),
])
def test_order_proxy_connect_probe(monkeypatch, reply, ok, phrase):
    proxy = _FakeProxy(reply)
    try:
        monkeypatch.setattr("autotrade.services.upstox_orders.order_proxy",
                            lambda: f"http://user:PW-never-shown@127.0.0.1:{proxy.port}")
        row = sh.check_order_proxy(timeout=0.5)
    finally:
        proxy.close()
    assert row["ok"] is ok and phrase in row["detail"]
    assert "PW-never-shown" not in row["detail"]
    # a bare CONNECT: no TLS, no HTTP request, no Authorization header, no token
    assert proxy.received == b"CONNECT api.upstox.com:443 HTTP/1.1\r\nHost: api.upstox.com:443\r\n\r\n"


def test_fastapi_check(monkeypatch):
    import requests

    class _R:
        def __init__(self, code, body):
            self.status_code, self._body = code, body

        def json(self):
            if self._body is None:
                raise ValueError("not json")
            return self._body

    cases = [(_R(200, {"ok": True}), True, "HTTP 200"),
             (_R(200, {"ok": False}), False, "not ok"),
             (_R(502, None), False, "HTTP 502"),
             (requests.exceptions.ConnectionError(), False, "not listening"),
             (requests.exceptions.ConnectTimeout(), False, "not answering")]
    for result, ok, phrase in cases:
        def get(*a, _r=result, **k):
            if isinstance(_r, Exception):
                raise _r
            return _r

        monkeypatch.setattr(requests, "get", get)
        row = sh.check_fastapi()
        assert row["name"] == "fastapi" and row["ok"] is ok and phrase in row["detail"], (phrase, row)


def test_fastapi_check_against_a_closed_port():
    row = sh.check_fastapi(url=f"http://127.0.0.1:{_closed_port()}/health", timeout=1)
    assert not row["ok"] and "not listening" in row["detail"]


@pytest.mark.django_db
def test_order_proxy_unset_fails_only_with_live_profiles(monkeypatch):
    monkeypatch.setattr("autotrade.services.upstox_orders.order_proxy", lambda: "")
    assert sh.check_order_proxy()["ok"]
