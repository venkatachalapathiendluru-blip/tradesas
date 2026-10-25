"""deploy/healthcheck.sh: Upstox order tunnel + FastAPI checks (22 Oct 2026).

21–22 Oct: the tunnel unit sat "active (running)" through 1,800+ restarts with
nothing listening on 127.0.0.1:8888 and nobody was told (all profiles paper).

Every run is isolated: a temp TA_DIR with a fake .env (fake token), stub
systemctl / ss / redis-cli / celery_ctl.sh, a curl wrapper that captures the
Telegram send instead of making it, and loopback-only fake proxy and FastAPI
servers on ephemeral ports. Nothing touches the real tunnel, port 8888/8003,
Telegram, Redis or logs/.healthcheck. Time is controlled by ageing the alert
files' mtime — no sleeps.
"""
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "healthcheck.sh"
FAKE_TOKEN = "000000000:FAKE-healthcheck-token-do-not-log"
ENV_SENTINEL = "ENV-SENTINEL-must-never-be-printed"
PROXY_PW = "PROXY-PW-must-never-be-printed"


# ── loopback fakes ──────────────────────────────────────────────────────────

class FakeProxy:
    """Answers a CONNECT with `reply` ("200", "403") or stays silent; records bytes."""

    def __init__(self, reply="200"):
        self.reply, self.received = reply, b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        self.sock.settimeout(0.2)
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(3)
                try:
                    # TCP is a byte stream: read to the end of the request
                    # headers like a real proxy, not one recv() (which can
                    # return the CONNECT line without its final blank line).
                    buf = b""
                    while b"\r\n\r\n" not in buf:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        buf += chunk
                    self.received += buf
                    if self.reply == "silent":
                        time.sleep(4)
                        continue
                    reason = "Connection established" if self.reply == "200" else "Forbidden"
                    conn.sendall(f"HTTP/1.1 {self.reply} {reason}\r\n\r\n".encode())
                    time.sleep(0.2)
                except OSError:
                    pass

    def close(self):
        self._stop = True
        self.sock.close()


class FakeHTTP:
    def __init__(self, status=200, body=b'{"ok": true, "redis": true, "version": "2.0.0"}'):
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(fake.status)
                self.end_headers()
                self.wfile.write(fake.body)

            def log_message(self, *a):
                pass

        self.status, self.body = status, body
        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/health"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ── harness ─────────────────────────────────────────────────────────────────

STUBS = {
    # unit state/pid come from files the test writes
    "systemctl": '#!/usr/bin/env bash\ncase "$*" in *ActiveState*) cat "$FAKE/unit_state";; *MainPID*) cat "$FAKE/unit_pid";; esac\n',
    "ss": '#!/usr/bin/env bash\ncat "$FAKE/ss" 2>/dev/null\n',
    "redis-cli": '#!/usr/bin/env bash\ncase "$*" in *ping*) echo PONG;; *llen*) echo 0;; *beat_hb*) date +%s;; esac\n',
    # Telegram sends (curl -K -) are captured, never made; everything else must be loopback.
    "curl": ('#!/usr/bin/env bash\n'
             'for a in "$@"; do [ "$a" = -K ] && { n=$(ls "$FAKE/sent" | wc -l); '
             'printf "%s\\n" "$@" > "$FAKE/sent/$n.argv"; cat > "$FAKE/sent/$n.stdin"; exit 0; }; done\n'
             'for a in "$@"; do case "$a" in http://*|https://*) case "$a" in http://127.0.0.1:*) ;; '
             '*) echo "non-loopback curl $a" >&2; exit 99;; esac;; esac; done\n'
             'exec /usr/bin/curl "$@"\n'),
}


class Check:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "ta"
        (self.dir / "scripts").mkdir(parents=True)
        (self.dir / ".env").write_text(
            f"TELEGRAM_BOT_TOKEN={FAKE_TOKEN}\nTELEGRAM_OWNER_CHAT_ID=42\nSOME_SECRET={ENV_SENTINEL}\n")
        ctl = self.dir / "scripts" / "celery_ctl.sh"
        ctl.write_text('echo "main=1 exits=0 exit_queue=0 orphans=0"\n')
        self.fake = tmp_path / "fake"
        (self.fake / "sent").mkdir(parents=True)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.state = tmp_path / "state"
        self.web = FakeHTTP()
        self.fastapi = FakeHTTP()
        self.proxy = FakeProxy("200")
        self.unit("active", 4242, listener_pid=4242)

    def unit(self, state, pid, listener_pid=None):
        (self.fake / "unit_state").write_text(f"{state}\n")
        (self.fake / "unit_pid").write_text(f"{pid}\n")
        ss = (f'LISTEN 0 128 127.0.0.1:{self.proxy.port} 0.0.0.0:* users:(("ssh",pid={listener_pid},fd=4))\n'
              if listener_pid else "")
        (self.fake / "ss").write_text(ss)

    def run(self, proxy_url=None):
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.dir), "FAKE": str(self.fake),
            "TA_DIR": str(self.dir), "TA_STATE_DIR": str(self.state), "TA_MARKET_HOURS": "0",
            "TA_HEALTH_URL": self.web.url.replace("/health", "/"), "TA_FASTAPI_URL": self.fastapi.url,
            "TA_TUNNEL_ADDR": proxy_url or f"http://127.0.0.1:{self.proxy.port}",
            "TUNNEL_PROBE_S": "2", "XDG_RUNTIME_DIR": str(self.fake),
        }
        r = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
        return r

    def sent(self):
        out = []
        for f in sorted(self.fake.joinpath("sent").glob("*.argv"), key=lambda p: int(p.stem)):
            argv = f.read_text()
            out.append(argv.split("text=", 1)[1] if "text=" in argv else argv)
        self.clear()
        return out

    def clear(self):
        for f in self.fake.joinpath("sent").iterdir():
            f.unlink()

    def age(self, name, seconds):
        f = self.state / name
        t = time.time() - seconds
        os.utime(f, (t, t))

    def close(self):
        self.web.close()
        self.fastapi.close()
        self.proxy.close()


@pytest.fixture
def hc(tmp_path):
    c = Check(tmp_path)
    yield c
    c.close()


def _alerts(texts, word):
    return [t for t in texts if word in t]


# ── healthy baseline ────────────────────────────────────────────────────────

def test_all_healthy_sends_nothing(hc):
    r = hc.run()
    assert r.returncode == 0 and r.stdout == "" and hc.sent() == []


def test_probe_is_a_bare_connect_with_no_token_or_request(hc):
    hc.run()
    assert hc.proxy.received == b"CONNECT api.upstox.com:443 HTTP/1.1\r\nHost: api.upstox.com:443\r\n\r\n"


# ── tunnel down / refused / stale ───────────────────────────────────────────

def test_unit_inactive_alerts_on_second_consecutive_failure(hc):
    hc.unit("inactive", 0)
    assert hc.run().stdout == "" and hc.sent() == []            # first miss: debounce only
    hc.run()
    texts = hc.sent()
    assert len(_alerts(texts, "ORDER tunnel down")) == 1
    assert "upstox-proxy-tunnel is inactive" in texts[0]


def test_connection_refused_while_unit_says_running_is_unhealthy(hc):
    """The 21–22 Oct case: systemd 'active', nothing listening (SSH blocked)."""
    hc.unit("active", 4242, listener_pid=None)
    port = _closed_port()
    hc.run(f"http://127.0.0.1:{port}")
    hc.run(f"http://127.0.0.1:{port}")
    texts = hc.sent()
    assert len(texts) == 1 and "nothing listening on 127.0.0.1" in texts[0]
    assert "upstox_proxy_allow_ip.sh" in texts[0]


def test_restart_loop_reports_the_ssh_cause_not_the_unit_state(hc):
    """Live 22 Oct: ActiveState flips active <-> activating (auto-restart)."""
    hc.unit("activating", 0)
    port = _closed_port()
    hc.run(f"http://127.0.0.1:{port}")
    hc.run(f"http://127.0.0.1:{port}")
    texts = hc.sent()
    assert len(texts) == 1 and "nothing listening" in texts[0] and "upstox_proxy_allow_ip.sh" in texts[0]


def test_listener_owned_by_another_process_is_reported_stale(hc):
    hc.unit("active", 4242, listener_pid=999)
    hc.run()
    hc.run()
    texts = hc.sent()
    assert len(texts) == 1 and "held by pid(s) 999, not the tunnel unit (pid 4242)" in texts[0]


def test_listener_that_never_answers_is_reported_stale(hc):
    hc.proxy.reply = "silent"
    hc.run()
    hc.run()
    texts = hc.sent()
    assert len(texts) == 1 and "tunnel stale" in texts[0]


def test_proxy_refusing_connect_is_reported(hc):
    hc.proxy.reply = "403"
    hc.run()
    hc.run()
    texts = hc.sent()
    assert len(texts) == 1 and "HTTP 403" in texts[0]


def test_tunnel_alert_does_not_depend_on_trading_profiles(hc):
    """The script never asks the DB about paper/live: down is down."""
    hc.unit("inactive", 0)
    hc.run()
    hc.run()
    assert "paper unaffected" in hc.sent()[0]
    assert "DJANGO" not in SCRIPT.read_text().split("# 5. Upstox order tunnel", 1)[1].split("# 6.", 1)[0]


# ── FastAPI ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("setup, phrase", [
    ("refused", "not listening on port 8003"),
    ("500", "returned HTTP 500"),
    ("not_ok", "returned HTTP 200 without ok"),
])
def test_fastapi_down_alerts_after_two_runs(hc, setup, phrase):
    if setup == "refused":
        hc.fastapi.close()
        hc.fastapi.url = f"http://127.0.0.1:{_closed_port()}/health"
    elif setup == "500":
        hc.fastapi.status = 500
    else:
        hc.fastapi.body = b'{"ok": false}'
    hc.run()
    assert hc.sent() == []
    hc.run()
    texts = hc.sent()
    assert len(texts) == 1 and "FastAPI down" in texts[0] and phrase in texts[0]


# ── throttling and recovery ─────────────────────────────────────────────────

def test_tunnel_alert_is_throttled_even_when_the_reason_changes(hc):
    hc.unit("inactive", 0)
    hc.run(); hc.run()
    assert len(hc.sent()) == 1
    hc.unit("active", 4242, listener_pid=None)                  # reason changes
    hc.run(f"http://127.0.0.1:{_closed_port()}")
    hc.run(f"http://127.0.0.1:{_closed_port()}")
    assert hc.sent() == []                                      # same key: no storm
    hc.age("alert.tunnel", 1801)
    hc.run(f"http://127.0.0.1:{_closed_port()}")
    texts = hc.sent()
    assert len(texts) == 1 and "nothing listening" in texts[0]  # reminder after 30 min


def test_recovery_is_announced_once(hc):
    hc.unit("inactive", 0)
    hc.run(); hc.run()
    hc.sent()
    hc.unit("active", 4242, listener_pid=4242)
    hc.run()
    texts = hc.sent()
    assert len(texts) == 1 and "tunnel recovered" in texts[0]
    hc.run()
    assert hc.sent() == []
    assert not (hc.state / "alert.tunnel").exists() and not (hc.state / "tunnel.fail").exists()


def test_single_blip_never_alerts_or_announces_recovery(hc):
    hc.unit("inactive", 0)
    hc.run()
    hc.unit("active", 4242, listener_pid=4242)
    hc.run()
    assert hc.sent() == [] and not (hc.state / "tunnel.fail").exists()


def test_fastapi_recovery_is_announced_once(hc):
    hc.fastapi.status = 500
    hc.run(); hc.run()
    hc.sent()
    hc.fastapi.status = 200
    hc.run()
    assert [t for t in hc.sent() if "FastAPI recovered" in t]
    hc.run()
    assert hc.sent() == []


def test_tunnel_and_fastapi_are_throttled_independently(hc):
    hc.unit("inactive", 0)
    hc.fastapi.status = 500
    hc.run(); hc.run()
    texts = hc.sent()
    assert len(texts) == 2 and _alerts(texts, "tunnel") and _alerts(texts, "FastAPI")


# ── secrets ─────────────────────────────────────────────────────────────────

def test_no_secret_reaches_stdout_argv_or_message_text(hc):
    hc.unit("inactive", 0)
    url = f"http://user:{PROXY_PW}@127.0.0.1:{hc.proxy.port}"
    out = hc.run(url).stdout + hc.run(url).stdout
    files = "".join(f.read_text() for f in hc.fake.joinpath("sent").glob("*.argv"))
    stdin = "".join(f.read_text() for f in hc.fake.joinpath("sent").glob("*.stdin"))
    for secret in (FAKE_TOKEN, PROXY_PW, ENV_SENTINEL):
        assert secret not in out and secret not in files
    assert PROXY_PW not in stdin and ENV_SENTINEL not in stdin
    assert FAKE_TOKEN in stdin            # the token travels only on curl's stdin config
    assert out.count("ALERT") == 1
