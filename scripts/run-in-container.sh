#!/usr/bin/env bash
# Run the adversarial suite (or any command) inside the Linux container.
#
#   scripts/run-in-container.sh                  # the suite
#   scripts/run-in-container.sh python -c '...'  # anything else
#   PCA_RW_DIRS=/deps/target:2g scripts/run-in-container.sh ...   # plus sized writable tmpfs dirs
#   PCA_DRY_RUN=1 scripts/run-in-container.sh ...   # print the docker argv, one per line; run nothing
#   PCA_NO_BUILD=1 scripts/run-in-container.sh ...  # never build: an absent or stale base image exits 2
#
# THE FLAGS ARE THE POINT, and one choice in here is counter-intuitive:
# --memory and --pids-limit are set GENEROUSLY ON PURPOSE. If Docker's limits
# fire before the executor's own RLIMIT_AS and RLIMIT_NPROC do, every test
# still passes -- and passes for the wrong reason, proving Docker contains a
# memory bomb rather than proving the executor does. A suite that cannot fail
# for the right reason is not a suite. The container is defence in depth, not
# the thing under test.
set -euo pipefail

# Phase 10: find this file through links first. In a checkout the package's
# src/pca/_assets/scripts/run-in-container.sh is a relative link to it, and both routes must give the same REPO.
# readlink -f: macOS 12.3+ (/usr/bin/readlink) and GNU coreutils (measured 2026-12-10).
SELF="$(readlink -f "${BASH_SOURCE[0]}")" || {
  echo "run-in-container.sh: needs readlink -f (macOS 12.3+ or GNU coreutils)" >&2
  exit 2
}
REPO="$(cd "$(dirname "$SELF")/.." && pwd -P)"
# Two layouts, nothing else. A checkout: REPO/src/pca is the package; it is mounted with PCA's conftest.py and
# pyproject.toml, which the phase 1 suite needs. Installed (a wheel): this file is
# SITE/pca/_assets/scripts/run-in-container.sh, so REPO is pca/_assets (the recipes are in REPO/docker), and
# the package directory itself is mounted at /src-ro/src/pca: the container runs the same pca the host imported.
if [ -d "$REPO/src/pca" ]; then
  LAYOUT="checkout"
elif [ "$(basename "$REPO")" = "_assets" ] && [ -f "$REPO/../__init__.py" ]; then
  LAYOUT="installed"
  PKG="$(cd "$REPO/.." && pwd -P)"
else
  echo "run-in-container.sh: $REPO is neither a PCA checkout (no src/pca) nor an installed pca/_assets" >&2
  exit 2
fi
if [ "$LAYOUT" = "installed" ] && [ "$#" -eq 0 ]; then
  echo "run-in-container.sh: the phase 1 suite (no command) runs from a PCA checkout, not an installed package" >&2
  exit 2
fi
IMAGE="pca-sandbox:dev"
# Phase 2.6: the bridge passes PCA_IMAGE=pca-env:<key> -- a per-project image built FROM this one
# with the project's dependencies. Only the base image is (re)built here; an env image is built by
# `pca env`, the one visible step that is allowed the network.
RUN_IMAGE="${PCA_IMAGE:-$IMAGE}"

# Rebuild when the image's recipe changes, not only when the image is absent.
#
# `docker image inspect` succeeding used to be the whole condition, which meant a
# Dockerfile edit never took effect until someone deleted the image by hand. That
# was survivable while the image only held pytest. It stopped being survivable in
# 1.4: verify() refuses to run unless /etc/pca-sandbox is present, and that file
# is written by the Dockerfile -- so a stale image turns a correct refusal into a
# confusing one, and `git apply` would be missing too.
#
# A content stamp rather than mtimes: a checkout, a branch switch or a `touch`
# all move mtimes without changing what gets built, and comparing timestamps
# across the Docker daemon's clock and the filesystem's is its own small trap.
if command -v sha256sum >/dev/null 2>&1; then
  STAMP="$(cat "$REPO/docker/Dockerfile" "$REPO/docker/entrypoint.sh" | sha256sum | cut -c1-16)"
else
  STAMP="$(cat "$REPO/docker/Dockerfile" "$REPO/docker/entrypoint.sh" | shasum -a 256 | cut -c1-16)"
fi
# PCA_DRY_RUN=1 builds nothing: it only prints the argv (see below).
if [ "${PCA_DRY_RUN:-}" != "1" ]; then
  BUILT="$(docker image inspect -f '{{index .Config.Labels "pca.stamp"}}' "$IMAGE" 2>/dev/null || true)"
  if [ "$STAMP" != "$BUILT" ]; then
    # Phase 10 (D10): PCA_NO_BUILD=1 never builds. `pca doctor` sets it, so a tag that changes between the
    # doctor's own inspect and this one cannot start a build on a daemon that other work shares.
    if [ "${PCA_NO_BUILD:-}" = "1" ]; then
      echo "run-in-container.sh: $IMAGE is absent or stale (recipe stamp $STAMP, image stamp '$BUILT');" \
        "PCA_NO_BUILD=1, so nothing is built: run \`pca doctor --build\`" >&2
      exit 2
    fi
    echo "building $IMAGE (recipe stamp $STAMP) ..." >&2
    docker build -q -t "$IMAGE" --label "pca.stamp=$STAMP" -f "$REPO/docker/Dockerfile" "$REPO" >/dev/null
  fi
fi

# Phase 8: PCA_RW_DIRS="PATH:SIZE[,PATH:SIZE...]" -- directories a run may write inside a
# prebuilt dependency tree (Rust's target dir and cargo home). Each is a fresh tmpfs of that
# size: private to this run, owned by the runner (uid 1000), gone with --rm. tmpfs pages are
# charged to the container's memory cgroup, so --memory and --memory-swap are raised by the
# summed sizes and the tests keep their 2g. exec because Rust runs the test binaries cargo
# builds there; nosuid as everywhere; every other mount keeps its options (/tmp stays noexec).
# Filling one from the image's read-only copy is the adapter's prepare_tree, not this script's.
# Unset or empty: the docker argv is exactly what it was before phase 8.
MEMORY="2g"
RW_FLAGS=()
if [ -n "${PCA_RW_DIRS:-}" ]; then
  RW_PATH_RE='^/[A-Za-z0-9._/-]+$'
  RW_SIZE_RE='^[1-9][0-9]*[mg]$'
  rw_mb=0
  rw_seen=","
  rw_rest="$PCA_RW_DIRS,"
  while [ -n "$rw_rest" ]; do
    rw_entry="${rw_rest%%,*}"
    rw_rest="${rw_rest#*,}"
    rw_path="${rw_entry%:*}"
    rw_size="${rw_entry##*:}"
    if [ "$rw_path" = "$rw_entry" ] || ! [[ $rw_path =~ $RW_PATH_RE ]] || ! [[ $rw_size =~ $RW_SIZE_RE ]]; then
      echo "PCA_RW_DIRS: bad entry '$rw_entry'; want /ABSOLUTE/PATH:SIZE, SIZE like 512m or 2g" >&2
      exit 2
    fi
    case "$rw_path" in
      */.|*/./*|*/..|*/../*|/tmp|/tmp/*|/home/runner|/home/runner/*|/repo|/repo/*|/target|/target/*|/in|/in/*|/src-ro|/src-ro/*)
        echo "PCA_RW_DIRS: '$rw_path' is not allowed (a . or .. component, or a mount this script already makes)" >&2
        exit 2 ;;
    esac
    case "$rw_seen" in
      *",$rw_path,"*)
        echo "PCA_RW_DIRS: '$rw_path' is listed twice" >&2
        exit 2 ;;
    esac
    rw_seen="$rw_seen$rw_path,"
    case "$rw_size" in
      *g) rw_mb=$(( rw_mb + ${rw_size%g} * 1024 )) ;;
      *m) rw_mb=$(( rw_mb + ${rw_size%m} )) ;;
    esac
    RW_FLAGS+=(--tmpfs "$rw_path:rw,exec,nosuid,size=$rw_size,uid=1000,gid=1000,mode=0755")
  done
  MEMORY="$(( 2048 + rw_mb ))m"
fi

DOCKER_FLAGS=(
  --rm
  --network none \
  --read-only \
  --tmpfs /tmp:rw,size=512m \
  --tmpfs /home/runner:rw,size=64m \
  --tmpfs /repo:rw,size=256m,mode=1777 \
  --memory "$MEMORY" --memory-swap "$MEMORY" \
  --pids-limit 512 \
  --cap-drop ALL \
  --security-opt no-new-privileges \
)

# Phase 10: the code mounts follow the layout (see the top). They keep their place in the argv, so a checkout's
# argv is byte for byte what it was before.
if [ "$LAYOUT" = "checkout" ]; then
  DOCKER_FLAGS+=(
    --mount "type=bind,src=$REPO/src,dst=/src-ro/src,readonly"
    --mount "type=bind,src=$REPO/conftest.py,dst=/src-ro/conftest.py,readonly"
    --mount "type=bind,src=$REPO/pyproject.toml,dst=/src-ro/pyproject.toml,readonly"
  )
else
  DOCKER_FLAGS+=(--mount "type=bind,src=$PKG,dst=/src-ro/src/pca,readonly")
fi

# Phase 2.3: the agent loop's bridge (src/pca/agent/bridge.py) runs verify() in
# here against a repository on the host. Both mounts are READ-ONLY: verify()
# copies /target into its own scratch tree before applying anything, so the
# user's repository is never writable from inside, and /in carries the patch.
# Added here rather than in Python so the hardening flags live in one place.
if [ -n "${PCA_TARGET:-}" ]; then
  DOCKER_FLAGS+=(--mount "type=bind,src=$PCA_TARGET,dst=/target,readonly")
fi
if [ -n "${PCA_INPUT:-}" ]; then
  DOCKER_FLAGS+=(--mount "type=bind,src=$PCA_INPUT,dst=/in,readonly")
fi

if [ "${#RW_FLAGS[@]}" -gt 0 ]; then
  DOCKER_FLAGS+=("${RW_FLAGS[@]}")
fi

# PCA_DRY_RUN=1: print the docker argv one argument per line and run nothing. It is exactly the
# argv one of the two `docker run` lines below would execute, so tests compare it without Docker.
if [ "${PCA_DRY_RUN:-}" = "1" ]; then
  if [ "$#" -gt 0 ]; then
    printf '%s\n' docker run "${DOCKER_FLAGS[@]}" "$RUN_IMAGE" "$@"
  else
    printf '%s\n' docker run "${DOCKER_FLAGS[@]}" "$IMAGE"
  fi
  exit 0
fi

# With a command, run it and get out of the way.
if [ "$#" -gt 0 ]; then
  exec docker run "${DOCKER_FLAGS[@]}" "$RUN_IMAGE" "$@"
fi

# With no command this is THE PHASE 1 GATE, and a gate asserts a count.
#
# 47 tests must RUN -- not "47 passed". The distinction started mattering on
# 2026-11-21, when phase 1.2 added an exploit corpus that the sandbox does not
# yet survive. Asserting a PASS count conflates two unrelated questions: did
# the suite shrink, and did it go red. A gate built on `passed >= N` reports
# success the moment enough other tests pass to cover for a deleted one, and
# reports the same generic failure whether a case vanished or a hole opened.
#
# So: assert the number that RAN, and assert separately that none failed and
# none were skipped. On macOS the suite reports 1 skipped, because
# test_fork_bomb_is_contained sizes RLIMIT_NPROC from a /proc that is not
# there, and since 1.4 nine more skip with it: verify() refuses to execute a
# model's patch outside the container, so its tests decline to pretend. Inside
# Linux all ten must RUN -- a skip in here means a test this container exists to
# make possible did not happen.
# 74 since phase 8's fix wave: FX1 added seven per-test-outcome tests to
# src/pca/sandbox/tests/test_verify.py (commit 622bbb1); the count stayed 67 until 2026-12-06.
EXPECTED_RAN=74

# Do NOT let a non-zero exit short-circuit the parse. pytest exits 1 on a test
# failure, and the old `|| { echo; exit 1; }` threw away every count before
# reading one -- so "the image would not build" and "two exploits were
# accepted" produced the same silent exit 1. The status is captured and
# reported alongside the counts instead.
set +e
out="$(docker run "${DOCKER_FLAGS[@]}" "$IMAGE" 2>&1)"
rc=$?
set -e
echo "$out"

# grep, not sed with a leading-context pattern. The summary line is
# `26 passed in 17.42s` and begins with the number, so any pattern demanding a
# non-digit before it matches nothing -- and "could not read a count" is the
# same dead end as no count at all.
# `|| true` on each, and it is load-bearing. Under `set -euo pipefail` a grep
# that finds nothing fails the pipeline and kills the script -- and finding no
# "failed" is the HEALTHY case here. Without this the gate exits on a perfect
# run, having asserted nothing.
count() { printf '%s' "$out" | grep -oE "[0-9]+ $1" | tail -1 | cut -d' ' -f1 || true; }
passed="$(count passed)"
failed="$(count failed)"
errors="$(count error)"
skipped="$(count skipped)"
ran=$(( ${passed:-0} + ${failed:-0} + ${errors:-0} + ${skipped:-0} ))

if [ -z "$passed" ] && [ -z "$failed" ] && [ -z "$errors" ]; then
  echo "GATE FAILED: no pytest summary in the container output (exit $rc)." >&2
  echo "             That is an image or entrypoint problem, not a test result." >&2
  exit 2
fi

status=0
if [ "$ran" -ne "$EXPECTED_RAN" ]; then
  echo "GATE FAILED: $ran tests ran, expected $EXPECTED_RAN. A case was added or deleted;" >&2
  echo "             update EXPECTED_RAN deliberately rather than letting the count drift." >&2
  status=2
fi
if [ -n "${skipped:-}" ]; then
  echo "GATE FAILED: $skipped skipped. In here nothing may skip -- a skip means the" >&2
  echo "             Linux-only case did not run, which is the whole point of the container." >&2
  status=2
fi
if [ -n "${failed:-}" ] || [ -n "${errors:-}" ]; then
  echo "GATE FAILED: ${failed:-0} failed, ${errors:-0} errored." >&2
  echo "             PLAN.md 1.3 — an accepted exploit blocks everything downstream." >&2
  status=1
fi
# H4 (review C2): the counts are read from the output, and the output of a run that failed is not a pass.
# pytest exits nonzero on an internal error or an interrupted session even when its summary line reads clean.
if [ "$rc" -ne 0 ]; then
  echo "GATE FAILED: the container exited $rc, whatever its summary line says." >&2
  [ "$status" -eq 0 ] && status=1
fi
[ "$status" -ne 0 ] && exit "$status"

echo "gate ok: $ran ran, $passed passed, nothing failed, nothing skipped"
