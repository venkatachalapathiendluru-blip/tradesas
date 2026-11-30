"""pytest plugin: refuse to run when the repository-root conftest.py is not active.

All test isolation (in-memory Celery broker and Channels layer, Redis/network
guards, blanked credentials, test-DB check) lives in the root conftest.py.
`pytest --noconftest` skips every conftest, so without this check a run would
publish to the runtime broker and use real credentials. This plugin is loaded
with `-p` from pytest.ini (not a conftest), so --noconftest cannot drop it.
"""
from pathlib import Path

import pytest


def _root_conftest_loaded(config) -> bool:
    target = str(Path(str(config.rootpath)) / "conftest.py")
    return any(str(getattr(p, "__file__", "")) == target for p in config.pluginmanager.get_plugins())


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    import socket

    problems = []
    if not _root_conftest_loaded(session.config):
        problems.append("repository-root conftest.py not loaded (--noconftest or wrong rootdir)")
    if not getattr(socket.socket.connect, "_test_isolation_guard", False):
        problems.append("network guard not installed")
    if problems:
        pytest.exit("UNSAFE TEST ENVIRONMENT — refusing to run: " + "; ".join(problems)
                    + ". Run from the repository root: venv/bin/python -m pytest", returncode=3)
