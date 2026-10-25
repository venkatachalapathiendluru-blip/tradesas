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


def test_prune_keeps_manual_snapshots_and_other_backend_files(monkeypatch, tmp_path):
    """24 Oct 2026: pruning by age deleted ANY oldest file in backups/ —
    manual pre-migration snapshots and the SQLite-era nightlies included.
    Only this backend's nightly series (db_YYYYMMDD.sql.gz) is rotated."""
    import os

    d = tmp_path / "backups"
    d.mkdir()
    manual = ["db_before_x.sqlite3", "pg_before_cleanup.dump", "env_before_pg.bak",
              "db_20260901.sqlite3", "db_20260901.sqlite3-wal"]
    for i, name in enumerate(manual):
        (d / name).write_bytes(b"x")
        os.utime(d / name, (1_000 + i, 1_000 + i))                  # oldest of all
    for i in range(32):
        f = d / f"db_202609{i:02d}.sql.gz"
        f.write_bytes(b"x")
        os.utime(f, (2_000 + i, 2_000 + i))
    _run_backup(monkeypatch, tmp_path, None)                         # writes today's dump, prunes
    left = {p.name for p in d.iterdir()}
    assert set(manual) <= left
    nightly = sorted(n for n in left if n.endswith(".sql.gz"))
    assert len(nightly) == 30 and "db_20260900.sql.gz" not in nightly
