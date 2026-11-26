#!/usr/bin/env bash
# Run a Django management command on the installed CRM, as the app user, with production settings.
#   sudo /opt/innovative-crm/current/ops/scripts/manage.sh setup_business --business "Acme" --owner owner
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need_root
manage "$@"
