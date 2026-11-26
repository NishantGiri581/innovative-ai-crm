#!/usr/bin/env bash
# Host-side driver for the offline install acceptance test (needs Docker and internet ONCE for the image + wheels).
#   ops/test/run_docker_test.sh
# Builds three bundles (current version, +patch, +patch with a failing migration), builds the Ubuntu 24.04
# prerequisites image, then runs ops/test/offline_install_test.sh in a container with --network none.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORK="${CRM_TEST_WORK:-$(mktemp -d)}"
cd "$ROOT"
[[ -z "$(git status --porcelain)" ]] || { echo "Commit first (bundles are built from HEAD)." >&2; exit 1; }
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
IFS=. read -r MA MI PA <<<"$VERSION"
VB="$MA.$MI.$((PA + 1))"; VC="$MA.$MI.$((PA + 2))"

build_from_clone() {  # version dir [broken]
  local v=$1 out=$2 broken=${3:-}
  rm -rf "$WORK/clone-$v"; git clone -q "$ROOT" "$WORK/clone-$v"
  ( cd "$WORK/clone-$v"
    sed -i.bak "s/^version = \".*\"/version = \"$v\"/" pyproject.toml && rm pyproject.toml.bak
    if [[ -n "$broken" ]]; then
      last=$(ls apps/leads/migrations/0*.py | sort | tail -1 | xargs basename .py)
      cat > apps/leads/migrations/0999_upgrade_test_failure.py <<PY
from django.db import migrations


def fail(apps, schema_editor):
    raise RuntimeError("Intentional failure to test upgrade rollback")


class Migration(migrations.Migration):
    dependencies = [("leads", "$last")]
    operations = [migrations.RunSQL("CREATE TABLE upgrade_probe (id int)"), migrations.RunPython(fail)]
PY
    fi
    uv lock -q && git -c user.name=test -c user.email=test@localhost commit -qam "test bundle $v" && git add -A \
      && git -c user.name=test -c user.email=test@localhost commit -qm "probe" --allow-empty
    ops/scripts/build_release.sh "$v" >/dev/null )
  mkdir -p "$out"; cp "$WORK/clone-$v"/dist/innovative-ai-crm-"$v".tar.gz "$WORK/clone-$v"/dist/SHA256SUMS "$out/"
}

echo "== Building bundles in $WORK"
rm -rf dist && ops/scripts/build_release.sh "$VERSION" >/dev/null
mkdir -p "$WORK/a" && cp dist/innovative-ai-crm-"$VERSION".tar.gz dist/SHA256SUMS "$WORK/a/"
build_from_clone "$VB" "$WORK/b"
build_from_clone "$VC" "$WORK/c" broken
ls -l "$WORK"/{a,b,c}

echo "== Building Ubuntu 24.04 prerequisites image (amd64)"
docker build -q --platform linux/amd64 -t innovative-crm-ubuntu2404-prereqs -f ops/test/Dockerfile.ubuntu2404 ops/test

echo "== Running the offline install test (--network none)"
docker run --rm --platform linux/amd64 --network none \
  -v "$WORK/a:/bundles/a:ro" -v "$WORK/b:/bundles/b:ro" -v "$WORK/c:/bundles/c:ro" \
  -v "$ROOT/ops/test/offline_install_test.sh:/test.sh:ro" \
  innovative-crm-ubuntu2404-prereqs bash /test.sh
