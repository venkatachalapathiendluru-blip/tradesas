"""Option-buyer header: NIFTY/BANKNIFTY/SENSEX, VIX, news counts and global view."""
from unittest.mock import patch

import pytest
from django.core.cache import cache

from marketdata import context_processors as cp

DC = {"NIFTY": {"spot": 22603.05, "prev_close": 22776.1, "vix": 13.6, "expiry": "13-OCT-2026"},
      "BANKNIFTY": {"spot": 55055.55, "prev_close": 55128.4},
      "SENSEX": {"spot": 72638.7, "prev_close": 73067.8, "expiry": "15-OCT-2026"}}   # chain already rolled


def test_header_has_three_indices_and_vix():
    with patch("optionchain.data_cache.get", side_effect=lambda i: DC.get(i)):
        out = cp.header_ticker(None)
    assert {"hdr_nifty", "hdr_banknifty", "hdr_sensex"} <= set(out)
    assert out["hdr_vix"] == 13.6
    assert out["hdr_banknifty"]["pct"] == round((55055.55 - 55128.4) / 55128.4 * 100, 2)


def test_header_shows_news_and_global(client, django_user_model):
    from django.conf import settings

    procs = settings.TEMPLATES[0]["OPTIONS"]["context_processors"]
    assert "marketdata.context_processors.news_counts" in procs
    assert "marketdata.context_processors.header_global" in procs
    client.force_login(django_user_model.objects.create_user("hdr_u", password="x", is_staff=True))
    html = client.get("/marketdata/swing-brief/").content.decode()
    assert 'class="tkr-chip tkr-news' in html and 'class="tkr-chip tkr-glob"' in html
    assert "tkr-sess" not in html and "tkr-exp" not in html
