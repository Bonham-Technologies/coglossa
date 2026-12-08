"""The release gate's version check (CGL-166): a tag v<version> may publish only when every
package the release ships names that version, so no part of a release claims another.
The packages are the engine, the API, the scorer and the web app, and the version strings the
engine and the scorer report at run time (`coglossa --version`, the API's /health, the bundle's
default name).
Usage: python3 deploy/check_release_version.py TAG [--root DIR]
Exits 0 when they all match, 1 with one line per mismatch otherwise (as a GitHub Actions error
annotation when run in Actions)."""

import json
import os
import re
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INIT_VERSION = re.compile(r"""^__version__\s*=\s*["']([^"']+)["']\s*$""", re.M)


def pyproject(text: str) -> str | None:
    return tomllib.loads(text).get("project", {}).get("version")


def package_json(text: str) -> str | None:
    return json.loads(text).get("version")


def init_py(text: str) -> str | None:
    match = INIT_VERSION.search(text)
    return match[1] if match else None


# Each file that carries a shipped package's version, and how to read it.
VERSIONED: dict[str, Callable[[str], str | None]] = {
    "engine/pyproject.toml": pyproject,
    "engine/coglossa/__init__.py": init_py,
    "api/pyproject.toml": pyproject,
    "scorer/pyproject.toml": pyproject,
    "scorer/coglossa_scorer/__init__.py": init_py,
    "web/package.json": package_json,
}


def problems(tag: str, root: Path = ROOT) -> list[str]:
    if not tag.startswith("v") or len(tag) == 1:
        return [f"tag {tag!r} is not v<version>"]
    want = tag[1:]
    found = []
    for name, read in VERSIONED.items():
        path = root / name
        try:
            version = read(path.read_text())
        except FileNotFoundError:
            found.append(f"{name} is missing")
            continue
        except (ValueError, tomllib.TOMLDecodeError) as error:
            found.append(f"{name} could not be read: {error}")
            continue
        if version is None:
            found.append(f"{name} names no version")
        elif version != want:
            found.append(f"tag {tag} does not match {name} version {version}")
    return found


def main(argv: list[str]) -> int:
    args = list(argv)
    root = ROOT
    if "--root" in args:
        at = args.index("--root")
        if at + 1 >= len(args):
            print("--root needs a directory", file=sys.stderr)
            return 2
        root = Path(args[at + 1])
        del args[at : at + 2]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    found = problems(args[0], root)
    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "FAIL: "
    for problem in found:
        print(f"{prefix}{problem}", file=sys.stderr)
    if not found:
        print(f"{args[0]}: every package names version {args[0][1:]}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
