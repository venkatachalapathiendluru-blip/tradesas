"""
Futures Audit Service — PMS-compliant immutable trade event logging.

Never modifies rows after creation. All callers use write_audit_event().
"""
import logging
from typing import Optional

logger = logging.getLogger(__name__)


def write_audit_event(
    event_type: str,
    *,
    position=None,
    user=None,
    instrument: str = "",
    direction: str = "",
    lots: int = 0,
    price: float = 0.0,
    detail: Optional[dict] = None,
    is_paper: bool = True,
) -> None:
    """
    Append one row to FuturesAuditLog. Never raises — failures are logged and swallowed
    so audit errors never disrupt the trading execution path.

    Usage:
        write_audit_event("OPENED", position=pos, user=pos.user,
                          detail={"strategy": pos.strategy_name, "signal_confidence": 72})
        write_audit_event("FUND_CLIENT_ADD", user=request.user,
                          detail={"client_name": "Ramesh K", "capital": 200000})
    """
    try:
        from autotrade.models import FuturesAuditLog

        # Derive common fields from position if not explicitly supplied
        if position is not None:
            instrument = instrument or getattr(position, "instrument", "")
            direction = direction or getattr(position, "direction", "")
            lots = lots or getattr(position, "lots", 0)
            is_paper = getattr(position, "is_paper", True)
            if not user:
                user = getattr(position, "user", None)

        FuturesAuditLog.objects.create(
            event_type=event_type,
            position=position,
            user=user,
            instrument=instrument,
            direction=direction,
            lots=lots,
            price=price,
            detail=detail or {},
            is_paper=is_paper,
        )
    except Exception as exc:
        logger.error("FuturesAuditLog write failed [%s]: %s", event_type, exc, exc_info=True)
