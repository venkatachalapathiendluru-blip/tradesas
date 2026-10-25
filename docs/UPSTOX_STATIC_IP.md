# Upstox API orders from a static IP

**Why:** SEBI's retail-algo rules (Upstox enforcement from 1 Apr 2026) make
brokers accept API **orders** only from a **registered static IP**. Upstox docs:
place / modify / cancel / multi-order / GTT / exit-all need the registered IP;
holdings, positions, funds, candles and market data do not. A home connection's
IP changes, so orders go out through a small Oracle Cloud VM with a reserved IP.

```
app (Daphne/Celery) ──HTTPS CONNECT──▶ 127.0.0.1:8888 (local SSH tunnel)
   ──ssh──▶ VM 129.225.79.232 ──▶ Squid 127.0.0.1:8888 ──TLS──▶ api.upstox.com
```

TLS is end-to-end (CONNECT tunnel): neither the tunnel nor Squid sees the access
token or order body. The proxy has no password because it is never reachable
from the internet — only through SSH with the dedicated key.

## Current setup (21 Oct 2026)

| Item | Value |
|---|---|
| OCI region / account | `ap-hyderabad-1` (home), Free Trial (Always Free resources only) |
| VM | `upstox-order-proxy`, `VM.Standard.E2.1.Micro` (Always Free), Ubuntu 22.04 Minimal x86_64, 50 GB boot |
| Public IP | **`129.225.79.232`**, RESERVED (`upstox-order-ip`) — survives VM rebuilds |
| Network | VCN `proxy-vcn` 10.50.0.0/16, subnet `proxy-public` 10.50.1.0/24, `proxy-igw`, `proxy-rt` |
| Security list `proxy-sl` | In: TCP 22 from the owner's IP `/32` only, ICMP 3/4. **No 8888.** Out: TCP 443/80, DNS + NTP to 169.254.169.254 |
| SSH key | `~/.ssh/upstox-order-proxy.key` (never copied); host key pinned in `~/.ssh/known_hosts.upstox-proxy` (ED25519 `SHA256:m8Aat/KipXR+Z6MCA1pJ7+tCUjupL6yOr/Q+SnUT1Bw`, verified against the OCI console log) |
| Proxy | Squid 5.9 (Ubuntu main, `jammy-security`), `127.0.0.1:8888` only |
| Local tunnel | systemd user unit `upstox-proxy-tunnel` (linger on), `127.0.0.1:8888` |
| App | `.env`: `UPSTOX_ORDER_PROXY=http://127.0.0.1:8888` |

### What the proxy allows

`/etc/squid/squid.conf` (original kept as `squid.conf.dist`):

- `CONNECT` only, port 443 only, exact hosts only: `api.upstox.com`,
  `api-hft.upstox.com` (Upstox docs list it for place/modify/cancel; the app
  currently uses `api.upstox.com`), `api.ipify.org` (egress-IP check).
- Destinations resolving to loopback / private / link-local (metadata) ranges
  are denied — DNS rebinding can't reach them.
- No cache, no `Via` / `X-Forwarded-For` added, no TLS interception.
- Access log: time, client, status, method, `host:port`, upstream IP, bytes —
  no headers, cookies, query strings or bodies.
- Host firewall (`iptables` chain `PROXY_EGRESS`, uid `proxy`): only replies,
  DNS to 127.0.0.53 and new TCP 443 to public addresses.
- systemd drop-in `/etc/systemd/system/squid.service.d/hardening.conf`
  (ProtectSystem=strict, NoNewPrivileges, Restart=always, …).

SSH (`/etc/ssh/sshd_config.d/10-hardening.conf`): user `ubuntu` only, key only,
no root, no agent/X11 forwarding, local forwarding only to `127.0.0.1:8888`.
Security updates: `unattended-upgrades` (includes `jammy-security`).

## Daily commands

```bash
# Tunnel (this machine)
systemctl --user status upstox-proxy-tunnel
systemctl --user restart upstox-proxy-tunnel
systemctl --user stop upstox-proxy-tunnel        # orders then FAIL (no direct fallback)
journalctl --user -u upstox-proxy-tunnel -n 50

# Egress check (never places an order)
venv/bin/python manage.py upstox_ip_check
curl -s -x http://127.0.0.1:8888 https://api.ipify.org      # must print 129.225.79.232

# Squid (VM)
SSHP="ssh -i ~/.ssh/upstox-order-proxy.key -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/known_hosts.upstox-proxy ubuntu@129.225.79.232"
$SSHP 'systemctl status squid --no-pager'
$SSHP 'sudo systemctl restart squid'
$SSHP 'sudo systemctl stop squid'
$SSHP 'sudo ss -ltnp | grep 8888'                # must be 127.0.0.1:8888 only
$SSHP 'sudo tail -20 /var/log/squid/access.log'
```

## Failure behaviour

If the tunnel or Squid is down, order calls return `{"status": "error"}` and
**nothing is sent directly** (tested: `tests/test_upstox_order_proxy.py`).
Exits and SL changes fail too — a broker-side SL already placed stays active,
and Upstox squares off MIS positions at 3:20 PM. Run `upstox_ip_check` before
9:15 AM on trading days.

If `UPSTOX_ORDER_PROXY` is empty, orders go direct (old behaviour) and Upstox
rejects them from the unregistered IP.

## Recovery

| Problem | Fix |
|---|---|
| Tunnel down | `systemctl --user restart upstox-proxy-tunnel`; check the journal. |
| Home IP changed (SSH times out, journal shows `connect to host … port 22: Connection timed out`) | `bash scripts/upstox_proxy_allow_ip.sh` — sets the `proxy-sl` TCP 22 rule to this machine's current `/32` and restarts the tunnel (or do it by hand: OCI console → VCN → Security lists). Upstox is unaffected. Happened 21 Oct 2026 08:37 ([REDACTED] → [REDACTED]). |
| VM reclaimed (Always Free idle rule) or broken | Recreate the same shape/image in `proxy-public`, attach reserved IP `upstox-order-ip`, re-apply the VM config above, re-pin the host key from the console history. Upstox registration stays valid. |
| Host key changed | Do **not** disable checking. Verify the new fingerprint from OCI console history, then replace `~/.ssh/known_hosts.upstox-proxy`. |
| Rotate SSH key | Add the new public key to `~ubuntu/.ssh/authorized_keys`, test login with it, remove the old key, update the unit's `-i` path. Lost key: OCI Console Connection or instance metadata. |

## Register the IP with Upstox (manual)

Upstox Developer → **My Apps** → your app → **Static IP** → Primary =
`129.225.79.232` (secondary optional). Changes are allowed **once per calendar
week** and **invalidate existing access tokens** — log in again afterwards, then
run `upstox_ip_check`.

## Before any real order

Profiles stay in **paper mode** until a user switches to live. Check the route
with `upstox_ip_check`; then one minimum-size live order during market hours,
confirmed in the Upstox order book.

## Costs and caveats

Compute (E2 Micro Free), 50 GB storage (200 GB free) and egress (10 TB free) are
$0 in Oracle's price list. **Unverified:** boot-volume performance units
(≤ $0.85 ≈ ₹81/month if billed) and the reserved IP (no price-list SKU) —
check Billing → Cost Analysis. Always Free VMs idle for 7 days may be reclaimed
by Oracle; the reserved IP is kept.
