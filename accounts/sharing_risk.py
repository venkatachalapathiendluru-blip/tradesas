"""
Account-sharing detector (no schema: reads the existing UserAuditLog login trail).

One paid account passed around a team or an institute looks different from one
trader: many networks, many devices, constant logins (the single-session rule kicks
the previous person out each time), and the same account appearing on two networks
within minutes. This module scores that and lists the accounts to look at. It only
FLAGS; a human decides (warn, require re-verification, suspend).
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import ipaddress
import re
from collections import defaultdict

from django.conf import settings
from django.utils import timezone

WINDOW_DAYS = 7
HOP_MINUTES = 30            # a login from a different network inside this gap is a "hop"

# (flag, threshold, points)
T_NETWORKS = 4              # distinct /24 (IPv4) or /48 (IPv6) networks
T_DEVICES = 4               # distinct browser+OS signatures
T_LOGINS_PER_DAY = 6        # average logins per active day
T_HOPS = 3                  # network hops inside HOP_MINUTES
FLAG_SCORE = 40             # score at/above which an account is listed as suspicious


def _network(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
        net = ipaddress.ip_network(f"{a}/{24 if a.version == 4 else 48}", strict=False)
        return str(net)
    except ValueError:
        return ip or "?"


_UA_PARTS = (
    (re.compile(r"Edg/|Edge/"), "Edge"), (re.compile(r"OPR/|Opera"), "Opera"), (re.compile(r"Firefox/"), "Firefox"),
    (re.compile(r"Chrome/|CriOS/"), "Chrome"), (re.compile(r"Safari/"), "Safari"),
)
_OS_PARTS = (
    (re.compile(r"Windows"), "Windows"), (re.compile(r"Android"), "Android"), (re.compile(r"iPhone|iPad|iOS"), "iOS"),
    (re.compile(r"Mac OS X|Macintosh"), "macOS"), (re.compile(r"Linux|X11"), "Linux"),
)


def device_signature(ua: str) -> str:
    ua = ua or ""
    browser = next((n for rx, n in _UA_PARTS if rx.search(ua)), "Other")
    os_ = next((n for rx, n in _OS_PARTS if rx.search(ua)), "Other")
    return f"{browser}/{os_}"


def analyse_events(events):
    """events: iterable of (created_at, ip, user_agent) for ONE user, any order.
    Returns the metrics + score + flag list."""
    ev = sorted(events, key=lambda e: e[0])
    nets = {_network(ip) for _, ip, _ in ev if ip}
    devs = {device_signature(ua) for _, _, ua in ev}
    days = {t.date() for t, _, _ in ev}
    per_day = len(ev) / max(len(days), 1)
    hops = 0
    for (t0, ip0, _), (t1, ip1, _) in zip(ev, ev[1:]):
        if ip0 and ip1 and _network(ip0) != _network(ip1) and (t1 - t0) <= datetime.timedelta(minutes=HOP_MINUTES):
            hops += 1
    flags, score = [], 0
    if len(nets) >= T_NETWORKS:
        flags.append(f"{len(nets)} networks"); score += min(10 * len(nets), 40)
    if len(devs) >= T_DEVICES:
        flags.append(f"{len(devs)} devices"); score += min(8 * len(devs), 32)
    if per_day >= T_LOGINS_PER_DAY:
        flags.append(f"{per_day:.0f} logins/day"); score += 20
    if hops >= T_HOPS:
        flags.append(f"{hops} network hops < {HOP_MINUTES} min"); score += min(12 * hops, 36)
    return {"logins": len(ev), "networks": len(nets), "devices": len(devs), "per_day": round(per_day, 1),
            "hops": hops, "score": min(score, 100), "flags": flags, "suspicious": score >= FLAG_SCORE}


def sharing_report(days: int = WINDOW_DAYS, only_paid: bool = True, limit: int = 100):
    """Accounts ranked by sharing risk over the last ``days``."""
    from django.contrib.auth.models import User

    from accounts.models import UserAuditLog
    from accounts.telegram_access import entitled_ids

    since = timezone.now() - datetime.timedelta(days=days)
    rows = UserAuditLog.objects.filter(action__in=["LOGIN_OK", "GOOGLE_AUTH"], user__isnull=False, success=True,
                                       created_at__gte=since).values_list("user_id", "created_at", "ip_address", "user_agent")
    by_user = defaultdict(list)
    for uid, t, ip, ua in rows:
        by_user[uid].append((t, ip or "", ua or ""))
    paid = entitled_ids() if only_paid else None
    users = {u.id: u for u in User.objects.filter(id__in=by_user.keys(), is_superuser=False, is_staff=False)}
    out = []
    for uid, ev in by_user.items():
        if uid not in users or (paid is not None and uid not in paid):
            continue
        m = analyse_events(ev)
        m.update(user_id=uid, username=users[uid].username, email=users[uid].email, tag=watermark_tag(uid))
        out.append(m)
    out.sort(key=lambda r: (-r["score"], -r["logins"]))
    return out[:limit]


# ── watermark tags (also used by the report so a leaked tag can be traced) ───
def watermark_tag(user_id: int) -> str:
    """Short per-account tag, e.g. 'A7K2QP'. Keyed with SECRET_KEY so it cannot be forged
    or guessed; the same tag is stamped in alerts and on signal pages."""
    digest = hmac.new(settings.SECRET_KEY.encode(), f"wm:{int(user_id)}".encode(), hashlib.sha256).digest()
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(alphabet[b % len(alphabet)] for b in digest[:6])


def user_for_tag(tag: str):
    """Reverse lookup for an investigation: which account owns this tag?"""
    from django.contrib.auth.models import User

    tag = (tag or "").strip().upper()
    for uid in User.objects.values_list("id", flat=True):
        if watermark_tag(uid) == tag:
            return User.objects.get(pk=uid)
    return None
