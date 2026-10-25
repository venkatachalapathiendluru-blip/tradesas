#!/usr/bin/env bash
# Enter the Upstox market-data app credentials on the PRODUCTION VM (25 Oct 2026).
# The OWNER runs this in an interactive SSH session; values are typed at hidden
# prompts and go straight into /opt/tradeassist/.env.prod — never into chat,
# argv, shell history, git or a log.
#
#   O="-F none -i ~/.ssh/tradeassist-prod -o UserKnownHostsFile=~/.ssh/known_hosts.tradeassist-prod"
#   scp $O deploy/vm/set_upstox_credentials.sh ubuntu@129.159.233.232:/tmp/set_upstox.sh
#   ssh -t $O ubuntu@129.159.233.232 'sudo bash /tmp/set_upstox.sh; rm -f /tmp/set_upstox.sh'
#
# What it does
#   1. shows whether each variable is currently set (length only, never the value);
#   2. copies .env.prod to .env.prod.bak-preupstox-<time> (600) before any change;
#   3. reads UPSTOX_API_KEY and UPSTOX_API_SECRET at hidden prompts (each twice);
#   4. sets UPSTOX_REDIRECT_URI to the callback this code serves;
#   5. rewrites only those three lines and proves every other line is unchanged.
# It does NOT restart anything, log in to Upstox, or touch order settings
# (UPSTOX_ORDER_PROXY / UPSTOX_ORDER_EGRESS_IP). Restart web + worker afterwards
# only with the approved command.
# Test overrides: TA_ENV_FILE, TA_REDIRECT_URI, TA_ASSUME_YES=1.
set -euo pipefail
umask 077
ENV="${TA_ENV_FILE:-/opt/tradeassist/.env.prod}"
REDIRECT="${TA_REDIRECT_URI:-https://trade.sivdevtech.in/marketdata/upstox/callback/}"
KEYS=(UPSTOX_API_KEY UPSTOX_API_SECRET UPSTOX_REDIRECT_URI)

[ -f "$ENV" ] || { echo "no $ENV"; exit 1; }
status() { local v; if grep -qE "^$1=" "$ENV"; then v=$(grep -E "^$1=" "$ENV" | tail -1 | cut -d= -f2-)
  [ -n "$v" ] && echo "  $1: set (${#v} chars)" || echo "  $1: present, empty"; else echo "  $1: absent"; fi; }
echo "Current state of $ENV:"; for k in "${KEYS[@]}"; do status "$k"; done

if [ -z "${TA_ASSUME_YES:-}" ]; then
  read -r -p "Replace the Upstox API key/secret and set the redirect URI? [type yes] " ok
  [ "$ok" = yes ] || { echo "Nothing changed."; exit 0; }
fi

ask() {  # ask <label> → hidden, entered twice, basic shape checks
  local a b
  while :; do
    read -r -s -p "$1: " a; echo >&2
    read -r -s -p "$1 (again): " b; echo >&2
    if [ "$a" != "$b" ]; then echo "  entries differ — try again" >&2; continue; fi
    if [ "${#a}" -lt 8 ] || [[ "$a" =~ [[:space:]\"\'\\\$\`=] ]]; then
      echo "  rejected: shorter than 8 characters or contains spaces/quotes/\$/=/backslash" >&2; continue; fi
    printf '%s' "$a"; return
  done
}
KEY=$(ask "UPSTOX_API_KEY (Upstox app 'API Key')")
SECRET=$(ask "UPSTOX_API_SECRET (Upstox app 'API Secret')")
[ "$KEY" != "$SECRET" ] || { echo "Key and secret are identical — refusing."; exit 1; }

bak="$ENV.bak-preupstox-$(date +%Y%m%d_%H%M%S)"
cp -p "$ENV" "$bak"; chmod 600 "$bak"
cmp -s "$ENV" "$bak" || { echo "backup verification failed — nothing changed"; exit 1; }

tmp=$(mktemp "$ENV.new.XXXXXX")
grep -vE '^(UPSTOX_API_KEY|UPSTOX_API_SECRET|UPSTOX_REDIRECT_URI)=' "$ENV" > "$tmp" || true
printf 'UPSTOX_API_KEY=%s\nUPSTOX_API_SECRET=%s\nUPSTOX_REDIRECT_URI=%s\n' "$KEY" "$SECRET" "$REDIRECT" >> "$tmp"
unset KEY SECRET

# Every line other than the three keys must be byte-identical and in order.
if ! diff <(grep -vE '^(UPSTOX_API_KEY|UPSTOX_API_SECRET|UPSTOX_REDIRECT_URI)=' "$bak") \
          <(grep -vE '^(UPSTOX_API_KEY|UPSTOX_API_SECRET|UPSTOX_REDIRECT_URI)=' "$tmp") >/dev/null; then
  rm -f "$tmp"; echo "other lines would change — nothing written"; exit 1
fi
chown --reference="$ENV" "$tmp" 2>/dev/null || true
chmod 600 "$tmp"; mv "$tmp" "$ENV"

echo "Done. Backup: $bak"; for k in "${KEYS[@]}"; do status "$k"; done
echo "Redirect URI set to: $REDIRECT  (must match the Upstox app exactly, trailing slash included)"
echo "Next (approval-gated): restart web + worker so both read the new values."
