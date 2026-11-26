#!/usr/bin/env bash
# Post-install / post-upgrade smoke check. Exits non-zero on the first failure.
#   smoke_check.sh [https://crm.office.lan]   (default: the app directly on 127.0.0.1:8001)
# Direct mode talks to Gunicorn as if behind the proxy (Host: localhost, X-Forwarded-Proto: https).
# HTTPS mode goes through Caddy with the real host name, so the Host header must not be overridden.
set -euo pipefail
BASE=${1:-http://127.0.0.1:8001}
if [[ "$BASE" == https://* ]]; then
  CURL=(curl -sS -o /dev/null -w '%{http_code}' ${CRM_CA_CERT:+--cacert "$CRM_CA_CERT"})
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
check /static/css/app.css 200
# Anonymous users are redirected to the login page (never shown data).
check /customers/ 302
