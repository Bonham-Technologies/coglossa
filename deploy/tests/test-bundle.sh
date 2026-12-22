#!/usr/bin/env bash
# Tests bundle.sh and check-bundle.sh with a stub `docker` that writes fake image archives (with a
# chosen platform) and SBOMs; its `compose` calls go to the real docker, whose `config` needs no
# daemon. A failed build must leave nothing under --out; CPU and CUDA bundles must pass
# check-bundle with their own scorer tags; a docs/ other than docs/user/ and an arm64 image must
# fail it. Without a .git (a release's source archive) the version is the package's __version__,
# the commit is null and git is never called. Last, a real source archive of HEAD, made as
# release.yml makes one, builds a bundle with its own scripts, and that bundle installs (CGL-250).
# Usage: deploy/tests/test-bundle.sh (a git checkout; Docker with the Compose plugin; no daemon, no
# images)
set -euo pipefail
deploy=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
REAL_DOCKER=$(command -v docker) || fail "needs docker with the Compose plugin"
REAL_GIT=$(command -v git) || fail "needs git" # before the stub goes on PATH
REAL_SHA256SUM=$(command -v sha256sum || true)
BUILD_LOG=$work/builds
export REAL_DOCKER REAL_SHA256SUM BUILD_LOG

# The files bundle.sh reads, in a repository of their own. The image checks are stubs: the images
# are fakes.
repo=$work/repo
mkdir -p "$repo/deploy/tests" "$repo/engine/coglossa/scoring" "$repo/docs" "$repo/web"
cp "$deploy"/*.sh "$deploy"/compose*.yaml "$repo/deploy/"
cp -R "$deploy/config" "$deploy/docker" "$repo/deploy/"
cp "$deploy/../engine/coglossa/scoring/tiers.yaml" "$repo/engine/coglossa/scoring/"
cp "$deploy/../engine/coglossa/__init__.py" "$repo/engine/coglossa/"
base=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$repo/engine/coglossa/__init__.py")
[ -n "$base" ] || fail "no __version__ in engine/coglossa/__init__.py"
cp "$deploy/../docs/operator-guide.md" "$repo/docs/"
cp -R "$deploy/../docs/user" "$repo/docs/"
for f in check-app-image.sh check-scorer-image.sh; do
  printf '#!/bin/sh\nexit 0\n' >"$repo/deploy/tests/$f"
  chmod +x "$repo/deploy/tests/$f"
done

mkdir -p "$work/bin"
# a git that answers like the real one: every call is logged; describe fails (128) unless
# STUB_GIT_TAG names the tag at HEAD
cat >"$work/bin/git" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$GIT_CALLS"
case "$*" in
  *"describe --tags --exact-match"*) if [ -n "${STUB_GIT_TAG:-}" ]; then echo "$STUB_GIT_TAG"; else exit 128; fi ;;
  *"rev-parse --short HEAD") echo 0123456 ;;
  *"rev-parse HEAD") echo 0123456789abcdef0123456789abcdef01234567 ;;
  *"status --porcelain") ;;
  *) exit 128 ;;
esac
EOF
cat >"$work/bin/sha256sum" <<'EOF'
#!/usr/bin/env bash
if [ -n "${STUB_SHA_FAIL:-}" ]; then echo "partial"; exit 1; fi
if [ -n "$REAL_SHA256SUM" ]; then exec "$REAL_SHA256SUM" "$@"; else exec shasum -a 256 "$@"; fi
EOF
cat >"$work/bin/docker" <<'EOF'
#!/usr/bin/env bash
case $1 in
  compose) exec "$REAL_DOCKER" "$@" ;;
  build) printf '%s\n' "$*" >>"$BUILD_LOG" ;; # one line per build: its arguments
  pull) ;;
  image) echo '[{"Id": "sha256:0", "RepoDigests": []}]' ;; # image inspect
  save) # save -o FILE TAG: a docker-archive of TAG whose config says linux/$STUB_ARCH
    [ -z "${STUB_SAVE_FAIL:-}" ] || exit 1
    python3 - "$3" "$4" <<'PY'
import io, json, os, sys, tarfile
out, tag = sys.argv[1:]
config = {"os": "linux", "architecture": os.environ.get("STUB_ARCH", "amd64")}
manifest = [{"Config": "blobs/sha256/c", "RepoTags": [tag], "Layers": []}]
with tarfile.open(out, "w") as t:
    for name, value in (("blobs/sha256/c", config), ("manifest.json", manifest)):
        data = json.dumps(value).encode()
        info = tarfile.TarInfo(name)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
PY
    ;;
  run) # syft: -v DIR:/sbom ... -o cyclonedx-json=/sbom/NAME
    sbom="" name=""
    while [ $# -gt 0 ]; do
      case $1 in
        -v) case $2 in *:/sbom) sbom=${2%:/sbom} ;; esac; shift ;;
        cyclonedx-json=/sbom/*) name=${1#cyclonedx-json=/sbom/} ;;
      esac
      shift
    done
    { [ -n "$sbom" ] && [ -n "$name" ]; } || exit 1
    echo '{"bomFormat": "CycloneDX"}' >"$sbom/$name" ;;
  *) echo "stub docker: unexpected: $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$work/bin"/*
export PATH="$work/bin:$PATH"
export GIT_CALLS=$work/git-calls
: >"$GIT_CALLS"
mkdir "$repo/.git" # a checkout, until the archive cases remove it

build() { # bundle.sh into the directory $1, with more options; its output in $work/out
  local out=$1
  shift
  : >"$BUILD_LOG"
  "$repo/deploy/bundle.sh" --no-weights --allow-dirty --version 1.0.0-test --out "$out" "$@" \
    >"$work/out" 2>&1
}
check() { "$deploy/tests/check-bundle.sh" "$1/coglossa-1.0.0-test-linux-amd64.tar" >"$work/out" 2>&1; }

# a failed build leaves no stage, no temporary checksum file and no SBOM scratch
if STUB_SAVE_FAIL=1 build "$work/fail-save"; then fail "a failed docker save was not an error"; fi
[ -z "$(ls -A "$work/fail-save")" ] || fail "a failed docker save left: $(ls -A "$work/fail-save")"
if STUB_SHA_FAIL=1 build "$work/fail-sums" --scorer cpu; then fail "a failed checksum was not an error"; fi
[ -z "$(ls -A "$work/fail-sums")" ] || fail "a failed checksum left: $(ls -A "$work/fail-sums")"
echo "ok - a failed build leaves nothing under --out"

build "$work/cpu" --scorer cpu || fail "CPU bundle: $(cat "$work/out")"
[ "$(ls -A "$work/cpu")" = "$(printf '%s\n' coglossa-1.0.0-test-linux-amd64.tar coglossa-1.0.0-test-linux-amd64.tar.sha256)" ] \
  || fail "CPU bundle: --out holds more than the tarball: $(ls -A "$work/cpu")"
check "$work/cpu" || fail "CPU bundle: $(cat "$work/out")"
# CGL-218: both images build as plain images (no provenance attestation, so no manifest list that
# docker save writes badly for the air-gapped host's docker load)
[ "$(wc -l <"$BUILD_LOG")" -eq 2 ] || fail "CPU bundle: expected 2 docker builds, got: $(cat "$BUILD_LOG")"
[ "$(grep -c 'app\.Dockerfile' "$BUILD_LOG")" -eq 1 ] || fail "CPU bundle: no single app build: $(cat "$BUILD_LOG")"
[ "$(grep -c 'scorer\.Dockerfile' "$BUILD_LOG")" -eq 1 ] || fail "CPU bundle: no single scorer build: $(cat "$BUILD_LOG")"
[ "$(grep -c -- '--provenance=false' "$BUILD_LOG")" -eq 2 ] || fail "CPU bundle: a build lacks --provenance=false: $(cat "$BUILD_LOG")"
echo "ok - a CPU bundle passes check-bundle, every overlay naming coglossa/scorer:1.0.0-test, and both images build with --provenance=false"

build "$work/cuda" --scorer cuda || fail "CUDA bundle: $(cat "$work/out")"
check "$work/cuda" || fail "CUDA bundle: $(cat "$work/out")"
tar -xOf "$work/cuda/coglossa-1.0.0-test-linux-amd64.tar" coglossa-1.0.0-test/compose.yaml \
  | grep -qx '    image: coglossa/scorer:1.0.0-test-cuda' || fail "CUDA bundle: compose.yaml does not name the -cuda tag"
echo "ok - a CUDA bundle tags its scorer coglossa/scorer:1.0.0-test-cuda and passes check-bundle"

# the bundle's docs/ is exactly docs/user/: a page that isn't one of them fails check-bundle
echo "# not a user doc" >"$repo/docs/user/notes.md"
build "$work/extra-doc" --scorer cpu || fail "extra doc bundle: $(cat "$work/out")"
rm "$repo/docs/user/notes.md"
if check "$work/extra-doc"; then fail "check-bundle accepted a docs/ that is not docs/user/"; fi
grep -q "docs/ does not hold exactly the files in docs/user/" "$work/out" || fail "extra doc: $(cat "$work/out")"
echo "ok - check-bundle refuses a docs/ that is not exactly docs/user/"

STUB_ARCH=arm64 build "$work/arm" --scorer cpu || fail "arm64 bundle: $(cat "$work/out")"
if check "$work/arm"; then fail "check-bundle accepted arm64 images"; fi
grep -q "the image is linux/arm64, not linux/amd64" "$work/out" || fail "arm64: $(cat "$work/out")"
echo "ok - check-bundle reads each image's platform and refuses arm64"

# a checkout with no tag at HEAD: <__version__>-g<short sha>; no --allow-dirty, so the dirty check runs
plain() { # bundle.sh into $1 with no --version and no --allow-dirty; its output in $work/out
  local out=$1
  shift
  "$repo/deploy/bundle.sh" --no-weights --out "$out" "$@" >"$work/out" 2>&1
}
checkname() { "$deploy/tests/check-bundle.sh" "$1/$2-linux-amd64.tar" >"$work/out" 2>&1; }
plain "$work/untagged" --scorer cpu || fail "checkout, no tag: $(cat "$work/out")"
checkname "$work/untagged" "coglossa-$base-g0123456" || fail "checkout, no tag: $(cat "$work/out")"
grep -q 'status --porcelain' "$GIT_CALLS" || fail "checkout, no tag: the dirty check did not run"
echo "ok - a checkout with no tag is named coglossa-<version>-g<sha>"

STUB_GIT_TAG=v9.9.9 plain "$work/tagged" --scorer cpu || fail "checkout at a tag: $(cat "$work/out")"
checkname "$work/tagged" coglossa-9.9.9 || fail "checkout at a tag: $(cat "$work/out")"
echo "ok - a checkout at a tag is named after the tag"

# a release's source archive: no .git, no git call, the version is __version__, the commit is null
rm -rf "$repo/.git"
: >"$GIT_CALLS"
plain "$work/archive" --scorer cpu || fail "no git checkout: $(cat "$work/out")"
! grep -q 'fatal:' "$work/out" || fail "no git checkout: $(cat "$work/out")"
grep -q 'pass --version to name a build that is not the release' "$work/out" || fail "no git checkout: no notice"
[ "$(ls -A "$work/archive")" = "$(printf '%s\n' "coglossa-$base-linux-amd64.tar" "coglossa-$base-linux-amd64.tar.sha256")" ] \
  || fail "no git checkout: --out holds: $(ls -A "$work/archive")"
checkname "$work/archive" "coglossa-$base" || fail "no git checkout: $(cat "$work/out")"
[ "$(tar -xOf "$work/archive/coglossa-$base-linux-amd64.tar" "coglossa-$base/VERSION")" = "$base" ] \
  || fail "no git checkout: VERSION is not $base"
tar -xOf "$work/archive/coglossa-$base-linux-amd64.tar" "coglossa-$base/manifest.json" \
  | grep -q '"commit": null' || fail "no git checkout: the manifest's commit is not null"
[ ! -s "$GIT_CALLS" ] || fail "no git checkout: git was called: $(cat "$GIT_CALLS")"
echo "ok - with no .git the bundle is named for __version__, records no commit and calls no git"

: >"$GIT_CALLS"
plain "$work/archive-v" --scorer cpu --version 2.0.0-x || fail "no git checkout, --version: $(cat "$work/out")"
checkname "$work/archive-v" coglossa-2.0.0-x || fail "no git checkout, --version: $(cat "$work/out")"
tar -xOf "$work/archive-v/coglossa-2.0.0-x-linux-amd64.tar" coglossa-2.0.0-x/manifest.json \
  | grep -q '"commit": null' || fail "no git checkout, --version: the manifest's commit is not null"
[ ! -s "$GIT_CALLS" ] || fail "no git checkout, --version: git was called: $(cat "$GIT_CALLS")"
echo "ok - with no .git and --version the commit is null and git is not called"

# CGL-250: the release's source archive itself, unpacked outside any repository. The cases above copy
# the files bundle.sh is known to read; here one of those, or of its scripts, missing from the real
# archive fails (not what the Dockerfiles copy: the stub docker builds nothing). It is made from HEAD
# as release.yml makes it, so changes that are not committed are not in it, a version bump included.
base=$("$REAL_GIT" -C "$deploy/.." show HEAD:engine/coglossa/__init__.py | sed -n 's/^__version__ = "\(.*\)"$/\1/p')
[ -n "$base" ] || fail "source archive: no __version__ in engine/coglossa/__init__.py at HEAD"
mkdir "$work/src"
"$REAL_GIT" -C "$deploy/.." archive --format=tar.gz --prefix="coglossa-$base/" -o "$work/source.tar.gz" HEAD \
  || fail "source archive: git archive failed (this test needs a git checkout)"
tar -xzf "$work/source.tar.gz" -C "$work/src"
src=$work/src/coglossa-$base
[ ! -e "$src/.git" ] || fail "source archive: it holds a .git"
for f in app.Dockerfile scorer.Dockerfile; do
  [ -s "$src/deploy/docker/$f" ] || fail "source archive: no deploy/docker/$f"
done
for f in check-app-image.sh check-scorer-image.sh; do # there, then stubbed: the images are fakes
  [ -x "$src/deploy/tests/$f" ] || fail "source archive: deploy/tests/$f is missing or not executable"
  printf '#!/bin/sh\nexit 0\n' >"$src/deploy/tests/$f"
done
: >"$GIT_CALLS"
"$src/deploy/bundle.sh" --no-weights --scorer cpu --out "$work/src-out" >"$work/out" 2>&1 \
  || fail "source archive: bundle.sh: $(cat "$work/out")"
"$src/deploy/tests/check-bundle.sh" "$work/src-out/coglossa-$base-linux-amd64.tar" >"$work/out" 2>&1 \
  || fail "source archive: $(cat "$work/out")"

# the bundle it built, unpacked as an operator does, installs to the end; the stub docker is
# test-install.sh's: it logs its calls, and there are no volumes yet
mkdir "$work/host" "$work/host-bin"
cat >"$work/host-bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "$*" >>"$DOCKER_LOG"
case "$*" in
  --version) echo "Docker version 28.0.0" ;;
  "compose version --short") echo 2.29.1 ;;
  "volume ls --quiet") ;;
  "load -i images/"*) [ -s "$3" ] ;;
  *) echo "stub docker: unexpected: $*" >&2; exit 1 ;;
esac
EOF
chmod +x "$work/host-bin/docker"
tar -xf "$work/src-out/coglossa-$base-linux-amd64.tar" -C "$work/host"
b=$work/host/coglossa-$base
: >"$work/docker-log"
env -u COMPOSE_PROJECT_NAME -u COGLOSSA_ENGINE PATH="$work/host-bin:$PATH" DOCKER_LOG="$work/docker-log" \
  "$b/install.sh" >"$work/out" 2>&1 || fail "source archive: install.sh: $(cat "$work/out")"
grep -qx "Coglossa $base is installed. Next:" "$work/out" || fail "source archive: install.sh: $(cat "$work/out")"
for image in app scorer postgres; do
  grep -qx "load -i images/$image.tar" "$work/docker-log" \
    || fail "source archive: install.sh did not load $image.tar: $(cat "$work/docker-log")"
done
for f in coglossa tiers; do
  cmp -s "$b/config/$f.yaml" "$b/config/$f.example.yaml" || fail "source archive: config/$f.yaml was not created"
done
grep -Eq '^COGLOSSA_DB_PASSWORD=[0-9a-f]{48}$' "$b/.env" || fail "source archive: .env has no password"
[ ! -s "$GIT_CALLS" ] || fail "source archive: git was called: $(cat "$GIT_CALLS")"
echo "ok - a release's source archive, unpacked, builds a bundle with its own scripts, and the bundle installs"

echo "bundle.sh: all tests passed"
