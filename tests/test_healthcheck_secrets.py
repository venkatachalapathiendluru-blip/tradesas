"""deploy/healthcheck.sh must not put the Telegram bot token on curl's argv
(argv is readable by every local user via `ps`). 21 Oct 2026: it did."""
import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "healthcheck.sh"
FAKE = "000000000:FAKE-test-token-not-a-real-bot-token"


def _curl_commands(text):
    """Each curl invocation with its backslash-continued lines joined."""
    joined = re.sub(r"\\\n", " ", text)
    return [ln for ln in joined.splitlines() if re.search(r"(^|[|;&(]\s*|\s)curl\s", ln)]


def test_no_curl_argument_carries_the_token():
    cmds = _curl_commands(SCRIPT.read_text())
    assert cmds, "expected at least one curl call"
    for cmd in cmds:
        curl_part = cmd[cmd.index("curl"):]
        assert "TOKEN" not in curl_part, cmd
        assert "api.telegram.org" not in curl_part, cmd


def test_send_line_keeps_token_out_of_argv(tmp_path):
    lines = SCRIPT.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.lstrip().startswith("printf 'url = "))
    end = start
    while lines[end].rstrip().endswith("\\") or lines[end + 1].startswith("${msg}"):
        end += 1
    (tmp_path / "send.sh").write_text("\n".join(lines[start:end + 1]) + "\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    stub = bindir / "curl"
    stub.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$OUT/argv"; cat > "$OUT/stdin"\n')
    stub.chmod(0o755)
    env = {"PATH": f"{bindir}:/usr/bin:/bin", "OUT": str(tmp_path),
           "TOKEN": FAKE, "CHAT": "42", "ts": "t", "msg": "m"}
    subprocess.run(["bash", str(tmp_path / "send.sh")], env=env, check=True, timeout=10)
    argv = (tmp_path / "argv").read_text()
    stdin = (tmp_path / "stdin").read_text()
    assert FAKE not in argv and "chat_id" not in argv
    assert "-K" in argv.split()
    assert f'url = "https://api.telegram.org/bot{FAKE}/sendMessage"' in stdin
    assert 'data-urlencode = "chat_id=42"' in stdin
