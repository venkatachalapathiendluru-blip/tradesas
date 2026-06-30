"""
Institutional Data Engine (IDE)

Aggregates participant-level OI data from NSE to produce an Institutional
Sentiment Score (0-100) with label: Strong Bullish / Bullish / Neutral /
Bearish / Strong Bearish.

Data sources:
  1. NSE participant OI CSV (EOD, downloaded daily at 4:30 PM)
     → InstitutionalOISnapshot model (DB)
  2. Option chain cache (oc:{index}) → PCR, ce_wall, pe_wall, total OI
  3. MarketRecord (DB) → previous day OHLC for price comparison
  4. Django cache spot → current price

Feature flag: settings.IDE_ENABLED (default True)
Zero impact on signal engine, CE/PE logic, or API contracts.
"""

from __future__ import annotations

import csv
import io
import logging
import time
from datetime import date, timedelta
from typing import Dict, List, Optional, Tuple

from django.conf import settings

from .institutional_scoring import (
    OI_BUILDUP_DIRECTION,
    OI_BUILDUP_LABELS,
    classify_oi_buildup,
    compute_institutional_sentiment_score,
    sentiment_label,
)

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

_NSE_PARTICIPANT_URL = (
    "https://archives.nseindia.com/content/nsccl/" "fao_participant_oi_{date}.csv"
)
_NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,text/plain,*/*;q=0.9",
    "Referer": "https://www.nseindia.com/",
    "Accept-Language": "en-US,en;q=0.9",
}

_IDE_RESULT_TTL = 5 * 60  # 5-minute result cache
_IDE_CACHE: Dict[str, Tuple[float, Dict]] = {}


def _is_enabled() -> bool:
    return getattr(settings, "IDE_ENABLED", True)


# ─────────────────────────────────────────────────────────────────────────────
# NSE Participant CSV Download & Parse
# ─────────────────────────────────────────────────────────────────────────────


def _parse_participant_csv(text: str) -> List[Dict]:
    """
    Parse NSE fao_participant_oi CSV.

    Expected CSV columns:
      Participant Type | Future Index Long | Future Index Short |
      Future Stock Long | Future Stock Short |
      Option Index Call Long | Option Index Call Short |
      Option Index Put Long  | Option Index Put Short  |
      Option Stock Call Long | Option Stock Call Short |
      Option Stock Put Long  | Option Stock Put Short

    Returns list of dicts with normalised integer fields.
    """
    rows: List[Dict] = []
    reader = csv.DictReader(io.StringIO(text.strip()))
    for row in reader:
        participant = (row.get("Participant Type") or "").strip().upper()
        if participant not in ("FII", "DII", "CLIENT", "PRO"):
            continue

        def _int(key: str) -> int:
            try:
                return int(str(row.get(key, 0) or 0).replace(",", "") or 0)
            except (ValueError, TypeError):
                return 0

        rows.append(
            {
                "participant": participant,
                "fut_index_long": _int("Future Index Long"),
                "fut_index_short": _int("Future Index Short"),
                "fut_stock_long": _int("Future Stock Long"),
                "fut_stock_short": _int("Future Stock Short"),
                "opt_idx_call_long": _int("Option Index Call Long"),
                "opt_idx_call_short": _int("Option Index Call Short"),
                "opt_idx_put_long": _int("Option Index Put Long"),
                "opt_idx_put_short": _int("Option Index Put Short"),
            }
        )
    return rows


def download_participant_data(trade_date: date | None = None) -> bool:
    """
    Download NSE participant OI CSV for trade_date and persist to DB.
    Called by Celery task at 5:30 PM weekdays.
    Returns True on success.
    """
    if trade_date is None:
        trade_date = date.today()

    date_str = trade_date.strftime("%d%m%Y")
    url = _NSE_PARTICIPANT_URL.format(date=date_str)

    try:
        import requests

        resp = requests.get(url, headers=_NSE_HEADERS, timeout=20)
        if resp.status_code != 200:
            logger.warning(
                "IDE: NSE participant download HTTP %s for %s",
                resp.status_code,
                date_str,
            )
            return False

        rows = _parse_participant_csv(resp.text)
        if not rows:
            logger.warning(
                "IDE: NSE participant CSV empty or unparseable for %s", date_str
            )
            return False

        from marketdata.models import InstitutionalOISnapshot

        for row in rows:
            InstitutionalOISnapshot.objects.update_or_create(
                date=trade_date,
                participant=row["participant"],
                defaults={k: v for k, v in row.items() if k != "participant"},
            )

        logger.info("IDE: Saved %d participant rows for %s", len(rows), date_str)
        return True

    except Exception as exc:
        logger.warning("IDE: NSE participant download failed for %s: %s", date_str, exc)
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Data Fetch Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _get_latest_participant_data() -> Dict[str, Dict]:
    """
    Load the most recent participant OI snapshot from DB.
    Returns {participant_upper: {field: value}} for FII, DII, CLIENT, PRO.
    Falls back gracefully to all-zeros if no data.
    """
    empty = {p: _zero_participant() for p in ("FII", "DII", "CLIENT", "PRO")}
    try:
        from marketdata.models import InstitutionalOISnapshot

        # Last 5 trading days window
        cutoff = date.today() - timedelta(days=5)
        latest = (
            InstitutionalOISnapshot.objects.filter(date__gte=cutoff)
            .order_by("-date")
            .first()
        )
        if not latest:
            return empty

        rows = InstitutionalOISnapshot.objects.filter(date=latest.date)
        result: Dict[str, Dict] = {}
        for row in rows:
            result[row.participant.upper()] = {
                "fut_index_long": row.fut_index_long,
                "fut_index_short": row.fut_index_short,
                "fut_stock_long": row.fut_stock_long,
                "fut_stock_short": row.fut_stock_short,
                "opt_idx_call_long": row.opt_idx_call_long,
                "opt_idx_call_short": row.opt_idx_call_short,
                "opt_idx_put_long": row.opt_idx_put_long,
                "opt_idx_put_short": row.opt_idx_put_short,
                "data_date": latest.date.isoformat(),
            }
        # Ensure all 4 participants present
        for p in ("FII", "DII", "CLIENT", "PRO"):
            result.setdefault(p, _zero_participant())
        return result
    except Exception as exc:
        logger.debug("IDE: participant DB read failed: %s", exc)
        return empty


def _zero_participant() -> Dict:
    return {
        k: 0
        for k in (
            "fut_index_long",
            "fut_index_short",
            "fut_stock_long",
            "fut_stock_short",
            "opt_idx_call_long",
            "opt_idx_call_short",
            "opt_idx_put_long",
            "opt_idx_put_short",
        )
    }


def _get_chain_data(index: str) -> Dict:
    """
    Read cached option chain data for the index.
    Returns dict with: spot, pcr, ce_wall, pe_wall, total_call_oi, total_put_oi.
    """
    empty = {
        "spot": 0.0,
        "pcr": 0.0,
        "ce_wall": None,
        "pe_wall": None,
        "total_call_oi": 0,
        "total_put_oi": 0,
    }
    try:
        # L1: in-process memory cache
        from optionchain.data_cache import get as dc_get

        data = dc_get(index)
        if not data:
            # L2: Redis
            from django.core.cache import cache

            data = cache.get(f"oc:{index.upper()}")
        if not data:
            return empty
        return {
            "spot": float(data.get("spot") or 0),
            "pcr": float(data.get("pcr") or 0),
            "ce_wall": data.get("ce_wall"),  # max call OI strike
            "pe_wall": data.get("pe_wall"),  # max put OI strike
            "total_call_oi": int(data.get("total_call_oi") or 0),
            "total_put_oi": int(data.get("total_put_oi") or 0),
        }
    except Exception as exc:
        logger.debug("IDE: chain data read failed for %s: %s", index, exc)
        return empty


def _get_prev_day_close(index: str) -> Tuple[float, int]:
    """
    Returns (prev_close_price, prev_total_oi) from MarketRecord.
    OI field falls back to 0 (not stored in MarketRecord — use participant data).
    """
    try:
        from marketdata.models import MarketRecord

        rec = MarketRecord.objects.filter(index__iexact=index).order_by("-date").first()
        if rec:
            return float(rec.close or 0), 0
    except Exception as exc:
        logger.debug("IDE: prev day close fetch failed: %s", exc)
    return 0.0, 0


def _compute_oi_trend(
    participants_today: Dict, participants_prev: Dict
) -> Tuple[float, int, int]:
    """
    Compute OI change % between today and yesterday's total index futures OI.
    Returns (oi_chg_pct, total_oi_today, total_oi_prev).
    """

    def _total_idx_oi(p: Dict) -> int:
        fii = p.get("FII", {})
        cli = p.get("CLIENT", {})
        dii = p.get("DII", {})
        pro = p.get("PRO", {})
        return sum(
            d.get("fut_index_long", 0) + d.get("fut_index_short", 0)
            for d in (fii, cli, dii, pro)
        )

    today_oi = _total_idx_oi(participants_today)
    prev_oi = _total_idx_oi(participants_prev)

    if prev_oi == 0:
        return 0.0, today_oi, prev_oi
    chg = (today_oi - prev_oi) / prev_oi * 100
    return chg, today_oi, prev_oi


def _get_prev_participant_data() -> Dict[str, Dict]:
    """Load the second-most-recent participant snapshot."""
    empty = {p: _zero_participant() for p in ("FII", "DII", "CLIENT", "PRO")}
    try:
        from marketdata.models import InstitutionalOISnapshot

        cutoff = date.today() - timedelta(days=7)
        dates = (
            InstitutionalOISnapshot.objects.filter(date__gte=cutoff)
            .values_list("date", flat=True)
            .distinct()
            .order_by("-date")
        )
        if len(dates) < 2:
            return empty
        prev_date = dates[1]
        rows = InstitutionalOISnapshot.objects.filter(date=prev_date)
        result: Dict[str, Dict] = {}
        for row in rows:
            result[row.participant.upper()] = {
                k: getattr(row, k)
                for k in (
                    "fut_index_long",
                    "fut_index_short",
                    "fut_stock_long",
                    "fut_stock_short",
                )
            }
        for p in ("FII", "DII", "CLIENT", "PRO"):
            result.setdefault(p, _zero_participant())
        return result
    except Exception:
        return empty


def _compute_monthly_pcr(index: str) -> float:
    """
    Estimate monthly PCR from HistoricalOptionSnapshot (last 4 trading days rolling).
    Falls back to 0 if insufficient data.
    """
    try:
        from marketdata.models import HistoricalOptionSnapshot

        cutoff = date.today() - timedelta(days=35)
        snaps = HistoricalOptionSnapshot.objects.filter(
            index__iexact=index, date__gte=cutoff
        ).order_by("-date")
        if not snaps.exists():
            return 0.0
        total_ce = sum(s.open_int for s in snaps if s.option_type == "CE")
        total_pe = sum(s.open_int for s in snaps if s.option_type == "PE")
        if total_ce == 0:
            return 0.0
        return round(total_pe / total_ce, 3)
    except Exception:
        return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Main Engine
# ─────────────────────────────────────────────────────────────────────────────


def run_ide(index: str) -> Dict:
    """
    Run the full Institutional Data Engine for one index.
    Returns a complete result dict. Never raises — errors produce Neutral fallback.
    """
    idx = index.upper()
    _empty = _empty_result(idx)

    try:
        # ── Participant data (FII / DII / Client / Pro) ───────────────────────
        p_today = _get_latest_participant_data()
        p_prev = _get_prev_participant_data()
        has_participant_data = any(
            p_today.get(p, {}).get("fut_index_long", 0)
            or p_today.get(p, {}).get("fut_index_short", 0)
            for p in ("FII", "CLIENT", "PRO")
        )

        fii = p_today.get("FII", {})
        client = p_today.get("CLIENT", {})
        pro = p_today.get("PRO", {})
        dii = p_today.get("DII", {})

        fii_idx_long = fii.get("fut_index_long", 0)
        fii_idx_short = fii.get("fut_index_short", 0)
        client_long = client.get("fut_index_long", 0)
        client_short = client.get("fut_index_short", 0)
        pro_long = pro.get("fut_index_long", 0)
        pro_short = pro.get("fut_index_short", 0)

        fii_long_short_ratio = (
            fii_idx_long / max(fii_idx_short, 1) if fii_idx_short else 0.0
        )

        # ── Option chain data ─────────────────────────────────────────────────
        chain = _get_chain_data(idx)
        spot = chain["spot"]
        weekly_pcr = chain["pcr"]
        ce_wall = chain["ce_wall"]
        pe_wall = chain["pe_wall"]
        total_call_oi = chain["total_call_oi"]
        total_put_oi = chain["total_put_oi"]

        # ── Monthly PCR (from historical data) ────────────────────────────────
        monthly_pcr = _compute_monthly_pcr(idx)

        # ── OI Momentum ───────────────────────────────────────────────────────
        oi_chg_pct, oi_today, oi_prev = _compute_oi_trend(p_today, p_prev)

        # ── OI Build-up (index futures aggregate) ─────────────────────────────
        prev_close, _ = _get_prev_day_close(idx)
        oi_buildup = classify_oi_buildup(
            current_oi=oi_today,
            prev_oi=oi_prev,
            current_price=spot,
            prev_price=prev_close,
        )
        price_chg_pct = (spot - prev_close) / prev_close * 100 if prev_close else 0.0

        # ── Compute score ─────────────────────────────────────────────────────
        score, sentiment, drivers = compute_institutional_sentiment_score(
            fii_idx_long=fii_idx_long,
            fii_idx_short=fii_idx_short,
            client_long=client_long,
            client_short=client_short,
            pro_long=pro_long,
            pro_short=pro_short,
            oi_buildup=oi_buildup,
            weekly_pcr=weekly_pcr,
            monthly_pcr=monthly_pcr,
            oi_chg_pct=oi_chg_pct,
            price_chg_pct=price_chg_pct,
            current_price=spot,
            max_call_oi_strike=float(ce_wall) if ce_wall else None,
            max_put_oi_strike=float(pe_wall) if pe_wall else None,
        )

        # ── Build detailed participant table ──────────────────────────────────
        participant_table = []
        for pname, pdata in (
            ("FII", fii),
            ("DII", dii),
            ("CLIENT", client),
            ("PRO", pro),
        ):
            il = pdata.get("fut_index_long", 0)
            is_ = pdata.get("fut_index_short", 0)
            net = il - is_
            participant_table.append(
                {
                    "participant": pname,
                    "fut_idx_long": il,
                    "fut_idx_short": is_,
                    "net": net,
                    "long_short_ratio": round(il / max(is_, 1), 2) if is_ else 0.0,
                }
            )

        # ── OI build-up per type ──────────────────────────────────────────────
        oi_buildups = {
            "index_futures": {
                "type": oi_buildup,
                "label": OI_BUILDUP_LABELS.get(oi_buildup, oi_buildup),
                "direction": OI_BUILDUP_DIRECTION.get(oi_buildup, "NEUTRAL"),
            }
        }

        data_date = fii.get("data_date") or date.today().isoformat()

        return {
            "index": idx,
            "score": score,
            "sentiment": sentiment,
            "drivers": drivers,
            # Participant data
            "fii_long_short_ratio": round(fii_long_short_ratio, 2),
            "fii_idx_long": fii_idx_long,
            "fii_idx_short": fii_idx_short,
            "fii_net": fii_idx_long - fii_idx_short,
            "participant_table": participant_table,
            "has_participant_data": has_participant_data,
            "data_date": data_date,
            # PCR
            "pcr": {
                "weekly": round(weekly_pcr, 3),
                "monthly": round(monthly_pcr, 3) if monthly_pcr else None,
                "current": round(weekly_pcr, 3),
            },
            # OI build-up
            "oi_buildups": oi_buildups,
            "oi_buildup": oi_buildup,
            "oi_buildup_label": OI_BUILDUP_LABELS.get(oi_buildup, oi_buildup),
            "oi_chg_pct": round(oi_chg_pct, 2),
            "price_chg_pct": round(price_chg_pct, 2),
            # OI concentration
            "oi_concentration": {
                "ce_wall": ce_wall,
                "pe_wall": pe_wall,
                "total_call_oi": total_call_oi,
                "total_put_oi": total_put_oi,
                "current_price": round(spot, 2),
            },
            # Meta
            "error": None,
        }

    except Exception as exc:
        logger.warning("IDE run_ide(%s) failed: %s", index, exc, exc_info=True)
        result = _empty.copy()
        result["error"] = str(exc)
        return result


def get_ide_result(index: str) -> Dict:
    """Cached wrapper around run_ide — recomputes every _IDE_RESULT_TTL seconds."""
    if not _is_enabled():
        return _empty_result(index.upper())

    idx = index.upper()
    now = time.time()
    cached = _IDE_CACHE.get(idx)
    if cached and (now - cached[0]) < _IDE_RESULT_TTL:
        return cached[1]

    result = run_ide(idx)
    _IDE_CACHE[idx] = (now, result)
    return result


def invalidate_cache(index: str | None = None) -> None:
    if index:
        _IDE_CACHE.pop(index.upper(), None)
    else:
        _IDE_CACHE.clear()


def _empty_result(index: str) -> Dict:
    return {
        "index": index,
        "score": 50,
        "sentiment": "Neutral",
        "drivers": [],
        "fii_long_short_ratio": 0.0,
        "fii_idx_long": 0,
        "fii_idx_short": 0,
        "fii_net": 0,
        "participant_table": [],
        "has_participant_data": False,
        "data_date": date.today().isoformat(),
        "pcr": {"weekly": 0.0, "monthly": None, "current": 0.0},
        "oi_buildups": {},
        "oi_buildup": "UNCHANGED",
        "oi_buildup_label": "Unchanged",
        "oi_chg_pct": 0.0,
        "price_chg_pct": 0.0,
        "oi_concentration": {
            "ce_wall": None,
            "pe_wall": None,
            "total_call_oi": 0,
            "total_put_oi": 0,
            "current_price": 0.0,
        },
        "error": None,
    }
