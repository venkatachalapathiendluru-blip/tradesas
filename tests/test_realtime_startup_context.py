"""
Realtime scale engineering — Part 1/Part 4 tests.

Proves the centralized startup-context policy
(``startup_context.realtime_services_allowed``) and that the three Django
``AppConfig.ready()`` hooks no longer start realtime/background producers
(Celery, management commands, pytest, FastAPI) while Daphne still does.

Offline — patches every network/starter call; nothing touches a broker,
Redis L2 producer thread, Telegram, or the web.
"""

from __future__ import annotations

import sys
import threading
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from startup_context import (
    realtime_services_allowed,
    _manage_subcommand,
    _celery_active,
    _serving_process,
)

_POLICY_ENV = [
    "PYTEST_CURRENT_TEST",
    "REALTIME_SERVICES_ENABLED",
    "FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS",
    "RUN_MAIN",
]

_STARTERS = {
    "start_background_feed": "optionchain.data_cache.start_background_feed",
    "start_feed": "optionchain.upstox_ws.start_feed",
    "start_polling": "accounts.telegram_service.start_polling",
    "register_heartbeat_on_ws": "autotrade.services.execution_guard.register_heartbeat_on_ws",
}


def _apply_context(monkeypatch, argv, env=None, drop_pytest=True):
    """Set argv + env and (optionally) hide pytest from sys.modules so the
    argv-based branches of the policy can be evaluated deterministically."""
    monkeypatch.setattr(sys, "argv", list(argv))
    for k in _POLICY_ENV:
        monkeypatch.delenv(k, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    if drop_pytest:
        monkeypatch.delitem(sys.modules, "pytest", raising=False)
        monkeypatch.delitem(sys.modules, "_pytest", raising=False)


def _patch_starters():
    stack = ExitStack()
    mocks = {}
    for name, path in _STARTERS.items():
        mocks[name] = stack.enter_context(patch(path, autospec=True))
    return stack, mocks


def _run_ready_all():
    from django.apps import apps

    apps.get_app_config("optionchain").ready()
    apps.get_app_config("accounts").ready()
    apps.get_app_config("autotrade").ready()


# ── Policy decision table ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "argv,env",
    [
        pytest.param(
            ["/home/venkat/trade/trading_assistant/.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
            {}, id="daphne bin venv",
        ),
        pytest.param(
            ["/usr/bin/daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
            {}, id="daphne bin",
        ),
        pytest.param(
            ["uvicorn", "trading_assistant.asgi:app"],
            {}, id="uvicorn bin",
        ),
        pytest.param(
            ["/usr/bin/gunicorn", "trading_assistant.asgi:application"],
            {}, id="gunicorn bin",
        ),
        pytest.param(
            ["python", "manage.py", "runserver", "--noreload"],
            {}, id="runserver noreload",
        ),
        pytest.param(
            ["python", "manage.py", "runserver"],
            {"RUN_MAIN": "true"}, id="runserver reloader child",
        ),
    ],
)
def test_serving_processes_are_allowed(monkeypatch, argv, env):
    _apply_context(monkeypatch, argv, env=env)
    assert realtime_services_allowed() is True


@pytest.mark.parametrize(
    "argv,env,label",
    [
        (["python", "manage.py", "runserver"], {}, "runserver reloader parent"),
        (["python", "manage.py", "check"], {}, "manage check"),
        (["python", "manage.py", "shell"], {}, "manage shell"),
        (["python", "manage.py", "migrate"], {}, "manage migrate"),
        (["python", "manage.py", "collectstatic"], {}, "manage collectstatic"),
        # Real `python -m daphne` presents argv[0] as .../daphne/__main__.py
        # (basename __main__.py), so startup_context correctly returns FALSE.
        # The old test mocked this as ["python","-m","daphne",...] which
        # artificially contained a "daphne" token and incorrectly returned TRUE.
        ([ "/home/venkat/trade/trading_assistant/.venv/lib/python3.10/site-packages/daphne/__main__.py",
           "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"], {}, "daphne pym via __main__.py (real)"),
        (["python", "-m", "celery", "-A", "trading_assistant", "worker", "-B"], {}, "celery worker pym"),
        (["/usr/bin/celery", "-A", "trading_assistant", "worker"], {}, "celery worker bin"),
        (["/usr/bin/celery", "-A", "trading_assistant", "beat"], {}, "celery beat"),
        ([".venv/bin/python", "scripts/backfill_history.py"], {}, "utility script"),
        ([".venv/bin/python", "run_fastapi.py"], {}, "fastapi runner"),
    ],
)
def test_non_serving_processes_are_blocked(monkeypatch, argv, env, label):
    _apply_context(monkeypatch, argv, env=env)
    assert realtime_services_allowed() is False, label


def test_pytest_active_always_blocks(monkeypatch):
    # Even with a real serving argv present, an active pytest run must win.
    _apply_context(
        monkeypatch,
        ["/home/venkat/trade/trading_assistant/.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
        env={"PYTEST_CURRENT_TEST": "tests/test_realtime_startup_context.py::x"},
        drop_pytest=False,
    )
    assert realtime_services_allowed() is False


def test_explicit_opt_in_overrides_blocks(monkeypatch):
    # REALTIME_SERVICES_ENABLED=1 is the documented escape hatch even for a
    # normally-blocked context (e.g. a custom serving script).
    _apply_context(
        monkeypatch,
        ["python", "manage.py", "shell"],
        env={"REALTIME_SERVICES_ENABLED": "1"},
    )
    assert realtime_services_allowed() is True


def test_fastapi_disable_env_wins(monkeypatch):
    # The FastAPI runner sets this; no feeds even if argv says daphne.
    _apply_context(
        monkeypatch,
        ["/home/venkat/trade/trading_assistant/.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
        env={"FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS": "1"},
    )
    assert realtime_services_allowed() is False


# ── Helper predicates ──────────────────────────────────────────────────────────


def test_manage_subcommand_detection(monkeypatch):
    _apply_context(monkeypatch, ["python", "manage.py", "runserver"])
    assert _manage_subcommand() == "runserver"
    _apply_context(monkeypatch, ["python", "manage.py", "check"])
    assert _manage_subcommand() == "check"
    _apply_context(monkeypatch, ["python", "-m", "daphne", "-p", "8002"])
    assert _manage_subcommand() is None


def test_celery_detection(monkeypatch):
    _apply_context(monkeypatch, ["python", "-m", "celery", "-A", "trading_assistant", "worker", "-B"])
    assert _celery_active() is True
    _apply_context(monkeypatch, ["python", "manage.py", "shell"])
    assert _celery_active() is False


def test_serving_process_detection(monkeypatch):
    _apply_context(monkeypatch, ["python", "-m", "daphne", "-p", "8002"])
    assert _serving_process("daphne") is True
    _apply_context(monkeypatch, ["python", "manage.py", "check"])
    assert _serving_process("manage.py") is False


# ── AppConfig.ready() integration: no producers under CLI/Celery/pytest ───────


def test_ready_starts_nothing_in_management_command_context(monkeypatch):
    _apply_context(monkeypatch, ["python", "manage.py", "check"])
    stack, mocks = _patch_starters()
    try:
        _run_ready_all()
        for name, mock in mocks.items():
            mock.assert_not_called()
    finally:
        stack.close()


def test_ready_starts_nothing_in_celery_context(monkeypatch):
    _apply_context(
        monkeypatch,
        ["python", "-m", "celery", "-A", "trading_assistant", "worker", "-B"],
    )
    stack, mocks = _patch_starters()
    try:
        _run_ready_all()
        for name, mock in mocks.items():
            mock.assert_not_called()
    finally:
        stack.close()


def test_ready_starts_nothing_in_test_harness():
    # Under pytest, PYTEST_CURRENT_TEST + "pytest" in sys.modules force False.
    assert realtime_services_allowed() is False
    stack, mocks = _patch_starters()
    try:
        _run_ready_all()
        for name, mock in mocks.items():
            mock.assert_not_called()
    finally:
        stack.close()


def test_no_realtime_threads_running_in_test_harness():
    names = {t.name for t in threading.enumerate()}
    for bad in ("ao-cache-feed", "upstox-ws-feed", "tg-poll", "vpie"):
        assert bad not in names, f"{bad} thread started during test import"


def test_daphne_still_starts_producers(monkeypatch):
    """Part 5 guard: the flagged serving path (Daphne) must still boot feeds."""
    _apply_context(
        monkeypatch,
        ["/home/venkat/trade/trading_assistant/.venv/bin/daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
    )
    stack, mocks = _patch_starters()
    try:
        _run_ready_all()
    finally:
        stack.close()
    assert mocks["start_feed"].called  # upstox WS producer
    assert mocks["register_heartbeat_on_ws"].called  # execution guard hooks in


def test_python_m_daphne_does_not_start_producers(monkeypatch):
    """Regression: real `python -m daphne` presents __main__.py and must NOT boot feeds."""
    _apply_context(
        monkeypatch,
        ["/home/venkat/trade/trading_assistant/.venv/lib/python3.10/site-packages/daphne/__main__.py",
         "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"],
    )
    assert realtime_services_allowed() is False
    stack, mocks = _patch_starters()
    try:
        _run_ready_all()
        for name, mock in mocks.items():
            mock.assert_not_called()
    finally:
        stack.close()