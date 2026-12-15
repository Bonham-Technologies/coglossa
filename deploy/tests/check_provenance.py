"""Checks the Makefile's image targets build plain images (CGL-218). With buildx, `docker build`
adds provenance attestations by default, which turns the image into a manifest list that `docker
save` writes in a form `docker load` on the air-gapped host may not handle cleanly. So the
`docker build` in image-app, image-scorer and image-scorer-cuda must pass `--provenance=false`
(deploy/bundle.sh's own builds are checked by test-bundle.sh). The scorer-dev image behind
SCORER_UV is a local tool image, not shipped, and is not checked.
A self-test runs first on fixtures, so a check that stops catching anything fails too.
Usage: python3 deploy/tests/check_provenance.py"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TARGETS = ("image-app", "image-scorer", "image-scorer-cuda")
FLAG = re.compile(r"(?<![\w-])--provenance=false(?![\w-])")
BUILD = re.compile(r"(?<![\w-])docker build(?![\w-])")


def recipe(text: str, target: str) -> list[str] | None:
    """The target's recipe lines (backslash continuations joined), or None if it is missing."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith(f"{target}:"):
            break
    else:
        return None
    out: list[str] = []
    joined = ""
    for line in lines[i + 1 :]:
        if not line.startswith("\t"):
            break
        body = line[1:]
        if body.endswith("\\"):
            joined += body[:-1] + " "
            continue
        out.append(joined + body)
        joined = ""
    if joined:
        out.append(joined)
    return out


def problems(makefile: str) -> list[str]:
    found = []
    for target in TARGETS:
        lines = recipe(makefile, target)
        if lines is None:
            found.append(f"Makefile has no {target} target")
            continue
        builds = [line for line in lines if BUILD.search(line)]
        if not builds:
            found.append(f"{target} has no docker build line")
        for line in builds:
            if not FLAG.search(line):
                found.append(f"{target}: docker build lacks --provenance=false")
    return found


GOOD = """SCORER_UV = docker build -q -f deploy/docker/scorer-dev.Dockerfile -t x .

image-app:
\tdocker build --platform $(PLATFORM) --provenance=false -f deploy/docker/app.Dockerfile \\
\t  --build-arg VERSION=1 -t a .
\tcheck

image-scorer:
\tdocker build --platform p -f s.Dockerfile \\
\t  --provenance=false -t b .

image-scorer-cuda:
\tdocker build --provenance=false -t c .
"""


def self_test() -> list[str]:
    found = []
    if problems(GOOD):
        found.append(f"self-test: a good Makefile was refused: {problems(GOOD)}")
    cases = {
        "a build without the flag": GOOD.replace("--provenance=false", "", 1),
        "a continuation line without the flag": GOOD.replace(
            "\t  --provenance=false -t b .", "\t  -t b ."
        ),
        "a flag set to true": GOOD.replace("--provenance=false", "--provenance=true", 1),
        "a missing target": GOOD.replace("image-scorer-cuda:", "image-other:"),
        "a target without a build line": GOOD.replace(
            "\tdocker build --provenance=false -t c .", "\techo hi"
        ),
        "the flag only in SCORER_UV": GOOD.replace("--provenance=false", "").replace(
            "docker build -q", "docker build -q --provenance=false", 1
        ),
    }
    for what, text in cases.items():
        if not problems(text):
            found.append(f"self-test: {what} not reported")
    return found


def main() -> int:
    found = self_test()
    if not found:
        found = problems((ROOT / "Makefile").read_text(encoding="utf-8"))
    for problem in found:
        print(f"FAIL: {problem}", file=sys.stderr)
    if not found:
        print("ok: image-app, image-scorer and image-scorer-cuda build with --provenance=false")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
