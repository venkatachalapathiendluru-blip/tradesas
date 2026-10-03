"""
Price-action SHADOW test: scan → record → resolve → report inputs.

The module must stay inert (no signals, no orders, no DB writes), record each
setup once, score it with exactly the backtest's rules, and never raise.
"""
import datetime as dt
from types import SimpleNamespace

import pytest

from marketdata import price_action_shadow as sh
from marketdata.price_action_engine import Bar
from tests.test_price_action_engine import _pullback_scenario, IST as FIXED_IST


@pytest.fixture(autouse=True)
def _shadow_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "SHADOW_DIR", tmp_path)
    return tmp_path


def _rows_from_5m(bars5):
    """Explode 5-minute bars into 1-minute Upstox-style rows that aggregate back
    to exactly the same OHLC."""
    rows = []
    for b in bars5:
        t = b.t
        seq = [(b.o, b.o, b.o, b.o), (b.o, b.h, b.o, b.o), (b.o, b.o, b.l, b.o),
               (b.o, b.o, b.o, b.c), (b.c, b.c, b.c, b.c)]
        for k, (o, h, l, c) in enumerate(seq):
            rows.append([(t + dt.timedelta(minutes=k)).isoformat(), o, h, l, c, 0])
    return rows


def _daily_rows(last_day=dt.date(2026, 9, 1), n=30, start=22900.0, step=-20.0):
    rows = []
    for k in range(n):
        d = last_day - dt.timedelta(days=n - 1 - k)
        c = start + step * k
        rows.append([f"{d}T00:00:00+05:30", c + 10, c + 30, c - 30, c, 0])
    return rows


def _scenario(now_offset_s=10):
    bars, _ = _pullback_scenario()
    pin = bars[-1]
    now = (pin.t + dt.timedelta(minutes=5, seconds=now_offset_s)).astimezone(sh.IST)
    return bars, pin, now


# ── pure helpers ─────────────────────────────────────────────────────────────

def test_strict_ok_needs_decisive_daily_agreeing_structure_and_time():
    t = dt.datetime(2026, 9, 2, 11, 0, tzinfo=FIXED_IST)
    assert sh._strict_ok("DOWN", "DOWN", t)
    assert not sh._strict_ok("DOWN", "MIXED", t)
    assert not sh._strict_ok("FLAT", "FLAT", t)
    assert not sh._strict_ok("DOWN", "DOWN", t.replace(hour=14, minute=0))      # after 13:30


@pytest.mark.parametrize("direction,daily,s15,expected", [
    ("PE", "DOWN", "DOWN", "WITH_STRICT"), ("PE", "DOWN", "MIXED", "WITH"),
    ("PE", "DOWN", "UP", "AGAINST"), ("PE", "UP", "DOWN", "AGAINST"),
    ("CE", "UP", "UP", "WITH_STRICT"), ("CE", "DOWN", "DOWN", "AGAINST"),
    ("CE", "FLAT", "MIXED", "NO_TREND"),
])
def test_classify_alignment(direction, daily, s15, expected):
    assert sh.classify_alignment(direction, daily, s15) == expected


def test_new_records_dedupe_and_cooldown():
    def rec(minute, setup="PULLBACK"):
        return {"index": "NIFTY", "setup": setup, "direction": "PE",
                "bar_time": dt.datetime(2026, 9, 2, 11, minute, tzinfo=FIXED_IST).isoformat()}

    existing = [rec(0)]
    got = sh._new_records([rec(0), rec(15), rec(35), rec(40), rec(0, "SWEEP")], existing)
    # same bar → dup; 11:15 inside the 30-min cool-down; 11:35 ok; 11:40 inside cool-down of 11:35;
    # a different setup is independent
    assert [(r["setup"], r["bar_time"][11:16]) for r in got] == [("SWEEP", "11:00"), ("PULLBACK", "11:35")]


# ── scanning ─────────────────────────────────────────────────────────────────

def test_scan_records_a_pullback_short_with_context_flags():
    bars, pin, now = _scenario()
    recs = sh.scan_index("NIFTY", now, _rows_from_5m(bars), _daily_rows())
    pb = [r for r in recs if r["setup"] == "PULLBACK" and r["direction"] == "PE"]
    assert pb, "the bearish pin bar at the EMA20 in a downtrend should be recorded"
    r = pb[0]
    assert r["bar_time"] == pin.t.isoformat() and r["daily"] == "DOWN"
    assert r["stop"] > r["entry"] > r["t1"] > r["t2"]
    assert r["strict_ok"] is True


def test_scan_ignores_a_candle_that_has_not_closed_yet():
    bars, pin, now = _scenario()
    early = pin.t + dt.timedelta(minutes=2)                       # bar still forming
    recs = sh.scan_index("NIFTY", early.astimezone(sh.IST), _rows_from_5m(bars), _daily_rows())
    assert all(r["bar_time"] != pin.t.isoformat() for r in recs)


def test_scan_needs_a_settled_daily_ema():
    bars, pin, now = _scenario()
    assert sh.scan_index("NIFTY", now, _rows_from_5m(bars), _daily_rows(n=10)) == []


def test_run_scan_records_once_and_never_raises(monkeypatch):
    bars, pin, now = _scenario()
    monkeypatch.setattr(sh, "_fetch_inputs", lambda idx, day: (_rows_from_5m(bars), _daily_rows()))
    first = sh.run_scan(now, indices=("NIFTY",))
    assert first > 0 and len(sh.read_jsonl(sh.SIGNALS_FILE)) == first
    assert sh.run_scan(now, indices=("NIFTY",)) == 0              # same candles → nothing new
    monkeypatch.setattr(sh, "_fetch_inputs", lambda idx, day: (_ for _ in ()).throw(RuntimeError("boom")))
    assert sh.run_scan(now + dt.timedelta(minutes=5), indices=("NIFTY",)) == 0   # failure swallowed


def test_shadow_never_touches_signals_or_orders(monkeypatch, db):
    from accounts.models import TradeSignal
    from autotrade.models import AutoTrade

    bars, pin, now = _scenario()
    monkeypatch.setattr(sh, "_fetch_inputs", lambda idx, day: (_rows_from_5m(bars), _daily_rows()))
    assert sh.run_scan(now, indices=("NIFTY",)) > 0
    assert TradeSignal.objects.count() == 0 and AutoTrade.objects.count() == 0


# ── resolution ───────────────────────────────────────────────────────────────

def _short_record(bar_time):
    return {"index": "NIFTY", "setup": "PULLBACK", "direction": "PE", "bar_time": bar_time.isoformat(),
            "date": str(bar_time.date()), "entry": 100.0, "stop": 110.0, "t1": 90.0, "t2": 80.0,
            "risk": 10.0, "atr": 8.0, "strict_ok": True}


def test_resolve_record_uses_next_open_and_backtest_rules():
    t = dt.datetime(2026, 9, 2, 11, 0, tzinfo=FIXED_IST)
    end = t + dt.timedelta(minutes=5)
    m1 = [Bar(end, 100, 100.5, 99, 99), Bar(end + dt.timedelta(minutes=1), 99, 99.2, 89, 90),
          Bar(end + dt.timedelta(minutes=2), 90, 90, 79, 80)]
    r = sh.resolve_record(_short_record(t), m1)
    assert (r["out"], r["Rs"], r["entry_fill"]) == ("T2", 1.5, 100.0)
    assert sh.resolve_record(_short_record(t), [])["out"] == "NO_DATA"
    gapped = [Bar(end, 112, 113, 111, 112)]                       # opened beyond the stop
    assert sh.resolve_record(_short_record(t), gapped)["out"] == "SKIPPED_GAP"


def test_resolve_pending_is_idempotent_and_feeds_the_report(monkeypatch):
    t = dt.datetime(2026, 9, 2, 11, 0, tzinfo=FIXED_IST)
    end = t + dt.timedelta(minutes=5)
    sh.append_jsonl(sh.SIGNALS_FILE, [_short_record(t)])
    day = [Bar(end, 100, 100.5, 99, 99), Bar(end + dt.timedelta(minutes=1), 99, 99.2, 79, 80)]
    monkeypatch.setattr(sh, "_day_bars", lambda idx, d, today: day)

    # session still running → not resolved yet
    assert sh.resolve_pending(dt.datetime(2026, 9, 2, 12, 0, tzinfo=sh.IST)) == 0
    # after the close → resolved once
    after = dt.datetime(2026, 9, 2, 15, 50, tzinfo=sh.IST)
    assert sh.resolve_pending(after) == 1
    assert sh.resolve_pending(after) == 0
    rows = sh.load_forward()
    assert len(rows) == 1 and rows[0]["out"] == "T2" and rows[0]["idx"] == "NIFTY" and rows[0]["strict_ok"]


def test_unresolvable_records_are_retried_not_lost(monkeypatch):
    t = dt.datetime(2026, 9, 2, 11, 0, tzinfo=FIXED_IST)
    sh.append_jsonl(sh.SIGNALS_FILE, [_short_record(t)])
    monkeypatch.setattr(sh, "_day_bars", lambda idx, d, today: [])        # data not available yet
    after = dt.datetime(2026, 9, 2, 15, 50, tzinfo=sh.IST)
    assert sh.resolve_pending(after) == 0 and sh.read_jsonl(sh.RESOLVED_FILE) == []


def test_torn_last_line_does_not_break_reading(tmp_path):
    (tmp_path / sh.SIGNALS_FILE).write_text('{"index": "NIFTY"}\n{"index": "SENS')
    assert sh.read_jsonl(sh.SIGNALS_FILE) == [{"index": "NIFTY"}]


# ── alignment of the platform's own signals ──────────────────────────────────

def _downtrend_minutes(days=40):
    out, i = [], 0
    for d in range(days):
        day = dt.date(2026, 8, 3) + dt.timedelta(days=d)
        if day.weekday() >= 5:
            continue
        for m in range(375):
            t = dt.datetime.combine(day, dt.time(9, 15), tzinfo=FIXED_IST) + dt.timedelta(minutes=m)
            p = 23000 - 0.4 * i
            out.append(Bar(t, p, p + 1, p - 1, p))
            i += 1
    return out


def test_alignment_rows_label_signals_by_trend_context():
    m1 = _downtrend_minutes()
    last_day = m1[-1].t.date()
    fired = dt.datetime.combine(last_day, dt.time(11, 0), tzinfo=FIXED_IST)

    def sig(direction, outcome):
        return SimpleNamespace(index="NIFTY", generated_at=fired, direction=direction,
                               strategy_source="TREND", outcome=outcome, pnl_pct=10.0)

    rows = sh.alignment_rows([sig("PE", "WIN_T1"), sig("CE", "LOSS")], {"NIFTY": m1})
    ctx = {r["direction"]: r["context"] for r in rows}
    assert ctx["PE"] in ("WITH", "WITH_STRICT")                    # shorting a clean downtrend
    assert ctx["CE"] == "AGAINST"                                  # buying it


def test_schedule_registers_the_shadow_jobs():
    from django.conf import settings

    sched = settings.CELERY_BEAT_SCHEDULE
    assert sched["price-action-shadow-scan"]["task"] == "marketdata.price_action_shadow_scan"
    assert sched["price-action-shadow-resolve"]["task"] == "marketdata.price_action_shadow_resolve"


# ── read-only war-room card ──────────────────────────────────────────────────

def test_summary_is_read_only_and_scoped_to_the_index(db):
    from accounts.models import TradeSignal
    from autotrade.models import AutoTrade

    t = dt.datetime(2026, 9, 2, 11, 0, tzinfo=FIXED_IST)
    other = {**_short_record(t), "index": "SENSEX"}
    sh.append_jsonl(sh.SIGNALS_FILE, [_short_record(t), other])
    s = sh.summary("nifty")
    assert s["index"] == "NIFTY" and s["recorded"] == 1 and s["recent"][0]["outcome"] == "OPEN"
    assert TradeSignal.objects.count() == 0 and AutoTrade.objects.count() == 0


def test_shadow_api_requires_login_and_validates_index(client, django_user_model, db):
    assert client.get("/marketdata/api/price-action-shadow/").status_code in (302, 401, 403)
    u = django_user_model.objects.create_user("pa_u", password="x")
    client.force_login(u)
    assert client.get("/marketdata/api/price-action-shadow/?index=EVIL").status_code == 400
    r = client.get("/marketdata/api/price-action-shadow/?index=NIFTY")
    assert r.status_code == 200 and r.json()["ok"] is True
