"""Opening Candle Intelligence (marketdata/opening_candles.py + filter=30d page).

Synthetic 1-minute sessions and injected fetchers — no broker or network.
"""

import csv
import datetime as dt
import io

import pytest

from marketdata import opening_candles as oc

IST = oc.IST
MON = dt.date(2026, 9, 7)  # a Monday


class FakeCache(dict):
    def get(self, k, default=None):
        return super().get(k, default)

    def set(self, k, v, ttl=None):
        self[k] = v


def ts(day, h, m):
    return IST.localize(dt.datetime.combine(day, dt.time(h, m)))


def row(day, h, m, o, hi, lo, c):
    return [ts(day, h, m).isoformat(), o, hi, lo, c, 0, 0]


def flat_session(day, price=100.0, skip=()):
    """375 one-minute bars, all O=H=L=C=price, minus any (h, m) in ``skip``."""
    out = []
    t = ts(day, 9, 15)
    for _ in range(oc.BARS_PER_SESSION):
        if (t.hour, t.minute) not in skip:
            out.append([t.isoformat(), price, price, price, price, 0, 0])
        t += dt.timedelta(minutes=1)
    return out


def with_bars(rows, overrides):
    """Replace bars by (h, m) → (o, h, l, c)."""
    by = {r[0]: r for r in rows}
    day = dt.datetime.fromisoformat(rows[0][0]).date()
    for (h, m), (o, hi, lo, c) in overrides.items():
        by[ts(day, h, m).isoformat()] = row(day, h, m, o, hi, lo, c)
    return sorted(by.values())


def bars_of(rows):
    return next(iter(oc.bars_by_session(rows).values()))


def weekdays(start, n):
    d, out = start, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


# ── 1/2/3/5. selection, timezone, colour, aggregation ──────────────────────

def test_first_candle_selection_for_all_timeframes():
    rows = with_bars(flat_session(MON), {
        (9, 15): (100, 103, 99, 102),
        (9, 16): (102, 104, 101, 103),
        (9, 17): (103, 106, 102, 105),
        (9, 19): (105, 107, 100, 101),
        (9, 29): (101, 101, 95, 96),
        (9, 30): (96, 200, 50, 150),   # outside every opening window
    })
    bars = bars_of(rows)
    one = oc.build_opening_candle(MON, bars, "1M", 1)
    three = oc.build_opening_candle(MON, bars, "3M", 3)
    five = oc.build_opening_candle(MON, bars, "5M", 5)
    fifteen = oc.build_opening_candle(MON, bars, "15M", 15)
    assert (one["o"], one["h"], one["l"], one["c"]) == (100, 103, 99, 102)
    assert (three["o"], three["h"], three["l"], three["c"]) == (100, 106, 99, 105)
    assert (five["h"], five["c"]) == (107, 101)
    assert (fifteen["h"], fifteen["l"], fifteen["c"]) == (107, 95, 96)
    assert fifteen["start"] == ts(MON, 9, 15) and fifteen["end"] == ts(MON, 9, 30)
    assert one["end"] == ts(MON, 9, 16)


def test_utc_timestamps_are_converted_to_ist():
    utc = dt.datetime(2026, 9, 7, 3, 45, tzinfo=dt.timezone.utc)  # = 09:15 IST
    got = oc.bars_by_session([[utc.isoformat(), 1, 2, 0.5, 1.5]])
    (bar,) = got[MON]
    assert bar.t == ts(MON, 9, 15)


def test_bars_outside_session_are_dropped():
    got = oc.bars_by_session([row(MON, 9, 14, 1, 1, 1, 1), row(MON, 15, 30, 1, 1, 1, 1), row(MON, 9, 15, 1, 1, 1, 1)])
    assert [b.t.time() for b in got[MON]] == [dt.time(9, 15)]


@pytest.mark.parametrize("o,c,color", [(100, 101, "GREEN"), (101, 100, "RED"), (100, 100, "DOJI")])
def test_color_classification(o, c, color):
    rows = with_bars(flat_session(MON), {(9, 15): (o, max(o, c) + 1, min(o, c) - 1, c)})
    rec = oc.build_opening_candle(MON, bars_of(rows), "1M", 1)
    assert rec["color"] == color
    assert rec["range"] == (max(o, c) + 1) - (min(o, c) - 1)
    assert rec["upper_wick"] == 1 and rec["lower_wick"] == 1


# ── 4. OHLC integrity ───────────────────────────────────────────────────────

@pytest.mark.parametrize("o,h,l,c,ok", [
    (100, 101, 99, 100.5, True),
    (100, 99, 98, 100, False),     # high below open
    (100, 101, 100.5, 100, False), # low above open
    (100, 99, 101, 100, False),    # high < low
    (float("nan"), 1, 1, 1, False),
])
def test_ohlc_integrity(o, h, l, c, ok):
    assert oc.ohlc_valid(o, h, l, c) is ok


def test_invalid_component_marks_candle_invalid():
    rows = with_bars(flat_session(MON), {(9, 16): (100, 99, 98, 100)})
    rec = oc.build_opening_candle(MON, bars_of(rows), "3M", 3)
    assert rec["status"] == oc.INVALID and "09:16" in rec["reason"]
    assert rec["o"] is None


# ── 6. missing components / incomplete intervals ───────────────────────────

def test_missing_component_minute_is_incomplete_never_aggregated():
    rows = flat_session(MON, skip={(9, 22)})
    bars = bars_of(rows)
    assert oc.build_opening_candle(MON, bars, "5M", 5)["status"] == oc.VALID
    rec = oc.build_opening_candle(MON, bars, "15M", 15)
    assert rec["status"] == oc.INCOMPLETE and "09:22" in rec["reason"]
    assert rec["h"] is None and rec["c"] is None


def test_no_bars_is_missing():
    rec = oc.build_opening_candle(MON, [], "1M", 1)
    assert rec["status"] == oc.MISSING and rec["o"] is None


# ── 14. before each candle completes ───────────────────────────────────────

@pytest.mark.parametrize("hh,mm,done", [
    (9, 15, set()), (9, 16, {"1M"}), (9, 17, {"1M"}), (9, 18, {"1M", "3M"}),
    (9, 20, {"1M", "3M", "5M"}), (9, 29, {"1M", "3M", "5M"}), (9, 30, {"1M", "3M", "5M", "15M"}),
])
def test_candles_pending_until_their_interval_ends(hh, mm, done):
    now = ts(MON, hh, mm)
    bars = [b for b in bars_of(flat_session(MON)) if b.t + dt.timedelta(minutes=1) <= now]
    snap = oc.current_snapshot(MON, bars, now, live=True)
    got = {c["tf"] for c in snap["cards"] if c["status"] == oc.VALID}
    assert got == done
    for c in snap["cards"]:
        if c["tf"] not in done:
            assert c["status"] == oc.PENDING and c["position"] is None and c["break_so_far"] is None


# ── 7. holidays / weekends / missing sessions ──────────────────────────────

def test_latest_sessions_skip_weekends_and_holidays():
    holiday = dt.date(2026, 9, 9)
    now = ts(dt.date(2026, 9, 14), 16, 0)  # Monday after the close
    days = oc.latest_sessions(now, 5, is_trading_day=lambda d: d.weekday() < 5 and d != holiday)
    assert days == [dt.date(2026, 9, 14), dt.date(2026, 9, 11), dt.date(2026, 9, 10),
                    dt.date(2026, 9, 8), dt.date(2026, 9, 7)]


def test_today_excluded_until_the_close():
    now = ts(dt.date(2026, 9, 14), 11, 0)
    assert oc.latest_sessions(now, 1, is_trading_day=lambda d: d.weekday() < 5) == [dt.date(2026, 9, 11)]


def _report(days, rows_by_day, now=None, intraday=None, **kw):
    now = now or ts(days[-1] + dt.timedelta(days=3), 8, 0)  # well after the last session, pre-open

    def fetch_range(index, start, end):
        out = []
        for d, r in rows_by_day.items():
            if start <= d <= end:
                out += r
        return out

    return oc.build_report(
        "NIFTY", now=now, n_sessions=len(days), fetch_range=fetch_range,
        fetch_intraday=intraday or (lambda index: []), cache=FakeCache(),
        is_trading_day=lambda d: d in set(days), **kw,
    )


def test_session_without_provider_data_is_reported_missing():
    days = weekdays(MON, 3)
    rep = _report(days, {days[0]: flat_session(days[0]), days[2]: flat_session(days[2])})
    miss = [r for r in rep["records"] if r["date"] == days[1]]
    assert len(miss) == 4 and all(r["status"] == oc.MISSING for r in miss)
    assert all("no 1-minute candles" in r["reason"] for r in miss)
    assert rep["summary"]["missing"] == 4 and rep["summary"]["complete_sessions"] == 2


def test_provider_error_is_visible_not_fabricated():
    days = weekdays(MON, 2)

    def boom(index, start, end):
        raise RuntimeError("No Upstox token")

    rep = oc.build_report("NIFTY", now=ts(days[-1] + dt.timedelta(days=3), 8, 0), n_sessions=2,
                          fetch_range=boom, fetch_intraday=lambda i: [], cache=FakeCache(),
                          is_trading_day=lambda d: d.weekday() < 5)
    assert rep["summary"]["valid"] == 0
    assert all(r["status"] == oc.MISSING and "No Upstox token" in r["reason"] for r in rep["records"])
    assert all(r["o"] is None for r in rep["records"])


# ── 8/9. cardinality ───────────────────────────────────────────────────────

def test_exactly_four_records_per_session_and_120_for_30_sessions():
    days = weekdays(MON, 30)
    rep = _report(days, {d: flat_session(d) for d in days})
    assert len(rep["records"]) == 120 and rep["summary"]["expected"] == 120
    assert rep["summary"]["valid"] == 120 and rep["summary"]["complete_sessions"] == 30
    keys = {(r["date"], r["tf"]) for r in rep["records"]}
    assert len(keys) == 120
    for d in days:
        assert sorted(r["tf"] for r in rep["records"] if r["date"] == d) == sorted(["1M", "3M", "5M", "15M"])


# ── 10/11/12. breakout & outcome ───────────────────────────────────────────

def _session_with(overrides, base=100.0):
    return bars_of(with_bars(flat_session(MON, base), overrides))


def test_first_break_up_then_hold():
    ov = {(9, 15): (100, 101, 99, 100.5)}
    rows = flat_session(MON, 100)
    rows = with_bars(rows, ov)
    # from 09:40 onwards the index sits at 103 (above the 101 high)
    rows = [r if r[0] < ts(MON, 9, 40).isoformat() else [r[0], 103, 103, 103, 103, 0, 0] for r in rows]
    bars = bars_of(rows)
    rec = oc.build_opening_candle(MON, bars, "1M", 1)
    out = oc.analyze_outcome(rec, bars)
    assert out["first_break"] == "UP" and out["first_break_time"] == ts(MON, 9, 40)
    assert out["broken"] == "UP"
    assert out["close_break"] == "UP" and out["quality"] == "CONTINUATION"
    assert out["session_dir"] == "BULLISH" and out["session_move"] == 2.5
    assert out["mfe"] == 2.5 and out["mae"] == 0.5  # GREEN: up favourable


def test_no_lookahead_into_the_opening_candle_itself():
    # the 1M bar's own high must not count as a break of its own range
    ov = {(9, 15): (100, 101, 99, 100)}
    bars = _session_with(ov)
    rec = oc.build_opening_candle(MON, bars, "1M", 1)
    out = oc.analyze_outcome(rec, bars)
    assert out["first_break"] is None and out["quality"] == "NO_BREAKOUT" and out["broken"] == "NEITHER"


def test_ambiguous_same_bar_break_is_indeterminate_and_excluded():
    ov = {(9, 15): (100, 101, 99, 100), (9, 20): (100, 102, 98, 100)}
    bars = _session_with(ov)
    rec = oc.build_opening_candle(MON, bars, "1M", 1)
    out = oc.analyze_outcome(rec, bars)
    assert out["first_break"] == "AMBIGUOUS" and out["broken"] == "BOTH"
    stats = oc.timeframe_stats([dict(rec, **out)])
    s1 = next(s for s in stats if s["tf"] == "1M")
    assert s1["fb_n"] == 0 and s1["ambiguous"] == 1 and s1["up_first_pct"] is None


def test_false_breakout_close_back_inside_within_window():
    ov = {(9, 15): (100, 101, 99, 100),
          (9, 30): (100, 102, 100, 101.5),   # closes above → confirmed (1M)
          (9, 40): (101.5, 101.5, 100, 100.2)}  # closes back inside 10 min later
    bars = bars_of(with_bars(flat_session(MON), ov))
    rec = oc.build_opening_candle(MON, bars, "1M", 1)
    out = oc.analyze_outcome(rec, bars)
    # the 09:31 bar (flat 100) already closes back inside → false within the window
    assert out["close_break"] == "UP" and out["quality"] == "FALSE_BREAKOUT"


def test_touch_without_close_is_touch_only():
    ov = {(9, 15): (100, 101, 99, 100), (9, 30): (100, 102, 100, 100.5)}
    bars = _session_with(ov)
    rec = oc.build_opening_candle(MON, bars, "1M", 1)
    out = oc.analyze_outcome(rec, bars)
    assert out["first_break"] == "UP" and out["close_break"] is None and out["quality"] == "TOUCH_ONLY"


def test_quality_uses_same_timeframe_closes():
    # 15M range 99–101. A 1-minute close above (09:35) that is back inside by
    # the end of its 15-minute candle (09:30–09:45) is NOT a confirmed 15M break.
    ov = {(9, 15): (100, 101, 99, 100), (9, 35): (100, 102, 100, 101.8)}
    bars = _session_with(ov)
    rec = oc.build_opening_candle(MON, bars, "15M", 15)
    out = oc.analyze_outcome(rec, bars)
    assert out["first_break"] == "UP" and out["quality"] == "TOUCH_ONLY"


def test_outcome_not_judged_on_incomplete_session():
    bars = bars_of(flat_session(MON, skip={(13, 0)}))
    rec = oc.build_opening_candle(MON, bars, "5M", 5)
    out = oc.analyze_outcome(rec, bars)
    assert rec["status"] == oc.VALID and out["outcome_status"] == "INDETERMINATE"
    assert out["quality"] == "INDETERMINATE" and out["session_dir"] is None


def test_flat_session_direction_band():
    ov = {(9, 15): (100, 101, 99, 100)}
    rows = with_bars(flat_session(MON), ov)
    rows[-1] = [rows[-1][0], 100.04, 100.04, 100.04, 100.04, 0, 0]  # +0.04% < 0.05% band
    bars = bars_of(rows)
    out = oc.analyze_outcome(oc.build_opening_candle(MON, bars, "1M", 1), bars)
    assert out["session_dir"] == "FLAT"


# ── 13. denominators ───────────────────────────────────────────────────────

def test_rates_use_eligible_denominators_and_report_exclusions():
    days = weekdays(MON, 4)
    up = lambda d: [r if r[0] < ts(d, 10, 0).isoformat() else [r[0], 103, 103, 103, 103, 0, 0]
                    for r in with_bars(flat_session(d), {(9, 15): (100, 101, 99, 100)})]
    rows = {days[0]: up(days[0]), days[1]: up(days[1]),
            days[2]: flat_session(days[2], skip={(14, 0)}),  # valid candles, outcome not judged
            }  # days[3]: no data at all
    rep = _report(days, rows)
    s5 = next(s for s in rep["stats"] if s["tf"] == "5M")
    assert s5["sessions"] == 4 and s5["valid"] == 3 and s5["not_valid"] == 1
    assert s5["judged"] == 2 and s5["outcome_excluded"] == 1
    assert s5["fb_n"] == 2 and s5["up_first_pct"] == 100.0 and s5["down_first_pct"] == 0.0
    ev = rep["evidence"]
    assert ev["common_n"] == 2  # only sessions where all four timeframes are judged


# ── 15. stale / unavailable price ──────────────────────────────────────────

def test_stale_and_unavailable_current_price():
    bars = [b for b in bars_of(flat_session(MON)) if b.t < ts(MON, 10, 0)]
    stale = oc.current_snapshot(MON, bars, ts(MON, 10, 30), live=True)
    assert stale["price_state"] == "STALE" and stale["price"] is None
    assert all(c["position"] is None for c in stale["cards"])
    fresh = oc.current_snapshot(MON, bars, ts(MON, 10, 1), live=True)
    assert fresh["price_state"] == "FRESH" and fresh["price"] == 100
    none = oc.current_snapshot(MON, [], ts(MON, 10, 1), live=True)
    assert none["price_state"] == "UNAVAILABLE" and none["alignment"]["state"] == "INSUFFICIENT DATA"
    msgs = " ".join(m["text"] for m in oc.buyer_context(none, [], []))
    assert "no reliable directional assessment" in msgs


def test_alignment_rules():
    g = {"status": oc.VALID, "color": "GREEN", "tf": "1M"}
    r = {"status": oc.VALID, "color": "RED", "tf": "3M"}
    p = {"status": oc.PENDING, "color": None, "tf": "5M"}
    assert oc.alignment([g, p])["state"] == "INSUFFICIENT DATA"
    assert oc.alignment([g, dict(g, tf="3M")])["state"] == "BULLISH ALIGNMENT"
    assert oc.alignment([dict(r, tf="1M"), r])["state"] == "BEARISH ALIGNMENT"
    assert oc.alignment([g, r])["state"] == "MIXED SIGNALS"
    assert oc.alignment([g, dict(g, tf="3M", color="DOJI")])["state"] == "MIXED SIGNALS"


def test_today_uses_intraday_endpoint_after_close():
    days = weekdays(MON, 3)
    today = days[-1]
    rep = _report(days, {d: flat_session(d) for d in days[:-1]},
                  now=ts(today, 16, 0), intraday=lambda i: flat_session(today))
    assert rep["summary"]["valid"] == 12
    assert rep["snapshot"]["is_today"] and rep["snapshot"]["price_state"] == "CLOSED"


def test_filter_records_order_is_date_desc_then_fixed_tf_order():
    days = weekdays(MON, 2)
    rep = _report(days, {d: flat_session(d) for d in days})
    rows = oc.filter_records(rep["records"])
    assert [(r["date"], r["tf"]) for r in rows[:5]] == [
        (days[1], "1M"), (days[1], "3M"), (days[1], "5M"), (days[1], "15M"), (days[0], "1M")]
    assert len(oc.filter_records(rep["records"], tf="15M")) == 2
    assert len(oc.filter_records(rep["records"], date_from=days[1])) == 4


# ── 16/17/18. page, API, CSV, regressions ──────────────────────────────────

@pytest.fixture
def patched_report(monkeypatch):
    days = weekdays(MON, 30)
    rows = {d: flat_session(d) for d in days if d != days[5]}  # one missing session
    rep = _report(days, rows)
    monkeypatch.setattr("marketdata.views._opening_candle_report", lambda index: rep)
    return rep


@pytest.fixture
def client_in(db):
    from django.contrib.auth.models import User
    from django.test import Client

    c = Client()
    c.force_login(User.objects.create_user("oc_tester", "oc@example.test", "pw12345!"))
    return c


def test_page_renders_with_counts(client_in, patched_report):
    r = client_in.get("/marketdata/history/?index=NIFTY&filter=30d")
    assert r.status_code == 200
    html = r.content.decode()
    assert "Opening alignment" in html and "How each opening timeframe behaved" in html
    assert "120 rows" in html and "116 valid" in html and "4 missing" in html
    assert r.context["page_obj"].paginator.count == 120


def test_csv_matches_filtered_table(client_in, patched_report):
    q = "/marketdata/history/?index=NIFTY&filter=30d&tf=15M"
    page = client_in.get(q)
    resp = client_in.get(q + "&export=csv")
    assert resp["Content-Type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(resp.content.decode())))
    assert rows[0] == oc.CSV_HEADERS
    assert len(rows) - 1 == page.context["shown_total"] == 30
    assert {r[1] for r in rows[1:]} == {"15M"}
    dates = [r[0] for r in rows[1:]]
    assert dates == sorted(dates, reverse=True)


def test_api_payload(client_in, patched_report):
    j = client_in.get("/marketdata/api/opening-candles/?index=NIFTY&tf=1M").json()
    assert j["summary"]["expected"] == 120 and j["summary"]["missing"] == 4
    assert len(j["records"]) == 30 and all(r["tf"] == "1M" for r in j["records"])
    assert {s["tf"] for s in j["stats"]} == {"1M", "3M", "5M", "15M"}
    assert client_in.get("/marketdata/api/opening-candles/?index=XYZ").status_code == 400


def test_api_requires_login(db):
    from django.test import Client

    assert Client().get("/marketdata/api/opening-candles/").status_code == 302


def test_first_mode_redirects_to_opening_candles(client_in):
    r = client_in.get("/marketdata/history/?index=SENSEX&filter=30d&mode=first")
    assert r.status_code == 302 and r["Location"].endswith("index=SENSEX&filter=30d")


def test_intraday_view_builds_15m_only_from_complete_5m_slots(client_in):
    from marketdata.models import MarketRecord
    import pytz
    from datetime import datetime

    d = datetime.now(pytz.timezone("Asia/Kolkata")).date()
    for i, (hh, mm) in enumerate([(9, 15), (9, 20), (9, 25), (9, 30), (9, 35)]):  # 2nd slot partial
        MarketRecord.objects.create(index="NIFTY", date=d, hour=dt.time(hh, mm), interval="5m",
                                    open=100 + i, high=110 + i, low=90 + i, close=101 + i, points=0)
    r = client_in.get("/marketdata/history/?index=NIFTY&filter=30d&mode=full")
    assert r.status_code == 200
    assert r.context["candles_5m_count"] == 5 and r.context["candles_15m_count"] == 1
    c15 = [x for x in r.context["combined"] if x["tf"] == "15m"]
    assert c15[0]["o"] == 100 and c15[0]["h"] == 112 and c15[0]["l"] == 90 and c15[0]["c"] == 103
    lines = r.context["csv_block"].split("\n")
    assert lines[0] == "Date,Time,TF,Open,High,Low,Close" and len(lines) == 1 + 5 + 1  # real newlines


def test_session_history_still_default_and_links_here(client_in):
    r = client_in.get("/marketdata/history/")
    assert r.status_code == 302 and r["Location"].endswith("filter=1year")
    r = client_in.get("/marketdata/history/?index=NIFTY&filter=1year")
    assert r.status_code == 200 and "filter=30d" in r.content.decode()


# ── audit follow-ups ───────────────────────────────────────────────────────

def _after(rows, h, m, price):
    """Every bar from (h, m) onwards sits flat at ``price``."""
    cut = ts(MON, h, m).isoformat()
    return [r if r[0] < cut else [r[0], price, price, price, price, 0, 0] for r in rows]


def _judge(rows, tf="1M", minutes=1):
    bars = bars_of(rows)
    rec = oc.build_opening_candle(MON, bars, tf, minutes)
    return rec, oc.analyze_outcome(rec, bars)


def test_close_back_inside_after_the_window_is_not_false():
    rows = with_bars(flat_session(MON), {(9, 15): (100, 101, 99, 100)})
    rows = _after(rows, 9, 30, 102)   # confirmed above at 09:30, holds 35 min
    rows = _after(rows, 10, 5, 100)   # back inside only after the 30-min window
    _, out = _judge(rows)
    assert out["close_break"] == "UP" and out["quality"] == "RETURNED_INSIDE"


def test_reversed_through_the_other_side():
    rows = with_bars(flat_session(MON), {(9, 15): (100, 101, 99, 100)})
    rows = _after(_after(rows, 9, 30, 102), 10, 5, 98)
    _, out = _judge(rows)
    assert out["quality"] == "REVERSED" and out["broken"] == "BOTH" and out["session_dir"] == "BEARISH"


def test_down_continuation_and_red_excursions():
    rows = _after(with_bars(flat_session(MON), {(9, 15): (100, 101, 99, 99.5)}), 9, 40, 97)
    rec, out = _judge(rows)
    assert rec["color"] == "RED"
    assert out["first_break"] == "DOWN" and out["close_break"] == "DOWN" and out["quality"] == "CONTINUATION"
    assert out["session_dir"] == "BEARISH"
    assert out["down_exc"] == 2.5 and out["up_exc"] == 0.5
    assert out["mfe"] == 2.5 and out["mae"] == 0.5   # RED: down is favourable


def test_excursions_are_floored_at_zero():
    rows = _after(with_bars(flat_session(MON), {(9, 15): (99, 101, 98.5, 100.5)}), 9, 16, 100)
    _, out = _judge(rows)
    assert out["up_exc"] == 0.0 and out["down_exc"] == 0.5


def test_late_confirmation_is_indeterminate_even_if_it_later_fails():
    rows = with_bars(flat_session(MON), {(9, 15): (100, 101, 99, 100)})
    rows = _after(_after(rows, 15, 10, 103), 15, 20, 100)   # confirm 15:10, back inside 15:20
    _, out = _judge(rows)
    assert out["close_break"] == "UP" and out["quality"] == "INDETERMINATE"
    s1 = next(s for s in oc.timeframe_stats([dict(oc.build_opening_candle(MON, bars_of(rows), "1M", 1), **out)]) if s["tf"] == "1M")
    assert s1["false_n"] == 0 and s1["quality_excluded"] == 1


def test_snapshot_ignores_forming_and_future_bars():
    rows = with_bars(flat_session(MON), {(9, 15): (100, 101, 99, 100), (9, 40): (100, 105, 100, 104),
                                         (10, 0): (100, 106, 100, 106)})
    now = ts(MON, 9, 40) + dt.timedelta(seconds=30)        # 09:40 bar still forming
    snap = oc.current_snapshot(MON, bars_of(rows), now, live=True)
    one = snap["cards"][0]
    assert one["status"] == oc.VALID and one["break_so_far"] == "NONE"
    assert snap["price_time"] == ts(MON, 9, 40)             # never the 10:00 or 15:29 bar


def test_history_cache_hit_and_empty_days_not_cached():
    days = weekdays(MON, 2)
    calls = []

    def fetch(index, start, end):
        calls.append((start, end))
        return flat_session(days[0])               # days[1] comes back empty

    cache = FakeCache()
    first = oc.load_history_bars("NIFTY", days, fetch_range=fetch, cache=cache)
    assert len(first["bars"][days[0]]) == oc.BARS_PER_SESSION and days[1] in first["errors"]
    assert oc._cache_key("NIFTY", days[0]) in cache and oc._cache_key("NIFTY", days[1]) not in cache
    again = oc.load_history_bars("NIFTY", days, fetch_range=fetch, cache=cache)
    assert calls[-1] == (days[1], days[1])          # only the uncached day is refetched
    assert again["bars"][days[0]] == first["bars"][days[0]]  # cache round-trip intact


def test_closed_session_context_reports_judged_outcome():
    days = weekdays(MON, 12)
    rep = _report(days, {d: flat_session(d) for d in days})
    text = " ".join(m["text"] for m in rep["context"])
    assert "Session closed" in text and "not yet confirmed" not in text


def test_csv_rows_match_page_values(client_in, patched_report):
    q = "/marketdata/history/?index=NIFTY&filter=30d&tf=5M"
    page_rows = list(client_in.get(q).context["page_obj"])
    csv_rows = list(csv.reader(io.StringIO(client_in.get(q + "&export=csv").content.decode())))[1:]
    for pr, cr in zip(page_rows, csv_rows):
        assert cr[0] == pr["date"].isoformat() and cr[1] == pr["tf"] and cr[24] == pr["status"]
        if pr["o"] is not None:
            assert float(cr[4]) == pr["o"] and float(cr[7]) == pr["c"]
