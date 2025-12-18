# optionchain/services.py
import logging
import requests
from requests.adapters import HTTPAdapter, Retry

logger = logging.getLogger(__name__)

NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/option-chain",
    "Origin": "https://www.nseindia.com",
    "Connection": "keep-alive",
    "DNT": "1",
    "Upgrade-Insecure-Requests": "1",
}

def fetch_nifty50_option_chain(expiry=None):
    url = "https://www.nseindia.com/api/option-chain-indices?symbol=NIFTY"
    session = requests.Session()
    retries = Retry(total=3, backoff_factor=1, status_forcelist=[429,500,502,503,504])
    session.mount("https://", HTTPAdapter(max_retries=retries))
    try:
        # warm up the session (NSE often expects a referer visit)
        session.get("https://www.nseindia.com/option-chain", headers=NSE_HEADERS, timeout=10)
        data = session.get(url, headers=NSE_HEADERS, timeout=10).json()
    except Exception as e:
        logger.error(f"NSE fetch error: {e}")
        return [], 0, []

    all_expiries = data.get("records", {}).get("expiryDates", [])
    if not expiry and all_expiries:
        expiry = all_expiries[0]

    records = [r for r in data.get("records", {}).get("data", []) if r.get("expiryDate") == expiry]
    underlying = data.get("records", {}).get("underlyingValue", 0)

    option_data = []
    for item in records:
        ce, pe = item.get("CE"), item.get("PE")
        if ce or pe:
            option_data.append({
                "strikePrice": item.get("strikePrice"),
                "call_ltp": ce.get("lastPrice", 0) if ce else 0,
                "call_oi": ce.get("openInterest", 0) if ce else 0,
                "call_iv": ce.get("impliedVolatility", 0) if ce else 0,
                "put_ltp": pe.get("lastPrice", 0) if pe else 0,
                "put_oi": pe.get("openInterest", 0) if pe else 0,
                "put_iv": pe.get("impliedVolatility", 0) if pe else 0,
            })

    return option_data, underlying, all_expiries
