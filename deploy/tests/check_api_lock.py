"""Checks api/uv.lock locks every package it shares with engine/uv.lock at the engine's version
(CGL-172). The app image (deploy/docker/app.Dockerfile) and the hosted Modal app install the API,
worker, CLI and migrations from api/uv.lock, while the engine's tests run against engine/uv.lock,
so a package the two locks pin differently ships at a version the engine tests never ran.

A package is shared when both locks name it. Its locked versions must be the same in both. A
package from a local source (editable, path, directory or virtual: the `coglossa` engine itself,
which api/ installs from ../engine) is skipped, as is one only one lock names (the API's own
dependencies, the engine's extras). Fix a reported package in api/ with
`uv lock --upgrade-package <name>==<engine version>`.

A self-test runs first on a fixture pair of locks, so a check that stops catching anything fails
too. Offline; it builds nothing.
Usage: python3 deploy/tests/check_api_lock.py"""

import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCAL_SOURCES = {"editable", "path", "directory", "virtual"}


def versions(text: str) -> dict[str, set[str]]:
    """The versions each package from an index, git or URL source is locked at."""
    found: dict[str, set[str]] = {}
    for package in tomllib.loads(text).get("package", []):
        if LOCAL_SOURCES & set(package.get("source", {})):
            continue
        found.setdefault(package["name"], set()).add(package.get("version", ""))
    return found


def problems(api: str, engine: str) -> list[str]:
    api_versions, engine_versions = versions(api), versions(engine)
    if not api_versions or not engine_versions:
        return ["a lock names no packages"]
    return [
        f"{name}: api/uv.lock locks {', '.join(sorted(api_versions[name]))}, "
        f"engine/uv.lock {', '.join(sorted(engine_versions[name]))}"
        for name in sorted(api_versions.keys() & engine_versions.keys())
        if api_versions[name] != engine_versions[name]
    ]


FIXTURE_API = """version = 1
revision = 3
requires-python = ">=3.12"

[[package]]
name = "coglossa"
version = "0.1.1"
source = { editable = "../engine" }

[[package]]
name = "coglossa-api"
version = "0.1.1"
source = { editable = "." }

[[package]]
name = "fastapi"
version = "0.118.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pydantic"
version = "2.14.4"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pyyaml"
version = "6.0.4"
source = { registry = "https://pypi.org/simple" }
"""
FIXTURE_ENGINE = """version = 1
revision = 3
requires-python = ">=3.12"

[[package]]
name = "boto3"
version = "1.44.18"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "coglossa"
version = "0.1.1"
source = { editable = "." }

[[package]]
name = "pydantic"
version = "2.14.4"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "pyyaml"
version = "6.0.4"
source = { registry = "https://pypi.org/simple" }
"""
FIXTURES = {"api": FIXTURE_API, "engine": FIXTURE_ENGINE}
PYYAML = 'name = "pyyaml"\nversion = "6.0.4"'
# (what, lock, fixture text, replacement): each must be reported
BREAKS = [
    ("an older shared package in api/", "api", PYYAML, PYYAML.replace("6.0.4", "6.0.3")),
    ("a newer shared package in api/", "api", PYYAML, PYYAML.replace("6.0.4", "6.0.5")),
    (
        "a shared package api/ locks at two versions",
        "api",
        PYYAML,
        PYYAML
        + '\nsource = { registry = "https://pypi.org/simple" }\n\n[[package]]\n'
        + PYYAML.replace("6.0.4", "6.0.3"),
    ),
    (
        "a shared package api/ locks at an older version too, listed first",
        "api",
        PYYAML,
        PYYAML.replace("6.0.4", "6.0.3")
        + '\nsource = { registry = "https://pypi.org/simple" }\n\n[[package]]\n'
        + PYYAML,
    ),
    ("an empty lock", "engine", FIXTURE_ENGINE, "version = 1\nrevision = 3\n"),
]
# (what, lock, fixture text, replacement): each must still pass
ALLOWED = [
    (
        "the engine's own version, from a local source",
        "engine",
        'version = "0.1.1"\nsource = { editable = "." }',
        'version = "0.2.0"\nsource = { editable = "." }',
    ),
    (
        "a package only api/ locks",
        "api",
        'name = "fastapi"\nversion = "0.118.0"',
        'name = "fastapi"\nversion = "0.119.0"',
    ),
]


def self_test() -> list[str]:
    found = [f"self-test: agreeing fixture locks reported: {p}" for p in problems(**FIXTURES)]
    for cases, want in ((BREAKS, True), (ALLOWED, False)):
        for what, name, old, new in cases:
            if FIXTURES[name].count(old) != 1:
                found.append(f"self-test: {what}: the fixture text to replace is not there once")
                continue
            reported = problems(**{**FIXTURES, name: FIXTURES[name].replace(old, new)})
            if want and not reported:
                found.append(f"self-test: {what} not reported")
            elif not want and reported:
                found.append(f"self-test: {what} reported: {reported[0]}")
    return found


def main() -> int:
    found = self_test()
    if not found:
        found = problems(
            (ROOT / "api/uv.lock").read_text(encoding="utf-8"),
            (ROOT / "engine/uv.lock").read_text(encoding="utf-8"),
        )
        if found:
            found.append(
                "relock api/ to the engine's versions: "
                "cd api && uv lock --upgrade-package <name>==<engine version>"
            )
    for problem in found:
        print(f"FAIL: {problem}", file=sys.stderr)
    if not found:
        print("ok: api/uv.lock locks every package it shares with engine/uv.lock at its version")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
