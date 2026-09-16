"""
accounts.account_deletion — Account deletion / anonymization (approved D1).

Implements the Data Retention Policy's account-deletion behaviour at the
application layer. Deleting a user:

  DELETED     user-owned TradeMemory (+ on-demand AI trade reviews derived
              from it), private journal entries, AutoTrade/CopiedTrade and
              FuturesPosition rows, AutoTrade profile (broker tokens),
              subscriptions, API tokens, referrals, outbound webhooks,
              per-user P&L snapshots, notes, and the Django auth User row.

  ANONYMIZED  UserAuditLog and FuturesAuditEvent keep their rows but the
              ``user`` FK is nulled (on_delete=SET_NULL) and token-like keys
              are scrubbed from their ``detail`` maps.

  RETAINED    Global market knowledge/history (TradeSignal rows, MarketRecord,
              HistoricalOptionSnapshot, VIX/indicator data, TrapEpisode,
              global events) and platform-level credentials (the shared
              option-chain Upstox token) are NOT touched — they are not
              user-owned and carry no per-user identifying data.

No retention periods are invented and no legal claims are made here; this is
documentation of system behaviour only.

Safety guard: deletion is REFUSED while the user holds any OPEN live
(non-paper) broker position — deleting the tracking rows and revoking the
broker token would orphan a real position at the broker with no monitor.
Close those positions first.
"""
from __future__ import annotations

import logging
from typing import Dict

from django.contrib.auth.models import User
from django.db import transaction

logger = logging.getLogger("accounts.account_deletion")

# Keys considered sensitive when found inside retained audit-log ``detail``
# maps (never store a live secret; scrub defensively on deletion).
_SENSITIVE_DETAIL_KEYS = (
    "token",
    "access_token",
    "refresh_token",
    "api_key",
    "apikey",
    "key",
    "secret",
    "password",
    "auth",
    "authorization",
    "authorization_header",
    "webhook_token",
)


class DeletionBlocked(Exception):
    """Raised when account deletion cannot proceed safely."""


class ActiveLivePositionsError(DeletionBlocked):
    """User still holds an OPEN live (non-paper) broker position."""


def _scrub_sensitive_keys(detail: dict) -> dict:
    """Return a copy of ``detail`` with sensitive-looking keys removed.

    Used only on RETAINED records (audit logs) so secrets never linger after
    account deletion. Recursively scrubs nested maps.
    """
    if not isinstance(detail, dict):
        return detail

    scrubbed: Dict = {}
    for k, v in detail.items():
        k_lower = str(k).lower()
        if any(s in k_lower for s in _SENSITIVE_DETAIL_KEYS):
            # Drop the value, keep the key as a redaction marker.
            scrubbed[k] = "<redacted>"
            continue
        if isinstance(v, dict):
            scrubbed[k] = _scrub_sensitive_keys(v)
        else:
            scrubbed[k] = v
    return scrubbed


def _anonymize_retained_records(user) -> None:
    """Null the user FK and scrub secrets on retained (SET_NULL) records.

    Runs BEFORE the auth User row is deleted so the FK is still resolvable.
    """
    from accounts.models import UserAuditLog

    for log in UserAuditLog.objects.filter(user=user).iterator():
        log.detail = _scrub_sensitive_keys(log.detail)
        log.save(update_fields=["detail"])

    from autotrade.models import FuturesAuditLog

    for evt in FuturesAuditLog.objects.filter(user=user).iterator():
        scrubbed = _scrub_sensitive_keys(getattr(evt, "detail", {}) or {})
        if hasattr(evt, "detail"):
            evt.detail = scrubbed
            evt.save(update_fields=["detail"])


def _assert_no_open_live_positions(user) -> None:
    """Refuse deletion while any OPEN live (paper_trade=False) position exists."""
    from autotrade.models import AutoTrade, FuturesPosition

    open_live_options = AutoTrade.objects.filter(
        user=user, status="OPEN", paper_trade=False
    ).count()
    open_live_futures = FuturesPosition.objects.filter(
        user=user, status="OPEN"
    ).count()

    from copytrade.models import CopiedTrade

    open_live_copies = 0
    for ct in CopiedTrade.objects.filter(
        status="OPEN", paper_trade=False
    ).select_related("subscription"):
        if ct.subscription.follower_id == user.id:
            open_live_copies += 1

    if open_live_options or open_live_futures or open_live_copies:
        raise ActiveLivePositionsError(
            "Account deletion blocked: you still hold open LIVE broker "
            f"positions ({open_live_options} option, {open_live_futures} "
            f"futures, {open_live_copies} copied). Close them at your broker "
            "before deleting your account so they are not orphaned."
        )


def delete_user_account(user, *, requested_by=None) -> dict:
    """
    Delete a user's account and anonymize/retain per the data retention policy.

    Args:
        user: The Django User being deleted (or an object with ``id``).
        requested_by: Optional actor description for logging (e.g. "self" or a
            staff username). No DB writes are made with it.

    Returns:
        A summary dict describing what was deleted/anonymized/retained.

    Raises:
        ActiveLivePositionsError: if the user holds open live positions.
    """
    _assert_no_open_live_positions(user)

    # 1. Revoke broker credentials / tokens before anything else.
    from autotrade.models import AutoTradeProfile

    profile = AutoTradeProfile.objects.filter(user=user).first()
    if profile is not None:
        for field in (
            "upstox_access_token",
            "kite_access_token",
            "dhan_access_token",
            "fyers_access_token",
            "angel_one_access_token",
            "icici_access_token",
            "webhook_token",
        ):
            setattr(profile, field, "")
        profile.enabled = False
        profile.save(update_fields=[field for field in (
            "upstox_access_token",
            "kite_access_token",
            "dhan_access_token",
            "fyers_access_token",
            "angel_one_access_token",
            "icici_access_token",
            "webhook_token",
        )] + ["enabled"])

    # 2. Anonymize + scrub retained SET_NULL records.
    _anonymize_retained_records(user)

    # 3. Delete user-owned data (cascades through CASCADE FKs: TradeMemory,
    #    journal, AutoTrade, CopiedTrade/FuturesPosition, subscription, tokens,
    #    referrals, webhooks, P&L snapshots, notes, the auth User row).
    with transaction.atomic():
        deleted_user_id = user.id
        deleted_username = getattr(user, "username", "?")
        user.delete()

    logger.info(
        "Account deleted: user_id=%s username=%s (requested_by=%s)",
        deleted_user_id,
        deleted_username,
        requested_by or "self",
    )

    return {
        "deleted_user_id": deleted_user_id,
        "deleted": [
            "UserProfile", "TrialGuard", "Subscription", "APIToken",
            "TradeJournalEntry", "ReferralCode", "ReferralSignup",
            "OutboundWebhook", "AutoTradeProfile (broker tokens revoked)",
            "AutoTrade", "FuturesPosition", "CopiedTrade/CopySubscription",
            "StrategyDeployment", "DailyPnLSnapshot", "MultiLegStrategy",
            "TradeNote", "SmartAlert", "ConditionalOrder", "RiskSnapshot",
            "TraderProfile", "Portfolio", "DailyPnL", "TradeMemory "
            "(incl. on-demand AI trade reviews)",
        ],
        "anonymized": [
            "UserAuditLog (user FK nulled, sensitive detail keys redacted)",
            "FuturesAuditLog (user FK nulled, sensitive detail keys redacted)",
        ],
        "retained": [
            "Global market knowledge/history (TradeSignal, MarketRecord, "
            "HistoricalOptionSnapshot, VIX/indicator data, TrapEpisode, events)",
            "Platform-level Upstox option-chain token (shared, not user-owned)",
        ],
    }