"""The repo-wide test isolation (conftest.py at the repository root) holds.

Every probe below targets either the in-memory broker or 127.0.0.1:1 (no
listener) — never the real Redis on 6379 — so even a broken guard could not
reach a runtime broker from these tests.
"""
import asyncio

import pytest

_UNUSED_PORT = 1  # nothing listens here; a real connect attempt would just be refused


@pytest.fixture
def root(request):
    """The repository-root conftest module, as pytest loaded it (both it and
    tests/conftest.py import under the bare name `conftest`, so a plain
    `import conftest` would return the wrong one)."""
    target = request.config.rootpath / "conftest.py"
    for plugin in request.config.pluginmanager.get_plugins():
        if str(getattr(plugin, "__file__", "")) == str(target):
            return plugin
    pytest.fail(f"root conftest not loaded: {target}")


def _queue_size(app, queue="celery"):
    with app.connection_for_write() as conn:
        return conn.default_channel._size(queue)


def test_celery_broker_is_the_in_memory_test_broker():
    from trading_assistant.celery import app

    assert app.conf.broker_url == "memory://"
    assert app.conf.result_backend == "cache+memory://"
    assert app.conf.task_always_eager is False  # tasks are queued, not executed
    # Celery reads these env vars before any config, so they must be test values too
    import os

    assert os.environ["CELERY_BROKER_URL"] == "memory://"
    assert os.environ["CELERY_RESULT_BACKEND"] == "cache+memory://"
    # Re-routing must not deregister the app (shared tasks would stop registering)
    from celery._state import _get_active_apps

    assert app in _get_active_apps()
    with app.connection_for_write() as conn:
        assert conn.transport.driver_type == "memory"


def test_delay_publishes_into_the_in_memory_queue_only():
    """A real task's .delay() lands in the process-local memory queue."""
    from marketdata.tasks import generate_news_digest
    from trading_assistant.celery import app

    before = _queue_size(app)
    generate_news_digest.delay("te")
    assert _queue_size(app) == before + 1


def test_guard_decision_refuses_runtime_redis_dbs_and_allows_only_the_test_db(root):
    host, port, db = root._test_redis_target()
    assert root.redis_target_allowed(host, port, db)
    for runtime_db in (0, 1, 2):          # broker / results / app cache
        assert not root.redis_target_allowed("localhost", 6379, runtime_db)
        assert not root.redis_target_allowed("127.0.0.1", 6379, runtime_db)
    assert not root.redis_target_allowed("redis.example.com", port, db)
    assert not root.redis_target_allowed("localhost", _UNUSED_PORT, db)


def test_sync_redis_client_to_non_test_target_is_blocked_before_connecting(root):
    import redis

    client = redis.Redis(host="127.0.0.1", port=_UNUSED_PORT, db=0, socket_connect_timeout=1)
    with pytest.raises(root.TestIsolationError, match="TEST ISOLATION"):
        client.ping()


def test_async_redis_client_to_non_test_target_is_blocked_before_connecting(root):
    import redis.asyncio as aredis

    async def _ping():
        client = aredis.Redis(host="127.0.0.1", port=_UNUSED_PORT, db=0, socket_connect_timeout=1)
        try:
            await client.ping()
        finally:
            await client.aclose()

    with pytest.raises(root.TestIsolationError, match="TEST ISOLATION"):
        asyncio.run(_ping())


def _chain_text(exc):
    seen, out = set(), []
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        out.append(repr(exc))
        exc = exc.__cause__ or exc.__context__
    return " | ".join(out)


def test_celery_app_configured_with_a_redis_broker_still_uses_memory():
    """Celery reads CELERY_BROKER_URL from the environment before any config,
    and the root conftest sets it to memory:// — so even an app explicitly
    built with a Redis broker cannot publish to Redis inside tests.
    set_as_current=False: the probe must not replace the project's app."""
    from celery import Celery

    probe = Celery("isolation_probe", broker=f"redis://127.0.0.1:{_UNUSED_PORT}/0", set_as_current=False)
    try:
        with probe.connection_for_write() as conn:
            assert conn.transport.driver_type == "memory"
    finally:
        probe.close()


def test_kombu_redis_transport_is_blocked_before_connecting():
    """Second layer: a broker connection made through kombu's Redis transport
    (what Celery uses) is refused by the Redis guard, so a lost env override
    would fail loudly instead of publishing."""
    from kombu import Connection

    with Connection(f"redis://127.0.0.1:{_UNUSED_PORT}/0", connect_timeout=1) as conn:
        with pytest.raises(Exception) as exc:
            conn.ensure_connection(max_retries=1, interval_start=0, interval_step=0, interval_max=0)
            conn.default_channel  # opening a channel PINGs the broker
    assert "TEST ISOLATION" in _chain_text(exc.value)


def test_channel_layer_is_in_memory():
    from asgiref.sync import async_to_sync
    from channels.layers import InMemoryChannelLayer, get_channel_layer

    layer = get_channel_layer()
    assert isinstance(layer, InMemoryChannelLayer)
    async_to_sync(layer.group_send)("isolation_probe", {"type": "probe.message"})


# ── Credentials, network, database, other entry points ───────────────────────

def test_real_credentials_are_blanked_in_the_test_process(root):
    import os

    from django.conf import settings

    for key in root.CREDENTIAL_KEYS:
        assert os.environ.get(key, "") == "", key
        assert getattr(settings, key, "") in ("", None), key
    assert settings.SECRET_KEY == root.TEST_SECRET_KEY


def test_outbound_connection_is_blocked(root):
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1)
    try:
        with pytest.raises(root.OutboundNetworkBlocked, match="TEST ISOLATION"):
            s.connect(("203.0.113.1", 443))   # TEST-NET-3: documentation-only, never routed
    finally:
        s.close()


def test_external_dns_lookup_is_blocked():
    import socket

    with pytest.raises(socket.gaierror, match="TEST ISOLATION"):
        socket.getaddrinfo("api.upstox.com", 443)


def test_loopback_connections_still_work():
    """Test Postgres/Redis are on loopback; the guard must not block them."""
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        cli.connect(srv.getsockname())
    finally:
        cli.close()
        srv.close()


@pytest.mark.django_db
def test_database_is_a_pytest_django_test_database(root):
    from django.db import connection

    assert root._is_test_database(connection.settings_dict), connection.settings_dict.get("NAME")


def test_database_guard_rejects_runtime_names(root):
    assert not root._is_test_database({"ENGINE": "django.db.backends.postgresql", "NAME": "tradeassist"})
    assert not root._is_test_database({"ENGINE": "django.db.backends.sqlite3", "NAME": "/home/x/db.sqlite3"})
    assert root._is_test_database({"ENGINE": "django.db.backends.postgresql", "NAME": "test_tradeassist"})


def test_manage_py_test_is_disabled_with_an_actionable_error():
    from django.core.management import call_command
    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="manage.py test` is disabled"):
        call_command("test")
    with pytest.raises(CommandError, match="pytest"):
        call_command("test", "accounts", "--keepdb")
