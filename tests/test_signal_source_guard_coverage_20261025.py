"""
Every path that persists a TradeSignal refuses non-genuine market data (25 Oct 2026).

Production's data cache reads source="synthetic" (Black-Scholes model chain)
whenever no provider is logged in. A saved signal feeds alerts, paper entries
and the public track record, so:

  * the inventory below must list every TradeSignal creation site — a new one
    fails this test until it is reviewed and added with its source guard;
  * the primary TREND path (accounts.signal_engine) is covered in
    test_phase2_readiness_20261025;
  * the secondary engines (marketdata.secondary_signal_tasks._run_index) are
    covered here: synthetic / empty / unknown / stale chains save nothing,
    a fresh Upstox chain still saves (positive control).
"""
import ast
from pathlib import Path

import pytest

from tests.test_secondary_signal_execution_boundary import _run_index_with_chain

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"venv", "tests", "docs", "migrations", "node_modules", "staticfiles", "frontend", ".git"}
CREATORS = {"create", "get_or_create", "update_or_create", "bulk_create"}
# file → the guard that makes its creation site safe
KNOWN = {
    "accounts/signal_engine.py": "provider guard: data_cache source in quote_gate.TRUSTED_SOURCES",
    "marketdata/secondary_signal_tasks.py": "_run_index: source in {upstox, angelone} and age <= 60 s",
}


def _creates_signal(func):
    """TradeSignal(...) or TradeSignal.objects.<create|…>(...)."""
    if isinstance(func, ast.Name):
        return func.id == "TradeSignal"
    return (isinstance(func, ast.Attribute) and func.attr in CREATORS
            and isinstance(func.value, ast.Attribute) and func.value.attr == "objects"
            and isinstance(func.value.value, ast.Name) and func.value.value.id == "TradeSignal")


def test_every_tradesignal_creation_site_is_known_and_guarded():
    found = set()
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if set(rel.parts) & SKIP_DIRS:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _creates_signal(node.func):
                found.add(str(rel))
    assert found == set(KNOWN), (
        f"TradeSignal creation sites changed: {sorted(found ^ set(KNOWN))} — "
        "add a genuine-source guard and list it in KNOWN")


@pytest.mark.django_db
@pytest.mark.parametrize("source, age", [
    ("synthetic", 1.0), ("", 1.0), ("nse_scrape", 1.0), ("yfinance", 1.0),
    ("upstox", 61.0),           # genuine but stale
])
def test_secondary_engines_save_nothing_from_untrusted_or_stale_chains(monkeypatch, source, age):
    from accounts.models import TradeSignal

    chain = {"spot": 23650, "vix": 14.2, "pcr": 1.05, "change_pct": 0.3,
             "atm_ce": 150.0, "atm_pe": 140.0, "source": source,
             "ce_wall": 24000, "pe_wall": 23000, "max_pain": 23600}
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda i: age)
    import optionchain.data_cache as dc

    real_setattr = monkeypatch.setattr

    # _run_index_with_chain sets get_age to 1.0; re-apply ours after it does.
    def patched(target, value, *a, **k):
        if target == "optionchain.data_cache.get_age":
            value = lambda i: age  # noqa: E731
        return real_setattr(target, value, *a, **k)

    monkeypatch.setattr = patched
    try:
        saved = _run_index_with_chain(monkeypatch, chain=chain)
    finally:
        monkeypatch.setattr = real_setattr
    assert dc.get_age("NIFTY") == age
    assert saved == []
    assert not TradeSignal.objects.exists()


@pytest.mark.django_db
def test_secondary_positive_control_fresh_upstox_chain_still_saves(monkeypatch):
    from accounts.models import TradeSignal

    saved = _run_index_with_chain(monkeypatch)
    assert saved and TradeSignal.objects.exists()
