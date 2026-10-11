"""accounts.db_backup must dump PostgreSQL with a pg_dump the server accepts.

The host pg_dump (14) refuses the Docker postgres:16 server, so every nightly
backup failed 2026-10-03..09. With PG_BACKUP_DOCKER_CONTAINER set, the dump
runs inside that container with the server's own pg_dump.
"""
import gzip
import subprocess
from unittest.mock import patch

import pytest
from django.conf import settings


def _run_backup(monkeypatch, tmp_path, container):
    from accounts import tasks

    if container is None:
        monkeypatch.delenv("PG_BACKUP_DOCKER_CONTAINER", raising=False)
    else:
        monkeypatch.setenv("PG_BACKUP_DOCKER_CONTAINER", container)
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)
    db = {**settings.DATABASES["default"], "ENGINE": "django.db.backends.postgresql",
          "NAME": "tradeassist", "USER": "tradeassist", "PASSWORD": "pw"}
    monkeypatch.setitem(settings.DATABASES, "default", db)
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"-- dump\n", stderr=b"")

    with patch("subprocess.run", fake_run):
        tasks.db_backup()
    return calls


@pytest.mark.parametrize("container", ["tradeassist-pg"])
def test_docker_container_dump_uses_server_pg_dump(monkeypatch, tmp_path, container):
    calls = _run_backup(monkeypatch, tmp_path, container)
    cmd, kw = [c for c in calls if "pg_dump" in c[0]][0]
    assert cmd[:5] == ["docker", "exec", "-e", "PGPASSWORD", "tradeassist-pg"]
    assert cmd[5:8] == ["pg_dump", "-U", "tradeassist"]
    assert cmd[-1] == "tradeassist"
    assert kw["env"]["PGPASSWORD"] == "pw"


def test_without_container_uses_host_pg_dump(monkeypatch, tmp_path):
    calls = _run_backup(monkeypatch, tmp_path, None)
    cmd, _kw = [c for c in calls if "pg_dump" in c[0]][0]
    assert cmd[0] == "pg_dump"
