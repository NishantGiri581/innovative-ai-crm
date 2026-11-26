#!/usr/bin/env bash
# Post-install / post-upgrade smoke check. Exits non-zero on the first failure.
#   smoke_check.sh [https://crm.office.lan]   (default: the app directly on 127.0.0.1:8001)
# Direct mode (run as root) talks to Gunicorn as if behind the proxy (Host: localhost, X-Forwarded-Proto: https).
# HTTPS mode goes through Caddy with the real host name (SNI + Host), connecting to this server itself
# (CRM_SMOKE_IP, default 127.0.0.1) so it does not depend on LAN DNS knowing the name.
set -euo pipefail
BASE=${1:-http://127.0.0.1:8001}
if [[ "$BASE" == https://* ]]; then
  HOSTPORT=${BASE#https://}; HOSTPORT=${HOSTPORT%%/*}
  [[ "$HOSTPORT" == *:* ]] || HOSTPORT="$HOSTPORT:443"
  # Caddy's local CA is not in the server's trust store (skip_install_trust): verify against it directly.
  CADDY_CA=/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt
  [[ -z "${CRM_CA_CERT:-}" && -r "$CADDY_CA" ]] && CRM_CA_CERT=$CADDY_CA
  CURL=(curl -sS -o /dev/null -w '%{http_code}' --resolve "$HOSTPORT:${CRM_SMOKE_IP:-127.0.0.1}"
        ${CRM_CA_CERT:+--cacert "$CRM_CA_CERT"})
else
  CURL=(curl -sS -o /dev/null -w '%{http_code}' -H "Host: localhost" -H "X-Forwarded-Proto: https")
fi

check() {  # path expected-code
  local code
  code=$("${CURL[@]}" "$BASE$1" 2>/dev/null || true)
  [[ "$code" == "$2" ]] || { echo "SMOKE FAIL: $1 returned ${code:-no response}, expected $2" >&2; exit 1; }
  echo "ok  $1 → $code"
}
check /healthz 200
check /accounts/login/ 200
if [[ "$BASE" == https://* ]]; then
  check /static/css/app.css 200   # served by Caddy
else
  # Gunicorn does not serve static files (Caddy does). Check the active release's files exist and that
  # a user other than the app user (as Caddy runs) can read them.
  STATIC=/var/lib/innovative-crm-static/current
  [[ -f "$STATIC/staticfiles.json" ]] || { echo "SMOKE FAIL: no static manifest in $STATIC" >&2; exit 1; }
  sudo -u nobody test -r "$STATIC/css/app.css" \
    || { echo "SMOKE FAIL: $STATIC/css/app.css not readable by the web server" >&2; exit 1; }
  echo "ok  static files present and readable by the web server"
fi
# Anonymous users are redirected to the login page (never shown data).
check /customers/ 302
