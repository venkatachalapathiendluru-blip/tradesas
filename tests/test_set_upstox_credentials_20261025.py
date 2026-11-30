"""deploy/vm/set_upstox_credentials.sh (25 Oct 2026) — run against a temp env file only."""
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "vm" / "set_upstox_credentials.sh"
KEY = "fake-key-AbCd1234"
SECRET = "fake-secret-ZyXw9876"
ORIGINAL = (
    "SITE_DOMAIN=trade.example.test\n"
    "SECRET_KEY=keep-me-exactly\n"
    "UPSTOX_API_KEY=\n"
    "UPSTOX_API_SECRET=\n"
    "UPSTOX_ORDER_PROXY=\n"
    "# comment stays\n"
    "PRODUCTION_LIKE=true\n"
)


def _run(tmp_path, answers, env_text=ORIGINAL):
    env_file = tmp_path / ".env.prod"
    env_file.write_text(env_text)
    env_file.chmod(0o600)
    r = subprocess.run(
        ["bash", str(SCRIPT)], input=answers, capture_output=True, text=True, timeout=20,
        env={"PATH": "/usr/bin:/bin", "TA_ENV_FILE": str(env_file), "TA_ASSUME_YES": "1",
             "TA_REDIRECT_URI": "https://trade.example.test/marketdata/upstox/callback/"})
    return r, env_file


def test_sets_three_keys_keeps_every_other_line_and_backs_up(tmp_path):
    r, env_file = _run(tmp_path, f"{KEY}\n{KEY}\n{SECRET}\n{SECRET}\n")
    assert r.returncode == 0, r.stdout + r.stderr
    lines = env_file.read_text().splitlines()
    assert f"UPSTOX_API_KEY={KEY}" in lines and f"UPSTOX_API_SECRET={SECRET}" in lines
    assert "UPSTOX_REDIRECT_URI=https://trade.example.test/marketdata/upstox/callback/" in lines
    others = [l for l in ORIGINAL.splitlines() if not l.startswith(("UPSTOX_API_KEY=", "UPSTOX_API_SECRET="))]
    assert [l for l in lines if not l.startswith(("UPSTOX_API_KEY=", "UPSTOX_API_SECRET=", "UPSTOX_REDIRECT_URI="))] == others
    assert oct(env_file.stat().st_mode & 0o777) == "0o600"
    baks = list(tmp_path.glob(".env.prod.bak-preupstox-*"))
    assert len(baks) == 1 and baks[0].read_text() == ORIGINAL and oct(baks[0].stat().st_mode & 0o777) == "0o600"


def test_values_never_appear_in_output(tmp_path):
    r, _ = _run(tmp_path, f"{KEY}\n{KEY}\n{SECRET}\n{SECRET}\n")
    out = r.stdout + r.stderr
    assert KEY not in out and SECRET not in out
    assert f"UPSTOX_API_KEY: set ({len(KEY)} chars)" in out


def test_mismatched_entry_is_asked_again(tmp_path):
    r, env_file = _run(tmp_path, f"{KEY}\nwrong-entry-123\n{KEY}\n{KEY}\n{SECRET}\n{SECRET}\n")
    assert r.returncode == 0 and "entries differ" in r.stderr
    assert f"UPSTOX_API_KEY={KEY}" in env_file.read_text()


@pytest.mark.parametrize("bad", ["short", "has space here", "quote'inside1", "dollar$sign12", "equals=sign12"])
def test_malformed_value_is_rejected(tmp_path, bad):
    r, env_file = _run(tmp_path, f"{bad}\n{bad}\n{KEY}\n{KEY}\n{SECRET}\n{SECRET}\n")
    assert r.returncode == 0 and "rejected" in r.stderr
    assert bad not in env_file.read_text()


def test_identical_key_and_secret_refused_and_nothing_written(tmp_path):
    r, env_file = _run(tmp_path, f"{KEY}\n{KEY}\n{KEY}\n{KEY}\n")
    assert r.returncode == 1 and env_file.read_text() == ORIGINAL
    assert not list(tmp_path.glob(".env.prod.bak-*"))


def test_existing_values_are_replaced_not_duplicated(tmp_path):
    text = ORIGINAL.replace("UPSTOX_API_KEY=\n", "UPSTOX_API_KEY=old-key-11111\n") + "UPSTOX_REDIRECT_URI=http://127.0.0.1:8002/x/\n"
    r, env_file = _run(tmp_path, f"{KEY}\n{KEY}\n{SECRET}\n{SECRET}\n", env_text=text)
    body = env_file.read_text()
    assert r.returncode == 0 and body.count("UPSTOX_API_KEY=") == 1 and body.count("UPSTOX_REDIRECT_URI=") == 1
    assert "old-key" not in body and "127.0.0.1" not in body


def test_script_never_restarts_or_calls_upstox():
    text = SCRIPT.read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    for word in ("docker", "curl", "systemctl", "api.upstox.com", "UPSTOX_ORDER_PROXY=", "UPSTOX_ORDER_EGRESS_IP="):
        assert word not in code
