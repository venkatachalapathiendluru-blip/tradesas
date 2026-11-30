"""Dashboard chain cache + shared Angel One login back-off (2026-10-07 perf pass)."""
from unittest.mock import MagicMock, patch

import pytest
from django.core.cache import cache

from optionchain import angelone
from optionchain.services import fetch_option_chain_cached

ROW = ([{"strikePrice": 22600, "call_oi": 1, "put_oi": 1}], 22600, [], 1.0, 22600, 50, "x")


def test_chain_summary_is_cached_between_page_loads():
    cache.delete("oc_summary:NIFTY")
    with patch("optionchain.services.fetch_option_chain", return_value=ROW) as f:
        fetch_option_chain_cached("NIFTY")
        fetch_option_chain_cached("NIFTY")
    assert f.call_count == 1
    cache.delete("oc_summary:NIFTY")


def test_empty_chain_is_not_cached():
    cache.delete("oc_summary:NIFTY")
    with patch("optionchain.services.fetch_option_chain", return_value=([], 0, [], 0, 0, 50, "")) as f:
        fetch_option_chain_cached("NIFTY")
        fetch_option_chain_cached("NIFTY")
    assert f.call_count == 2


@pytest.fixture
def ao_reset():
    cache.delete(angelone._LOGIN_FAIL_KEY)
    angelone._session_cache, angelone._login_failed_at = {}, 0
    yield
    cache.delete(angelone._LOGIN_FAIL_KEY)
    angelone._session_cache, angelone._login_failed_at = {}, 0


def test_rejected_credentials_back_off_across_processes(ao_reset):
    creds = {"api_key": "k", "client_id": "c", "mpin": "1", "totp_secret": ""}
    sc = MagicMock()
    sc.return_value.generateSession.return_value = {"status": False, "message": "Invalid totp and client combination"}
    with patch.object(angelone, "_get_credentials", return_value=creds), \
            patch.object(angelone, "_SMARTAPI_AVAILABLE", True), \
            patch.dict("sys.modules", {"SmartApi": MagicMock(SmartConnect=sc)}):
        assert angelone._login() is None
        assert cache.get(angelone._LOGIN_FAIL_KEY)          # shared marker set
        angelone._login_failed_at = 0                       # "another process": no local memory
        assert angelone._login() is None
    assert sc.return_value.generateSession.call_count == 1  # second process did not retry
