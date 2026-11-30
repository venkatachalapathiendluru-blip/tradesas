"""Paper ENTRIES fill only at a REAL_LIVE quote — the bar live orders use.

2026-10-14 trade #213: live gate rejected the contract, the data_cache tier
returned ₹244.5 while it traded ~₹120, and the paper book showed a −51% loss
the market never printed."""

from autotrade import tasks


def _fake(ltp, meta):
    return lambda *a, **k: (ltp, meta)


def test_cache_fallback_is_not_an_entry_quote(monkeypatch):
    monkeypatch.setattr(tasks, "_quote_from_paper_cache",
                        _fake(244.5, {"provenance": "FRESH_CACHE", "instrument_key": "NSE_FO|47149",
                                      "identity_verified": True, "reason": "live_quote_rejected:live quote unavailable"}))
    ltp, meta = tasks._entry_quote("NIFTY", 22750, "CE", instrument_key="NSE_FO|47149")
    assert ltp is None and meta["reason"] == "entry_requires_live_quote:FRESH_CACHE"
    assert meta["instrument_key"] == "NSE_FO|47149"          # diagnostics kept


def test_live_quote_passes_through(monkeypatch):
    m = {"provenance": "REAL_LIVE", "instrument_key": "NSE_FO|47149", "identity_verified": True}
    monkeypatch.setattr(tasks, "_quote_from_paper_cache", _fake(121.4, m))
    assert tasks._entry_quote("NIFTY", 22750, "CE", instrument_key="NSE_FO|47149") == (121.4, m)


def test_no_quote_stays_no_quote(monkeypatch):
    monkeypatch.setattr(tasks, "_quote_from_paper_cache", _fake(None, {"reason": "data_cache_stale"}))
    assert tasks._entry_quote("NIFTY", 22750, "CE") == (None, {"reason": "data_cache_stale"})


def test_display_and_exit_reads_still_use_the_cache_tier(monkeypatch):
    # _ltp_from_cache (display) is untouched — only entries are stricter
    monkeypatch.setattr(tasks, "_quote_from_paper_cache", _fake(244.5, {"provenance": "FRESH_CACHE"}))
    assert tasks._ltp_from_cache("NIFTY", 22750, "CE") == 244.5
