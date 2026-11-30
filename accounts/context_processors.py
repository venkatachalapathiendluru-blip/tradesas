"""Plan prices from Admin → Site settings for every template (``price.*``).

Every displayed price and figure derived from it (per day, per month, yearly
saving, lifetime break-even) comes from the same SiteSettings row Razorpay is
charged from — so the page can never show a price other than the one charged.
"""


def _inr(n) -> str:
    """Indian digit grouping: 44999 → '44,999', 125000 → '1,25,000'."""
    s = str(int(round(n)))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups + [tail])


def plan_prices(price_monthly, price_yearly, price_lifetime) -> dict:
    m, y, l = price_monthly or 0, price_yearly or 0, price_lifetime or 0
    save = max(m * 12 - y, 0)
    return {
        "monthly": _inr(m), "yearly": _inr(y), "lifetime": _inr(l),
        "monthly_day": _inr(m / 30) if m else "0",
        "yearly_month": _inr(y / 12) if y else "0",
        "yearly_day": _inr(y / 365) if y else "0",
        "yearly_save": _inr(save),
        "yearly_save_pct": round(save / (m * 12) * 100) if m else 0,
        "lifetime_breakeven_months": round(l / (y / 12)) if y else 0,
        "monthly_raw": m, "yearly_raw": y, "lifetime_raw": l,
    }


def site_prices(request):
    try:
        from accounts.models import get_site_settings

        s = get_site_settings()
        return {"price": plan_prices(s.price_monthly, s.price_yearly, s.price_lifetime)}
    except Exception:  # templates must render even if the DB is unavailable
        return {"price": plan_prices(2999, 27999, 44999)}


def account_trade_mode(request):
    """``account_is_paper`` for manual-order screens: their per-order Live
    control is locked while the account (Broker Setup) is in Paper mode. The
    server refuses such orders anyway (api_views.quick_execute) — this only
    keeps the UI honest. Lazy: the profile is read only by a template that
    uses it, and anything unexpected counts as Paper."""
    cached = []

    def _is_paper():
        if not cached:
            paper = True
            try:
                if request.user.is_authenticated:
                    from autotrade.models import AutoTradeProfile

                    prof = AutoTradeProfile.objects.filter(user=request.user).only("paper_mode").first()
                    paper = True if prof is None else bool(prof.paper_mode)
            except Exception:
                paper = True
            cached.append(paper)
        return cached[0]

    return {"account_is_paper": _is_paper}
