#!/usr/bin/env bash
# CI's browser install (CGL-193). Runs a Playwright install that pulls Chromium's system packages
# from apt, such as `pnpm exec playwright install --with-deps chromium`, up to 3 times, each under
# a time limit, because a stale or slow Ubuntu mirror ("Unable to locate package ...") fails it
# now and then. Playwright runs apt-get update itself, so each retry reads a fresh index. Before a
# retry it lets apt and dpkg finish, kills any left over and repairs dpkg, then waits a little.
# When every attempt fails it says so in the job log as an install problem, not a test failure.
# Usage: deploy/ci/install-playwright-chromium.sh COMMAND [ARG...]
set -euo pipefail
[ $# -gt 0 ] || { echo "usage: $0 COMMAND [ARG...]" >&2; exit 2; }

attempts=3
# Overridden only by deploy/tests/test-install-playwright-chromium.sh, so the test runs without
# root and without waiting; CI sets none of them (deploy/tests/check_workflows.py enforces it).
attempt_seconds=${COGLOSSA_TEST_BROWSER_INSTALL_ATTEMPT_SECONDS:-180}
kill_seconds=${COGLOSSA_TEST_BROWSER_INSTALL_KILL_SECONDS:-20}
backoff_seconds=${COGLOSSA_TEST_BROWSER_INSTALL_BACKOFF_SECONDS:-15}
lock_wait_seconds=${COGLOSSA_TEST_BROWSER_INSTALL_LOCK_WAIT_SECONDS:-30}
sudo=${COGLOSSA_TEST_BROWSER_INSTALL_SUDO:-sudo}

clear_apt() {  # a killed attempt can leave apt-get or dpkg running, or dpkg half-configured
  local waited=0
  while [ "$waited" -lt "$lock_wait_seconds" ] && pgrep -x 'apt-get|dpkg' >/dev/null; do
    sleep 1
    waited=$((waited + 1))
  done
  "$sudo" pkill -KILL -x 'apt-get|dpkg' || true
  "$sudo" dpkg --configure -a || echo "dpkg --configure -a failed; retrying anyway"
}

status=1
reason=""
for attempt in $(seq 1 "$attempts"); do
  echo "::group::Installing Chromium and its system packages, attempt $attempt of $attempts"
  status=0
  timeout -k "$kill_seconds" "$attempt_seconds" "$@" || status=$?
  echo "::endgroup::"
  if [ "$status" = 0 ]; then
    echo "Browser install: attempt $attempt of $attempts succeeded."
    exit 0
  fi
  case $status in
    124 | 137) reason="timed out after $attempt_seconds s" ;;
    *) reason="exit $status" ;;
  esac
  echo "Browser install: attempt $attempt of $attempts failed ($reason)."
  [ "$attempt" -lt "$attempts" ] || break
  echo "::warning title=Browser install retried::Attempt $attempt of $attempts to install" \
    "Chromium and its system packages failed ($reason); clearing apt and dpkg, then retrying."
  clear_apt
  sleep $((backoff_seconds * attempt))
done

echo "::error title=Browser install failed::Installing Chromium and its system packages failed" \
  "$attempts times (apt mirror or network). This is an install problem, not a test failure;" \
  "re-run the job."
exit "$status"
