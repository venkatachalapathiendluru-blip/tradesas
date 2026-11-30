"""deploy/healthcheck.sh alert quality (25 Oct 2026).

07:12 laptop reboot: "Celery DOWN" + "EXITS DOWN" + "auto-restart rc=0" in one
minute, then Daphne/FastAPI — all from the LAPTOP dev stack, read as a
production outage. 23–24 Oct: the same tunnel alert 36 times in 18 h.

Same isolated harness as test_healthcheck_tunnel_fastapi (fake .env, stub
celery_ctl.sh, Telegram sends captured, loopback fakes only).
"""
import pytest

from tests.test_healthcheck_tunnel_fastapi import Check, _closed_port

CTL = """#!/usr/bin/env bash
case "$1" in
  status) cat "$FAKE/celery_status"; exit "$(cat "$FAKE/celery_rc")" ;;
  start)  [ -f "$FAKE/celery_after" ] && cp "$FAKE/celery_after" "$FAKE/celery_status" \\
            && echo 0 > "$FAKE/celery_rc"; echo "started main worker + beat (pid 1)"; exit 0 ;;
esac
"""


class CeleryCheck(Check):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        (self.dir / "scripts" / "celery_ctl.sh").write_text(CTL)
        self.celery("main=1 exits=1 exit_queue=1 orphans=0", 0)

    def celery(self, status, rc, after=None):
        (self.fake / "celery_status").write_text(status + "\n")
        (self.fake / "celery_rc").write_text(f"{rc}\n")
        f = self.fake / "celery_after"
        f.write_text(after + "\n") if after else f.unlink(missing_ok=True)


@pytest.fixture
def hc(tmp_path):
    c = CeleryCheck(tmp_path)
    yield c
    c.close()


def _env(hc, line):
    # Check.run builds the environment from scratch, so options go in the fake .env.
    with open(hc.dir / ".env", "a") as f:
        f.write(line + "\n")


def _header(text):
    return text.split("\n", 1)[0]


# ── which machine is talking ────────────────────────────────────────────────

def test_alert_header_says_laptop_dev_stack_not_production(hc):
    hc.web.status = 500
    hc.run(); hc.run()
    texts = hc.sent()
    assert texts and all("LAPTOP dev stack" in _header(t) and "not production" in _header(t) for t in texts)
    assert all("PRODUCTION" not in _header(t) for t in texts)


def test_label_can_be_set_in_env(hc):
    _env(hc, "HEALTHCHECK_LABEL=office box")
    hc.web.status = 500
    hc.run(); hc.run()
    assert _header(hc.sent()[0]).startswith("TradeAssist office box · ")


# ── auto-restart: one message, not DOWN + restarted ────────────────────────

def test_successful_auto_restart_sends_one_message_and_no_down_alert(hc):
    _env(hc, "HEALTHCHECK_AUTORESTART=1")
    hc.celery("main=0 exits=0 exit_queue=1 orphans=0", 1, after="main=1 exits=1 exit_queue=1 orphans=0")
    r = hc.run()
    texts = hc.sent()
    assert len(texts) == 1, texts
    assert "auto-restarted OK" in texts[0] and "main=0 exits=0" in texts[0]
    assert not [t for t in texts if "DOWN" in t]
    assert "AUTORESTART rc=0" in r.stdout
    assert not [t for t in texts if "beat" in t.lower() and "heartbeat" in t.lower()]


def test_failed_auto_restart_reports_down_and_failure(hc):
    _env(hc, "HEALTHCHECK_AUTORESTART=1")
    hc.celery("main=0 exits=1 exit_queue=1 orphans=0", 1)          # start changes nothing
    hc.run()
    texts = hc.sent()
    assert [t for t in texts if "Celery worker is DOWN" in t]
    assert [t for t in texts if "auto-restart" in t.lower() and "FAILED" in t]


# ── recovery messages ───────────────────────────────────────────────────────

def test_celery_down_then_back_announces_recovery_once(hc):
    hc.celery("main=0 exits=1 exit_queue=1 orphans=0", 1)
    hc.run()
    assert [t for t in hc.sent() if "Celery worker is DOWN" in t]
    hc.celery("main=1 exits=1 exit_queue=1 orphans=0", 0)
    hc.run()
    assert [t for t in hc.sent() if "Celery main worker running again" in t]
    hc.run()
    assert hc.sent() == []


def test_exits_worker_recovery_is_announced(hc):
    hc.celery("main=1 exits=0 exit_queue=1 orphans=0", 1)
    hc.run()
    assert [t for t in hc.sent() if "EXITS worker is DOWN" in t]
    hc.celery("main=1 exits=1 exit_queue=1 orphans=0", 0)
    hc.run()
    assert [t for t in hc.sent() if "exits worker running again" in t]


def test_daphne_recovery_is_announced_once(hc):
    hc.web.status = 500
    hc.run(); hc.run()
    assert [t for t in hc.sent() if "Daphne (port 8002) not answering" in t]
    hc.web.status = 200
    hc.run()
    assert [t for t in hc.sent() if "Daphne (port 8002) answering again" in t]
    hc.run()
    assert hc.sent() == []


# ── reminders back off while an issue persists ──────────────────────────────

def test_persistent_keyed_issue_reminders_back_off(hc):
    hc.unit("inactive", 0)
    hc.run(); hc.run()
    assert len(hc.sent()) == 1                                    # first alert
    hc.age("alert.tunnel", 1801); hc.run()
    assert len(hc.sent()) == 1                                    # reminder after 30 min
    hc.age("alert.tunnel", 1801); hc.run()
    assert hc.sent() == []                                        # next one needs 1 h
    hc.age("alert.tunnel", 3601); hc.run()
    assert len(hc.sent()) == 1
    hc.age("alert.tunnel", 7201); hc.run()
    assert len(hc.sent()) == 1                                    # 2 h
    for _ in range(4):
        hc.age("alert.tunnel", 21601); hc.run()
        assert len(hc.sent()) == 1                                # capped at 6 h


def test_backoff_resets_after_recovery(hc):
    hc.unit("inactive", 0)
    hc.run(); hc.run(); hc.age("alert.tunnel", 1801); hc.run()
    hc.sent()
    hc.unit("active", 4242, listener_pid=4242)
    hc.run()
    assert [t for t in hc.sent() if "recovered" in t]
    hc.unit("inactive", 0)
    hc.run(); hc.run()
    assert len(hc.sent()) == 1
    hc.age("alert.tunnel", 1801); hc.run()
    assert len(hc.sent()) == 1                                    # back to 30 min
