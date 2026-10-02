"""Authorization boundary for fund-manager (multi-client) LIVE execution.

Owner decision: live fund execution is unlocked ONLY when a superuser has set
``FundManagerProfile.live_execution_approved`` (Django admin) on an active
profile belonging to the requesting user.  Page visits, subscription tier,
``is_staff`` and the mere existence of a profile confer nothing.  Default is
denied.
"""

FUND_LIVE_DISABLED_REASON = (
    "Fund-manager live execution is not approved for this account. "
    "A superuser must approve it in admin."
)


def fund_live_execution_authorized(user, fm_profile=None):
    """Return ``(allowed, reason)``. Fail closed."""
    if fm_profile is None or getattr(fm_profile, "user_id", None) != getattr(user, "pk", None):
        return False, FUND_LIVE_DISABLED_REASON
    if not (fm_profile.is_active and fm_profile.live_execution_approved):
        return False, FUND_LIVE_DISABLED_REASON
    return True, ""
