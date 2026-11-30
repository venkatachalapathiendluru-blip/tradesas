"""Upstox v2 order placement for auto-trading."""

import logging
import requests
from requests.adapters import HTTPAdapter, Retry

from autotrade.services.order_outcome import (
    REJECTED, UNKNOWN, classify_exception, classify_http, rows_from_reply,
)

logger = logging.getLogger(__name__)

BASE = "https://api.upstox.com/v2"


def order_proxy() -> str:
    """UPSTOX_ORDER_PROXY (e.g. http://user:pass@<static-ip>:8888) or "".

    SEBI's retail-algo rules make brokers accept API ORDERS only from a
    registered static IP; a home connection's IP changes. Order calls (and
    only order calls) can be sent through a proxy on a static-IP server so
    Upstox sees that IP. TLS stays end-to-end (HTTPS CONNECT) — the proxy never
    sees the access token. Empty = direct, as before."""
    try:
        from django.conf import settings

        return str(getattr(settings, "UPSTOX_ORDER_PROXY", "") or "").strip()
    except Exception:
        return ""


def _session():
    s = requests.Session()
    s.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=0.3)))
    proxy = order_proxy()
    if proxy:
        s.proxies = {"https": proxy, "http": proxy}
    return s


class UpstoxOrderService:
    def __init__(self, access_token: str):
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _post(self, path, payload):
        # Every error reply carries "outcome" (order_outcome): NOT_SENT and
        # REJECTED are definite; UNKNOWN means the broker may hold the order.
        try:
            r = _session().post(
                f"{BASE}{path}", json=payload, headers=self.headers, timeout=10
            )
            # Check HTTP status to prevent silent failures on auth errors
            if r.status_code == 401:
                return {"status": "error", "message": "Token expired or invalid", "http_status": 401,
                        "outcome": REJECTED}
            if r.status_code == 429:
                return {"status": "error", "message": "Rate limit exceeded", "http_status": 429,
                        "outcome": REJECTED}
            if r.status_code >= 400:
                try:
                    data = r.json()
                except Exception:
                    data = {"raw": r.text[:500]}
                return {"status": "error", "message": f"HTTP {r.status_code}: {data}", "http_status": r.status_code,
                        "outcome": classify_http(r.status_code)}
            try:
                return r.json()
            except ValueError:
                return {"status": "error", "message": "unreadable broker reply", "http_status": r.status_code,
                        "outcome": UNKNOWN}
        except requests.exceptions.Timeout as e:
            return {"status": "error", "message": "Request timed out", "outcome": classify_exception(e)}
        except Exception as e:
            return {"status": "error", "message": str(e), "outcome": classify_exception(e)}

    def _get(self, path, params=None):
        try:
            r = _session().get(
                f"{BASE}{path}", params=params, headers=self.headers, timeout=8
            )
            # Check HTTP status to prevent silent failures on auth errors
            if r.status_code == 401:
                return {"status": "error", "message": "Token expired or invalid", "http_status": 401}
            if r.status_code == 429:
                return {"status": "error", "message": "Rate limit exceeded", "http_status": 429}
            if r.status_code >= 400:
                try:
                    data = r.json()
                except Exception:
                    data = {"raw": r.text[:500]}
                return {"status": "error", "message": f"HTTP {r.status_code}: {data}", "http_status": r.status_code}
            return r.json()
        except requests.exceptions.Timeout:
            return {"status": "error", "message": "Request timed out"}
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def place_market_buy(self, instrument_token: str, qty: int, product: str = "I", tag: str | None = None) -> dict:
        # product: "I" = MIS intraday (default), "D" = delivery/NRML carry
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": 0,
                "tag": tag or "TA_AUTO",
                "instrument_token": instrument_token,
                "order_type": "MARKET",
                "transaction_type": "BUY",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )

    def place_sl_sell(
        self, instrument_token: str, qty: int, trigger_price: float, limit_price: float,
        product: str = "I", tag: str | None = None,
    ) -> dict:
        """SL-Limit sell order — exits if LTP hits trigger."""
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": round(limit_price, 2),
                "tag": tag or "TA_SL",
                "instrument_token": instrument_token,
                "order_type": "SL",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": round(trigger_price, 2),
                "is_amo": False,
            },
        )

    def place_market_sell(self, instrument_token: str, qty: int, product: str = "I", tag: str | None = None) -> dict:
        """Market exit — used for target hit or EOD close."""
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": 0,
                "tag": tag or "TA_EXIT",
                "instrument_token": instrument_token,
                "order_type": "MARKET",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": 0,
                "is_amo": False,
            },
        )

    def cancel_order(self, order_id: str) -> dict:
        try:
            r = _session().delete(
                f"{BASE}/order/cancel",
                params={"order_id": order_id},
                headers=self.headers,
                timeout=8,
            )
            return r.json()
        except Exception as e:
            return {"status": "error", "message": str(e)}

    def get_ltp(self, instrument_key: str) -> float | None:
        data = self._get("/market-quote/ltp", {"instrument_key": instrument_key})
        try:
            return float(data["data"][instrument_key]["last_price"])
        except (KeyError, TypeError, ValueError):
            return None

    def get_order_status(self, order_id: str) -> dict:
        return self._get("/order/details", {"order_id": order_id})

    def get_order_history_recent(self, window_s: int = 900) -> list:
        """Today's orders (reconciliation fallback for uncertain submissions).

        Upstox v2 has no date-range order endpoint — the one this used
        (/order/history/date-range) is not in the docs, so it always came back
        empty. Today's order book (/order/retrieve-all) is the documented
        source; ``window_s`` is kept for callers and no longer narrows it.
        Returns [] on any failure — never raises."""
        ok, rows = self.get_order_book_checked()
        return rows if ok else []

    def get_positions(self) -> list:
        data = self._get("/portfolio/short-term-positions")
        return data.get("data", []) or []

    def _get_list_checked(self, path) -> tuple[bool, list]:
        """(ok, rows): ok only on a reply whose shape is understood (wrapped
        success or a bare list), so a failed read is never mistaken for "no
        positions" / "no orders"."""
        return rows_from_reply(self._get(path))

    def get_positions_checked(self) -> tuple[bool, list]:
        return self._get_list_checked("/portfolio/short-term-positions")

    def get_order_book_checked(self) -> tuple[bool, list]:
        """Today's order book: every order with its current status."""
        return self._get_list_checked("/order/retrieve-all")

    def get_funds(self) -> dict:
        """Returns available margin. Note: Upstox v2 segment param is 'SEC' for equity."""
        data = self._get("/user/get-funds-and-margin", {"segment": "SEC"})
        try:
            return data.get("data", {})
        except (AttributeError, TypeError):
            return {}

    def get_available_margin(self) -> float:
        funds = self.get_funds()
        try:
            return float(funds.get("equity", {}).get("available_margin", 0) or 0)
        except (KeyError, TypeError, ValueError):
            return 0.0

    def validate_token(self) -> bool:
        """Quick check — returns True if token is still valid."""
        data = self._get("/user/profile")
        return data.get("status") == "success"
