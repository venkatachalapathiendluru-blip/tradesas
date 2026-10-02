"""
GET /api/v2/sniper/intraday/{index}
Same engine as the Django card (/sniper/intraday/api/) but served by FastAPI
for the React SniperPage. Reads the same Redis-backed state → no divergence.
Signal-only — never places orders.
"""

from fastapi import APIRouter, Path
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/api/v2/sniper", tags=["sniper"])

_VALID = ("NIFTY", "SENSEX", "BANKNIFTY")


@router.get("/intraday/{index}")
async def sniper_intraday(
    index: str = Path(..., description="Index (NIFTY/SENSEX/BANKNIFTY)"),
):
    index = index.upper()
    if index not in _VALID:
        index = "NIFTY"

    def _run():
        from sniper.intraday.engine import compute_intraday_sniper

        return compute_intraday_sniper(index)

    return await run_in_threadpool(_run)