#!/usr/bin/env bash
# Local load test (phase 8): the real install (Ubuntu 24.04, PostgreSQL 16, Gunicorn, Caddy HTTPS) in a
# container on an INTERNAL Docker network (no internet), filled with generate_load_data, driven by k6
# (grafana/k6 Docker image) at several user levels.
#
#   loadtests/run_local.sh                      # 50 100 250 500 virtual users (500 = what an 8 GB laptop
#                                               #   sharing Docker with other projects can drive)
#   VUS_LEVELS="50 100" HOLD=2m loadtests/run_local.sh
#
# Needs Docker, a clean git tree (the bundle is built from HEAD) and internet once (Ubuntu image, k6 image,
# wheels). On Apple Silicon the server runs as native arm64 (CRM_BUNDLE_ARCH=aarch64) — never emulated.
#
# THIS IS NOT CAPACITY EVIDENCE: server and load generator share one laptop. Capacity claims need the
# reference server described in docs/performance.md.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[[ -z "$(git status --porcelain)" ]] || { echo "Commit first (the bundle is built from HEAD)." >&2; exit 1; }

VUS_LEVELS=${VUS_LEVELS:-"50 100 250 500"}
HOLD=${HOLD:-3m}
RAMP=${RAMP:-1m}
SERVER_CPUS=${SERVER_CPUS:-4}
SERVER_MEM=${SERVER_MEM:-1700m}
K6_CPUS=${K6_CPUS:-3}
K6_MEM=${K6_MEM:-1000m}
LOAD_CUSTOMERS=${LOAD_CUSTOMERS:-50000}
# One distinct login per virtual user (see k6/crm.js): enough managers (1 per 25 VUs) and sales staff.
MAX_VUS=$(printf '%s\n' $VUS_LEVELS | sort -n | tail -1)
LOAD_BRANCHES=${LOAD_BRANCHES:-$(( MAX_VUS / 25 > 10 ? MAX_VUS / 25 : 10 ))}
LOAD_SALES=${LOAD_SALES:-$(( MAX_VUS > 100 ? MAX_VUS : 100 ))}
LOAD_WORKERS=${LOAD_WORKERS:-$((SERVER_CPUS * 2 + 1))}   # same formula as install.sh, for the CPUs given
K6_IMAGE=${K6_IMAGE:-grafana/k6:latest}
NET=crm-load-net
NAME=crm-load-server
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$ROOT/loadtests/results/$STAMP"
WORK=$(mktemp -d)
# Random per run; passed to containers through the environment / an env file, never on a command line.
export CRM_LOAD_PASSWORD="Load-$(openssl rand -hex 12)"
mkdir -p "$OUT"

case "$(uname -m)" in
  arm64|aarch64) ARCH=aarch64; PLATFORM=linux/arm64 ;;
  *) ARCH=x86_64; PLATFORM=linux/amd64 ;;
esac

STATS_PID=""
cleanup() {
  [[ -n "$STATS_PID" ]] && kill "$STATS_PID" 2>/dev/null || true
  docker ps -q --filter "network=$NET" | xargs -r docker rm -f >/dev/null 2>&1 || true
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)
echo "== Building $ARCH bundle $VERSION from HEAD"
git clone -q "$ROOT" "$WORK/clone"
( cd "$WORK/clone" && CRM_BUNDLE_ARCH=$ARCH ops/scripts/build_release.sh "$VERSION" >/dev/null )
mkdir -p "$WORK/bundle" && BUILT="$WORK/clone/dist"; [[ "$ARCH" == x86_64 ]] || BUILT="$BUILT/$ARCH"
cp "$BUILT/innovative-ai-crm-$VERSION.tar.gz" "$BUILT/SHA256SUMS" "$WORK/bundle/"

echo "== Images ($PLATFORM)"
docker build -q --platform "$PLATFORM" --build-arg TARGET_PLATFORM="$PLATFORM" \
  -t "innovative-crm-ubuntu2404-prereqs:$ARCH" -f ops/test/Dockerfile.ubuntu2404 ops/test >/dev/null
docker pull -q "$K6_IMAGE" >/dev/null

echo "== Server container ($SERVER_CPUS CPUs, $SERVER_MEM) on internal network $NET (no internet)"
docker network rm "$NET" >/dev/null 2>&1 || true
docker network create --internal "$NET" >/dev/null
docker run -d --name "$NAME" --platform "$PLATFORM" --network "$NET" --network-alias crm.load.lan \
  --cpus "$SERVER_CPUS" --memory "$SERVER_MEM" \
  -v "$WORK/bundle:/bundle:ro" -v "$ROOT/loadtests/server_setup.sh:/setup.sh:ro" \
  "innovative-crm-ubuntu2404-prereqs:$ARCH" sleep infinity >/dev/null
docker exec -e CRM_LOAD_PASSWORD -e LOAD_CUSTOMERS="$LOAD_CUSTOMERS" -e LOAD_WORKERS="$LOAD_WORKERS" \
  -e LOAD_BRANCHES="$LOAD_BRANCHES" -e LOAD_SALES="$LOAD_SALES" "$NAME" bash /setup.sh | tee "$OUT/server.txt"

{
  echo "Date: $(date -Iseconds)"
  echo "Commit: $(git rev-parse --short HEAD)"
  echo "Host: $(sysctl -n machdep.cpu.brand_string 2>/dev/null || uname -m), $(($(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824)) GB RAM"
  echo "Docker VM: $(docker info --format '{{.NCPU}} CPUs, {{.MemTotal}} bytes')"
  echo "Server container: $SERVER_CPUS CPUs, $SERVER_MEM; k6 container: $K6_CPUS CPUs, $K6_MEM"
  echo "Profile: ramp $RAMP, hold $HOLD, think time 3-10 s, $LOAD_CUSTOMERS customers, $LOAD_BRANCHES branches, $LOAD_SALES sales staff (one login per VU)"
  echo "Test-install settings: CRM_LOGIN_MAX_FAILURES_PER_IP raised (all VUs share one IP); PostgreSQL default config"
} > "$OUT/environment.txt"
cat "$OUT/environment.txt"

for VUS in $VUS_LEVELS; do
  echo "== k6: $VUS virtual users"
  ( while sleep 15; do docker stats --no-stream --format '{{.CPUPerc}} {{.MemUsage}}' "$NAME" 2>/dev/null; done ) \
    > "$OUT/stats-$VUS.txt" &
  STATS_PID=$!
  set +e
  PASSWORD="$CRM_LOAD_PASSWORD" docker run --rm --network "$NET" --cpus "$K6_CPUS" --memory "$K6_MEM" \
    -v "$ROOT/loadtests/k6:/scripts:ro" -v "$OUT:/out" \
    -e BASE=https://crm.load.lan -e PASSWORD -e VUS="$VUS" -e HOLD="$HOLD" -e RAMP="$RAMP" \
    -e MANAGERS="$LOAD_BRANCHES" -e SALES="$LOAD_SALES" \
    "$K6_IMAGE" run --quiet --summary-export "/out/summary-$VUS.json" /scripts/crm.js > "$OUT/k6-$VUS.txt" 2>&1
  RC=$?
  set -e
  kill "$STATS_PID" 2>/dev/null || true; wait "$STATS_PID" 2>/dev/null || true
  echo "   k6 exit $RC (99 = thresholds crossed)"
  tail -45 "$OUT/k6-$VUS.txt" | grep -E "http_req_duration|http_req_failed|http_reqs|checks|crm_write|vus_max|✗" || true
done
python3 "$ROOT/loadtests/summarize.py" "$OUT" | tee "$OUT/SUMMARY.md"
echo "Results: $OUT"
