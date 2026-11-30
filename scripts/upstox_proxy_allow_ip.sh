#!/usr/bin/env bash
# Point the order-proxy VM's SSH rule (OCI security list "proxy-sl", TCP 22)
# at this machine's current public IPv4, then restart the tunnel.
# Why: the home IP changes; the VM only accepts SSH from one /32, so after a
# change the tunnel times out and live orders fail (fail-closed).
# Owner runs this (it edits a cloud firewall rule): bash scripts/upstox_proxy_allow_ip.sh
# See docs/UPSTOX_STATIC_IP.md → Recovery.
set -euo pipefail
export SUPPRESS_LABEL_WARNING=True

IP=$(curl -4 -s --max-time 10 https://api.ipify.org)
[[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Could not read public IPv4 (got '$IP')"; exit 1; }
TENANCY=$(grep -m1 '^tenancy' ~/.oci/config | cut -d= -f2 | tr -d ' ')
SL_ID=$(oci network security-list list -c "$TENANCY" --all \
        --query 'data[?"display-name"==`proxy-sl`].id | [0]' --raw-output)
[[ -n "$SL_ID" && "$SL_ID" != "null" ]] || { echo "Security list proxy-sl not found"; exit 1; }

TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
oci network security-list get --security-list-id "$SL_ID" \
    --query 'data."ingress-security-rules"' > "$TMP/rules.json"
OLD=$(python3 - "$TMP/rules.json" "$IP" <<'PY'
import json, sys
path, ip = sys.argv[1], sys.argv[2]
# `get` prints kebab-case keys; `update` wants camelCase. Drop nulls.
camel = lambda k: k.split("-")[0] + "".join(w.title() for w in k.split("-")[1:])
conv = lambda v: ({camel(k): conv(x) for k, x in v.items() if x is not None} if isinstance(v, dict)
                  else [conv(x) for x in v] if isinstance(v, list) else v)
rules = conv(json.load(open(path)))
old = ""
for r in rules:
    tcp = r.get("tcpOptions") or {}
    rng = tcp.get("destinationPortRange") or {}
    if r.get("protocol") == "6" and rng.get("min") == 22 and rng.get("max") == 22:
        old, r["source"] = r["source"], f"{ip}/32"
if not old:
    sys.exit("no TCP 22 rule in proxy-sl — nothing changed")
json.dump(rules, open(path, "w"))
print(old)
PY
)
if [[ "$OLD" == "$IP/32" ]]; then
    echo "SSH rule already allows $IP/32"
else
    oci network security-list update --security-list-id "$SL_ID" \
        --ingress-security-rules "file://$TMP/rules.json" --force > /dev/null
    echo "SSH rule: $OLD → $IP/32"
fi
systemctl --user restart upstox-proxy-tunnel
sleep 8
systemctl --user is-active upstox-proxy-tunnel
echo "Now check: venv/bin/python manage.py upstox_ip_check   (must show 129.225.79.232)"
