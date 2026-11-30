"""Exit-check latency under AI-task saturation (C-4) — isolated load test.

Runs REAL Celery workers against a disposable Redis broker and compares two
topologies with the project's real routing (trading_assistant/celery_routing.py,
loaded by file path so no Django settings or credentials are touched):

  single  today's layout: one worker (`-B` style, default queue), routing off
  split   CELERY_DEDICATED_EXIT_QUEUE=1: main worker `-Q celery` + exits worker
          `-Q exits --prefetch-multiplier=1 -O fair` (as scripts/celery_ctl.sh)

A beat-like publisher sends `autotrade.fast_exit_check` every second with
`expires=2` (the production schedule option) while slow `mbie.realtime_ai_sweep`
stubs (sleep, like a 30 s NVIDIA timeout) keep the main pool saturated.
Measured per mode: published, executed, dropped (expired), scheduling delay.

Run ONLY inside a private network namespace with a disposable broker, e.g.:
  unshare -rnpm --fork --mount-proc bash -c 'ip link set lo up;
     redis-server --port 6390 --save "" --daemonize yes;
     venv/bin/python scripts/loadtest_exit_latency.py --broker redis://127.0.0.1:6390/0 --out res.json'
The script refuses any broker that is not 127.0.0.1:<port != 6379>.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

from celery import Celery
from celery.signals import task_revoked

HERE = Path(__file__).resolve().parent
ROUTING_FILE = HERE.parent / "trading_assistant" / "celery_routing.py"
BROKER = os.environ.get("LOADTEST_BROKER", "redis://127.0.0.1:6390/0")
AI_SLEEP = float(os.environ.get("LOADTEST_AI_SLEEP", "30"))
EXIT_WORK = float(os.environ.get("LOADTEST_EXIT_WORK", "0.05"))
RESULTS_KEY = "loadtest:exit_latency"
EXPIRED_KEY = "loadtest:exit_expired"


def _routing():
    spec = importlib.util.spec_from_file_location("celery_routing_under_test", ROUTING_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


routing = _routing()
app = Celery("loadtest_exit_latency", broker=BROKER, set_as_current=True)
app.conf.update(
    task_default_queue=routing.DEFAULT_QUEUE,
    task_routes=routing.exit_task_routes(os.environ),
    task_ignore_result=True,
    worker_hijack_root_logger=False,
    broker_connection_retry_on_startup=True,
)


def _redis():
    import redis

    return redis.Redis.from_url(BROKER)


@app.task(name="autotrade.fast_exit_check")
def fast_exit_check(published_at):
    started = time.time()
    time.sleep(EXIT_WORK)  # DB scan of open trades
    _redis().rpush(RESULTS_KEY, json.dumps({"pub": published_at, "start": started}))


@app.task(name="mbie.realtime_ai_sweep")
def realtime_ai_sweep():
    time.sleep(AI_SLEEP)


@task_revoked.connect
def _count_expired(sender=None, request=None, expired=None, **kw):
    if expired and getattr(sender, "name", "") == "autotrade.fast_exit_check":
        _redis().incr(EXPIRED_KEY)


# ── driver ───────────────────────────────────────────────────────────────────

def _assert_disposable(url):
    from urllib.parse import urlsplit

    u = urlsplit(url)
    if u.hostname not in ("127.0.0.1", "localhost") or (u.port or 6379) == 6379:
        sys.exit(f"REFUSING broker {url!r}: load test needs a disposable 127.0.0.1:<port != 6379> Redis")


def _worker(args, env, log):
    cmd = [sys.executable, "-m", "celery", "-A", "loadtest_exit_latency", "worker",
           "--loglevel=warning", "--without-mingle", "--without-gossip", *args]
    return subprocess.Popen(cmd, cwd=str(HERE), env=env, stdout=log, stderr=subprocess.STDOUT)


def run_mode(mode, duration, main_conc, ai_burst, logdir):
    r = _redis()
    r.flushdb()
    env = dict(os.environ, LOADTEST_BROKER=BROKER, PYTHONPATH=str(HERE),
               CELERY_DEDICATED_EXIT_QUEUE="1" if mode == "split" else "0")
    procs = []
    log = open(Path(logdir) / f"workers_{mode}.log", "w")
    if mode == "single":
        procs.append(_worker([f"--concurrency={main_conc}", "-n", "main@lt"], env, log))
    else:
        procs.append(_worker([f"--concurrency={main_conc}", "-Q", "celery", "-n", "main@lt"], env, log))
        procs.append(_worker(["--concurrency=3", "-Q", "exits", "-n", "exits@lt",
                              "--prefetch-multiplier=1", "-O", "fair"], env, log))
    # This process stands in for beat: it was started with the mode's
    # CELERY_DEDICATED_EXIT_QUEUE (see main), so app routing matches.
    assert os.environ.get("CELERY_DEDICATED_EXIT_QUEUE") == env["CELERY_DEDICATED_EXIT_QUEUE"]
    time.sleep(6)  # workers up
    published = 0
    t0 = time.time()
    next_ai = t0
    while time.time() - t0 < duration:
        now = time.time()
        if now >= next_ai:                      # keep the main pool saturated
            for _ in range(ai_burst):
                realtime_ai_sweep.apply_async()
            next_ai = now + AI_SLEEP / 2
        fast_exit_check.apply_async(args=[now], expires=2)
        published += 1
        time.sleep(max(0.0, 1.0 - (time.time() - now)))
    # Let prefetched checks run or expire (a busy pool frees up after one AI
    # task); anything still unacknowledged after this was starved.
    time.sleep(AI_SLEEP + 5)
    rows = [json.loads(x) for x in r.lrange(RESULTS_KEY, 0, -1)]
    expired = int(r.get(EXPIRED_KEY) or 0)
    for p in procs:
        p.terminate()
    for p in procs:
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
    log.close()
    delays = sorted(x["start"] - x["pub"] for x in rows)
    q = (lambda f: round(delays[min(len(delays) - 1, int(f * len(delays)))], 3)) if delays else (lambda f: None)
    return {
        "mode": mode, "duration_s": duration, "main_concurrency": main_conc,
        "ai_burst": ai_burst, "ai_task_sleep_s": AI_SLEEP,
        "published": published, "executed": len(rows), "expired_dropped": expired,
        "unaccounted": published - len(rows) - expired,
        "delay_p50_s": q(0.5), "delay_p95_s": q(0.95), "delay_p99_s": q(0.99),
        "delay_max_s": round(max(delays), 3) if delays else None,
        "delay_mean_s": round(statistics.mean(delays), 3) if delays else None,
        "over_2s": sum(1 for d in delays if d > 2.0),
    }


def main():
    global BROKER
    ap = argparse.ArgumentParser()
    ap.add_argument("--broker", default=os.environ.get("LOADTEST_BROKER", "redis://127.0.0.1:6390/0"))
    ap.add_argument("--duration", type=int, default=90)
    ap.add_argument("--main-concurrency", type=int, default=4)
    ap.add_argument("--ai-burst", type=int, default=12)
    ap.add_argument("--modes", default="single,split")
    ap.add_argument("--out", required=True)
    ap.add_argument("--child", help=argparse.SUPPRESS)
    a = ap.parse_args()
    _assert_disposable(a.broker)
    BROKER = a.broker
    app.conf.broker_url = a.broker
    if a.child:   # one mode, publisher routing fixed at import from the env
        res = run_mode(a.child, a.duration, a.main_concurrency, a.ai_burst, Path(a.out).parent)
        Path(a.out).write_text(json.dumps(res))
        return
    results = []
    for m in a.modes.split(","):
        part = Path(a.out).with_suffix(f".{m}.json")
        env = dict(os.environ, LOADTEST_BROKER=a.broker,
                   CELERY_DEDICATED_EXIT_QUEUE="1" if m == "split" else "0")
        subprocess.run([sys.executable, __file__, "--child", m, "--broker", a.broker,
                        "--duration", str(a.duration), "--main-concurrency", str(a.main_concurrency),
                        "--ai-burst", str(a.ai_burst), "--out", str(part)], env=env, check=True)
        results.append(json.loads(part.read_text()))
    Path(a.out).write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
