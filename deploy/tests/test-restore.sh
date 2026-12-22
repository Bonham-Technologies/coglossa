#!/usr/bin/env bash
# Tests restore.sh's validation against a stub `docker` that records its calls: a bad input must be
# refused before any service is stopped. Usage: deploy/tests/test-restore.sh
set -euo pipefail
deploy=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir -p "$work/bin" "$work/src"
cat >"$work/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$DOCKER_LOG"
case "$*" in
  "volume ls"*) for v in ${STUB_VOLUMES:-}; do echo "$v"; done ;;
  *"pg_restore -l"*) [ -z "${STUB_BAD_DUMP:-}" ] || exit 1 ;;
  *"pg_restore -f /dev/null"*) [ -z "${STUB_TRUNCATED_DUMP:-}" ] || exit 1 ;;
  *"pg_restore --no-owner"*) [ -z "${STUB_DB_RESTORE_FAIL:-}" ] || exit 1 ;;  # the database step
  *"--entrypoint sh"*)  # the files step; STUB_FILES_NOSTART fails before it starts
    [ -z "${STUB_FILES_NOSTART:-}" ] || exit 1
    [ -n "${STUB_FILES_NO_MARKER:-}" ] || echo files-step-started
    exit "${STUB_FILES_RC:-0}" ;;
esac
EOF
chmod +x "$work/bin/docker"
export PATH="$work/bin:$PATH"

echo hello >"$work/src/a.txt"
tar -czf "$work/files.tar.gz" -C "$work/src" .
echo dump >"$work/db.dump"
echo "not gzip" >"$work/bad.tar.gz"

restore() {  # runs restore.sh with --yes; output in $work/out, docker calls in $work/log
  : >"$work/log"
  DOCKER_LOG="$work/log" "$deploy/restore.sh" --yes "$@" >"$work/out" 2>&1
}

if restore "$work/db.dump" "$work/bad.tar.gz"; then fail "a bad archive was accepted"; fi
grep -q "^error: .*bad.tar.gz is not a valid files archive" "$work/out" || fail "bad archive: $(cat "$work/out")"
! grep -q "stop" "$work/log" || fail "bad archive: services were stopped"
echo "ok - a bad files archive is refused before anything is stopped"

if restore "$work/files.tar.gz" "$work/db.dump"; then fail "swapped arguments were accepted"; fi
grep -q "^error: .*db.dump is not a valid files archive" "$work/out" || fail "swapped: $(cat "$work/out")"
! grep -q "stop" "$work/log" || fail "swapped: services were stopped"
echo "ok - swapped arguments are refused"

if STUB_BAD_DUMP=1 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a bad dump was accepted"; fi
grep -q "^error: .*db.dump is not a valid database dump" "$work/out" || fail "bad dump: $(cat "$work/out")"
! grep -q "stop" "$work/log" || fail "bad dump: services were stopped"
echo "ok - a bad database dump is refused before anything is stopped"

# pg_restore -l reads only the table of contents, so a truncated dump passes it: the whole dump is
# read before anything is stopped or changed, and the refusal is one line naming the file
if STUB_TRUNCATED_DUMP=1 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a truncated dump was accepted"; fi
grep -q "^error: .*db.dump is incomplete or damaged" "$work/out" || fail "truncated dump: $(cat "$work/out")"
[ "$(wc -l <"$work/out")" -eq 1 ] || fail "truncated dump: not one line: $(cat "$work/out")"
if grep -q "stop\|DROP SCHEMA\|--entrypoint" "$work/log"; then fail "truncated dump: something was changed: $(cat "$work/log")"; fi
echo "ok - a truncated database dump is refused before anything is changed"

if "$deploy/restore.sh" "$work/db.dump" "$work/files.tar.gz" </dev/null >"$work/out" 2>&1; then fail "no terminal, no --yes"; fi
grep -q "^error: this needs a terminal" "$work/out" || fail "no tty: $(cat "$work/out")"
echo "ok - no terminal and no --yes is refused"

restore "$work/db.dump" "$work/files.tar.gz" || fail "good restore: $(cat "$work/out")"
grep -q "^compose stop api worker" "$work/log" || fail "good restore: no stop"
read_at=$(grep -n "pg_restore -f /dev/null" "$work/log" | cut -d: -f1 || true)
stop_at=$(grep -n "^compose stop" "$work/log" | cut -d: -f1 || true)
if [ -z "$read_at" ] || [ "$read_at" -gt "$stop_at" ]; then fail "good restore: the whole dump is not read before the stop"; fi
# a backup from before a schema-changing upgrade: the newer tables must go too, in the same
# transaction as the restore (the air-gap test restores over a newer schema for real)
grep -q "BEGIN; DROP SCHEMA public CASCADE;" "$work/log" || fail "good restore: the schema is not emptied first"
grep -q 'pg_restore --no-owner -f - && echo "COMMIT;"' "$work/log" || fail "good restore: COMMIT does not wait for pg_restore"
[ "$(tail -n1 "$work/log")" = "compose up -d --wait" ] || fail "good restore: not restarted: $(cat "$work/log")"
echo "ok - a good restore stops, restores and restarts"

# a failing database step (pg_restore or psql inside the one transaction): one plain error, the
# files step never runs, and Coglossa is brought back up
if STUB_DB_RESTORE_FAIL=1 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a database restore failure was ignored"; fi
grep -q "^error: the database restore failed and was rolled back" "$work/out" || fail "db fail: $(cat "$work/out")"
[ "$(wc -l <"$work/out")" -eq 1 ] || fail "db fail: not one line: $(cat "$work/out")"
if grep -q "\-\-entrypoint" "$work/log"; then fail "db fail: the files step ran: $(cat "$work/log")"; fi
if grep -q "^compose up -d --wait$" "$work/log"; then fail "db fail: the final health wait ran: $(cat "$work/log")"; fi
[ "$(grep -c "^compose stop" "$work/log")" -eq 1 ] || fail "db fail: services stopped other than once: $(cat "$work/log")"
[ "$(tail -n1 "$work/log")" = "compose up -d" ] || fail "db fail: not restarted: $(cat "$work/log")"
echo "ok - a failing database restore stops there, leaves the files alone and restarts Coglossa"

if STUB_FILES_RC=4 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a files failure was ignored"; fi
grep -q "^error: the files restore failed after the old files were removed" "$work/out" || fail "files fail: $(cat "$work/out")"
[ "$(tail -n1 "$work/log")" = "compose up -d" ] || fail "files fail: not restarted: $(cat "$work/log")"
echo "ok - a files failure says so and restarts Coglossa"

if STUB_FILES_NOSTART=1 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a files step that did not start was ignored"; fi
grep -q "^error: the files restore could not start, so the old files are untouched" "$work/out" || fail "files no start: $(cat "$work/out")"
if grep -q "were removed" "$work/out"; then fail "files no start: says the old files were removed"; fi
[ "$(tail -n1 "$work/log")" = "compose up -d" ] || fail "files no start: not restarted: $(cat "$work/log")"
echo "ok - a files step that could not start says the old files are untouched"

# exit 4 comes only from the step itself: the old files went even if the marker never arrived
if STUB_FILES_NO_MARKER=1 STUB_FILES_RC=4 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a files failure without the marker was ignored"; fi
grep -q "^error: the files restore failed after the old files were removed" "$work/out" || fail "files fail, no marker: $(cat "$work/out")"
echo "ok - a files failure is reported as one even if the marker was lost"

# a failure after the marker with any other code (the container was killed, say) means the old files may be gone
if STUB_FILES_RC=137 restore "$work/db.dump" "$work/files.tar.gz"; then fail "a killed files step was ignored"; fi
grep -q "^error: the files restore failed after the old files were removed" "$work/out" || fail "files killed: $(cat "$work/out")"
echo "ok - a files step that started and then died says the old files were removed"

# CGL-242: Podman. restore.sh and engine.sh copied into an install directory of their own (for its
# .env), a stub podman that answers as the stub docker does, and a PATH without docker or podman.
# shellcheck source=deploy/tests/jail.sh
. "$deploy/tests/jail.sh"
jail=$(make_jail "$work/jail" bash env dirname basename gzip tar sed tail tr sort head cat)
mkdir -p "$work/pbin" "$work/site"
{
  echo '#!/usr/bin/env bash'
  echo 'case "$*" in'
  echo '  --version) echo "podman version 5.4.2"; exit 0 ;;'
  echo '  "compose version --short") echo 2.29.1; exit 0 ;;'
  echo '  "info --format"*) echo "true true"; exit 0 ;;'
  echo 'esac'
  sed -e 1d -e 's/DOCKER_LOG/PODMAN_LOG/' "$work/bin/docker"
} >"$work/pbin/podman"
chmod +x "$work/pbin/podman"
cp "$work/pbin/podman" "$work/bin/podman"
cp "$deploy/restore.sh" "$deploy/engine.sh" "$work/site/"
restore_site() {  # restore.sh --yes in the site; output in $work/out, calls in $work/log and $work/plog
  : >"$work/log"
  : >"$work/plog"
  DOCKER_LOG="$work/log" PODMAN_LOG="$work/plog" "$work/site/restore.sh" --yes "$@" >"$work/out" 2>&1
}
podman_only() { PATH="$work/pbin:$jail" restore_site "$@"; }

podman_only "$work/db.dump" "$work/files.tar.gz" || fail "podman: $(cat "$work/out")"
grep -qx "Using Podman 5.4.2 (rootless) with Docker Compose 2.29.1 (podman compose)." "$work/out" || fail "podman: not named: $(cat "$work/out")"
grep -q "^compose stop api worker$" "$work/plog" || fail "podman: no stop: $(cat "$work/plog")"
grep -q 'pg_restore --no-owner -f - && echo "COMMIT;"' "$work/plog" || fail "podman: no database restore: $(cat "$work/plog")"
[ "$(tail -n1 "$work/plog")" = "compose up -d --wait" ] || fail "podman: not restarted: $(cat "$work/plog")"
grep -q "^Restored " "$work/out" || fail "podman: $(cat "$work/out")"
echo "ok - with Podman alone, restore.sh uses podman compose and says so"

if podman_only "$work/db.dump" "$work/bad.tar.gz"; then fail "podman: a bad archive was accepted"; fi
grep -q "^error: .*bad.tar.gz is not a valid files archive" "$work/out" || fail "podman bad archive: $(cat "$work/out")"
if grep -q "stop" "$work/plog"; then fail "podman bad archive: services were stopped"; fi
if STUB_DB_RESTORE_FAIL=1 podman_only "$work/db.dump" "$work/files.tar.gz"; then fail "podman: a database failure was ignored"; fi
grep -q "^error: the database restore failed and was rolled back" "$work/out" || fail "podman db fail: $(cat "$work/out")"
[ "$(tail -n1 "$work/plog")" = "compose up -d" ] || fail "podman db fail: not restarted: $(cat "$work/plog")"
echo "ok - on Podman a bad input is refused before the stop, and a failure restarts Coglossa"

# COGLOSSA_ENGINE=podman in a Docker install's directory: refused before anything runs
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" >"$work/site/.env"
if COGLOSSA_ENGINE=podman STUB_VOLUMES=coglossa_pgdata restore_site "$work/db.dump" "$work/files.tar.gz"; then
  fail "COGLOSSA_ENGINE=podman over a Docker install was accepted"
fi
grep -q "^error: this install's data is in Docker's volumes" "$work/out" || fail "podman over docker: $(cat "$work/out")"
if grep -q "^compose" "$work/log" "$work/plog"; then fail "podman over docker: something ran"; fi
echo "ok - COGLOSSA_ENGINE=podman never restores beside a Docker install's data"

# both engines, and .env records Podman: the restore never reaches Docker's (empty) volumes
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" "COGLOSSA_ENGINE=podman" >"$work/site/.env"
restore_site "$work/db.dump" "$work/files.tar.gz" || fail "recorded podman: $(cat "$work/out")"
grep -q "^compose stop api worker$" "$work/plog" || fail "recorded podman: not restored with podman: $(cat "$work/plog")"
if grep -q "^compose" "$work/log"; then fail "recorded podman: docker compose ran: $(cat "$work/log")"; fi
if COGLOSSA_ENGINE=docker restore_site "$work/db.dump" "$work/files.tar.gz"; then fail "COGLOSSA_ENGINE=docker over a Podman install was accepted"; fi
grep -q "^error: this install runs on podman (COGLOSSA_ENGINE=podman in .env)" "$work/out" || fail "engine conflict: $(cat "$work/out")"
if grep -q "^compose" "$work/log" "$work/plog"; then fail "engine conflict: something ran"; fi
echo "ok - on a host with both engines, the engine .env records is the one restored"

if DOCKER_HOST=unix:///run/docker.sock podman_only "$work/db.dump" "$work/files.tar.gz"; then fail "podman: DOCKER_HOST was accepted"; fi
grep -q "^error: DOCKER_HOST is set; on Podman" "$work/out" || fail "podman DOCKER_HOST: $(cat "$work/out")"
if grep -q "^compose" "$work/plog"; then fail "podman DOCKER_HOST: something ran: $(cat "$work/plog")"; fi
echo "ok - on Podman, DOCKER_HOST is refused before anything runs"

echo "restore.sh: all tests passed"
