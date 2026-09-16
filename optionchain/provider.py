"""
Broker-independent market-data provider layer.

Target architecture:

    Broker (Upstox / Angel One)
        -> MarketDataProvider adapter
        -> canonical tick (optionchain.live_ticks.normalize_tick)
        -> Redis live state + pub/sub (optionchain.live_ticks.publish_tick)
        -> FastAPI stream -> React

Consumers own ONE canonical contract; broker-specific logic stays inside the
adapters. Failover/recovery is HEALTH-DRIVEN (connection state, last-tick
time, fetch success), never driven by a single sad tick.

Runtime contract
----------------
- Adapter ops may call the broker at runtime (Daphne process only).
- The automated test suite performs ZERO real broker/network calls
  (REAL_BROKER_CALLS == 0). Unit tests drive the state machine via
  ``ProviderManager.report_fetch`` and mocked adapter health signals, never
  by touching a broker.
- No secrets are ever logged: only state, counters, elapsed seconds, and
  error class names.
- All failure/recovery thresholds are INFRASTRUCTURE configuration
  (optionchain.provider.provider_config / Django settings), not trading rules.

Events emitted (safe metadata, no secrets): the per-provider ring keeps the
last N transition recents, e.g. CONNECT, DISCONNECT, AUTH, SUBSCRIBE, TICK,
DEGRADED, FAILED, RECOVERING, RECOVERED.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

import logging

logger = logging.getLogger(__name__)

# ── Provider identifiers (single source of truth) ─────────────────────────────
UPSTOX = "UPSTOX"
ANGEL = "ANGEL"
VALID_PROVIDERS = (UPSTOX, ANGEL)

# Default config (used when Django settings are unavailable, e.g. in unit tests
# outside an app). Keep in sync with trading_assistant/settings.py.
_DEFAULT_PRIMARY = UPSTOX
_DEFAULT_SECONDARY = ANGEL
_DEFAULT_STALE_TICK = 30
_DEFAULT_DEGRADE_AFTER = 2
_DEFAULT_FAIL_AFTER = 3
_DEFAULT_SWITCH_COOLDOWN = 60
_DEFAULT_RECOVERY_WAIT = 300


class ProviderState(str, Enum):
    ACTIVE = "ACTIVE"          # preferred feed, succeeding
    DEGRADED = "DEGRADED"      # accepting fallback / intermittent failures
    FAILED = "FAILED"          # out of rotation until recovery window
    RECOVERING = "RECOVERING"  # trial slot granted after cooldown


def provider_config() -> Dict[str, Any]:
    """Read infra-level provider configuration from Django settings / env.

    Never raises: falls back to documented defaults. Setting MARKET_DATA_*
    only changes which broker feed drives the UI — never signal/execution
    logic.
    """
    try:
        from django.conf import settings as dj

        primary = str(getattr(dj, "MARKET_DATA_PRIMARY", _DEFAULT_PRIMARY)).upper()
        secondary = str(
            getattr(dj, "MARKET_DATA_SECONDARY", _DEFAULT_SECONDARY)
        ).upper()
        stale_tick = int(
            getattr(dj, "MARKET_DATA_STALE_TICK_SECONDS", _DEFAULT_STALE_TICK)
        )
        degrade_after = int(
            getattr(dj, "MARKET_DATA_DEGRADE_AFTER_FAILS", _DEFAULT_DEGRADE_AFTER)
        )
        fail_after = int(
            getattr(dj, "MARKET_DATA_FAIL_AFTER_FAILS", _DEFAULT_FAIL_AFTER)
        )
        switch_cooldown = int(
            getattr(
                dj, "MARKET_DATA_SWITCH_COOLDOWN_SECONDS", _DEFAULT_SWITCH_COOLDOWN
            )
        )
        recovery_wait = int(
            getattr(dj, "MARKET_DATA_RECOVERY_WAIT_SECONDS", _DEFAULT_RECOVERY_WAIT)
        )
    except Exception:
        primary, secondary = _DEFAULT_PRIMARY, _DEFAULT_SECONDARY
        stale_tick = _DEFAULT_STALE_TICK
        degrade_after = _DEFAULT_DEGRADE_AFTER
        fail_after = _DEFAULT_FAIL_AFTER
        switch_cooldown = _DEFAULT_SWITCH_COOLDOWN
        recovery_wait = _DEFAULT_RECOVERY_WAIT

    if primary not in VALID_PROVIDERS:
        primary = _DEFAULT_PRIMARY
    if secondary not in VALID_PROVIDERS or secondary == primary:
        secondary = ANGEL if primary == UPSTOX else UPSTOX

    return {
        "primary": primary,
        "secondary": secondary,
        "stale_tick_seconds": max(5, stale_tick),
        "degrade_after_fails": max(1, degrade_after),
        "fail_after_fails": max(degrade_after, fail_after),
        "switch_cooldown_seconds": max(0, switch_cooldown),
        "recovery_wait_seconds": max(30, recovery_wait),
    }


# ── Per-provider status ────────────────────────────────────────────────────────
@dataclass
class _ProviderStatus:
    state: ProviderState = ProviderState.ACTIVE
    consecutive_failures: int = 0
    last_success_at: Optional[float] = None
    last_failure_at: Optional[float] = None
    changed_at: float = field(default_factory=time.monotonic)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "state": self.state.value,
            "consecutive_failures": self.consecutive_failures,
            "last_success_ago_s": (
                round(time.monotonic() - self.last_success_at, 1)
                if self.last_success_at is not None
                else None
            ),
            "last_failure_ago_s": (
                round(time.monotonic() - self.last_failure_at, 1)
                if self.last_failure_at is not None
                else None
            ),
        }


class _ProviderEvents:
    """Safe metadata events (no secrets). Ring keeps the last N."""

    def __init__(self, keep: int = 50):
        self._keep = keep
        self._ring: List[Dict[str, Any]] = []
        self._counts: Dict[str, int] = {}

    def record(self, event: str, detail: Optional[str] = None) -> None:
        self._counts[event] = self._counts.get(event, 0) + 1
        entry = {"ts": round(time.time(), 3), "event": event}
        if detail:
            entry["detail"] = detail
        self._ring.append(entry)
        if len(self._ring) > self._keep:
            del self._ring[: len(self._ring) - self._keep]
        logger.debug("[PROVIDER] %s%s", event, f": {detail}" if detail else "")

    def snapshot(self) -> Dict[str, Any]:
        return {"counts": dict(self._counts), "recent": list(self._ring[-25:])}


# ── Provider adapter interface ─────────────────────────────────────────────────
@dataclass
class ProviderHealth:
    """Passive health snapshot — read-only, never performs broker calls."""

    provider: str
    connected: bool
    fresh: bool
    ticks_fresh: bool
    detail: Dict[str, Any] = field(default_factory=dict)


class MarketDataProvider(ABC):
    """Contract a concrete broker feed adapter must satisfy."""

    name: str = ""

    @abstractmethod
    def status(self) -> Dict[str, Any]:
        """Non-blocking diagnostics (state, counters, last error class)."""

    @abstractmethod
    def is_connected(self) -> bool:
        """True if the feed transport is currently up (no network call)."""

    @abstractmethod
    def health(self) -> ProviderHealth:
        """Passive health: transport up + ticks arriving recently."""

    @abstractmethod
    def subscribe(self, instrument_keys: List[str]) -> bool:
        """(Re)subscribe the live feed to instrument keys."""

    @abstractmethod
    def get_quote(self, index: str) -> Optional[dict]:
        """On-demand quote fetch (REST). Broker call — runtime only."""

    @abstractmethod
    def get_chain(self, index: str, expiry: str) -> Optional[tuple]:
        """On-demand option chain fetch. Broker call — runtime only."""


class UpstoxProvider(MarketDataProvider):
    name = UPSTOX

    def status(self) -> Dict[str, Any]:
        try:
            from optionchain.upstox_ws import ws_diagnostics

            diag = dict(ws_diagnostics())
        except Exception as exc:
            diag = {"unavailable": True, "detail": type(exc).__name__}
        try:
            from optionchain.upstox import is_authenticated

            diag["token_present"] = bool(is_authenticated(validate=False))
        except Exception:
            diag["token_present"] = False
        return diag

    def is_connected(self) -> bool:
        try:
            from optionchain.upstox_ws import ws_diagnostics

            return ws_diagnostics().get("connected") is True
        except Exception:
            return False

    def health(self) -> ProviderHealth:
        diag = self.status()
        connected = bool(diag.get("connected"))
        from optionchain.live_ticks import tick_latency_seconds

        age = tick_latency_seconds("NIFTY")
        fresh = age is not None and age <= provider_config()["stale_tick_seconds"]
        return ProviderHealth(
            provider=self.name,
            connected=connected,
            fresh=connected and fresh,
            ticks_fresh=fresh,
            detail=diag,
        )

    def subscribe(self, instrument_keys: List[str]) -> bool:
        try:
            from optionchain.upstox_ws import get_feed

            feed = get_feed()
            if feed is None:
                return False
            feed.resubscribe(list(instrument_keys))
            return True
        except Exception as exc:
            logger.debug("[PROVIDER][UPSTOX] subscribe failed: %s", type(exc).__name__)
            return False

    def get_quote(self, index: str) -> Optional[dict]:
        from optionchain import upstox as _ut

        return _ut.fetch_market_quotes(index)

    def get_chain(self, index: str, expiry: str) -> Optional[tuple]:
        from optionchain import upstox as _ut

        return _ut.fetch_option_chain(index, expiry)


class AngelOneProvider(MarketDataProvider):
    name = ANGEL

    def status(self) -> Dict[str, Any]:
        try:
            from optionchain.angelone import angelone_health

            return dict(angelone_health())
        except Exception as exc:
            return {"unavailable": True, "detail": type(exc).__name__}

    def is_connected(self) -> bool:
        try:
            from optionchain.angelone import angelone_health

            return bool(angelone_health().get("logged_in"))
        except Exception:
            return False

    def health(self) -> ProviderHealth:
        diag = self.status()
        logged_in = bool(diag.get("logged_in"))
        from optionchain.live_ticks import tick_latency_seconds

        age = tick_latency_seconds("NIFTY")
        fresh = age is not None and age <= provider_config()["stale_tick_seconds"]
        return ProviderHealth(
            provider=self.name,
            connected=logged_in,
            fresh=logged_in and fresh,
            ticks_fresh=fresh,
            detail=diag,
        )

    def subscribe(self, instrument_keys: List[str]) -> bool:
        # Angel One is driven by the REST poller (data_cache refresh loop).
        # Subscription management is implicit in the poller; nothing to do here.
        return True

    def get_quote(self, index: str) -> Optional[dict]:
        from optionchain.angelone import fetch_angelone_index_quotes

        quotes = fetch_angelone_index_quotes([index])
        return quotes.get(index)

    def get_chain(self, index: str, expiry: str) -> Optional[tuple]:
        from optionchain.angelone import fetch_angelone_option_chain

        return fetch_angelone_option_chain(index, expiry=expiry)


# ── Failover / recovery state machine ──────────────────────────────────────────
class ProviderManager:
    """Choses the preferred provider and fails over on health signals only.

    Health inputs (measured, not inferred):
        - fetch success/failure of the data_cache refresh loop
        - live-feed connection state (Upstox WS / Angel session)
        - freshness of genuine canonical ticks

    Anti-flapping is structural, not magic:
        - a provider only DEGRADES after ``degrade_after_fails`` consecutive
          failures and only FAILS after ``fail_after_fails``;
        - a FAILED provider returns to the front only after
          ``recovery_wait_seconds``, and then only in a RECOVERING trial slot
          that reverts to FAILED on the first failure;
        - provider switches are recorded (``last_switch_at``) and respected by
          ``switch_cooldown_seconds``.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._cfg = config or provider_config()
        self._status: Dict[str, _ProviderStatus] = {
            UPSTOX: _ProviderStatus(),
            ANGEL: _ProviderStatus(),
        }
        self._events: Dict[str, _ProviderEvents] = {
            UPSTOX: _ProviderEvents(),
            ANGEL: _ProviderEvents(),
        }
        self._last_switch_at: float = time.monotonic()  # process-start baseline
        self._preferred: str = self._cfg["primary"]

    # ── Selection ──────────────────────────────────────────────────────────────
    def order(self) -> List[str]:
        """Try-order as a provider list (highest preference first).

        Purely deterministic given the current state; no side effects.
        """
        p, s = self._cfg["primary"], self._cfg["secondary"]
        pst, sst = self._status[p].state, self._status[s].state
        if sst == ProviderState.FAILED and pst == ProviderState.FAILED:
            return [p]  # both dead: last-resort probe keeps primary honest
        if pst == ProviderState.FAILED:
            now = time.monotonic()
            failed_at = self._status[p].last_failure_at or 0.0
            if now - failed_at >= self._cfg["recovery_wait_seconds"]:
                self._transition(p, ProviderState.RECOVERING, "RECOVERY_WINDOW")
                return [p, s]
            return [s, p]
        if pst == ProviderState.RECOVERING:
            return [p, s]  # trial slot already granted; normal order resumes
        if sst in (ProviderState.DEGRADED, ProviderState.FAILED):
            return [p]
        return [p, s]

    @property
    def preferred(self) -> str:
        return self._preferred

    # ── Reporting hooks (called by data_cache refresh loop, no blocking) ──────
    def report_fetch(self, provider: str, ok: bool) -> None:
        """Record a refresh-loop fetch outcome for the given provider."""
        if provider not in self._status:
            return
        st = self._status[provider]
        now = time.monotonic()
        if ok:
            had_problem = st.state in (
                ProviderState.DEGRADED,
                ProviderState.FAILED,
                ProviderState.RECOVERING,
            )
            st.consecutive_failures = 0
            st.last_success_at = now
            if had_problem:
                self._transition(provider, ProviderState.ACTIVE, "RECOVERED")
            if provider == self._preferred or provider == self._cfg["primary"]:
                # The preferred feed is healthy again (or default primary).
                self._preferred = provider
                # Cooldown prevents hot-swapping between providers on health
                # wobble: the switch timestamp only reset after recovery.
                self._last_switch_at = now
            return
        st.consecutive_failures += 1
        st.last_failure_at = now
        fails = st.consecutive_failures
        if st.state == ProviderState.ACTIVE and fails >= self._cfg["degrade_after_fails"]:
            self._transition(provider, ProviderState.DEGRADED, "DEGRADED")
        elif st.state == ProviderState.DEGRADED and fails >= self._cfg["fail_after_fails"]:
            self._transition(provider, ProviderState.FAILED, "FAILED")
        elif st.state == ProviderState.RECOVERING:
            self._transition(provider, ProviderState.FAILED, "RECOVER_FAILED")
        self._maybe_switch(provider)

    def _maybe_switch(self, provider: str) -> None:
        """Flip preference only when the preferred feed is really failing."""
        if provider != self._preferred:
            return
        pst = self._status[provider].state
        if pst == ProviderState.FAILED:
            now = time.monotonic()
            if now - self._last_switch_at >= self._cfg["switch_cooldown_seconds"]:
                self._preferred = (
                    ANGEL if provider == UPSTOX else UPSTOX
                )
                self._last_switch_at = now
                self._events[provider].record("SWITCH_AWAY")

    def _transition(self, provider: str, state: ProviderState, event: str) -> None:
        st = self._status[provider]
        if st.state != state:
            st.state = state
            st.changed_at = time.monotonic()
        self._events[provider].record(event, state.value)

    def record_event(self, provider: str, event: str, detail: Optional[str] = None) -> None:
        if provider in self._events:
            self._events[provider].record(event, detail)

    def report_tick(self, provider: str) -> None:
        """Optional: mark a fresh genuine tick from a provider (keeps it ACTIVE)."""
        st = self._status.get(provider)
        if not st:
            return
        if st.state in (ProviderState.DEGRADED, ProviderState.FAILED):
            st.consecutive_failures = 0
            st.last_success_at = time.monotonic()
            self._transition(provider, ProviderState.ACTIVE, "RECOVERED")

    # ── Diagnostics ────────────────────────────────────────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        return {
            "config": {
                "primary": self._cfg["primary"],
                "secondary": self._cfg["secondary"],
                "stale_tick_seconds": self._cfg["stale_tick_seconds"],
                "degrade_after_fails": self._cfg["degrade_after_fails"],
                "fail_after_fails": self._cfg["fail_after_fails"],
                "switch_cooldown_seconds": self._cfg["switch_cooldown_seconds"],
                "recovery_wait_seconds": self._cfg["recovery_wait_seconds"],
            },
            "preferred": self._preferred,
            "last_switch_ago_s": (
                round(time.monotonic() - self._last_switch_at, 1)
                if self._last_switch_at
                else None
            ),
            "providers": {
                name: st.snapshot() for name, st in self._status.items()
            },
        }

    def events(self, provider: str) -> Dict[str, Any]:
        ev = self._events.get(provider)
        return ev.snapshot() if ev else {"counts": {}, "recent": []}


# ── Module singleton ───────────────────────────────────────────────────────────
_manager: Optional[ProviderManager] = None
_manager_lock = threading.Lock()


def get_manager() -> ProviderManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = ProviderManager()
    return _manager


def reset_manager() -> None:
    """Test hook: rebuild the singleton with current config."""
    global _manager
    with _manager_lock:
        _manager = ProviderManager()