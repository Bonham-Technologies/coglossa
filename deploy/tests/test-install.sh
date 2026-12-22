#!/usr/bin/env bash
# Tests install.sh against a minimal fake bundle and a stub `docker` that records its calls.
# No images and no Docker daemon are needed. Usage: deploy/tests/test-install.sh
set -euo pipefail
deploy=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }

mkdir -p "$work/bin"
cat >"$work/bin/sha256" <<'EOF'
#!/usr/bin/env bash
if command -v sha256sum >/dev/null; then exec sha256sum "$@"; else exec shasum -a 256 "$@"; fi
EOF
cat >"$work/bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$DOCKER_LOG"
if [ "$1 $2" = "compose version" ]; then echo "${STUB_COMPOSE_VERSION:-2.29.1}"; fi
if [ "$1 $2" = "volume ls" ]; then  # the volumes in $STUB_VOLUMES and $STUB_VOLUMES_FILE, or a daemon error
  if [ -n "${STUB_VOLUME_LS_FAIL:-}" ]; then echo "Cannot connect to the Docker daemon" >&2; exit 1; fi
  for v in ${STUB_VOLUMES:-}; do echo "$v"; done
  if [ -n "${STUB_VOLUMES_FILE:-}" ]; then cat "$STUB_VOLUMES_FILE"; fi
fi
EOF
chmod +x "$work/bin/docker" "$work/bin/sha256"
export PATH="$work/bin:$PATH"

# CGL-242: Podman. A stub `podman` that records its calls in $PODMAN_LOG, and a PATH "jail" holding
# only the tools install.sh uses, so a case can run with podman and no docker, or with neither.
# shellcheck source=deploy/tests/jail.sh
. "$deploy/tests/jail.sh"
mkdir -p "$work/pbin" "$work/shim"
jail=$(make_jail "$work/jail" bash env dirname basename sed grep tail tr sort head paste cat cp chmod find od mv rm \
  sha256sum shasum)
cat >"$work/pbin/podman" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$PODMAN_LOG"
case "$*" in
  --version) echo "podman version ${STUB_PODMAN_VERSION:-5.4.2}" ;;
  "compose version --short")  # the provider's version; STUB_NO_PROVIDER: none found
    if [ -n "${STUB_NO_PROVIDER:-}" ]; then echo "Error: looking up compose provider failed" >&2; exit 125; fi
    echo "${STUB_COMPOSE_VERSION:-2.29.1}" ;;
  "info --format"*) echo "${STUB_ROOTLESS:-true} ${STUB_SOCKET:-true}" ;;
  "volume ls"*)
    if [ -n "${STUB_VOLUME_LS_FAIL:-}" ]; then echo "Error: cannot list volumes" >&2; exit 125; fi
    for v in ${STUB_VOLUMES:-}; do echo "$v"; done ;;
esac
EOF
# the podman-docker package's `docker`: a script that runs podman
cat >"$work/shim/docker" <<'EOF'
#!/usr/bin/env bash
echo "Emulate Docker CLI using podman. Create /etc/containers/nodocker to quiet msg." >&2
exec podman "$@"
EOF
chmod +x "$work/pbin/podman" "$work/shim/docker"
cp "$work/pbin/podman" "$work/bin/podman"  # beside the stub docker: called only with COGLOSSA_ENGINE=podman
unset COMPOSE_PROJECT_NAME  # install.sh reads it for the volume names; the tests set it themselves

new_bundle() {  # a fresh bundle directory, checksummed as bundle.sh does; prints its path
  # $1: the scorer build its manifest.json names (cpu or cuda); without it, no manifest
  local b
  b=$(mktemp -d "$work/bundle-XXXXXX")
  mkdir -p "$b/images" "$b/config"
  cp "$deploy/install.sh" "$deploy/engine.sh" "$b/"
  echo app >"$b/images/app.tar"
  echo scorer >"$b/images/scorer.tar"
  cp "$deploy/config/coglossa.example.yaml" "$b/config/"
  cp "$deploy/../engine/coglossa/scoring/tiers.yaml" "$b/config/tiers.example.yaml"
  echo 0.0.0-test >"$b/VERSION"
  if [ -n "${1:-}" ]; then printf '{\n  "scorer": {\n    "build": "%s",\n    "torch_index": "x"\n  }\n}\n' "$1" >"$b/manifest.json"; fi
  # shellcheck disable=SC2094  # find skips SHA256SUMS, so it is not read while written
  (cd "$b" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256 >SHA256SUMS)
  echo "$b"
}

install() {  # runs install.sh in bundle $1 with args; output in $work/out, docker calls in $work/log
  local b=$1; shift
  : >"$work/log"
  : >"$work/plog"
  DOCKER_LOG="$work/log" PODMAN_LOG="$work/plog" "$b/install.sh" "$@" >"$work/out" 2>&1
}
podman_only() { PATH="$work/pbin:$jail" install "$@"; }  # podman, no docker

# a fresh install loads every image and creates the config and .env
b=$(new_bundle)
install "$b" || fail "fresh install: $(cat "$work/out")"
{ grep -qx "load -i images/app.tar" "$work/log" && grep -qx "load -i images/scorer.tar" "$work/log"; } \
  || fail "fresh install: images not loaded: $(cat "$work/log")"
cmp -s "$b/config/coglossa.yaml" "$b/config/coglossa.example.yaml" || fail "config not created"
cmp -s "$b/config/tiers.yaml" "$b/config/tiers.example.yaml" || fail "config/tiers.yaml not created"
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail ".env has no 48-hex password"
[ "$(stat -c %a "$b/.env" 2>/dev/null || stat -f %Lp "$b/.env")" = 600 ] || fail ".env must be mode 600"
{ grep -q "config/coglossa.yaml" "$work/out" && grep -q "docker compose up -d --wait" "$work/out"; } \
  || fail "the next steps are not printed"
grep -q "docker compose up -d --wait --force-recreate migrate api worker" "$work/out" \
  || fail "how to apply a config change is not printed"
grep -qx "volume ls --quiet" "$work/log" || fail "fresh install: no database volume check: $(cat "$work/log")"
echo "ok - a fresh install"

# Review Focus 1: a second run keeps the config, the tiers and .env; the edited tiers are not
# checked against SHA256SUMS (an upgrade copies them in, then runs install.sh)
echo "# edited" >>"$b/config/coglossa.yaml"
echo 'pairs: { "en>yo": B }' >>"$b/config/tiers.yaml"
cp "$b/config/coglossa.yaml" "$work/config.before"
cp "$b/config/tiers.yaml" "$work/tiers.before"
cp "$b/.env" "$work/env.before"
install "$b" || fail "second run: $(cat "$work/out")"
cmp -s "$b/config/coglossa.yaml" "$work/config.before" || fail "second run changed the config"
cmp -s "$b/config/tiers.yaml" "$work/tiers.before" || fail "second run changed config/tiers.yaml"
cmp -s "$b/.env" "$work/env.before" || fail "second run changed .env"
echo "ok - a second run keeps the config, the tiers and .env"

# Review Focus 2: a damaged or incomplete bundle is refused before anything is loaded
b=$(new_bundle)
echo x >>"$b/images/scorer.tar"
if install "$b"; then fail "a damaged bundle was installed"; fi
grep -q "^error: the bundle is damaged or incomplete (.*images/scorer.tar" "$work/out" \
  || fail "damaged: $(cat "$work/out")"
grep -q "^load" "$work/log" && fail "damaged: an image was loaded"
[ -e "$b/.env" ] && fail "damaged: .env was created"
echo "ok - a damaged bundle is refused"

b=$(new_bundle)
rm "$b/images/app.tar"
if install "$b"; then fail "an incomplete bundle was installed"; fi
grep -q "^error: the bundle is damaged or incomplete (.*images/app.tar" "$work/out" \
  || fail "incomplete: $(cat "$work/out")"
echo "ok - an incomplete bundle is refused"

b=$(new_bundle)
rm "$b/SHA256SUMS"
if install "$b"; then fail "a bundle without SHA256SUMS was installed"; fi
grep -q "^error: SHA256SUMS is missing" "$work/out" || fail "no SHA256SUMS: $(cat "$work/out")"
echo "ok - a bundle without checksums is refused"

b=$(new_bundle)
if STUB_COMPOSE_VERSION=2.20.3 install "$b"; then fail "an old Compose was accepted"; fi
grep -q "^error: Docker Compose 2.20.3 is too old; Coglossa needs 2.24.0 or newer" "$work/out" \
  || fail "old compose: $(cat "$work/out")"
STUB_COMPOSE_VERSION=v5.1.3 install "$b" || fail "Compose v5.1.3 was refused: $(cat "$work/out")"
echo "ok - the Compose version is checked"

b=$(new_bundle)
install "$b" --gpu || fail "--gpu: $(cat "$work/out")"
install "$b" --gpu || fail "--gpu twice: $(cat "$work/out")"
[ "$(grep -c '^COMPOSE_FILE=compose.yaml:compose.gpu.yaml$' "$b/.env")" = 1 ] || fail "--gpu: COMPOSE_FILE once"
echo "ok - --gpu adds the GPU compose file once"

# an edited .env without its last newline: COMPOSE_FILE goes on a line of its own
b=$(new_bundle)
install "$b" || fail "no newline: first run: $(cat "$work/out")"
printf 'GPU_A_KEY=secret' >>"$b/.env"
install "$b" --gpu || fail "no newline: --gpu: $(cat "$work/out")"
{ grep -qx 'GPU_A_KEY=secret' "$b/.env" && grep -qx 'COMPOSE_FILE=compose.yaml:compose.gpu.yaml' "$b/.env"; } \
  || fail "no newline: COMPOSE_FILE joined the last line: $(cat "$b/.env")"
echo "ok - --gpu after a last line without a newline"

# --gpu over a COMPOSE_FILE the operator chose: stop and say what to change, before loading
b=$(new_bundle)
install "$b" || fail "other COMPOSE_FILE: first run: $(cat "$work/out")"
echo 'COMPOSE_FILE=compose.yaml:compose.site.yaml' >>"$b/.env"
cp "$b/.env" "$work/env.before"
if install "$b" --gpu; then fail "--gpu was accepted over another COMPOSE_FILE"; fi
grep -q "^error: .env has COMPOSE_FILE=compose.yaml:compose.site.yaml.*COMPOSE_FILE=compose.yaml:compose.site.yaml:compose.gpu.yaml" "$work/out" \
  || fail "other COMPOSE_FILE: $(cat "$work/out")"
if grep -q "^load" "$work/log"; then fail "other COMPOSE_FILE: an image was loaded"; fi
cmp -s "$b/.env" "$work/env.before" || fail "other COMPOSE_FILE: .env changed"
echo "ok - --gpu stops over another COMPOSE_FILE"

# ... but carries on when that COMPOSE_FILE already has the GPU file, and sets the plain default
b=$(new_bundle)
install "$b" || fail "gpu in COMPOSE_FILE: first run: $(cat "$work/out")"
echo 'COMPOSE_FILE="compose.yaml:compose.gpu.yaml:compose.site.yaml"' >>"$b/.env"
cp "$b/.env" "$work/env.before"
install "$b" --gpu || fail "gpu in COMPOSE_FILE: $(cat "$work/out")"
cmp -s "$b/.env" "$work/env.before" || fail "gpu in COMPOSE_FILE: .env changed"
b=$(new_bundle)
install "$b" || fail "default COMPOSE_FILE: first run: $(cat "$work/out")"
echo 'COMPOSE_FILE=compose.yaml' >>"$b/.env"
install "$b" --gpu || fail "default COMPOSE_FILE: $(cat "$work/out")"
[ "$(grep '^COMPOSE_FILE=' "$b/.env")" = "COMPOSE_FILE=compose.yaml:compose.gpu.yaml" ] \
  || fail "default COMPOSE_FILE: not set to the GPU files: $(cat "$b/.env")"
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail "default COMPOSE_FILE: password lost"
[ "$(stat -c %a "$b/.env" 2>/dev/null || stat -f %Lp "$b/.env")" = 600 ] || fail "default COMPOSE_FILE: .env must stay mode 600"
echo "ok - --gpu keeps a COMPOSE_FILE with the GPU file and replaces the plain default"

# compose also reads "export COMPOSE_FILE=" and indented lines: --gpu must not add a second
# line that overrides them
b=$(new_bundle)
install "$b" || fail "export COMPOSE_FILE: first run: $(cat "$work/out")"
echo 'export COMPOSE_FILE=compose.yaml:compose.site.yaml' >>"$b/.env"
cp "$b/.env" "$work/env.before"
if install "$b" --gpu; then fail "--gpu was accepted over an exported COMPOSE_FILE"; fi
grep -q "^error: .env has COMPOSE_FILE=compose.yaml:compose.site.yaml," "$work/out" \
  || fail "export COMPOSE_FILE: $(cat "$work/out")"
cmp -s "$b/.env" "$work/env.before" || fail "export COMPOSE_FILE: .env changed"
# the last line is the one compose uses: a plain default after a GPU line is still replaced
b=$(new_bundle)
install "$b" || fail "two COMPOSE_FILE lines: first run: $(cat "$work/out")"
printf '%s\n' 'COMPOSE_FILE=./compose.yaml:./compose.gpu.yaml' ' COMPOSE_FILE = "compose.yaml" # default' >>"$b/.env"
install "$b" --gpu || fail "two COMPOSE_FILE lines: $(cat "$work/out")"
[ "$(grep -c 'COMPOSE_FILE=compose.yaml:compose.gpu.yaml$' "$b/.env")" = 2 ] \
  || fail "two COMPOSE_FILE lines: the last is not the GPU files: $(cat "$b/.env")"
echo "ok - --gpu reads COMPOSE_FILE as compose does (export, blanks, quotes, the last line)"

# only the archives SHA256SUMS lists are loaded; an extra one is named and skipped
b=$(new_bundle)
echo extra >"$b/images/extra.tar"
install "$b" || fail "unlisted archive: $(cat "$work/out")"
if grep -q "extra.tar" "$work/log"; then fail "unlisted archive: images/extra.tar was loaded"; fi
{ grep -qx "load -i images/app.tar" "$work/log" && grep -qx "load -i images/scorer.tar" "$work/log"; } \
  || fail "unlisted archive: the listed images were not loaded: $(cat "$work/log")"
grep -q "^warning: images/extra.tar is not in SHA256SUMS" "$work/out" \
  || fail "unlisted archive: no warning: $(cat "$work/out")"
echo "ok - an archive SHA256SUMS does not list is not loaded"

# a SHA256SUMS line that leaves images/ is checked but never loaded
b=$(new_bundle)
echo outside >"$b/outside.tar"
(cd "$b" && sha256 outside.tar | sed 's#  outside#  ./images/../outside#' >>SHA256SUMS)
install "$b" || fail "path outside images/: $(cat "$work/out")"
if grep -q "outside" "$work/log"; then fail "path outside images/: it was loaded: $(cat "$work/log")"; fi
echo "ok - a SHA256SUMS entry outside images/ is not loaded"

# SHA256SUMS written in binary mode (`*` before the name) and without the ./ prefix
b=$(new_bundle)
sed -E 's#^([0-9a-f]+)  \./#\1 *#' "$b/SHA256SUMS" >"$work/sums" && cp "$work/sums" "$b/SHA256SUMS"
grep -q ' \*images/app.tar$' "$b/SHA256SUMS" || fail "binary mode: the test's SHA256SUMS was not rewritten"
install "$b" || fail "binary mode: $(cat "$work/out")"
{ grep -qx "load -i images/app.tar" "$work/log" && grep -qx "load -i images/scorer.tar" "$work/log"; } \
  || fail "binary mode: images not loaded: $(cat "$work/log")"
if grep -q "^warning" "$work/out"; then fail "binary mode: $(cat "$work/out")"; fi
echo "ok - a SHA256SUMS in binary mode lists the archives too"

# --gpu needs the CUDA scorer; a bundle built with the CPU one says so before anything else
b=$(new_bundle cpu)
if install "$b" --gpu; then fail "--gpu was accepted with the CPU scorer"; fi
grep -qx "error: this bundle's scorer is the CPU build; build the bundle with SCORER=cuda for --gpu" "$work/out" \
  || fail "cpu scorer: $(cat "$work/out")"
grep -q "^load" "$work/log" && fail "cpu scorer: an image was loaded"
install "$b" || fail "cpu scorer without --gpu: $(cat "$work/out")"
b=$(new_bundle cuda)
install "$b" --gpu || fail "cuda scorer: $(cat "$work/out")"
echo "ok - --gpu is refused on a bundle with the CPU scorer"

# an interrupted install (config, no .env) is completed without touching the config
b=$(new_bundle)
cp "$b/config/coglossa.example.yaml" "$b/config/coglossa.yaml"
echo "# mine" >>"$b/config/coglossa.yaml"
cp "$b/config/coglossa.yaml" "$work/config.before"
install "$b" || fail "interrupted: $(cat "$work/out")"
cmp -s "$b/config/coglossa.yaml" "$work/config.before" || fail "interrupted: config changed"
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail "interrupted: no .env"
echo "ok - an interrupted install keeps the config and creates .env"

# a hardened host's umask 077 must not leave the config unreadable by the containers' uid 10001
b=$(new_bundle)
(umask 077 && install "$b") || fail "umask 077: $(cat "$work/out")"
[ "$(find "$b/config" ! -perm -o=r)" = "" ] || fail "umask 077: config/coglossa.yaml is not world-readable"
[ "$(stat -c %a "$b/.env" 2>/dev/null || stat -f %Lp "$b/.env")" = 600 ] || fail "umask 077: .env must stay mode 600"
echo "ok - under umask 077 the config stays readable by the containers"

# bench data extracted under umask 077 (tar applies it) must become readable by the worker
b=$(new_bundle)
(umask 077 && mkdir -p "$b/bench/flores200/flores200_dataset/devtest" \
  && echo hello >"$b/bench/flores200/flores200_dataset/devtest/eng_Latn.devtest")
(umask 077 && install "$b") || fail "bench, umask 077: $(cat "$work/out")"
[ "$(find "$b/bench" ! -perm -o=r)" = "" ] || fail "umask 077: a file under bench/ is not world-readable"
[ "$(find "$b/bench" -type d ! -perm -o=x)" = "" ] || fail "umask 077: a directory under bench/ is not world-searchable"
echo "ok - under umask 077 the bench data becomes readable by the worker"

# CGL-217: without .env, an earlier install's database volume stops install.sh before it writes
# anything, since a new .env would hold a password that database does not accept
refused() {  # $1: the test's name; $2: the project name the message should use
  grep -qx "error: .env is missing, but the database volume $2_pgdata from an earlier install still exists.*" "$work/out" \
    || fail "$1: $(cat "$work/out")"
  grep -q "copy .env from the earlier Coglossa directory" "$work/out" || fail "$1: no way to keep the data: $(cat "$work/out")"
  grep -Fq "COGLOSSA_DB_PASSWORD=unused docker compose down -v" "$work/out" \
    || fail "$1: no way to start over: $(cat "$work/out")"
  grep -Fq "$2_pgdata and $2_files" "$work/out" || fail "$1: the volumes are not named: $(cat "$work/out")"
  if grep -q "^load" "$work/log"; then fail "$1: an image was loaded"; fi
  if [ -e "$b/.env" ] || [ -e "$b/config/coglossa.yaml" ] || [ -e "$b/config/tiers.yaml" ]; then
    fail "$1: a file was written: $(ls -A "$b" "$b/config")"
  fi
}
b=$(new_bundle)
if STUB_VOLUMES="other_files coglossa_pgdata coglossa_files" install "$b"; then
  fail "install.sh wrote a new .env over an earlier database volume"
fi
refused "volume, no .env" coglossa
if STUB_VOLUMES="coglossa_pgdata" install "$b" --gpu; then fail "--gpu wrote a new .env over an earlier database volume"; fi
refused "volume, no .env, --gpu" coglossa
# a host with many anonymous volumes: a list longer than a pipe's buffer, the match first
{ echo coglossa_pgdata; seq -f '%064g' 1 3000; } >"$work/volumes"
if STUB_VOLUMES_FILE="$work/volumes" install "$b"; then fail "a long volume list hid the database volume"; fi
refused "volume first in a long list, no .env" coglossa
echo "ok - without .env, an earlier database volume stops install.sh before it writes anything"

# a volume whose name only contains the project's, or another project's, is not it
b=$(new_bundle)
STUB_VOLUMES="coglossa_pgdata_old xcoglossa_pgdata coglossa-demo_pgdata other_pgdata" install "$b" \
  || fail "other volumes: $(cat "$work/out")"
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail "other volumes: no .env"
echo "ok - other projects' volumes do not stop a fresh install"

# COMPOSE_PROJECT_NAME in the shell renames the project, and so its volumes
b=$(new_bundle)
if COMPOSE_PROJECT_NAME=site STUB_VOLUMES="site_pgdata" install "$b"; then fail "COMPOSE_PROJECT_NAME: accepted"; fi
refused "COMPOSE_PROJECT_NAME" site
COMPOSE_PROJECT_NAME=site STUB_VOLUMES="coglossa_pgdata" install "$b" || fail "COMPOSE_PROJECT_NAME: $(cat "$work/out")"
echo "ok - COMPOSE_PROJECT_NAME names the database volume"

# with .env, a re-run does not look for volumes and keeps .env (an upgrade or a second run)
b=$(new_bundle)
install "$b" || fail "both: first run: $(cat "$work/out")"
cp "$b/.env" "$work/env.before"
STUB_VOLUMES="coglossa_pgdata coglossa_files" install "$b" || fail "both: $(cat "$work/out")"
cmp -s "$b/.env" "$work/env.before" || fail "both: .env changed"
if grep -q "^volume" "$work/log"; then fail "both: volumes listed with .env present: $(cat "$work/log")"; fi
echo "ok - with .env and a database volume, a re-run keeps .env"

# a daemon that cannot list its volumes stops install.sh before it writes anything
b=$(new_bundle)
if STUB_VOLUME_LS_FAIL=1 install "$b"; then fail "a failed volume list was ignored"; fi
grep -qx "error: docker could not list its volumes; is the Docker daemon running?" "$work/out" \
  || fail "volume ls fails: $(cat "$work/out")"
if [ -e "$b/.env" ] || grep -q "^load" "$work/log"; then fail "volume ls fails: something was written or loaded"; fi
echo "ok - a failed volume list stops install.sh"

# CGL-242: a host with Podman and no Docker installs with podman, says so, and records the engine
b=$(new_bundle)
podman_only "$b" || fail "podman only: $(cat "$work/out")"
{ grep -qx "load -i images/app.tar" "$work/plog" && grep -qx "load -i images/scorer.tar" "$work/plog"; } \
  || fail "podman only: images not loaded with podman: $(cat "$work/plog")"
grep -qx "volume ls --quiet" "$work/plog" || fail "podman only: no database volume check: $(cat "$work/plog")"
grep -qx "Using Podman 5.4.2 (rootless) with Docker Compose 2.29.1 (podman compose)." "$work/out" \
  || fail "podman only: the engine is not named: $(cat "$work/out")"
{ grep -q "^  2. podman compose up -d --wait$" "$work/out" && grep -q "podman compose exec api coglossa doctor" "$work/out" \
  && grep -q "podman compose up -d --wait --force-recreate migrate api worker" "$work/out"; } \
  || fail "podman only: the next steps do not use podman compose: $(cat "$work/out")"
if grep -q "docker" "$work/out"; then fail "podman only: the output names docker: $(cat "$work/out")"; fi
grep -qx "COGLOSSA_ENGINE=podman" "$b/.env" || fail "podman only: the engine is not recorded in .env: $(cat "$b/.env")"
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail "podman only: no password"
[ "$(stat -c %a "$b/.env" 2>/dev/null || stat -f %Lp "$b/.env")" = 600 ] || fail "podman only: .env must be mode 600"
cp "$b/.env" "$work/env.before"
podman_only "$b" || fail "podman only, second run: $(cat "$work/out")"
cmp -s "$b/.env" "$work/env.before" || fail "podman only: a second run changed .env"
echo "ok - with Podman and no Docker, install.sh uses podman, says so and records it in .env"

untouched() {  # $1: the case's name; nothing was loaded with either engine and no file was written
  if grep -q "^load" "$work/log" "$work/plog"; then fail "$1: an image was loaded"; fi
  if [ -e "$b/.env" ] || [ -e "$b/config/coglossa.yaml" ]; then fail "$1: a file was written"; fi
}
refuses() {  # NAME ERROR HOW [VAR=value ...]: install.sh in a new bundle, HOW being docker (the stubs'
  # PATH), podman (podman, no docker) or none (neither), with the variables set, stops with
  # "error: ERROR" (a grep pattern) before anything is loaded or written
  local name=$1 want=$2 how=$3; shift 3
  b=$(new_bundle)
  if (
    # shellcheck disable=SC2163  # "$@" holds VAR=value words, exported as they are
    if [ $# -gt 0 ]; then export "$@"; fi
    case $how in
      docker) install "$b" ;;
      podman) podman_only "$b" ;;
      none) PATH="$jail" install "$b" ;;
    esac
  ); then fail "$name: accepted"; fi
  grep -q "^error: $want" "$work/out" || fail "$name: $(cat "$work/out")"
  untouched "$name"
}

refuses "neither engine" "neither Docker nor Podman is installed (operator guide, Requirements)$" none
echo "ok - with neither Docker nor Podman, install.sh says so before anything changes"
# the engine is read only at step 2: --help, a bad option and a damaged bundle need neither
b=$(new_bundle)
PATH="$jail" "$b/install.sh" --help >"$work/out" 2>&1 || fail "--help, no engine: $(cat "$work/out")"
grep -q "Usage: ./install.sh" "$work/out" || fail "--help, no engine: $(cat "$work/out")"
if PATH="$jail" install "$b" --bogus; then fail "--bogus, no engine: accepted"; fi
grep -q "^error: unknown option --bogus" "$work/out" || fail "--bogus, no engine: $(cat "$work/out")"
echo x >>"$b/images/scorer.tar"
if PATH="$jail" install "$b"; then fail "damaged, no engine: accepted"; fi
grep -q "^error: the bundle is damaged or incomplete" "$work/out" || fail "damaged, no engine: $(cat "$work/out")"
b=$(new_bundle)
rm "$b/engine.sh"
(cd "$b" && grep -v ' \./engine\.sh$' SHA256SUMS >SHA256SUMS.new && mv SHA256SUMS.new SHA256SUMS)
if install "$b"; then fail "no engine.sh: accepted"; fi
grep -qx "error: engine.sh is missing: this is not a complete Coglossa bundle; copy it again" "$work/out" \
  || fail "no engine.sh: $(cat "$work/out")"
untouched "no engine.sh"
echo "ok - --help, a bad option and a damaged bundle need no engine; a missing engine.sh is named"

refuses "bad COGLOSSA_ENGINE" "COGLOSSA_ENGINE must be docker or podman, not 'lxc'$" docker COGLOSSA_ENGINE=lxc
echo "ok - an unknown COGLOSSA_ENGINE is refused"

# Docker is chosen whenever it is installed, and then podman is never called (AC5)
b=$(new_bundle)
install "$b" || fail "docker and podman: $(cat "$work/out")"
grep -qx "Using Docker with Docker Compose 2.29.1 (docker compose)." "$work/out" || fail "docker: the engine is not named: $(cat "$work/out")"
[ ! -s "$work/plog" ] || fail "docker: podman was called: $(cat "$work/plog")"
if grep -q "COGLOSSA_ENGINE" "$b/.env"; then fail "docker: the engine was recorded in .env"; fi
echo "ok - with Docker installed, install.sh uses Docker, says so and never calls podman"

b=$(new_bundle)
COGLOSSA_ENGINE=podman install "$b" || fail "COGLOSSA_ENGINE=podman: $(cat "$work/out")"
grep -qx "load -i images/app.tar" "$work/plog" || fail "COGLOSSA_ENGINE=podman: not loaded with podman: $(cat "$work/plog")"
if grep -q "^load" "$work/log"; then fail "COGLOSSA_ENGINE=podman: loaded with docker"; fi
# a re-run without COGLOSSA_ENGINE keeps Podman (recorded in .env), and the other engine is refused
install "$b" || fail "recorded podman: $(cat "$work/out")"
grep -qx "load -i images/app.tar" "$work/plog" || fail "recorded podman: the re-run did not use podman: $(cat "$work/plog")"
cp "$b/.env" "$work/env.before"
if COGLOSSA_ENGINE=docker install "$b"; then fail "COGLOSSA_ENGINE=docker over a Podman install was accepted"; fi
grep -q "^error: this install runs on podman (COGLOSSA_ENGINE=podman in .env)" "$work/out" || fail "engine conflict: $(cat "$work/out")"
if grep -q "^load" "$work/log" "$work/plog"; then fail "engine conflict: an image was loaded"; fi
cmp -s "$b/.env" "$work/env.before" || fail "engine conflict: .env changed"
echo "ok - COGLOSSA_ENGINE=podman beside Docker uses Podman, and .env keeps it for later runs"

# COGLOSSA_ENGINE=podman in a Docker install's directory: its data is in Docker's volumes, so refuse
b=$(new_bundle)
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" >"$b/.env"
cp "$b/.env" "$work/env.before"
if COGLOSSA_ENGINE=podman STUB_VOLUMES="coglossa_pgdata" install "$b"; then fail "COGLOSSA_ENGINE=podman over a Docker install was accepted"; fi
grep -q "^error: this install's data is in Docker's volumes, and COGLOSSA_ENGINE=podman would use Podman's" "$work/out" \
  || fail "podman over docker: $(cat "$work/out")"
if grep -q "^load" "$work/log" "$work/plog"; then fail "podman over docker: an image was loaded"; fi
cmp -s "$b/.env" "$work/env.before" || fail "podman over docker: .env changed"
printf '%s\n' "COMPOSE_PROJECT_NAME=other" >>"$b/.env"
if COGLOSSA_ENGINE=podman STUB_VOLUMES="other_pgdata" install "$b"; then fail "podman over docker, own project name: accepted"; fi
COGLOSSA_ENGINE=podman STUB_VOLUMES="coglossa_pgdata" install "$b" || fail "another project's Docker volume: $(cat "$work/out")"
grep -qx "COGLOSSA_ENGINE=podman" "$b/.env" || fail "another project's Docker volume: podman not recorded"
echo "ok - COGLOSSA_ENGINE=podman over a Docker install's data is refused"
# a Docker that cannot be asked (stopped, or no permission) may hold the data: refuse, .env unchanged
b=$(new_bundle)
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" >"$b/.env"
cp "$b/.env" "$work/env.before"
if COGLOSSA_ENGINE=podman STUB_VOLUME_LS_FAIL=1 install "$b"; then fail "COGLOSSA_ENGINE=podman with Docker stopped was accepted"; fi
grep -q "^error: COGLOSSA_ENGINE=podman is set, but .env records no engine" "$work/out" || fail "podman, docker stopped: $(cat "$work/out")"
if grep -q "^load" "$work/log" "$work/plog"; then fail "podman, docker stopped: an image was loaded"; fi
cmp -s "$b/.env" "$work/env.before" || fail "podman, docker stopped: .env changed"
# the line both messages name settles it, and Docker is not asked again
echo "COGLOSSA_ENGINE=podman" >>"$b/.env"
STUB_VOLUMES="coglossa_pgdata" install "$b" || fail "podman recorded by hand: $(cat "$work/out")"
grep -qx "load -i images/app.tar" "$work/plog" || fail "podman recorded by hand: not loaded with podman: $(cat "$work/plog")"
if grep -q "^volume" "$work/log"; then fail "podman recorded by hand: docker was asked: $(cat "$work/log")"; fi
echo "ok - COGLOSSA_ENGINE=podman is refused when Docker cannot say whether it holds the data"

# a .env from a Podman install on a host with only Docker (a move): say which line to delete
mkdir -p "$work/dbin" && cp "$work/bin/docker" "$work/dbin/docker"
b=$(new_bundle)
printf '%s\n' "COGLOSSA_DB_PASSWORD=x" "COGLOSSA_ENGINE=podman" >"$b/.env"
if PATH="$work/dbin:$jail" install "$b"; then fail "a Podman .env on a Docker host was accepted"; fi
grep -qx "error: this install runs on Podman (COGLOSSA_ENGINE=podman in .env), but podman is not installed here. If you moved to a host with Docker, delete that line from .env and run this again" "$work/out" \
  || fail "podman .env, docker host: $(cat "$work/out")"
if grep -q "^load" "$work/log"; then fail "podman .env, docker host: an image was loaded"; fi
echo "ok - a Podman .env on a host with only Docker names the line to delete"

# podman-docker's shim is Podman: install.sh uses podman directly
b=$(new_bundle)
PATH="$work/shim:$work/pbin:$jail" install "$b" || fail "shim: $(cat "$work/out")"
grep -qx "load -i images/app.tar" "$work/plog" || fail "shim: not loaded with podman: $(cat "$work/plog")"
grep -q "^Using Podman" "$work/out" || fail "shim: $(cat "$work/out")"
echo "ok - podman-docker's docker counts as Podman"

refuses "podman-compose" \
  "podman compose runs compose version 1.0.6; Coglossa needs Docker Compose 2.24.0 or newer as Podman's compose provider (podman-compose is not supported" podman STUB_COMPOSE_VERSION=1.0.6
refuses "old provider" "podman compose runs compose version 2.20.3;" podman STUB_COMPOSE_VERSION=v2.20.3
refuses "no provider" "podman compose found no compose provider; install Docker Compose 2.24.0 or newer" podman STUB_NO_PROVIDER=1
refuses "old podman" "Podman 5.3.2 is too old; Coglossa needs Podman 5.4.0 or newer" podman STUB_PODMAN_VERSION=5.3.2
refuses "Ubuntu 24.04's podman" "Podman 4.9.3 is too old; Coglossa needs Podman 5.4.0 or newer" podman STUB_PODMAN_VERSION=4.9.3
echo "ok - Podman's version and its compose provider are checked"

refuses "no socket, rootless" \
  "Podman's API socket is not running, and podman compose needs it; run systemctl --user enable --now podman.socket" podman STUB_SOCKET=false
refuses "no socket, root" \
  "Podman's API socket is not running, and podman compose needs it; run systemctl enable --now podman.socket" podman STUB_SOCKET=false STUB_ROOTLESS=false
b=$(new_bundle)
STUB_ROOTLESS=false podman_only "$b" || fail "root podman: $(cat "$work/out")"
grep -qx "Using Podman 5.4.2 (root) with Docker Compose 2.29.1 (podman compose)." "$work/out" || fail "root podman: $(cat "$work/out")"
echo "ok - without Podman's API socket install.sh says how to start it"

# DOCKER_HOST would send podman compose to another engine; with Docker it is left alone, as before
refuses "DOCKER_HOST" "DOCKER_HOST is set; on Podman" podman DOCKER_HOST=unix:///run/docker.sock
b=$(new_bundle)
DOCKER_HOST=unix:///run/user/1000/podman/podman.sock install "$b" || fail "DOCKER_HOST with docker: $(cat "$work/out")"
echo "ok - DOCKER_HOST is refused on Podman and left alone on Docker"

b=$(new_bundle)
if STUB_VOLUMES="coglossa_pgdata" podman_only "$b"; then fail "podman: a new .env over an earlier database volume"; fi
grep -qx "error: .env is missing, but the database volume coglossa_pgdata from an earlier install still exists.*" "$work/out" \
  || fail "podman volume: $(cat "$work/out")"
untouched "podman volume"
grep -Fq "COGLOSSA_DB_PASSWORD=unused podman compose down -v" "$work/out" || fail "podman volume: not podman compose: $(cat "$work/out")"
if STUB_VOLUME_LS_FAIL=1 podman_only "$b"; then fail "podman: a failed volume list was ignored"; fi
grep -qx "error: podman could not list its volumes; does podman info work for this user?" "$work/out" \
  || fail "podman volume ls fails: $(cat "$work/out")"
echo "ok - on Podman, an earlier database volume and a failed volume list stop install.sh"

# --gpu on Podman: a note that points to the guide's CDI section, and the install goes on
b=$(new_bundle)
podman_only "$b" --gpu || fail "podman --gpu: $(cat "$work/out")"
grep -q '^note: on Podman, --gpu does not give the scorer the GPU by itself; see the operator guide, "GPU with Podman (CDI)"' "$work/out" \
  || fail "podman --gpu: no note: $(cat "$work/out")"
grep -qx 'COMPOSE_FILE=compose.yaml:compose.gpu.yaml' "$b/.env" || fail "podman --gpu: no COMPOSE_FILE"
b=$(new_bundle)
install "$b" --gpu || fail "docker --gpu: $(cat "$work/out")"
if grep -q "^note" "$work/out"; then fail "docker --gpu: a Podman note: $(cat "$work/out")"; fi
echo "ok - --gpu on Podman says where the guide covers the GPU"

b=$(new_bundle)
(cd / && "$b/install.sh" --help) >"$work/out" 2>&1 || fail "--help failed: $(cat "$work/out")"
grep -q "Usage: ./install.sh" "$work/out" || fail "--help text: $(cat "$work/out")"
echo "ok - --help works from any directory"

b=$(new_bundle)
if install "$b" --bogus; then fail "an unknown option was accepted"; fi
grep -q "^error: unknown option --bogus" "$work/out" || fail "usage: $(cat "$work/out")"
echo "ok - unknown options are refused"

echo "install.sh: all tests passed"
