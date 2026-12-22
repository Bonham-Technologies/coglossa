# shellcheck shell=bash
# The container engine Coglossa runs on (CGL-242): Docker with the Compose plugin, or Podman with
# Docker Compose as its compose provider (`podman compose`, through Podman's Docker-compatible
# socket). install.sh, backup.sh and restore.sh source this file from the install directory, after
# they cd there, and call choose_engine; the scripts define die(). choose_engine sets:
#   engine, ctr    docker or podman (ctr runs `load` and `volume ls`)
#   compose        the compose command, as an array: (docker compose) or (podman compose)
#   compose_text   the same, as an operator types it
#   engine_hint    what to check when the engine itself fails
# The engine is COGLOSSA_ENGINE when set; else the COGLOSSA_ENGINE line install.sh writes to .env
# on Podman, so a host with both engines never backs up or restores from the other engine's
# (empty) volumes; else Docker when a real docker is installed (not podman-docker's shim); else
# Podman. A Docker install is exactly what it was: nothing is recorded and nothing else is called.

# Podman before 5.4 reports a container's network by its name where Docker Compose 2.32 and newer
# compare the network's id, so every `up` recreates the running services, a live database included.
MIN_PODMAN=5.4.0
# shellcheck disable=SC2034  # read by the scripts that source this file
COMPOSE_MIN_VERSION=2.24.0

version_ok() { # version_ok MIN VERSION: VERSION is MIN or newer
  [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n1)" = "$1" ]
}

dotenv_value() { # dotenv_value NAME: NAME's value in .env as compose reads it (the last line), or nothing
  local value
  [ -f .env ] || return 0
  value=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$1[[:space:]]*=[[:space:]]*//p" .env | tail -n1 | tr -d '\r')
  case $value in
    \"*) value=${value#\"}; value=${value%%\"*} ;;
    \'*) value=${value#\'}; value=${value%%\'*} ;;
    *) value=${value%%[[:space:]]#*}; value=${value%"${value##*[![:space:]]}"} ;;
  esac
  printf '%s\n' "$value"
}

real_docker() { # docker is installed, and is not podman-docker's shim
  local version
  command -v docker >/dev/null || return 1
  version=$(docker --version 2>/dev/null) || return 1
  [[ $version != *[Pp]odman* ]]
}

# refuse_docker_data: COGLOSSA_ENGINE=podman over a .env that records no engine, which is what a
# Docker install's looks like: stop if Docker holds this install's database volume, or cannot be
# asked (no daemon, no permission). Going on would record Podman in a Docker install's .env.
refuse_docker_data() {
  local project volumes mine
  if [ ! -f .env ] || ! real_docker; then return 0; fi
  mine="If this directory is a Podman install whose .env was copied from a Docker one, add the line COGLOSSA_ENGINE=podman to .env"
  project=${COMPOSE_PROJECT_NAME:-$(dotenv_value COMPOSE_PROJECT_NAME)}
  volumes=$(docker volume ls --quiet 2>/dev/null) \
    || die "COGLOSSA_ENGINE=podman is set, but .env records no engine, so this may be a Docker install, and docker volume ls failed, so its data cannot be ruled out. Start Docker (or run this as a user who may use it) and run this again. $mine"
  if grep -qxF -- "${project:-coglossa}_pgdata" <<<"$volumes"; then
    die "this install's data is in Docker's volumes, and COGLOSSA_ENGINE=podman would use Podman's, which do not hold it. Run it without COGLOSSA_ENGINE, or move the data with a backup and a restore into a new directory (operator guide, Troubleshooting). $mine"
  fi
}

choose_engine() {
  local wanted=${COGLOSSA_ENGINE:-} recorded
  recorded=$(dotenv_value COGLOSSA_ENGINE)
  case $wanted in
    docker | podman | "") ;;
    *) die "COGLOSSA_ENGINE must be docker or podman, not '$wanted'" ;;
  esac
  case $recorded in
    docker | podman | "") ;;
    *) die ".env has COGLOSSA_ENGINE=$recorded; it must be docker or podman" ;;
  esac
  if [ -n "$wanted" ] && [ -n "$recorded" ] && [ "$wanted" != "$recorded" ]; then
    die "this install runs on $recorded (COGLOSSA_ENGINE=$recorded in .env), and its data is in $recorded's volumes; COGLOSSA_ENGINE=$wanted would use $wanted's, which do not hold it. Run it without COGLOSSA_ENGINE, or move the data with a backup and a restore (operator guide, Backups)"
  fi
  if [ "$wanted" = podman ] && [ -z "$recorded" ]; then refuse_docker_data; fi
  engine=${wanted:-$recorded}
  if [ -z "$wanted" ] && [ "$recorded" = podman ] && ! command -v podman >/dev/null; then
    die "this install runs on Podman (COGLOSSA_ENGINE=podman in .env), but podman is not installed here. If you moved to a host with Docker, delete that line from .env and run this again"
  fi
  if [ -z "$engine" ]; then
    if real_docker; then
      engine=docker
    elif command -v podman >/dev/null; then
      engine=podman
    else
      die "neither Docker nor Podman is installed (operator guide, Requirements)"
    fi
  fi
  # shellcheck disable=SC2034  # read by the scripts that source this file
  {
    ctr=$engine
    compose=("$engine" compose)
    compose_text="$engine compose"
    if [ "$engine" = docker ]; then
      engine_hint="is the Docker daemon running?"
    else
      engine_hint="does podman info work for this user?"
    fi
  }
}

# check_podman: Podman can run Coglossa's compose files; prints which Podman and Compose it uses.
check_podman() {
  local version provider info rootless socket mode
  command -v podman >/dev/null || die "podman is not installed (operator guide, Requirements)"
  # podman compose points the provider at Podman's own socket only when DOCKER_HOST is unset; set,
  # the commands would go to whatever it names, such as a Docker daemon with none of this data
  if [ -n "${DOCKER_HOST:-}" ]; then
    die "DOCKER_HOST is set; on Podman, Coglossa reaches Podman through podman compose, which must not be sent elsewhere. Run unset DOCKER_HOST, then run this again"
  fi
  version=$(podman --version 2>/dev/null) || version=""
  version=${version##* }
  version=${version#v}
  [ -n "$version" ] || die "podman --version printed no version; is Podman installed correctly?"
  version_ok "$MIN_PODMAN" "$version" \
    || die "Podman $version is too old; Coglossa needs Podman $MIN_PODMAN or newer (operator guide, Requirements)"
  provider=$(podman compose version --short 2>/dev/null) \
    || die "podman compose found no compose provider; install Docker Compose $COMPOSE_MIN_VERSION or newer as docker-compose (operator guide, Requirements)"
  provider=${provider#v}
  if [[ ! $provider =~ ^[0-9]+\.[0-9]+ ]] || ! version_ok "$COMPOSE_MIN_VERSION" "$provider"; then
    die "podman compose runs compose version ${provider:-unknown}; Coglossa needs Docker Compose $COMPOSE_MIN_VERSION or newer as Podman's compose provider (podman-compose is not supported; operator guide, Requirements)"
  fi
  info=$(podman info --format '{{.Host.Security.Rootless}} {{.Host.RemoteSocket.Exists}}' 2>/dev/null) \
    || die "podman info failed; run podman info to see why"
  read -r rootless socket <<<"$info"
  if [ "$socket" != true ]; then
    if [ "$rootless" = true ]; then
      die "Podman's API socket is not running, and podman compose needs it; run systemctl --user enable --now podman.socket, then run this again"
    fi
    die "Podman's API socket is not running, and podman compose needs it; run systemctl enable --now podman.socket, then run this again"
  fi
  if [ "$rootless" = true ]; then mode=rootless; else mode=root; fi
  echo "Using Podman $version ($mode) with Docker Compose $provider (podman compose)."
}
