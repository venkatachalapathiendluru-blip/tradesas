"""Upstox v2 order placement for auto-trading."""

import logging
import requests
from requests.adapters import HTTPAdapter, Retry

logger = logging.getLogger(__name__)

BASE = "https://api.upstox.com/v2"


def _session():
    s = requests.Session()
    s.mount("https://", HTTPAdapter(max_retries=Retry(total=2, backoff_factor=0.3)))
    return s


class UpstoxOrderService:
    def __init__(self, access_token: str):
        self.headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _post(self, path, payload):
        try:
            r = _session().post(
                f"{BASE}{path}", json=payload, headers=self.headers, timeout=10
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

    def place_market_buy(self, instrument_token: str, qty: int, product: str = "I") -> dict:
        # product: "I" = MIS intraday (default), "D" = delivery/NRML carry
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": 0,
                "tag": "TA_AUTO",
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
        product: str = "I",
    ) -> dict:
        """SL-Limit sell order — exits if LTP hits trigger."""
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": round(limit_price, 2),
                "tag": "TA_SL",
                "instrument_token": instrument_token,
                "order_type": "SL",
                "transaction_type": "SELL",
                "disclosed_quantity": 0,
                "trigger_price": round(trigger_price, 2),
                "is_amo": False,
            },
        )

    def place_market_sell(self, instrument_token: str, qty: int, product: str = "I") -> dict:
        """Market exit — used for target hit or EOD close."""
        return self._post(
            "/order/place",
            {
                "quantity": qty,
                "product": product,
                "validity": "DAY",
                "price": 0,
                "tag": "TA_EXIT",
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
        """Recent order history (reconciliation fallback for uncertain
        submissions). Date-range endpoint, bounded to last ``window_s`` seconds.
        Returns [] on any failure — never raises."""
        import datetime as _dt

        _now = _dt.datetime.now(_dt.timezone.utc)
        start = (_now - _dt.timedelta(seconds=max(window_s, 60))).strftime("%Y-%m-%d %H:%M:%S")
        end = _now.strftime("%Y-%m-%d %H:%M:%S")
        try:
            data = self._get(
                "/order/history/date-range",
                {"start_date": start, "end_date": end},
            )
            return data.get("data") or []
        except Exception as exc:  # noqa: BLE001 - boundary keeps callers safe
            logger.warning("Order history fetch failed: %s", exc)
            return []

    def get_positions(self) -> list:
        data = self._get("/portfolio/short-term-positions")
        return data.get("data", []) or []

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
