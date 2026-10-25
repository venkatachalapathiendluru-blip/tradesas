"""Repo-wide test isolation: tests may never publish to the runtime broker.

pytest loads this file for EVERY test path in the repository (tests/,
autotrade/tests.py, traps/tests.py, ...), not only the `tests/` suite.

Why: settings route Celery's broker and the Channels layer to REDIS_URL — the
runtime Redis db0 — and CELERY_TASK_ALWAYS_EAGER is off. Celery copies its
config once and ignores Django's setting_changed, so override_settings cannot
redirect it. On 2026-10-13 a plain `pytest` run left 12 test tasks in the
runtime `celery` queue; a later isolated run showed the suite enqueues 13.

What this does (test process only — application behaviour is untouched):
  1. Celery    → in-memory broker + result backend (tasks are queued, not run).
  2. Channels  → in-memory channel layer.
  3. Redis     → fail-closed guard on redis-py connect() (sync and asyncio):
                 only the test Redis DB (TEST_REDIS_URL, default db 15) may be
                 opened. Anything else — kombu's Redis transport, channels_redis,
                 hard-coded clients such as marketdata/night_engine.py — raises
                 TestIsolationError before a socket is opened.
  4. Credentials → every known secret is blanked in this process (env + settings);
                 tests never see the real .env values.
  5. Network   → outbound connections and DNS lookups are refused unless the
                 target is loopback (test Postgres/Redis) or a UNIX socket.
  6. Database  → the run aborts unless Django is on a pytest-django test DB.
  7. Session start aborts the run if any layer above is not in place.

`manage.py test` bypasses this file, so it is disabled
(accounts/management/commands/test.py).
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import pytest

TEST_BROKER_URL = "memory://"
TEST_RESULT_BACKEND = "cache+memory://"
TEST_CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _test_redis_target():
    """(host, port, db) of the only Redis DB tests may open — the same URL
    tests/conftest.py gives the Django cache."""
    u = urlsplit(os.getenv("TEST_REDIS_URL", "redis://localhost:6379/15"))
    db = int((u.path or "/0").lstrip("/") or 0)
    return (u.hostname or "localhost"), (u.port or 6379), db


def redis_target_allowed(host, port, db) -> bool:
    t_host, t_port, t_db = _test_redis_target()
    same_host = host == t_host or (host in _LOCAL_HOSTS and t_host in _LOCAL_HOSTS)
    try:
        return same_host and int(port) == int(t_port) and int(db or 0) == int(t_db)
    except (TypeError, ValueError):
        return False


try:
    import redis.exceptions as _redis_exc

    class TestIsolationError(_redis_exc.ConnectionError):
        """A test tried to open a non-test Redis connection."""
except Exception:  # redis not installed — nothing to guard
    class TestIsolationError(ConnectionError):
        pass


def _check_connection(conn):
    host = getattr(conn, "host", None)
    port = getattr(conn, "port", None)
    db = getattr(conn, "db", 0)
    if host is None or not redis_target_allowed(host, port, db):
        where = f"{host}:{port}/{db}" if host is not None else f"unix:{getattr(conn, 'path', '?')}"
        t = _test_redis_target()
        raise TestIsolationError(
            f"TEST ISOLATION: blocked Redis connection to {where} — tests may only "
            f"use the test Redis {t[0]}:{t[1]}/{t[2]} (see conftest.py)"
        )


def _install_redis_guard():
    try:
        import redis.connection as _sync
    except Exception:
        return
    if not getattr(_sync.AbstractConnection.connect, "_test_isolation_guard", False):
        _orig_sync = _sync.AbstractConnection.connect

        def connect(self, *a, **kw):
            _check_connection(self)
            return _orig_sync(self, *a, **kw)

        connect._test_isolation_guard = True
        _sync.AbstractConnection.connect = connect
    try:
        import redis.asyncio.connection as _async
    except Exception:
        return
    if not getattr(_async.AbstractConnection.connect, "_test_isolation_guard", False):
        _orig_async = _async.AbstractConnection.connect

        async def aconnect(self, *a, **kw):
            _check_connection(self)
            return await _orig_async(self, *a, **kw)

        aconnect._test_isolation_guard = True
        _async.AbstractConnection.connect = aconnect


def _route_celery_to_memory():
    # Celery resolves broker_url / result_backend from os.environ FIRST
    # (celery.app.utils.Settings), then from config — and this app reads its
    # config with namespace="CELERY", so the namespaced keys win over plain
    # ones. Set all three layers in this test process only.
    os.environ["CELERY_BROKER_URL"] = TEST_BROKER_URL
    os.environ["CELERY_RESULT_BACKEND"] = TEST_RESULT_BACKEND
    from trading_assistant.celery import app

    app.conf.update(
        CELERY_BROKER_URL=TEST_BROKER_URL,
        CELERY_RESULT_BACKEND=TEST_RESULT_BACKEND,
        CELERY_TASK_ALWAYS_EAGER=False,
        broker_url=TEST_BROKER_URL,
        result_backend=TEST_RESULT_BACKEND,
        task_always_eager=False,
    )
    # Drop a connection pool built with the runtime URL, if one exists. Not
    # app.close(): that also deregisters the app, after which shared tasks
    # imported later are never registered (NotRegistered).
    pool = getattr(app, "_pool", None)
    if pool is not None:
        pool.force_close_all()
        app._pool = None
    return app


def _route_channels_to_memory():
    from django.conf import settings

    settings.CHANNEL_LAYERS = TEST_CHANNEL_LAYERS
    try:
        from channels.layers import channel_layers

        channel_layers.backends = {}
    except Exception:
        pass


# Secrets from .env / the environment. Blanked in the test process so no test
# can authenticate to a real provider (and no test can depend on a real key).
CREDENTIAL_KEYS = (
    "ANTHROPIC_API_KEY", "NVIDIA_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
    "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET",
    "UPSTOX_API_KEY", "UPSTOX_API_SECRET",
    "ANGELONE_API_KEY", "ANGELONE_CLIENT_ID", "ANGELONE_MPIN", "ANGELONE_TOTP_SECRET",
    "TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_CHAT_ID",
    "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
    "SMTP_USER", "SMTP_PASSWORD", "EMAIL_HOST_PASSWORD",
    "SENTRY_DSN", "DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN",
)
TEST_SECRET_KEY = "pytest-only-secret-key-not-for-production"


def _blank_credentials():
    from django.conf import settings

    for key in CREDENTIAL_KEYS:
        os.environ[key] = ""
        if hasattr(settings, key):
            setattr(settings, key, "")
    settings.SECRET_KEY = TEST_SECRET_KEY


class OutboundNetworkBlocked(OSError):
    """A test tried to reach a non-loopback network address."""


def _is_loopback(host) -> bool:
    import ipaddress

    if host in _LOCAL_HOSTS or host == "testserver":
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


def _install_network_guard():
    import socket

    if getattr(socket.socket.connect, "_test_isolation_guard", False):
        return
    _orig_connect = socket.socket.connect
    _orig_connect_ex = socket.socket.connect_ex
    _orig_getaddrinfo = socket.getaddrinfo

    def _check(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0] if isinstance(address, tuple) else address
            if not _is_loopback(host):
                raise OutboundNetworkBlocked(
                    f"TEST ISOLATION: outbound network to {address!r} blocked — tests may "
                    "only reach loopback services (see conftest.py)")

    def connect(self, address):
        _check(self, address)
        return _orig_connect(self, address)

    def connect_ex(self, address):
        _check(self, address)
        return _orig_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if host is not None and not _is_loopback(host if isinstance(host, str) else host.decode()):
            raise socket.gaierror(socket.EAI_NONAME,
                                  f"TEST ISOLATION: DNS lookup of {host!r} blocked (no external network in tests)")
        return _orig_getaddrinfo(host, *args, **kwargs)

    for fn in (connect, connect_ex, getaddrinfo):
        fn._test_isolation_guard = True
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    socket.getaddrinfo = getaddrinfo


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    _install_redis_guard()
    _install_network_guard()
    _blank_credentials()
    _route_celery_to_memory()
    _route_channels_to_memory()


def _is_test_database(settings_dict) -> bool:
    name = str(settings_dict.get("NAME") or "")
    if "sqlite" in settings_dict.get("ENGINE", ""):
        return name == ":memory:" or "memorydb" in name or os.path.basename(name).startswith("test")
    return name.startswith("test_")


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup):
    """Fail closed if the DB pytest-django set up is not a test database."""
    from django.db import connections

    for alias in connections:
        sd = connections[alias].settings_dict
        if not _is_test_database(sd):
            pytest.exit(f"UNSAFE TEST ENVIRONMENT — database alias {alias!r} is not a test "
                        f"database (NAME={sd.get('NAME')!r}); refusing to run", returncode=3)
    yield


def pytest_sessionstart(session):
    """Fail closed: refuse to run if any publish could leave the process."""
    from trading_assistant.celery import app

    problems = []
    if app.conf.broker_url != TEST_BROKER_URL:
        problems.append(f"Celery broker_url={app.conf.broker_url!r}")
    if app.conf.result_backend != TEST_RESULT_BACKEND:
        problems.append(f"Celery result_backend={app.conf.result_backend!r}")
    if app.conf.task_always_eager:
        problems.append("Celery task_always_eager=True (tasks would run inside tests)")
    try:
        with app.connection_for_write() as conn:
            if conn.transport.driver_type != "memory":
                problems.append(f"Celery transport={conn.transport.driver_type!r}")
    except Exception as exc:  # pragma: no cover - surfaced as a failure below
        problems.append(f"Celery transport check failed: {exc!r}")
    try:
        import redis.connection as _sync

        if not getattr(_sync.AbstractConnection.connect, "_test_isolation_guard", False):
            problems.append("Redis connection guard not installed")
    except Exception:
        pass
    import socket

    if not getattr(socket.socket.connect, "_test_isolation_guard", False):
        problems.append("network guard not installed")
    leaked = [k for k in CREDENTIAL_KEYS if os.environ.get(k)]
    if leaked:
        problems.append(f"credentials still set: {', '.join(leaked)}")
    from django.conf import settings

    layers = (settings.CHANNEL_LAYERS or {}).get("default", {}).get("BACKEND", "")
    if layers != TEST_CHANNEL_LAYERS["default"]["BACKEND"]:
        problems.append(f"Channels backend={layers!r}")
    if problems:
        pytest.exit("UNSAFE TEST ENVIRONMENT — refusing to run: " + "; ".join(problems), returncode=3)
