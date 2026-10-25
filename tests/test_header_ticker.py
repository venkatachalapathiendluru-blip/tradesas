"""Option-buyer header: NIFTY/BANKNIFTY/SENSEX, VIX, news counts and global view."""
from unittest.mock import patch

import pytest
from django.core.cache import cache

from marketdata import context_processors as cp

DC = {"NIFTY": {"spot": 22603.05, "prev_close": 22776.1, "vix": 13.6, "expiry": "13-OCT-2026"},
      "BANKNIFTY": {"spot": 55055.55, "prev_close": 55128.4},
      "SENSEX": {"spot": 72638.7, "prev_close": 73067.8, "expiry": "15-OCT-2026"}}   # chain already rolled


def _dc_with_current_vix():
    """DC with a current India VIX reading: source + observation time, as the
    chain producer writes it (optionchain/vix.py). Stamped at call time so the
    reading is fresh whenever the test runs."""
    from optionchain import vix as V

    d = {k: dict(v) for k, v in DC.items()}
    d["NIFTY"].update(V.payload_fields(V.reading(13.6, "upstox", V._clock())))
    return d


def test_header_has_three_indices_and_vix():
    dc = _dc_with_current_vix()
    with patch("optionchain.data_cache.get", side_effect=lambda i: dc.get(i)):
        out = cp.header_ticker(None)
    assert {"hdr_nifty", "hdr_banknifty", "hdr_sensex"} <= set(out)
    assert out["hdr_vix"] == 13.6
    assert out["hdr_banknifty"]["pct"] == round((55055.55 - 55128.4) / 55128.4 * 100, 2)


def test_header_hides_vix_without_provenance():
    """A bare "vix" number (no source / observation time) cannot be shown as
    current — the header reports it unavailable instead (VIX observability)."""
    with patch("optionchain.data_cache.get", side_effect=lambda i: DC.get(i)):
        out = cp.header_ticker(None)
    assert "hdr_vix" not in out
    assert out["hdr_vix_status"] == "unavailable"


def test_header_shows_news_and_global(client, django_user_model):
    from django.conf import settings

    procs = settings.TEMPLATES[0]["OPTIONS"]["context_processors"]
    assert "marketdata.context_processors.news_counts" in procs
    assert "marketdata.context_processors.header_global" in procs
    client.force_login(django_user_model.objects.create_user("hdr_u", password="x", is_staff=True))
    html = client.get("/marketdata/swing-brief/").content.decode()
    assert 'class="tkr-chip tkr-news' in html and 'class="tkr-chip tkr-glob"' in html
    assert "tkr-sess" not in html and "tkr-exp" not in html


def test_global_chip_uses_moves_since_india_close_outside_hours():
    """16 Oct 06:50: the chip said "mixed −0.09%" (US futures vs their settle)
    while every risk cue was up since India's close."""
    import datetime as dt

    import pytz

    from marketdata.context_processors import _global_since_india_close

    ist = pytz.timezone("Asia/Kolkata")
    moves = {"ES=F": {"pct": 0.55, "moved": True}, "NQ=F": {"pct": 0.72, "moved": True},
             "YM=F": {"pct": 0.88, "moved": True}, "^N225": {"pct": 1.74, "moved": True},
             "^HSI": {"pct": 0.0, "moved": False}, "CL=F": {"pct": 2.3, "moved": True}}

    class _C:
        def __init__(self, v): self.v = v
        def get(self, k, default=None): return self.v if k.startswith("overnight_moves:v4:20261015") else default

    pre_open = ist.localize(dt.datetime(2026, 10, 16, 6, 50))
    g = _global_since_india_close(_C(moves), now=pre_open)
    assert g["global_bias"] == "BULLISH" and g["global_bias_pct"] == 0.97
    assert "Hang Seng" not in g["since_text"] and "crude +2.30%" in g["since_text"]
    # Small moves → mixed; in the session → no override (US futures view stays)
    small = {k: dict(v, pct=0.1) for k, v in moves.items()}
    assert _global_since_india_close(_C(small), now=pre_open)["global_bias"] == "MIXED"
    assert _global_since_india_close(_C(moves), now=ist.localize(dt.datetime(2026, 10, 16, 11, 0))) is None
    # Cold cache → None (header falls back, never fetches)
    assert _global_since_india_close(_C({}), now=pre_open) is None
