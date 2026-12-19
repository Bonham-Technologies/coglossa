# shellcheck shell=bash
# make_jail DIR TOOL...: prints a PATH that holds only TOOL... (CGL-242). The install, backup and
# restore tests run the scripts with it to hide docker and podman. DIR gets a link to each TOOL as
# PATH finds it, and DIR.next one to the next TOOL on PATH, for a wrapper that runs that one (such
# as a guard in front of rm). A TOOL that is not installed is left out.
make_jail() {
  local dir=$1 t p n
  shift
  mkdir -p "$dir" "$dir.next"
  for t in "$@"; do
    n=0
    while IFS= read -r p; do
      case $n in
        0) ln -s "$p" "$dir/$t" ;;
        1) ln -s "$p" "$dir.next/$t" ;;
      esac
      n=$((n + 1))
    done < <(type -aP "$t")
  done
  echo "$dir:$dir.next"
}
