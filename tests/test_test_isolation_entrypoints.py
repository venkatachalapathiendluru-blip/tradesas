"""Unsupported test entry points fail closed (run as real subprocesses).

- `pytest --noconftest` would skip the root conftest.py (all isolation);
  trading_assistant/pytest_isolation_check.py, loaded via pytest.ini `-p`,
  must abort the session with exit code 3 before any test runs.
- `manage.py test` (Django's runner never loads conftest.py) must refuse.

The child processes get blank credentials and a memory broker in their
environment (load_dotenv never overrides set variables), and both exit during
start-up, so nothing can reach a broker or provider either way.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def child_env(request):
    root = None
    target = str(request.config.rootpath / "conftest.py")
    for plugin in request.config.pluginmanager.get_plugins():
        if str(getattr(plugin, "__file__", "")) == target:
            root = plugin
    env = dict(os.environ)
    for key in root.CREDENTIAL_KEYS:
        env[key] = ""
    env.update(CELERY_BROKER_URL="memory://", CELERY_RESULT_BACKEND="cache+memory://",
               DEBUG="True", PYTHONDONTWRITEBYTECODE="1")
    return env


def _run(cmd, env, tmp_path):
    return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)


def test_pytest_noconftest_is_refused(child_env, tmp_path):
    probe = tmp_path / "test_probe.py"
    probe.write_text("def test_should_never_run():\n    raise AssertionError('ran without isolation')\n")
    r = _run([sys.executable, "-m", "pytest", "--noconftest", "-p", "no:cacheprovider", "-q",
              "--rootdir", str(ROOT), "-c", str(ROOT / "pytest.ini"), str(probe)], child_env, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 3, out
    assert "UNSAFE TEST ENVIRONMENT" in out and "root conftest.py not loaded" in out
    assert "ran without isolation" not in out


def test_plugin_is_registered_in_pytest_ini():
    ini = (ROOT / "pytest.ini").read_text()
    assert "-p trading_assistant.pytest_isolation_check" in ini


def test_manage_py_test_subprocess_is_refused(child_env, tmp_path):
    r = _run([sys.executable, "manage.py", "test", "accounts"], child_env, tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "`manage.py test` is disabled" in out
