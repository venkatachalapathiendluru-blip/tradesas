"""deploy/vm/tradeassist-healthcheck and deploy/vm/tradeassist-backup (25 Oct 2026).

Isolated: stub docker / curl on PATH, temp state, app and backup dirs, a fake
alert.env with a fake token. Telegram sends are captured, never made; no real
Docker, network or production file is touched.
"""
import os
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HC = ROOT / "deploy" / "vm" / "tradeassist-healthcheck"
BK = ROOT / "deploy" / "vm" / "tradeassist-backup"
FAKE_TOKEN = "111111111:FAKE-vm-token-do-not-log"

DOCKER = r"""#!/usr/bin/env bash
args="$*"
case "$args" in
  *" ps -q "*) svc="${args##* }"; [ -f "$FAKE/missing_$svc" ] || echo "cid_$svc" ;;
  inspect*) cid="${args##* }"; cat "$FAKE/inspect_${cid#cid_}" 2>/dev/null || echo "true healthy 0" ;;
  *"redis-cli get ta:beat_hb"*) [ -f "$FAKE/hang" ] && sleep 30; cat "$FAKE/hb" ;;
  *psql*) printf '%s\n' "$@" > "$FAKE/psql_args"; cat "$FAKE/pg" ;;
  *pg_dump*) cat "$FAKE/dump" ;;
esac
"""
CURL = r"""#!/usr/bin/env bash
for a in "$@"; do [ "$a" = -K ] && { n=$(ls "$FAKE/sent" | wc -l); printf "%s\n" "$@" > "$FAKE/sent/$n.argv"; cat > "$FAKE/sent/$n.stdin"; exit 0; }; done
printf '{"status": "ok"}\n%s' "$(cat "$FAKE/site_code")"
"""


class VM:
    def __init__(self, tmp):
        self.tmp = tmp
        self.fake = tmp / "fake"; (self.fake / "sent").mkdir(parents=True)
        self.bin = tmp / "bin"; self.bin.mkdir()
        for name, body in (("docker", DOCKER), ("curl", CURL)):
            (self.bin / name).write_text(body); (self.bin / name).chmod(0o755)
        self.app = tmp / "app"; self.app.mkdir()
        (self.app / ".env.prod").write_text("SITE_DOMAIN=example.test\nSECRET_KEY=APP-SECRET-never-printed\n")
        self.alert = tmp / "alert.env"
        self.alert.write_text(f"TELEGRAM_BOT_TOKEN={FAKE_TOKEN}\nTELEGRAM_OWNER_CHAT_ID=7\n")
        self.backups = tmp / "backups"; self.backups.mkdir()
        self.state = tmp / "state"
        self.set(site="200", hb=str(int(time.time())), pg="12|100")
        self.backup_file(age_h=3)

    def set(self, **kv):
        for k, v in kv.items():
            (self.fake / ("site_code" if k == "site" else k)).write_text(v)

    def backup_file(self, age_h, size=50000, name="ta_2026-10-25_0200.sql.gz"):
        f = self.backups / name
        f.write_bytes(b"x" * size)
        t = time.time() - age_h * 3600
        os.utime(f, (t, t))

    def env(self, **extra):
        e = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE": str(self.fake), "TA_APP_DIR": str(self.app),
             "TA_STATE_DIR": str(self.state), "TA_ALERT_ENV": str(self.alert),
             "TA_BACKUP_DIR": str(self.backups), "TA_DF_PCT": "40", "TA_MEM_AVAIL_PCT": "60"}
        e.update(extra)
        return e

    def run(self, **extra):
        return subprocess.run(["bash", str(HC)], env=self.env(**extra), capture_output=True, text=True, timeout=30)

    def sent(self):
        out = []
        for f in sorted((self.fake / "sent").glob("*.argv"), key=lambda p: int(p.stem)):
            a = f.read_text(); out.append(a.split("text=", 1)[1] if "text=" in a else a)
        for f in (self.fake / "sent").iterdir():
            f.unlink()
        return out


@pytest.fixture
def vm(tmp_path):
    return VM(tmp_path)


def _twice(vm, **extra):
    vm.run(**extra)
    return vm.run(**extra)


def test_healthy_vm_sends_nothing(vm):
    r = _twice(vm)
    assert r.returncode == 0 and r.stdout == "" and vm.sent() == []


@pytest.mark.parametrize("setup, phrase", [
    (lambda v: v.set(site="503"), "/health/ failed"),
    (lambda v: v.set(pg="85|100"), "PostgreSQL connections 85/100"),
    (lambda v: v.set(hb=str(int(time.time()) - 900)), "beat heartbeat 15 min old"),
    (lambda v: v.set(hb=""), "beat heartbeat missing"),
    (lambda v: (v.fake / "missing_worker").write_text(""), "container worker is not running"),
    (lambda v: (v.fake / "inspect_web").write_text("true unhealthy 0"), "container web running=true health=unhealthy"),
    (lambda v: v.backup_file(age_h=30), "nightly backup failing"),
])
def test_each_problem_alerts_from_the_second_bad_run(vm, setup, phrase):
    setup(vm)
    assert vm.run().stdout == "" and vm.sent() == []          # one bad run: debounce
    vm.run()
    texts = vm.sent()
    assert len(texts) == 1 and phrase in texts[0], texts
    assert texts[0].startswith("TradeAssist PRODUCTION VM · ")


def test_disk_and_memory_thresholds(vm):
    _twice(vm, TA_DF_PCT="91", TA_MEM_AVAIL_PCT="5")
    texts = vm.sent()
    assert any("disk / is 91% full" in t for t in texts) and any("5% memory available" in t for t in texts)


def test_container_restart_alerts_immediately_once(vm):
    vm.run()
    (vm.fake / "inspect_worker").write_text("true none 1")
    vm.run()
    texts = vm.sent()
    assert len(texts) == 1 and "container worker restarted (0 → 1)" in texts[0]
    vm.run()
    assert vm.sent() == []


def test_recovery_is_announced_once_and_reminders_back_off(vm):
    vm.set(site="503")
    _twice(vm)
    assert len(vm.sent()) == 1
    f = vm.state / "alert.site"
    t = time.time() - 1801; os.utime(f, (t, t)); vm.run()
    assert len(vm.sent()) == 1                                 # 30 min reminder
    t = time.time() - 1801; os.utime(f, (t, t)); vm.run()
    assert vm.sent() == []                                     # next needs 1 h
    vm.set(site="200"); vm.run()
    texts = vm.sent()
    assert len(texts) == 1 and "✅ recovered: site" in texts[0]
    vm.run()
    assert vm.sent() == []


def test_without_alert_env_issues_are_logged_not_sent(vm):
    vm.set(site="503")
    r = _twice(vm, TA_ALERT_ENV=str(vm.tmp / "absent.env"))
    assert "ALERT" in r.stdout and vm.sent() == []


def test_token_only_on_curl_stdin_never_argv_or_log(vm):
    vm.set(site="503")
    r = _twice(vm)
    argv = "".join(f.read_text() for f in (vm.fake / "sent").glob("*.argv"))
    stdin = "".join(f.read_text() for f in (vm.fake / "sent").glob("*.stdin"))
    assert FAKE_TOKEN not in r.stdout and FAKE_TOKEN not in argv and FAKE_TOKEN in stdin
    assert "APP-SECRET" not in r.stdout + argv + stdin


def test_postgres_probe_is_a_server_enforced_read_only_session(vm):
    vm.run()
    args = (vm.fake / "psql_args").read_text().splitlines()
    assert "PGOPTIONS=-c default_transaction_read_only=on" in args
    assert any(a.startswith("select count(*)") for a in args)
    assert not any(w in " ".join(args).lower() for w in ("insert", "update ", "delete", "drop", "alter", "truncate"))


def test_overlapping_run_is_skipped_while_one_holds_the_lock(vm):
    import fcntl

    vm.state.mkdir(parents=True, exist_ok=True)
    with open(vm.state / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = vm.run()
    assert r.returncode == 0 and "still running" in r.stdout and vm.sent() == []


def test_hung_docker_call_is_time_boxed_and_counts_as_bad(vm):
    (vm.fake / "hang").write_text("")
    t = time.time()
    vm.run(DOCKER_TIMEOUT_S="1"); r = vm.run(DOCKER_TIMEOUT_S="1")
    assert time.time() - t < 20
    assert "beat heartbeat missing" in r.stdout


# ── backup ──────────────────────────────────────────────────────────────────

def _backup(vm, dump):
    return subprocess.run(["bash", str(BK)], capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", "TA_APP_DIR": str(vm.app),
                               "TA_BACKUP_DIR": str(vm.backups), "TA_DUMP_CMD": dump})


def test_backup_ok_writes_a_verified_600_file_and_keeps_others(vm):
    r = _backup(vm, "printf 'CREATE TABLE t();\\n-- PostgreSQL database dump complete\\n'")
    assert r.returncode == 0 and "backup ok" in r.stdout
    new = [p for p in vm.backups.glob("ta_*.sql.gz") if p.name != "ta_2026-10-25_0200.sql.gz"]
    assert len(new) == 1 and oct(new[0].stat().st_mode & 0o777) == "0o600"
    assert (vm.backups / "ta_2026-10-25_0200.sql.gz").exists()


def test_backup_accepts_the_real_pg_dump_16_trailer(vm):
    """Prod pg_dump 16.15 ends: '-- ... dump complete', '--', '', '\\unrestrict <key>', ''."""
    trailer = "--\\n-- PostgreSQL database dump complete\\n--\\n\\n\\\\unrestrict AbC123\\n\\n"
    r = _backup(vm, f"printf 'CREATE TABLE t();\\n\\n\\n{trailer}'")
    assert r.returncode == 0 and "backup ok" in r.stdout, r.stdout


@pytest.mark.parametrize("dump, why", [
    ("printf 'CREATE TABLE t();\\n'", "dump incomplete"),
    ("exit 3", "exited non-zero"),
])
def test_backup_failure_is_reported_and_leaves_no_partial_file(vm, dump, why):
    old = vm.backups / "ta_2026-10-01_0200.sql.gz"
    old.write_bytes(b"old"); t = time.time() - 20 * 86400; os.utime(old, (t, t))
    r = _backup(vm, dump)
    assert r.returncode == 1 and "backup FAILED" in r.stdout and why in r.stdout
    assert not list(vm.backups.glob("*.part"))
    assert old.exists()                                        # retention skipped on failure
