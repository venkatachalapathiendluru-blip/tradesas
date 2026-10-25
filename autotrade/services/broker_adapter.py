"""
Broker adapter pattern — one interface for Upstox, Kite, Dhan.
Only import heavy SDKs inside each subclass so unused brokers don't crash.
"""

from __future__ import annotations
import logging

logger = logging.getLogger(__name__)


class BrokerAdapter:
    """Abstract base — all brokers implement this interface.

    `product` is the platform-level product type: "MIS" (intraday, default —
    preserves the behaviour of every existing call site) or "NRML" (overnight
    carry, used by Night Plan swing trades). Each adapter maps it to its
    broker's own constant (Upstox I/D, Kite MIS/NRML, Dhan INTRA/MARGIN).
    """

    def __init__(self, profile):
        self.profile = profile

    # ── core order operations ────────────────────────────────────────────────

    def place_market_buy(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        """Place a market BUY order; returns broker order_id."""
        raise NotImplementedError

    def place_market_sell(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        """Place a market SELL order; returns broker order_id."""
        raise NotImplementedError

    def place_sl_sell(
        self, instrument_key: str, qty: int, trigger_price: float, limit_price: float,
        product: str = "MIS", tag: str | None = None,
    ) -> str:
        """Place a stop-loss SELL order; returns broker order_id."""
        raise NotImplementedError

    def cancel_order(self, order_id: str) -> bool:
        raise NotImplementedError

    def get_ltp(self, instrument_key: str) -> float | None:
        """Last traded price of a single instrument."""
        raise NotImplementedError

    def get_margins(self) -> dict:
        """Return dict with at least {'available': float, 'used': float}."""
        raise NotImplementedError

    def get_positions(self) -> list[dict]:
        """Return list of open positions."""
        raise NotImplementedError

    def position_qty(self, instrument_key: str) -> int | None:
        """Net quantity the broker holds in one contract; None when positions
        are unreadable OR no row lists the contract (a missing row never
        means flat). Adapters without it raise NotImplementedError."""
        raise NotImplementedError

    def working_orders(self, instrument_key: str, side: str) -> list | None:
        """Today's not-yet-terminal orders on one contract and side; None if
        the order book is unreadable."""
        raise NotImplementedError

    def order_book(self) -> tuple[bool, list]:
        """(ok, today's order rows). Adapters without it raise NotImplementedError."""
        raise NotImplementedError


# ── Upstox ──────────────────────────────────────────────────────────────────


class UpstoxAdapter(BrokerAdapter):
    """Thin wrapper around the UpstoxOrderService class."""

    def _service(self):
        from autotrade.services.upstox_orders import UpstoxOrderService
        return UpstoxOrderService(self.profile.upstox_access_token)

    @staticmethod
    def _order_id(result: dict) -> str:
        """Broker order id, or "" when the order was definitely not placed
        (never sent / refused). Raises SubmissionUncertain when the broker may
        hold it — a timeout or 5xx is not a rejection (audit B1)."""
        from autotrade.services.order_outcome import UNKNOWN, SubmissionUncertain

        if not isinstance(result, dict):
            raise SubmissionUncertain("unreadable broker reply")
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        order_id = str(result.get("order_id") or data.get("order_id") or "")
        if order_id:
            return order_id
        if result.get("status") == "success" or result.get("outcome") == UNKNOWN:
            raise SubmissionUncertain(str(result.get("message") or "accepted without an order id")[:200])
        return ""

    @staticmethod
    def _product_code(product: str) -> str:
        # Upstox v2: "I" = intraday (MIS), "D" = delivery/carry-forward (NRML)
        return "D" if (product or "MIS").upper() == "NRML" else "I"

    def place_market_buy(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        result = self._service().place_market_buy(
            instrument_key, qty, product=self._product_code(product), tag=tag
        )
        return self._order_id(result)

    def place_market_sell(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        result = self._service().place_market_sell(
            instrument_key, qty, product=self._product_code(product), tag=tag
        )
        return self._order_id(result)

    def place_sl_sell(
        self, instrument_key: str, qty: int, trigger_price: float, limit_price: float,
        product: str = "MIS", tag: str | None = None,
    ) -> str:
        result = self._service().place_sl_sell(
            instrument_key, qty, trigger_price, limit_price,
            product=self._product_code(product), tag=tag,
        )
        return self._order_id(result)

    def cancel_order(self, order_id: str) -> bool:
        result = self._service().cancel_order(order_id)
        return result.get("status") == "success"

    def get_ltp(self, instrument_key: str) -> float | None:
        from optionchain.upstox import fetch_market_quotes

        try:
            data = fetch_market_quotes([instrument_key])
            return data.get(instrument_key, {}).get("last_price")
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            margin = self._service().get_available_margin()
            return {"available": margin, "used": 0}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            return self._service().get_positions() or []
        except Exception:
            return []

    def position_qty(self, instrument_key: str) -> int | None:
        from autotrade.services.order_outcome import held_quantity

        ok, rows = self._service().get_positions_checked()
        return held_quantity(rows, instrument_key) if ok else None

    def working_orders(self, instrument_key: str, side: str) -> list | None:
        from autotrade.services.order_outcome import working_orders

        ok, rows = self.order_book()
        return working_orders(rows, instrument_key, side) if ok else None

    def order_book(self) -> tuple[bool, list]:
        return self._service().get_order_book_checked()


# ── Kite (Zerodha) ──────────────────────────────────────────────────────────


class KiteAdapter(BrokerAdapter):
    """KiteConnect v4 adapter."""

    def _kite(self):
        from kiteconnect import KiteConnect

        kite = KiteConnect(api_key=self.profile.kite_api_key)
        kite.set_access_token(self.profile.kite_access_token)
        return kite

    @staticmethod
    def _product_code(product: str):
        from kiteconnect import KiteConnect

        return (
            KiteConnect.PRODUCT_NRML
            if (product or "MIS").upper() == "NRML"
            else KiteConnect.PRODUCT_MIS
        )

    def place_market_buy(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        from kiteconnect import KiteConnect

        kite = self._kite()
        # instrument_key format: "NSE:NIFTY2461523500CE"
        exchange, tradingsymbol = (
            instrument_key.split(":", 1)
            if ":" in instrument_key
            else ("NFO", instrument_key)
        )
        order_id = kite.place_order(
            variety=KiteConnect.VARIETY_REGULAR,
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            transaction_type=KiteConnect.TRANSACTION_TYPE_BUY,
            quantity=qty,
            product=self._product_code(product),
            order_type=KiteConnect.ORDER_TYPE_MARKET,
        )
        return str(order_id)

    def place_market_sell(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        from kiteconnect import KiteConnect

        kite = self._kite()
        exchange, tradingsymbol = (
            instrument_key.split(":", 1)
            if ":" in instrument_key
            else ("NFO", instrument_key)
        )
        order_id = kite.place_order(
            variety=KiteConnect.VARIETY_REGULAR,
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            transaction_type=KiteConnect.TRANSACTION_TYPE_SELL,
            quantity=qty,
            product=self._product_code(product),
            order_type=KiteConnect.ORDER_TYPE_MARKET,
        )
        return str(order_id)

    def place_sl_sell(
        self, instrument_key: str, qty: int, trigger_price: float, limit_price: float,
        product: str = "MIS", tag: str | None = None,
    ) -> str:
        from kiteconnect import KiteConnect

        kite = self._kite()
        exchange, tradingsymbol = (
            instrument_key.split(":", 1)
            if ":" in instrument_key
            else ("NFO", instrument_key)
        )
        order_id = kite.place_order(
            variety=KiteConnect.VARIETY_REGULAR,
            exchange=exchange,
            tradingsymbol=tradingsymbol,
            transaction_type=KiteConnect.TRANSACTION_TYPE_SELL,
            quantity=qty,
            product=self._product_code(product),
            order_type=KiteConnect.ORDER_TYPE_SL,
            trigger_price=trigger_price,
            price=limit_price,
        )
        return str(order_id)

    def cancel_order(self, order_id: str) -> bool:
        from kiteconnect import KiteConnect

        try:
            self._kite().cancel_order(
                variety=KiteConnect.VARIETY_REGULAR, order_id=order_id
            )
            return True
        except Exception as e:
            logger.error("Kite cancel_order error: %s", e)
            return False

    def get_ltp(self, instrument_key: str) -> float | None:
        try:
            quote = self._kite().ltp([instrument_key])
            return quote.get(instrument_key, {}).get("last_price")
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            data = self._kite().margins(segment="equity")
            avail = data.get("net", 0)
            return {"available": float(avail), "used": 0}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            data = self._kite().positions()
            return data.get("day", [])
        except Exception:
            return []


# ── Dhan ────────────────────────────────────────────────────────────────────


class DhanAdapter(BrokerAdapter):
    """dhanhq v2 adapter.

    Instrument key convention for Dhan: ``SEGMENT:SECURITY_ID`` (e.g.
    ``NSE_FNO:35000``) resolved from the Dhan scrip master at execution time.
    A bare value (legacy / numeric only) is treated as NSE_FNO with the raw
    security id. SENSEX (BSE) is routed with ``BSE_FNO``.
    """

    @staticmethod
    def _parse_instrument(instrument_key: str):
        key = str(instrument_key or "")
        if ":" in key:
            seg, sid = key.split(":", 1)
            seg = (seg or "NSE_FNO").upper()
            if seg not in ("NSE_FNO", "BSE_FNO"):
                seg = "NSE_FNO"
        else:
            seg, sid = "NSE_FNO", key
        return seg, sid

    def _dhan(self):
        from dhanhq import dhanhq, DhanContext

        return dhanhq(
            DhanContext(
                client_id=self.profile.dhan_client_id,
                access_token=self.profile.dhan_access_token,
            )
        )

    @staticmethod
    def _product_code(product: str):
        from dhanhq import dhanhq as DhanHQ

        # Dhan: INTRA = intraday; MARGIN = F&O carry-forward (NRML equivalent)
        if (product or "MIS").upper() == "NRML":
            return getattr(DhanHQ, "MARGIN", "MARGIN")
        return DhanHQ.INTRA

    def place_market_buy(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        from dhanhq import dhanhq as DhanHQ

        dhan = self._dhan()
        seg, sid = self._parse_instrument(instrument_key)
        result = dhan.place_order(
            security_id=sid,
            exchange_segment=seg,
            transaction_type=DhanHQ.BUY,
            quantity=qty,
            order_type=DhanHQ.MARKET,
            product_type=self._product_code(product),
            price=0,
        )
        return str(result.get("data", {}).get("orderId", ""))

    def place_market_sell(self, instrument_key: str, qty: int, product: str = "MIS", tag: str | None = None) -> str:
        from dhanhq import dhanhq as DhanHQ

        dhan = self._dhan()
        seg, sid = self._parse_instrument(instrument_key)
        result = dhan.place_order(
            security_id=sid,
            exchange_segment=seg,
            transaction_type=DhanHQ.SELL,
            quantity=qty,
            order_type=DhanHQ.MARKET,
            product_type=self._product_code(product),
            price=0,
        )
        return str(result.get("data", {}).get("orderId", ""))

    def place_sl_sell(
        self, instrument_key: str, qty: int, trigger_price: float, limit_price: float,
        product: str = "MIS", tag: str | None = None,
    ) -> str:
        from dhanhq import dhanhq as DhanHQ

        dhan = self._dhan()
        seg, sid = self._parse_instrument(instrument_key)
        # STOP_LOSS_MARKET (SLM): trigger-then-market SL fills in fast F&O
        # where a stop-limit (STOP_LOSS) could gap past and never fill.
        result = dhan.place_order(
            security_id=sid,
            exchange_segment=seg,
            transaction_type=DhanHQ.SELL,
            quantity=qty,
            order_type=getattr(DhanHQ, "SLM", "STOP_LOSS_MARKET"),
            product_type=self._product_code(product),
            price=0,
            trigger_price=trigger_price,
        )
        return str(result.get("data", {}).get("orderId", ""))

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._dhan().cancel_order(order_id)
            return True
        except Exception as e:
            logger.error("Dhan cancel_order error: %s", e)
            return False

    def get_ltp(self, instrument_key: str) -> float | None:
        try:
            seg, sid = self._parse_instrument(instrument_key)
            result = self._dhan().quote_data({seg: [int(sid)]})
            data = result.get("data") or {}
            row = data.get(str(sid)) or data.get(str(int(sid))) or {}
            val = row.get("lastPrice") or row.get("last_price")
            return float(val) if val not in (None, "") else None
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            data = self._dhan().get_fund_limits()
            body = data.get("data") or {}
            avail = body.get("data", {}).get("availabelBalance") or body.get("availabelBalance", 0)
            return {"available": float(avail), "used": 0}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            result = self._dhan().get_positions()
            return result.get("data", []) or []
        except Exception:
            return []


# ── Fyers ────────────────────────────────────────────────────────────────────


class FyersAdapter(BrokerAdapter):
    """Fyers API v3 adapter."""

    def _client(self):
        from fyers_apiv3 import fyersModel
        return fyersModel.FyersModel(
            client_id=self.profile.fyers_app_id,
            is_async=False,
            token=self.profile.fyers_access_token,
            log_path="",
        )

    def _fyers_symbol(self, instrument_key: str) -> str:
        # Convert Upstox-style key or plain symbol to Fyers format: NSE:NIFTY26JULCE23500
        return instrument_key if ":" in instrument_key else f"NSE:{instrument_key}"

    def place_market_buy(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        data = {
            "symbol": self._fyers_symbol(instrument_key),
            "qty": qty,
            "type": 2,          # Market
            "side": 1,          # Buy
            "productType": "INTRADAY",
            "limitPrice": 0,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        result = self._client().place_order(data=data)
        return str(result.get("id", ""))

    def place_market_sell(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        data = {
            "symbol": self._fyers_symbol(instrument_key),
            "qty": qty,
            "type": 2,          # Market
            "side": -1,         # Sell
            "productType": "INTRADAY",
            "limitPrice": 0,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        result = self._client().place_order(data=data)
        return str(result.get("id", ""))

    def place_sl_sell(self, instrument_key: str, qty: int, trigger_price: float, limit_price: float, tag: str | None = None) -> str:
        data = {
            "symbol": self._fyers_symbol(instrument_key),
            "qty": qty,
            "type": 4,          # Stop-Limit
            "side": -1,         # Sell
            "productType": "INTRADAY",
            "limitPrice": limit_price,
            "stopPrice": trigger_price,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
        }
        result = self._client().place_order(data=data)
        return str(result.get("id", ""))

    def cancel_order(self, order_id: str) -> bool:
        try:
            result = self._client().cancel_order(data={"id": order_id})
            return result.get("s") == "ok"
        except Exception as e:
            logger.error("Fyers cancel_order error: %s", e)
            return False

    def get_ltp(self, instrument_key: str) -> float | None:
        try:
            result = self._client().quotes(data={"symbols": self._fyers_symbol(instrument_key)})
            return result.get("d", [{}])[0].get("v", {}).get("lp")
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            result = self._client().funds()
            fund_limit = result.get("fund_limit", [])
            avail = next((x.get("equityAmount", 0) for x in fund_limit if x.get("title") == "Available Balance"), 0)
            return {"available": float(avail), "used": 0}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            result = self._client().positions()
            return result.get("netPositions", []) or []
        except Exception:
            return []


# ── Angel One (SmartAPI) ─────────────────────────────────────────────────────


class AngelOneAdapter(BrokerAdapter):
    """Angel One SmartAPI adapter (smartapi-python installed)."""

    def _smartapi(self):
        from SmartApi import SmartConnect
        import pyotp
        obj = SmartConnect(api_key=self.profile.angel_one_api_key)
        totp = pyotp.TOTP(self.profile.angel_one_totp_secret).now() if self.profile.angel_one_totp_secret else ""
        if not self.profile.angel_one_access_token:
            data = obj.generateSession(
                self.profile.angel_one_client_id,
                self.profile.angel_one_pin,
                totp,
            )
            token = data.get("data", {}).get("jwtToken", "")
            if token:
                self.profile.angel_one_access_token = token
                self.profile.save(update_fields=["angel_one_access_token", "angel_one_connected_at"])
        else:
            obj.setAccessToken(self.profile.angel_one_access_token)
        return obj

    def _angel_order(self, symbol_token: str, qty: int, txn_type: str, order_type: str = "MARKET",
                     price: float = 0, trigger_price: float = 0) -> str:
        order = {
            "variety": "NORMAL",
            "tradingsymbol": symbol_token,
            "symboltoken": symbol_token,
            "transactiontype": txn_type,
            "exchange": "NFO",
            "ordertype": order_type,
            "producttype": "INTRADAY",
            "duration": "DAY",
            "price": str(price),
            "squareoff": "0",
            "stoploss": "0",
            "quantity": str(qty),
            "triggerprice": str(trigger_price),
        }
        result = self._smartapi().placeOrder(order)
        return str(result.get("data", {}).get("orderid", ""))

    def place_market_buy(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        return self._angel_order(instrument_key, qty, "BUY")

    def place_market_sell(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        return self._angel_order(instrument_key, qty, "SELL")

    def place_sl_sell(self, instrument_key: str, qty: int, trigger_price: float, limit_price: float, tag: str | None = None) -> str:
        return self._angel_order(instrument_key, qty, "SELL", "STOPLOSS_LIMIT", limit_price, trigger_price)

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._smartapi().cancelOrder(order_id, "NORMAL")
            return True
        except Exception as e:
            logger.error("AngelOne cancel_order error: %s", e)
            return False

    def get_ltp(self, instrument_key: str) -> float | None:
        try:
            result = self._smartapi().ltpData("NFO", instrument_key, instrument_key)
            return result.get("data", {}).get("ltp")
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            result = self._smartapi().rmsLimit()
            data = result.get("data", {})
            avail = data.get("availablecash", 0)
            used = data.get("utiliseddebits", 0)
            return {"available": float(avail), "used": float(used)}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            result = self._smartapi().position()
            return result.get("data", []) or []
        except Exception:
            return []


# ── ICICI Breeze ─────────────────────────────────────────────────────────────


class ICICIBreezeAdapter(BrokerAdapter):
    """ICICI Direct Breeze Connect adapter."""

    def _breeze(self):
        from breeze_connect import BreezeConnect
        breeze = BreezeConnect(api_key=self.profile.icici_api_key)
        breeze.generate_session(
            api_secret=self.profile.icici_api_secret,
            session_token=self.profile.icici_access_token,
        )
        return breeze

    def place_market_buy(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        result = self._breeze().place_order(
            stock_code=instrument_key,
            exchange_code="NFO",
            product="options",
            action="buy",
            order_type="market",
            quantity=qty,
            price="0",
            validity="day",
        )
        return str(result.get("Success", {}).get("order_id", ""))

    def place_market_sell(self, instrument_key: str, qty: int, tag: str | None = None) -> str:
        result = self._breeze().place_order(
            stock_code=instrument_key,
            exchange_code="NFO",
            product="options",
            action="sell",
            order_type="market",
            quantity=qty,
            price="0",
            validity="day",
        )
        return str(result.get("Success", {}).get("order_id", ""))

    def place_sl_sell(self, instrument_key: str, qty: int, trigger_price: float, limit_price: float, tag: str | None = None) -> str:
        result = self._breeze().place_order(
            stock_code=instrument_key,
            exchange_code="NFO",
            product="options",
            action="sell",
            order_type="stop_loss",
            quantity=qty,
            price=str(limit_price),
            stoploss=str(trigger_price),
            validity="day",
        )
        return str(result.get("Success", {}).get("order_id", ""))

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._breeze().cancel_order(exchange_code="NFO", order_id=order_id)
            return True
        except Exception as e:
            logger.error("ICICI cancel_order error: %s", e)
            return False

    def get_ltp(self, instrument_key: str) -> float | None:
        try:
            result = self._breeze().get_quotes(stock_code=instrument_key, exchange_code="NFO")
            return result.get("Success", [{}])[0].get("last_rate")
        except Exception:
            return None

    def get_margins(self) -> dict:
        try:
            result = self._breeze().get_margin(exchange_code="NFO")
            data = result.get("Success", [{}])[0]
            return {"available": float(data.get("available_margin", 0)), "used": float(data.get("utilised_margin", 0))}
        except Exception:
            return {"available": 0, "used": 0}

    def get_positions(self) -> list[dict]:
        try:
            result = self._breeze().get_portfolio_positions()
            return result.get("Success", []) or []
        except Exception:
            return []


# ── Factory ──────────────────────────────────────────────────────────────────


def get_broker_adapter(profile) -> BrokerAdapter:
    """Return the right adapter for a user's active broker selection."""
    broker = getattr(profile, "broker", "upstox")
    if broker == "kite":
        return KiteAdapter(profile)
    if broker == "dhan":
        return DhanAdapter(profile)
    if broker == "fyers":
        return FyersAdapter(profile)
    if broker == "angelone":
        return AngelOneAdapter(profile)
    if broker == "icici":
        return ICICIBreezeAdapter(profile)
    return UpstoxAdapter(profile)
