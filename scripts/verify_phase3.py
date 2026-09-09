"""Run verification with disposable Redis and no Django startup feed side effects.

Usage: .venv/bin/python scripts/verify_phase3.py [pytest paths...]
Without paths, runs full pytest, Django checks/tests and the frontend build.
"""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import redis


def main():
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="tradeassist-phase3-") as directory:
        server = subprocess.Popen([
            "redis-server", "--bind", "127.0.0.1", "--port", str(port),
            "--save", "", "--appendonly", "no", "--dir", directory,
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            client = redis.Redis(host="127.0.0.1", port=port)
            for _ in range(50):
                if server.poll() is not None:
                    raise RuntimeError("Temporary Redis failed to start")
                try:
                    if client.ping():
                        break
                except redis.ConnectionError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Temporary Redis did not become ready")
            env = {**os.environ, "REDIS_URL": f"redis://127.0.0.1:{port}/2",
                   "CELERY_BROKER_URL": "memory://", "CELERY_RESULT_BACKEND": "cache+memory://",
                   "FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS": "1"}
            paths = sys.argv[1:]
            commands = [[sys.executable, "-m", "pytest", *(paths or ["tests/"]), "-q"]]
            if not paths:
                commands += [[sys.executable, "manage.py", "check"],
                             [sys.executable, "manage.py", "test", "autotrade.tests", "--noinput"],
                             ["npm", "--prefix", "frontend", "run", "build"]]
            codes = []
            for command in commands:
                print("VERIFY:", " ".join(command), flush=True)
                codes.append(subprocess.run(command, cwd=root, env=env).returncode)
            return int(any(codes))
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    sys.exit(main())
