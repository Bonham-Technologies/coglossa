#!/usr/bin/env bash
# Tests deploy/ci/install-playwright-chromium.sh, CI's retrying browser install (CGL-193), with
# stub commands and a stub `sudo` that records its calls: no apt, no root, no waiting.
# Usage: deploy/tests/test-install-playwright-chromium.sh
set -euo pipefail
helper=$(cd "$(dirname "$0")/.." && pwd)/ci/install-playwright-chromium.sh
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

[ -x "$helper" ] || fail "$helper is missing or not executable"

# the stub sudo records each cleanup command instead of running it
cat >"$work/sudo" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$SUDO_LOG"
EOF
# the stub install: counts its runs, fails its first $FAILS runs, and hangs on run $HANG_ON
cat >"$work/install" <<'EOF'
#!/usr/bin/env bash
n=$(( $(cat "$COUNT" 2>/dev/null || echo 0) + 1 ))
echo "$n" >"$COUNT"
echo "stub install run $n: $*"
if [ "$n" = "${HANG_ON:-0}" ]; then sleep 60; fi
[ "$n" -gt "${FAILS:-0}" ] || { echo "E: Unable to locate package fonts-unifont" >&2; exit 100; }
EOF
chmod +x "$work/sudo" "$work/install"

export COGLOSSA_TEST_BROWSER_INSTALL_SUDO="$work/sudo"
export COGLOSSA_TEST_BROWSER_INSTALL_BACKOFF_SECONDS=0
export COGLOSSA_TEST_BROWSER_INSTALL_LOCK_WAIT_SECONDS=0
export COGLOSSA_TEST_BROWSER_INSTALL_ATTEMPT_SECONDS=2
export COGLOSSA_TEST_BROWSER_INSTALL_KILL_SECONDS=1
export SUDO_LOG="$work/sudo.log" COUNT="$work/count"

run() {  # runs the helper on the stub install; output in $work/out, its exit code in $status
  rm -f "$COUNT" "$SUDO_LOG"
  : >"$SUDO_LOG"
  status=0
  "$helper" "$work/install" install --with-deps chromium >"$work/out" 2>&1 || status=$?
}
runs() { cat "$COUNT" 2>/dev/null || echo 0; }
cleanups() { grep -c -- '^dpkg --configure -a$' "$SUDO_LOG" || true; }

# succeeds at once: one attempt, no cleanup, the command's arguments passed through
FAILS=0 run
[ "$status" = 0 ] || fail "first-try success exited $status: $(cat "$work/out")"
[ "$(runs)" = 1 ] || fail "first-try success ran $(runs) times"
[ -s "$SUDO_LOG" ] && fail "first-try success cleaned up: $(cat "$SUDO_LOG")"
grep -q "^stub install run 1: install --with-deps chromium$" "$work/out" \
  || fail "the arguments were not passed through: $(cat "$work/out")"
grep -q "^::group::" "$work/out" || fail "no ::group:: line for the attempt: $(cat "$work/out")"
grep -q "::error" "$work/out" && fail "first-try success printed an error: $(cat "$work/out")"
echo "ok - a first-try success runs once and cleans nothing"

# fails twice, then succeeds: three attempts, apt and dpkg cleared before each retry
FAILS=2 run
[ "$status" = 0 ] || fail "fail-fail-pass exited $status: $(cat "$work/out")"
[ "$(runs)" = 3 ] || fail "fail-fail-pass ran $(runs) times"
[ "$(cleanups)" = 2 ] || fail "fail-fail-pass cleaned up $(cleanups) times: $(cat "$SUDO_LOG")"
grep -q "^pkill " "$SUDO_LOG" || fail "leftover apt-get and dpkg were not killed: $(cat "$SUDO_LOG")"
[ "$(grep -c '^::group::' "$work/out")" = 3 ] || fail "not one ::group:: per attempt: $(cat "$work/out")"
grep -q "::error" "$work/out" && fail "a retried success printed an error: $(cat "$work/out")"
echo "ok - two failures, then a success on the third attempt"

# always fails: three attempts, then the install problem is named, and the job fails
FAILS=99 run
[ "$status" != 0 ] || fail "three failures exited 0: $(cat "$work/out")"
[ "$status" = 100 ] || fail "three failures did not keep the command's exit code 100: $status"
[ "$(runs)" = 3 ] || fail "three failures ran $(runs) times, not 3"
[ "$(cleanups)" = 2 ] || fail "three failures cleaned up $(cleanups) times: $(cat "$SUDO_LOG")"
grep -q '^::error title=Browser install failed::.*failed 3 times.*install problem, not a test failure' \
  "$work/out" || fail "no install-problem error line: $(cat "$work/out")"
echo "ok - three failures fail the step and say it is an install problem"

# hangs on the first attempt: the attempt is killed at its time limit and retried
start=$SECONDS
HANG_ON=1 FAILS=0 run
[ "$status" = 0 ] || fail "a hung first attempt exited $status: $(cat "$work/out")"
[ "$(runs)" = 2 ] || fail "a hung first attempt ran $(runs) times, not 2"
[ "$(cleanups)" = 1 ] || fail "a hung first attempt cleaned up $(cleanups) times"
[ $((SECONDS - start)) -lt 20 ] || fail "the hung attempt was not killed at its time limit"
grep -qi "timed out" "$work/out" || fail "the timeout is not reported: $(cat "$work/out")"
echo "ok - a hung attempt is killed at its time limit and retried"

# no command: a usage error, nothing run
status=0
"$helper" >"$work/out" 2>&1 || status=$?
[ "$status" = 2 ] || fail "no command exited $status, not 2: $(cat "$work/out")"
echo "ok - no command is a usage error"
