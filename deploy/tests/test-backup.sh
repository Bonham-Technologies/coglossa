#!/usr/bin/env bash
# Tests backup.sh against stub `docker` and `podman` commands that record their calls (CGL-242):
# Docker as before, Podman when it is the only engine, and the engine .env records on a host with
# both. No containers are needed. Usage: deploy/tests/test-backup.sh
set -euo pipefail
deploy=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir -p "$work/bin" "$work/pbin" "$work/site"
# One stub for both engines: docker's calls go to $DOCKER_LOG, podman's to $PODMAN_LOG; the compose commands write a fake dump
# and a real gzip archive. The podman one also answers install-time questions (engine.sh).
cat >"$work/stub" <<'EOF'
#!/usr/bin/env bash
if [ "$(basename "$0")" = podman ]; then echo "$*" >>"$PODMAN_LOG"; else echo "$*" >>"$DOCKER_LOG"; fi
case "$*" in
  --version) if [ "$(basename "$0")" = podman ]; then echo "podman version 4.9.3"; else echo "Docker version 27.3.1"; fi ;;
  "compose version --short") echo 2.29.1 ;;
  "info --format"*) echo "true true" ;;
  *"pg_dump"*) [ -z "${STUB_DUMP_FAIL:-}" ] || exit 1; echo dump ;;
  *"--entrypoint tar"*) echo files | gzip ;;
esac
EOF
chmod +x "$work/stub"
cp "$work/stub" "$work/bin/docker"
cp "$work/stub" "$work/pbin/podman"
cp "$work/stub" "$work/bin/podman"
# shellcheck source=deploy/tests/jail.sh
. "$deploy/tests/jail.sh"
jail=$(make_jail "$work/jail" bash env dirname basename date mkdir rm mv gzip sed tail tr sort head cat)
cp "$deploy/backup.sh" "$deploy/engine.sh" "$work/site/"
export PATH="$work/bin:$PATH"

backup() {  # runs backup.sh in the site into $work/out-dir; output in $work/out, calls in $work/log and $work/plog
  rm -rf "$work/out-dir"
  : >"$work/log"
  : >"$work/plog"
  DOCKER_LOG="$work/log" PODMAN_LOG="$work/plog" "$work/site/backup.sh" "$work/out-dir" >"$work/out" 2>&1
}
podman_only() { PATH="$work/pbin:$jail" backup; }  # podman, no docker
kept() { ls "$work/out-dir"; }  # the files the backup left

# Docker: the commands and the output are what they were before Podman support
backup || fail "docker: $(cat "$work/out")"
grep -q "^compose exec -T postgres pg_dump -U coglossa -d coglossa --format=custom$" "$work/log" || fail "docker: no dump: $(cat "$work/log")"
grep -q "^compose run --rm --no-deps -T --entrypoint tar worker -C /data/files -czf - .$" "$work/log" || fail "docker: no files: $(cat "$work/log")"
{ [ "$(wc -l <"$work/out")" -eq 1 ] && grep -q "^Backed up to $work/out-dir/coglossa-db-.*\.dump and .*coglossa-files-.*\.tar\.gz$" "$work/out"; } \
  || fail "docker: the output changed: $(cat "$work/out")"
[ "$(kept | wc -l)" -eq 2 ] || fail "docker: $(kept)"
[ ! -s "$work/plog" ] || fail "docker: podman was called: $(cat "$work/plog")"
echo "ok - on Docker a backup is what it was"

if STUB_DUMP_FAIL=1 backup; then fail "docker: a failed dump was kept"; fi
grep -qx "error: the database backup failed; is Coglossa running (docker compose ps)?" "$work/out" || fail "docker dump fails: $(cat "$work/out")"
[ -z "$(kept)" ] || fail "docker dump fails: files were left: $(kept)"
echo "ok - a failed database backup on Docker leaves nothing"

# Podman alone: the same commands through podman compose, and it says so
podman_only || fail "podman: $(cat "$work/out")"
{ grep -q "^compose exec -T postgres pg_dump" "$work/plog" && grep -q "^compose run --rm --no-deps -T --entrypoint tar worker" "$work/plog"; } \
  || fail "podman: not run with podman compose: $(cat "$work/plog")"
grep -qx "Using Podman 4.9.3 (rootless) with Docker Compose 2.29.1 (podman compose)." "$work/out" || fail "podman: not named: $(cat "$work/out")"
[ "$(kept | wc -l)" -eq 2 ] || fail "podman: $(kept)"
if STUB_DUMP_FAIL=1 podman_only; then fail "podman: a failed dump was kept"; fi
grep -qx "error: the database backup failed; is Coglossa running (podman compose ps)?" "$work/out" || fail "podman dump fails: $(cat "$work/out")"
echo "ok - with Podman alone, backup.sh uses podman compose and says so"

# Both engines, and .env records Podman (install.sh writes it): podman, never docker's volumes
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" "COGLOSSA_ENGINE=podman" >"$work/site/.env"
backup || fail "recorded podman: $(cat "$work/out")"
if grep -q "^compose" "$work/log"; then fail "recorded podman: run with the other engine: $(cat "$work/log")"; fi
grep -q "^compose exec -T postgres pg_dump" "$work/plog" || fail "recorded podman: not run with podman: $(cat "$work/plog")"
grep -q "^Using Podman" "$work/out" || fail "recorded podman: $(cat "$work/out")"
if COGLOSSA_ENGINE=docker backup; then fail "COGLOSSA_ENGINE=docker over a Podman install was accepted"; fi
grep -q "^error: this install runs on podman (COGLOSSA_ENGINE=podman in .env)" "$work/out" || fail "engine conflict: $(cat "$work/out")"
if grep -q "^compose" "$work/log"; then fail "engine conflict: something ran: $(cat "$work/log")"; fi
echo "ok - on a host with both engines, the engine .env records is the one backed up"

echo "backup.sh: all tests passed"
