#!/usr/bin/env bash
# Post-install / post-upgrade smoke check. Exits non-zero on the first failure.
#   smoke_check.sh [https://crm.office.lan]   (default: the app directly on 127.0.0.1:8001)
set -euo pipefail
BASE=${1:-http://127.0.0.1:8001}
CURL=(curl -fsS -o /dev/null -w '%{http_code}' -H "X-Forwarded-Proto: https")
[[ "$BASE" == https://* ]] && CURL=(curl -fsS -o /dev/null -w '%{http_code}' ${CRM_CA_CERT:+--cacert "$CRM_CA_CERT"})

check() {  # path expected-code
  local code
  code=$("${CURL[@]}" -H "Host: localhost" "$BASE$1" 2>/dev/null || true)
  [[ "$code" == "$2" ]] || { echo "SMOKE FAIL: $1 returned ${code:-no response}, expected $2" >&2; exit 1; }
  echo "ok  $1 → $code"
}
check /healthz 200
check /accounts/login/ 200
check /static/css/app.css 200
# Anonymous users are redirected to the login page (never shown data).
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Host: localhost" -H "X-Forwarded-Proto: https" \
  ${CRM_CA_CERT:+--cacert "$CRM_CA_CERT"} "$BASE/customers/")
[[ "$code" == 302 ]] || { echo "SMOKE FAIL: /customers/ returned $code, expected 302" >&2; exit 1; }
echo "ok  /customers/ → 302 (login required)"
