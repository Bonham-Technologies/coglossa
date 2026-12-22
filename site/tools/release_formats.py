"""Writes site/release-formats.json: which file formats each Coglossa release reads (CGL-250).
coglossa.tech links one release, and its docs are built from main, so site/check.mjs compares
the formats the docs name with that release's list. The lists are a committed file because the
site's CI job has neither the release tags nor Python.

"formats" is kept by hand: each format's extensions and the words the docs use for it (a word may
belong to several formats, as "recordings of speech" does). "main" is what the engine reads now.
"releases" is what each release reads; a released list never changes.

Usage, from engine/ (it imports the engine):
  uv run python ../site/tools/release_formats.py                  "main", after a format change
  uv run python ../site/tools/release_formats.py --release 0.2.0  and that list for a new release
"""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from coglossa.ingest.audio import AUDIO_EXTENSIONS
from coglossa.ingest.pictures import PICTURE_EXTENSIONS
from coglossa.ingest.registry import available_ingestors

FILE = Path(__file__).resolve().parents[1] / "release-formats.json"


def read_by_the_engine() -> list[str]:
    """Every extension the engine reads: the registry's, pictures and recordings."""
    documents = {e for i in available_ingestors() for e in i.extensions}
    return sorted({*documents, *PICTURE_EXTENSIONS, *AUDIO_EXTENSIONS})


def updated(data: dict[str, Any], release: str | None = None) -> dict[str, Any]:
    """`data` with "main" as the engine is now and, for `release`, a copy of it as its list."""
    main = read_by_the_engine()
    named = {e for f in data["formats"] for e in f["extensions"]}
    if missing := [e for e in main if e not in named]:
        raise ValueError(f'add {", ".join(missing)} to "formats", with the words the docs use')
    releases = dict(data["releases"])
    if release is not None:
        if not re.fullmatch(r"\d+\.\d+\.\d+", release):
            raise ValueError(f"{release!r} is not a version such as 0.2.0")
        if release in releases:
            raise ValueError(
                f"{release} has a list already, and a released list never changes; if it is not "
                "released yet, delete its line and run this again"
            )
        releases[release] = main
    return {"formats": data["formats"], "main": main, "releases": releases}


def dump(data: dict[str, Any]) -> str:
    """The file's text: a line for each format and each list, so a diff reads well."""

    def line(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    formats = ",\n".join(f"    {line(f)}" for f in data["formats"])
    releases = ",\n".join(f"    {line(v)}: {line(e)}" for v, e in data["releases"].items())
    return (
        f'{{\n  "formats": [\n{formats}\n  ],\n  "main": {line(data["main"])},\n'
        f'  "releases": {{\n{releases}\n  }}\n}}\n'
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Write site/release-formats.json.")
    parser.add_argument("--release", metavar="VERSION", help="also copy the list to this version")
    args = parser.parse_args()
    try:
        data = updated(json.loads(FILE.read_text(encoding="utf-8")), args.release)
    except ValueError as e:
        parser.error(str(e))
    FILE.write_text(dump(data), encoding="utf-8")


if __name__ == "__main__":
    main()
