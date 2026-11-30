"""12 % stop cap against the ACTUAL paper fill — every paper entry path (S421).

S421 (NIFTY 22400 PE, 12 Oct 2026 12:30): zone 98.9–107.2, signal stop 90.7,
paper fill 105.52 → the stop sat 14.04 % below the fill. The cap
(autotrade/services/stop_cap.py, MAX_INTRADAY_SL_PCT = 12) had been applied to
the zone bottom. cf1a410 re-capped the stop at the fill in the two Celery paper
paths (paper_trade_signal and _execute_for_user). The fast paper path
(FastExecEngine → execute_auto_trade / ws_trigger) also fills at the live ask
but stored the zone-capped stop unchanged.

The cap rule itself is unchanged here; these tests check it is applied to the fill.
"""
import asyncio
import datetime as _dt
from types import SimpleNamespace

import pytest

from autotrade.services.stop_cap import MAX_INTRADAY_SL_PCT, cap_stop

_FIXED_NOW = _dt.datetime(2026, 9, 8, 5, 30, 0, tzinfo=_dt.timezone.utc)  # Tue 11:00 IST

S421 = dict(entry_lo=98.9, entry_hi=107.2, sl=90.7, fill_ltp=105.0)


# ── the rule (pure) ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("fill", [98.9, 103.05, 105.52, 107.2])
def test_cap_bounds_the_stop_to_12_pct_below_any_fill_in_the_zone(fill):
    sl = cap_stop(fill, S421["sl"], "TREND")
    assert sl < fill
    assert (1 - sl / fill) * 100 <= MAX_INTRADAY_SL_PCT + 0.1    # one-decimal rounding of the cap
    assert sl >= S421["sl"]                                       # never widened for TREND


def test_s421_numbers():
    assert round((1 - 90.7 / 105.52) * 100, 2) == 14.04           # the observed defect
    assert cap_stop(105.52, 90.7, "TREND") == 92.9                # 12 % of the fill, 1 dp
    assert cap_stop(98.9, 90.7, "TREND") == 90.7                  # zone-bottom fill: signal stop already inside 12 %


def test_nightplan_stays_exempt():
    assert cap_stop(105.52, 70.0, "NIGHTPLAN") == 70.0


# ── the Celery paper path fixed by cf1a410 ──────────────────────────────────

def test_paper_trade_signal_path_caps_at_the_fill():
    from autotrade.tasks import _rescale_levels_if_incoherent

    sl, _tgt, _ = _rescale_levels_if_incoherent(105.52, 98.9, 90.7, 124.8, "TREND")
    assert sl == 92.9
    sl_raw, _, _ = _rescale_levels_if_incoherent(105.52, 98.9, 90.7, 124.8)   # no source = old behaviour
    assert sl_raw == 90.7


# ── the fast paper path ─────────────────────────────────────────────────────

class _Profile:
    paper_mode = True
    enabled = True
    broker = "upstox"
    upstox_access_token = ""
    lots_per_trade = 1
    min_confidence = "LOW"
    max_open_trades = 5
    virtual_balance = 500000.0
    trading_capital = 0
    user = SimpleNamespace(username="fast_paper", id=7, pk=7)
    username = "fast_paper"

    def can_trade(self):
        return True, ""

    def within_loss_limit(self):
        return True

    def index_list(self):
        return ["NIFTY", "SENSEX", "BANKNIFTY"]

    def save(self, *a, **k):
        pass


class _DB:
    def __init__(self):
        self.created = []
        self.objects = self

    def filter(self, *a, **k):
        return self

    def count(self):
        return 0

    def exists(self):
        return False

    def first(self):
        return None

    def create(self, **kw):
        self.created.append(kw)
        return SimpleNamespace(id=len(self.created), **kw)


@pytest.fixture
def fast_paper(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    monkeypatch.setattr("optionchain.data_cache.get", lambda _i, **k: {"vix": 13.0, "spot": 0, "max_pain": 0})
    monkeypatch.setattr("traps.cvd_engine.get_gex", lambda _i: {})
    monkeypatch.setattr("autotrade.services.quote_gate.claim_daily_contract", lambda *a: True)
    db = _DB()
    monkeypatch.setattr("autotrade.models.AutoTrade", db)
    # the live quote the paper fill is booked at (S421: the premium was ~105)
    monkeypatch.setattr("autotrade.tasks._quote_from_paper_cache",
                        lambda *a, **k: (S421["fill_ltp"], {"provenance": "REAL_LIVE"}))

    def run(**over):
        from autotrade.services.fast_orders import FastExecEngine

        kw = dict(profile=_Profile(), instrument_key="NSE_FO|22400PE", lot_size=65, index="NIFTY",
                  strike=22400, option_type="PE", entry_lo=S421["entry_lo"], sl_price=S421["sl"],
                  target_price=124.8, confidence="HIGH", signal_ref="WS:TEST", idempotency_key="k-s421")
        kw.update(over)
        res = asyncio.run(FastExecEngine().execute_for_user(**kw))
        return res, db.created

    return run


def test_fast_paper_path_caps_the_stop_at_the_actual_fill(fast_paper):
    res, created = fast_paper()
    assert res.success and res.paper, res
    row = created[-1]
    fill, sl = float(row["entry_price"]), float(row["sl_price"])
    assert fill > S421["entry_lo"]                                 # booked at the live quote, not the zone bottom
    assert (1 - sl / fill) * 100 <= MAX_INTRADAY_SL_PCT + 0.1, (fill, sl)


def test_fast_paper_path_keeps_a_stop_already_inside_the_cap(fast_paper):
    res, created = fast_paper(sl_price=97.0)                       # 7.6 % below a ~105 fill
    assert float(created[-1]["sl_price"]) == 97.0
