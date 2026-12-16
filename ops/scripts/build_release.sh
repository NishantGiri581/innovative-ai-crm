#!/usr/bin/env bash
# Build a versioned release bundle for Ubuntu LTS (x86_64, Python 3.12).
#
#   ops/scripts/build_release.sh 0.3.0
#
# Output in dist/:
#   innovative-ai-crm-<ver>.tar.gz   app code + locked requirements + Linux wheels + notices + notes
#   SHA256SUMS
#
# CRM_BUNDLE_ARCH=aarch64 builds ARM64 wheels instead — for local load tests on Apple Silicon ONLY; the
# supported customer server is x86_64 (docs/installation.md).
#
# Needs internet once (to download wheels). The bundle itself installs without internet;
# that offline install is verified separately on the target OS (see docs/release.md).
set -euo pipefail

VERSION="${1:?usage: build_release.sh <version>}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

PROJECT_VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)"
if [[ "$VERSION" != "$PROJECT_VERSION" ]]; then
  echo "Version mismatch: tag/arg $VERSION but pyproject.toml has $PROJECT_VERSION" >&2
  exit 1
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "Working tree is not clean; commit first so the bundle matches a commit." >&2
  exit 1
fi

ARCH="${CRM_BUNDLE_ARCH:-x86_64}"
[[ "$ARCH" == x86_64 || "$ARCH" == aarch64 ]] || { echo "CRM_BUNDLE_ARCH must be x86_64 or aarch64" >&2; exit 1; }
# Ubuntu 24.04 has glibc 2.39. Include 2.28+ wheels (e.g. Pillow 13 and ARM64 psycopg-binary)
# while retaining 2.17/2014 compatibility for packages that still publish older wheels.
EXTRA_PLATFORMS=(--platform "manylinux_2_28_$ARCH")
NAME="innovative-ai-crm-$VERSION"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
OUT_DIR=dist
[[ "$ARCH" == x86_64 ]] || OUT_DIR="dist/$ARCH"   # test-only bundles never land next to customer bundles
mkdir -p "$STAGE/$NAME" "$OUT_DIR"

# 1. Application code exactly as committed (no .env, no local files).
export COPYFILE_DISABLE=1
git archive --format=tar HEAD | tar -x -C "$STAGE/$NAME"
rm -rf "$STAGE/$NAME/.github" "$STAGE/$NAME/.claude" "$STAGE/$NAME/loadtests"
# Wheel architecture of this bundle; install.sh refuses a bundle built for another CPU.
echo "$ARCH" > "$STAGE/$NAME/ARCH"

# 2. Locked runtime requirements with hashes, and Linux wheels for offline install.
uv export --frozen --no-dev --format requirements-txt --no-emit-project -o "$STAGE/$NAME/requirements.txt" >/dev/null
# Resolve environment markers for the TARGET interpreter (CPython 3.12 on Linux), not the build machine:
# run pip under Python 3.12 so markers such as python_version < "3.13" select the right wheels.
uvx --quiet --python 3.12 --from pip==26.3 pip download --quiet --no-deps --require-hashes \
  -r "$STAGE/$NAME/requirements.txt" \
  --only-binary=:all: --implementation cp --python-version 3.12 \
  --platform "manylinux_2_17_$ARCH" --platform "manylinux2014_$ARCH" ${EXTRA_PLATFORMS[@]+"${EXTRA_PLATFORMS[@]}"} --platform any \
  -d "$STAGE/$NAME/wheels"

# 3. Notices and release notes.
python3 ops/scripts/third_party_notices.py "$STAGE/$NAME/wheels" "$STAGE/$NAME/THIRD_PARTY_NOTICES.md"
PREV_TAG="$(git describe --tags --abbrev=0 HEAD^ 2>/dev/null || true)"
{
  echo "# Business CRM $VERSION"
  echo
  echo "Commit: $(git rev-parse --short HEAD)  ·  Built: $(date -u +%Y-%m-%dT%H:%MZ)  ·  Wheels: linux $ARCH"
  echo
  echo "## Changes${PREV_TAG:+ since $PREV_TAG}"
  git log --no-merges --format='- %s' ${PREV_TAG:+"$PREV_TAG"..}HEAD
  echo
  echo "## Install / upgrade"
  echo "See docs/installation.md and docs/release.md inside this bundle. Always take a backup before upgrading."
} > "$STAGE/$NAME/RELEASE_NOTES.md"

# 4. Archive + checksums (no macOS extended attributes / resource forks in the archive).
export COPYFILE_DISABLE=1
if tar --version 2>/dev/null | grep -q bsdtar; then
  tar --no-mac-metadata --no-xattrs -C "$STAGE" -czf "$OUT_DIR/$NAME.tar.gz" "$NAME"
else
  tar -C "$STAGE" -czf "$OUT_DIR/$NAME.tar.gz" "$NAME"
fi
cp "$STAGE/$NAME/RELEASE_NOTES.md" "$OUT_DIR/RELEASE_NOTES-$VERSION.md"
cd "$OUT_DIR"
if command -v sha256sum >/dev/null; then sha256sum "$NAME.tar.gz" > SHA256SUMS; else shasum -a 256 "$NAME.tar.gz" > SHA256SUMS; fi
echo "Built $OUT_DIR/$NAME.tar.gz ($ARCH)"
cat SHA256SUMS
