"""Checks the GitHub Actions workflows are hardened (CGL-37): each one declares a top-level
`permissions:` block, and every action is pinned to a full commit SHA with its version in a
comment (`uses: owner/repo@<40 hex> # v1.2.3`), or is the exact `owner/repo@ref` that the
committed `.github/workflows/actions.lock` (written by `gh actions-lock`) lists for that workflow
and locks to a commit, so a retagged action cannot change what runs (BORG-198). A tag the lockfile
does not list, or any tag when there is no lockfile, fails. Dependabot's github-actions ecosystem
keeps the pins and the lockfile current. A job that reads `secrets.*` must
name an `environment:`, so it uses environment-scoped secrets (the check asserts only that the key
is present, not what protection rules the environment has), and if the workflow can be run by
hand a line of the job must name `refs/heads/main`, so a manual run of another branch cannot read
the secrets (CGL-77, checklist GA-7 and GA-3).
Every `runs-on:` is a GitHub-hosted label or the one expression that reads `vars.RUNS_ON` (the
self-hosted runner) only for a push or a pull request whose head is this repo, so a fork PR and
any other event fall back to `ubuntu-24.04`; and every `actions/checkout` step sets
`persist-credentials: false` under its `with:` (CGL-102). In a workflow with a `ci-status`
job, every other job is in its `needs:`, so no failing check leaves `ci-status` green (CGL-123).
The release workflow (CGL-166) builds its SBOM in the `build` job, from the tagged checkout,
with syft pinned by version and image digest, never from the dependency graph (which describes
main's head when the job runs, not the tag); and that job runs the gate that every package's
version is the tag's (deploy/check_release_version.py). That gate runs the tag's own code, so it
comes after the gate that the tag is on a main commit whose ci-status passed: a step can rewrite
later steps' PATH and environment, so code from a tag off main could otherwise fake that gate.
Every Playwright browser install that pulls system packages from apt (`playwright install
--with-deps`, `playwright-core install --with-deps`, `playwright install-deps`) runs through
deploy/ci/install-playwright-chromium.sh, which retries it and names a failure as an install
problem, and no workflow sets that helper's test-only COGLOSSA_TEST_BROWSER_INSTALL_* variables
(CGL-193).
Every `pg_isready` probes over TCP (`-h 127.0.0.1`): over the socket it can pass against initdb's
temporary socket-only server before the real one listens (CGL-232).
A self-test feeds the checks bad and good fixtures first, so a check that stops catching anything
fails too.
Usage: python3 deploy/tests/check_workflows.py [workflow ...]"""

import re
import sys
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
LOCKFILE = WORKFLOWS / "actions.lock"
USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S*)(.*)$")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
VERSION = re.compile(r"^\s+# v\d+\.\d+\.\d+\s*$")
COMMENT = re.compile(r"(?:^|\s)#.*$")
TOP_KEY = re.compile(r"""^["']?([\w-]+)["']?:""")
JOB = re.compile(r"^( +)([\w-]+):$")
DISPATCH = re.compile(r"\bworkflow_dispatch\b")
# actions.lock is YAML in one fixed machine-written layout: a top-level `workflows:` mapping of
# workflow path to a list of `owner/repo@ref`, and `dependencies:` mapping each `owner/repo@ref`
# to its `ref:` and `commit: 'sha1-<40 hex>'`. Read as text, so the check stays stdlib-only.
LOCK_KEY = re.compile(r"""^( +)['"]?([^'"]+?)['"]?:\s*$""")
LOCK_ITEM = re.compile(r"""^ +-\s+['"]?([^'"\s]+)['"]?\s*$""")
LOCK_COMMIT = re.compile(r"""^ +commit:\s*['"]?sha1-([0-9a-f]{40})['"]?\s*$""")


def read_lock(text: str | None) -> dict[str, set[str]]:
    """Each workflow's locked `owner/repo@ref`s from actions.lock's text: those the `workflows:`
    section lists for it whose `dependencies:` entry has a `sha1-` commit. None (no lockfile)
    locks nothing."""
    listed: dict[str, set[str]] = {}
    committed: set[str] = set()
    section = key = None
    for line in (text or "").splitlines():
        line = line.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            top = TOP_KEY.match(line)
            section, key = (top.group(1) if top else None), None
            continue
        entry = LOCK_KEY.match(line)
        if entry and section in ("workflows", "dependencies") and len(entry.group(1)) <= 4:
            key = entry.group(2)
            continue
        if section == "workflows" and key and (item := LOCK_ITEM.match(line)):
            listed.setdefault(key, set()).add(item.group(1))
        elif section == "dependencies" and key and LOCK_COMMIT.match(line):
            committed.add(key)
    return {path: refs & committed for path, refs in listed.items()}


def load_lock() -> dict[str, set[str]]:
    return read_lock(LOCKFILE.read_text() if LOCKFILE.is_file() else None)


def sections(lines: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    """The top-level `on:` block's lines, and each job's lines by name (the keys at the first
    indent under the top-level `jobs:`), all with comments and blank lines dropped."""
    triggers: list[str] = []
    found: dict[str, list[str]] = {}
    top = current = indent = None
    for line in lines:
        line = COMMENT.sub("", line).rstrip()
        if not line.strip():
            continue
        if not line[0].isspace():
            key = TOP_KEY.match(line)
            top, current = (key.group(1) if key else None), None
            if top == "on":
                triggers.append(line)
            continue
        if top == "on":
            triggers.append(line)
        elif top == "jobs":
            match = JOB.match(line)
            if indent is None and match:
                indent = match.group(1)
            if match and match.group(1) == indent:
                current = match.group(2)
                found[current] = []
            elif current is not None:
                found[current].append(line)
    return triggers, found


# The one runner expression that may read vars.RUNS_ON (the self-hosted runner): a push, or a pull
# request whose head is this repo. Every other event, a fork PR among them, gets a hosted runner.
GUARDED_RUNNER = (
    "${{ (vars.RUNS_ON && (github.event_name == 'push'"
    " || github.event.pull_request.head.repo.full_name == github.repository))"
    " && fromJSON(vars.RUNS_ON) || 'ubuntu-24.04' }}"
)
HOSTED = re.compile(r"""^["']?(?:ubuntu|windows|macos)-[\w.-]+["']?$""")
RUNS_ON_KEY = re.compile(r"^(\s*)runs-on:(.*)$")
RUNS_ON_VAR = re.compile(r"runs_on", re.I)  # contexts are case-insensitive: vars.runs_on too
BLOCK = re.compile(r"^[>|][+-]?\d*")
STEP = re.compile(r"^\s*-(?:\s|$)")
CHECKOUT = re.compile(r"^actions/checkout(?:@|$)", re.I)
NO_CREDENTIALS = re.compile(r"""^persist-credentials:\s*(["']?)false\1$""")
NO_CREDENTIALS_FLOW = re.compile(r"""[{,]\s*persist-credentials:\s*(["']?)false\1\s*[,}]""")


def indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def runner_problems(name: str, lines: list[str]) -> list[str]:
    """Every `runs-on:` is a GitHub-hosted label or exactly GUARDED_RUNNER (on one line or
    several), and RUNS_ON appears nowhere else: fork code never reaches the self-hosted runner."""
    code = [COMMENT.sub("", line).rstrip() for line in lines]
    found, guarded = [], set()
    for i, line in enumerate(code):
        if not (match := RUNS_ON_KEY.match(line)):
            continue
        end = i + 1
        while end < len(code) and (not code[end].strip() or indent(code[end]) > len(match[1])):
            end += 1
        value = " ".join(" ".join([BLOCK.sub("", match[2].strip()), *code[i + 1 : end]]).split())
        if value == GUARDED_RUNNER:
            guarded.update(range(i, end))
        elif not HOSTED.match(value):
            found.append(
                f"{name}:{i + 1}: runs-on must be a GitHub-hosted label or the same-repo"
                f" vars.RUNS_ON expression with an 'ubuntu-24.04' fallback: {value}"
            )
            guarded.update(range(i, end))  # reported once, not again below
    for i, line in enumerate(code):
        if i not in guarded and RUNS_ON_VAR.search(line):
            found.append(f"{name}:{i + 1}: vars.RUNS_ON must be read only by a guarded runs-on")
    return found


def with_sets_no_credentials(step: list[str], key: int) -> bool:
    """Whether the step's `with:` (a key at column `key`) has `persist-credentials: false`."""
    for j, line in enumerate(step):
        if indent(line) != key or not line.strip().startswith("with:"):
            continue
        rest = line.strip()[len("with:") :].strip()
        if rest.startswith("{"):
            return bool(NO_CREDENTIALS_FLOW.search(rest))
        children = []
        for child in step[j + 1 :]:
            if child.strip() and indent(child) <= key:
                break
            if child.strip():
                children.append(child)
        if children:
            first = indent(children[0])
            return any(indent(c) == first and NO_CREDENTIALS.match(c.strip()) for c in children)
    return False


def checkout_problems(name: str, lines: list[str]) -> list[str]:
    """Every actions/checkout step sets `persist-credentials: false` under its `with:`, wherever
    `uses:` and `with:` sit in the step."""
    code = [COMMENT.sub("", line).rstrip() for line in lines]
    found = []
    for i, line in enumerate(code):
        match = USES.match(line)
        if not match or not CHECKOUT.match(match[1].strip("'\"")):
            continue
        key = line.index("uses:")
        start = i
        while start >= 0 and not (STEP.match(code[start]) and indent(code[start]) < key):
            if code[start].strip() and indent(code[start]) < key:
                start = -1  # not inside a step's mapping
                break
            start -= 1
        end = i + 1
        while end < len(code) and (not code[end].strip() or indent(code[end]) >= key):
            end += 1
        if start >= 0:
            step = [code[start].replace("-", " ", 1), *code[start + 1 : end]]
            if with_sets_no_credentials(step, key):
                continue
        found.append(f"{name}:{i + 1}: actions/checkout must set persist-credentials: false")
    return found


GATE = "ci-status"
NEEDS = re.compile(r"^\s*needs:\s*\[([^\]]*)\]\s*$")


def gate_problems(name: str, jobs: dict[str, list[str]]) -> list[str]:
    """Every job is in the `ci-status` job's one-line `needs: [...]`, when there is one."""
    if GATE not in jobs:
        return []
    needs = [m for line in jobs[GATE] if (m := NEEDS.match(line))]
    if len(needs) != 1:
        return [f"{name}: job {GATE} must list its needs on one line, as needs: [a, b]"]
    listed = {job.strip().strip("'\"") for job in needs[0][1].split(",")}
    return [
        f"{name}: job {job} is not in {GATE}'s needs, so its failure would not fail {GATE}"
        for job in jobs
        if job != GATE and job not in listed
    ]


RELEASE = "release.yml"
SYFT_PINNED = re.compile(
    r"(?:ghcr\.io/|docker\.io/)?anchore/syft:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}(?![0-9a-f])"
)
SYFT_ANY = re.compile(r"anchore/syft\S*", re.I)
SBOM_OUT = re.compile(r"\bspdx-json=\S*\.spdx\.json")
SYFT_DIR = re.compile(r"\bscan\s+[\"']?dir:")
VERSION_GATE = re.compile(
    r"""python3\s+deploy/check_release_version\.py\s+["']?\$\{?GITHUB_REF_NAME\b"""
)
ON_MAIN = re.compile(
    r"""git merge-base --is-ancestor\s+["']?\$\{?GITHUB_SHA\b\S*\s+origin/main\b"""
)
CI_PASSED = re.compile(r"check-runs\?check_name=ci-status\b")


def first(pattern: re.Pattern[str], lines: list[str]) -> int | None:
    return next((i for i, line in enumerate(lines) if pattern.search(line)), None)


def release_problems(name: str, lines: list[str], jobs: dict[str, list[str]]) -> list[str]:
    """The release workflow builds the SBOM in its `build` job from the tagged checkout with a
    pinned syft, never reads the dependency graph, and gates every package version on the tag."""
    code = [COMMENT.sub("", line).rstrip() for line in lines]
    found = []
    if any("dependency-graph" in line for line in code):
        found.append(f"{name}: reads the dependency graph's SBOM, which describes main's head")
    for number, line in enumerate(code, 1):
        for image in SYFT_ANY.findall(line):
            if not SYFT_PINNED.fullmatch(image.strip("'\"")):
                found.append(
                    f"{name}:{number}: syft must be pinned as anchore/syft:vX.Y.Z@sha256:<digest>:"
                    f" {image}"
                )
    build = jobs.get("build")
    if build is None:
        return found + [f"{name}: no build job"]
    if not any(SYFT_PINNED.search(line) for line in build):
        found.append(f"{name}: the build job does not run syft pinned by version and digest")
    if not any(SBOM_OUT.search(line) for line in build):
        found.append(f"{name}: the build job does not write the SPDX SBOM (spdx-json=*.spdx.json)")
    if not any(SYFT_DIR.search(line) for line in build):
        found.append(f"{name}: the build job's syft does not scan the checkout (scan dir:...)")
    if any(line.strip().startswith("ref:") for line in build):
        found.append(f"{name}: the build job must check out the tag itself, with no ref:")
    gate = first(VERSION_GATE, build)
    if gate is None:
        found.append(
            f"{name}: the build job does not gate every package version on the tag"
            ' (python3 deploy/check_release_version.py "$GITHUB_REF_NAME")'
        )
    on_main, ci_passed = first(ON_MAIN, build), first(CI_PASSED, build)
    if on_main is None or ci_passed is None:
        found.append(
            f"{name}: the build job does not gate the tag on a main commit whose ci-status passed"
        )
    elif gate is not None and gate < max(on_main, ci_passed):
        found.append(
            f"{name}: the build job runs the tag's version gate before the main and ci-status gate,"
            " so code from a tag off main could fake that gate"
        )
    for job, body in jobs.items():
        if job != "build" and any(SBOM_OUT.search(line) or SYFT_ANY.search(line) for line in body):
            found.append(f"{name}: job {job} builds an SBOM; only the build job, from the tag, may")
    return found


BROWSER_HELPER = "deploy/ci/install-playwright-chromium.sh"
BROWSER_INSTALL = re.compile(
    r"\bplaywright(?:-core)?\s+(?:install-deps\b|install\b(?=.*\s--with-deps\b))"
)
HELPER_TEST_VAR = re.compile(r"\bCOGLOSSA_TEST_BROWSER_INSTALL_\w*")
SHELL_JOIN = re.compile(r"[;&|]")


def browser_install_problems(name: str, lines: list[str]) -> list[str]:
    """Every Playwright install that pulls apt packages is the helper's argument on the same
    command line (a line continued with a backslash counts as one), and no workflow sets the
    helper's test-only variables, which would shorten its time limits or skip its cleanup."""
    code = [COMMENT.sub("", line).rstrip() for line in lines]
    found = []
    i = 0
    while i < len(code):
        start, logical = i, code[i]
        while logical.endswith("\\") and i + 1 < len(code):
            i += 1
            logical = logical[:-1] + " " + code[i].strip()
        i += 1
        if var := HELPER_TEST_VAR.search(logical):
            found.append(
                f"{name}:{start + 1}: {var[0]} is for the helper's test only; CI must not set it"
            )
        if not (install := BROWSER_INSTALL.search(logical)):
            continue
        helper = logical.rfind(BROWSER_HELPER, 0, install.start())
        if helper < 0 or SHELL_JOIN.search(logical[helper : install.start()]):
            found.append(
                f"{name}:{start + 1}: a Playwright install with system packages must run as"
                f" {BROWSER_HELPER} <command>, which retries it and says when it fails"
            )
    return found


def pg_probe_problems(name: str, lines: list[str]) -> list[str]:
    """A Postgres health check probes over TCP. Over the socket, pg_isready can pass against
    initdb's temporary socket-only server before the real one listens (CGL-232)."""
    return [
        f"{name}:{number}: pg_isready must probe over TCP (-h 127.0.0.1), not the socket"
        for number, line in enumerate(lines, 1)
        if "pg_isready" in (code := COMMENT.sub("", line)) and "-h 127.0.0.1" not in code
    ]


def problems(
    path: Path, text: str | None = None, lock: dict[str, set[str]] | None = None
) -> list[str]:
    """The workflow's problems. `lock` is read_lock's result; when it is not given, a workflow
    read from disk is checked against the committed actions.lock, and a fixture against none."""
    if lock is None:
        lock = load_lock() if text is None else {}
    locked = lock.get(f".github/workflows/{path.name}", set())
    lines = (path.read_text() if text is None else text).splitlines()
    found = runner_problems(path.name, lines) + checkout_problems(path.name, lines)
    found += browser_install_problems(path.name, lines)
    found += pg_probe_problems(path.name, lines)
    if not any(line.startswith("permissions:") for line in lines):
        found.append(f"{path.name}: no top-level permissions: block")
    for number, line in enumerate(lines, 1):
        match = USES.match(line)
        if match is None:
            continue
        action, rest = match.groups()
        action = action.strip("'\"")
        if not action:  # the value on the next line: write it on the same line to be checked
            found.append(f"{path.name}:{number}: write the action on the uses: line")
            continue
        if action.startswith("./"):
            continue  # an action in this repository is pinned by the checkout itself
        if action in locked and not action.startswith("docker://"):
            continue  # GitHub runs the commit actions.lock records for this exact ref
        if not PINNED.match(action) or not VERSION.match(rest):
            found.append(
                f"{path.name}:{number}: not pinned as owner/repo@<sha> # vX.Y.Z"
                f" nor locked in actions.lock: {action}"
            )
    triggers, jobs = sections(lines)
    found += gate_problems(path.name, jobs)
    if path.name == RELEASE:
        found += release_problems(path.name, lines, jobs)
    dispatch = any(DISPATCH.search(line) for line in triggers)
    for name, code in jobs.items():
        if not any("secrets." in line for line in code):
            continue
        if not any(line.strip().startswith("environment:") for line in code):
            found.append(f"{path.name}: job {name} reads secrets without an environment:")
        if dispatch and not any("refs/heads/main" in line for line in code):
            found.append(f"{path.name}: job {name} reads secrets on a manual run of any branch")
    return found


# Self-test: each bad runs-on and each bad checkout step must be reported, the good ones not.
CO = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
BAD_RUNNERS = [
    "${{ vars.RUNS_ON && fromJSON(vars.RUNS_ON) || 'ubuntu-latest' }}",
    "${{ vars.runs_on && fromJSON(vars.runs_on) || 'ubuntu-latest' }}",
    "${{ vars['RUNS_ON'] && fromJSON(vars['RUNS_ON']) || 'ubuntu-latest' }}",
    ">-\n      ${{ vars.RUNS_ON && fromJSON(vars.RUNS_ON) || 'ubuntu-latest' }}",
    GUARDED_RUNNER.replace(") && fromJSON", ") || fromJSON"),
    GUARDED_RUNNER.replace("'push'", "'pull_request'").replace(" == 'pull", " != 'pull"),
    "[self-hosted, linux]",
    "\n      - self-hosted",
]
GOOD_RUNNERS = [
    "ubuntu-latest",
    "'ubuntu-24.04'",
    GUARDED_RUNNER,
    ">-\n      " + GUARDED_RUNNER.replace(" || github.event", "\n        || github.event"),
]
BAD_CHECKOUTS = [
    f"- uses: {CO}",
    f"- if: true\n  uses: {CO}\n  with:\n    ref: x",
    '- uses: "' + CO.replace(" #", '" #'),
    f"- uses: {CO.replace('actions/checkout', 'Actions/Checkout')}",
    f"- uses: {CO}\n  env:\n    persist-credentials: false",
    f"- uses: {CO}\n  with:\n    persist-credentials: true",
    f"- uses: {CO}\n  with:\n    ref: x\n    x:\n      persist-credentials: false",
    f"-\n  uses: {CO}",
]
GOOD_CHECKOUTS = [
    f"- uses: {CO}\n  with:\n    persist-credentials: false",
    f"- name: x\n  with:\n    ref: x\n    persist-credentials: false\n  uses: {CO}",
    f"-\n  uses: {CO}\n  with: {{ ref: x, persist-credentials: false }}",
]


BROWSER_RUN = '"$GITHUB_WORKSPACE/deploy/ci/install-playwright-chromium.sh" pnpm exec '
BAD_BROWSER_STEPS = [
    "- run: pnpm exec playwright install --with-deps chromium",
    "- run: pnpm exec playwright-core install --with-deps chromium",
    "- run: npx playwright install chromium --with-deps",
    "- run: pnpm exec playwright install-deps chromium",
    "- run: |\n    pnpm exec playwright install \\\n      --with-deps chromium",
    "- run: deploy/ci/install-playwright-chromium.sh true; pnpm exec playwright install"
    " --with-deps chromium",
    "- run: pnpm exec playwright install --with-deps chromium"
    " # deploy/ci/install-playwright-chromium.sh",
    "- env:\n    COGLOSSA_TEST_BROWSER_INSTALL_SUDO: 'true'\n  run: |\n    "
    + BROWSER_RUN
    + "playwright install --with-deps chromium",
    "- run: COGLOSSA_TEST_BROWSER_INSTALL_ATTEMPT_SECONDS=1 "
    + BROWSER_RUN
    + "playwright install --with-deps chromium",
]
GOOD_BROWSER_STEPS = [
    "- name: x\n  run: |\n    " + BROWSER_RUN + "playwright-core install --with-deps chromium",
    "- run: |\n    " + BROWSER_RUN + "playwright \\\n      install --with-deps chromium",
    "- run: pnpm exec playwright install chromium",  # the browser alone: no apt
    "- run: pnpm exec playwright test",
    "- run: pnpm e2e\n  env:\n    COGLOSSA_TEST_DATABASE_URL: postgresql://x",
]

GATE_JOBS = (
    "permissions:\n  contents: read\njobs:\n"
    "  a:\n    runs-on: ubuntu-latest\n  b:\n    runs-on: ubuntu-latest\n"
)
GATE_MISSING = GATE_JOBS + "  ci-status:\n    runs-on: ubuntu-latest\n    needs: [a]\n"
GATE_ALL = GATE_JOBS + "  ci-status:\n    runs-on: ubuntu-latest\n    needs: [a, b]\n"


SYFT_IMAGE = "ghcr.io/anchore/syft:v1.57.2@sha256:" + "e9" * 32
RELEASE_GOOD = f"""permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-24.04
    steps:
      - uses: {CO}
        with:
          persist-credentials: false
      - run: |
          git merge-base --is-ancestor "$GITHUB_SHA" origin/main
          gh api "repos/o/r/commits/$GITHUB_SHA/check-runs?check_name=ci-status"
      - run: python3 deploy/check_release_version.py "$GITHUB_REF_NAME"
      - env:
          SYFT_IMAGE: {SYFT_IMAGE} # v1.57.2
        run: |
          git archive -o release/src.tar.gz "$GITHUB_SHA"
          docker run "$SYFT_IMAGE" scan dir:/src -o spdx-json=/out/coglossa.spdx.json
  publish:
    needs: build
    runs-on: ubuntu-24.04
    steps:
      - run: gh release create "$GITHUB_REF_NAME" release/*.spdx.json
"""
PUBLISH_RUN = '      - run: gh release create "$GITHUB_REF_NAME" release/*.spdx.json'
ON_MAIN_RUN = 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main'
CI_RUN = 'gh api "repos/o/r/commits/$GITHUB_SHA/check-runs?check_name=ci-status"'
VERSION_RUN = '      - run: python3 deploy/check_release_version.py "$GITHUB_REF_NAME"\n'
GATES = RELEASE_GOOD[
    RELEASE_GOOD.index("      - run: |\n          git merge-base") : RELEASE_GOOD.index(
        "      - env:\n          SYFT_IMAGE"
    )
]
SYFT_RUN = 'docker run "$SYFT_IMAGE" scan dir:/src -o spdx-json=/out/coglossa.spdx.json'
BAD_RELEASES = [
    RELEASE_GOOD.replace(
        PUBLISH_RUN,
        PUBLISH_RUN + "\n      - run: gh api repos/o/r/dependency-graph/sbom >x.spdx.json",
    ),
    RELEASE_GOOD.replace(SYFT_IMAGE, "ghcr.io/anchore/syft:v1.57.2"),
    RELEASE_GOOD.replace(SYFT_IMAGE, "anchore/syft:latest"),
    RELEASE_GOOD.replace(SYFT_IMAGE, SYFT_IMAGE[:-2]),
    RELEASE_GOOD.replace(SYFT_RUN, "true").replace(
        PUBLISH_RUN, PUBLISH_RUN + "\n      - run: |\n          " + SYFT_RUN
    ),
    RELEASE_GOOD.replace("scan dir:/src", "scan registry:coglossa/app"),
    RELEASE_GOOD.replace(
        "persist-credentials: false", "persist-credentials: false\n          ref: main"
    ),
    RELEASE_GOOD.replace('python3 deploy/check_release_version.py "$GITHUB_REF_NAME"', "true"),
    RELEASE_GOOD.replace(
        'python3 deploy/check_release_version.py "$GITHUB_REF_NAME"',
        "sed -n 's/^version = //p' engine/pyproject.toml",
    ),
    RELEASE_GOOD.replace(ON_MAIN_RUN, "true"),
    RELEASE_GOOD.replace(CI_RUN, "true"),
    RELEASE_GOOD.replace(
        GATES, GATES[GATES.index(VERSION_RUN) :] + GATES[: GATES.index(VERSION_RUN)]
    ),
]

BAD_PG_PROBES = [
    "- run: pg_isready -U coglossa",
    "- run: pg_isready -h localhost -U coglossa",
    "- run: pg_isready -U coglossa  # -h 127.0.0.1",
]
GOOD_PG_PROBES = ["- run: pg_isready -h 127.0.0.1 -U coglossa -d coglossa"]


def fixture(runners: list[str], steps: list[str]) -> str:
    jobs = "".join(f"  j{n}:\n    runs-on: {r}\n    steps: []\n" for n, r in enumerate(runners))
    body = "".join("\n".join("      " + s for s in step.split("\n")) + "\n" for step in steps)
    return f"permissions:\n  contents: read\njobs:\n{jobs}  steps:\n    steps:\n{body}"


def self_test() -> list[str]:
    found = [
        f"self-test: bad {kind} not reported: {case!r}"
        for kind, cases, make in (
            ("runs-on", BAD_RUNNERS, lambda c: fixture([c], [])),
            ("checkout", BAD_CHECKOUTS, lambda c: fixture([], [c])),
            ("browser install", BAD_BROWSER_STEPS, lambda c: fixture([], [c])),
            ("pg_isready probe", BAD_PG_PROBES, lambda c: fixture([], [c])),
        )
        for case in cases
        if not problems(Path("fixture.yml"), make(case))
    ]
    steps = GOOD_CHECKOUTS + GOOD_BROWSER_STEPS + GOOD_PG_PROBES
    good = problems(Path("fixture.yml"), fixture(GOOD_RUNNERS, steps))
    for case, want in ((GATE_MISSING, True), (GATE_ALL, False)):
        if bool(problems(Path("fixture.yml"), case)) != want:
            found.append(f"self-test: ci-status needs {'not ' if want else ''}reported: {case!r}")
    release = Path(RELEASE)
    found += [
        f"self-test: bad release workflow not reported: {case!r}"
        for case in BAD_RELEASES
        if not problems(release, case)
    ]
    good += problems(release, RELEASE_GOOD)
    found += lock_self_test()
    return found + [f"self-test: good fixture reported: {problem}" for problem in good]


LOCK_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
LOCK_TEXT = f"""# machine-generated
version: 'v0.0.3'
workflows:
    '.github/workflows/fixture.yml':
        - 'actions/checkout@v7.0.1'
        - 'actions/setup-node@v7.2.0'
    '.github/workflows/other.yml':
        - 'actions/upload-artifact@v7.0.2'
dependencies:
    'actions/checkout@v7.0.1':
        ref: 'v7.0.1'
        commit: 'sha1-{LOCK_SHA}'
        owner_id: 44036562
    'actions/setup-node@v7.2.0':
        ref: 'v7.2.0'
    'actions/upload-artifact@v7.0.2':
        ref: 'v7.0.2'
        commit: 'sha1-{LOCK_SHA}'
"""
LOCK_CASES = [  # (uses:, lockfile text or None for no lockfile, whether it passes)
    (f"actions/checkout@{LOCK_SHA} # v7.0.1", None, True),  # a SHA pin needs no lockfile
    ("actions/checkout@v7.0.1", LOCK_TEXT, True),  # a tag the lockfile locks
    ("actions/cache@v6.1.0", LOCK_TEXT, False),  # a tag the lockfile does not list
    ("actions/checkout@v7.0.1", None, False),  # a tag with no lockfile at all
    ("actions/checkout@v7", LOCK_TEXT, False),  # only the exact ref counts
    ("actions/setup-node@v7.2.0", LOCK_TEXT, False),  # listed, but locked to no commit
    ("actions/upload-artifact@v7.0.2", LOCK_TEXT, False),  # locked for another workflow only
    ("docker://alpine:3", LOCK_TEXT, False),  # a container ref keeps its rule
]


def lock_self_test() -> list[str]:
    found = []
    for uses, text, want in LOCK_CASES:
        step = f"- uses: {uses}\n  with:\n    persist-credentials: false"
        got = not problems(Path("fixture.yml"), fixture([], [step]), read_lock(text))
        if got != want:
            verdict = "reported" if want else "not reported"
            found.append(f"self-test: lockfile case {verdict}: {uses!r} with lockfile {bool(text)}")
    return found


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or sorted(WORKFLOWS.glob("*.y*ml"))
    found = self_test() + [p for path in paths for p in problems(path)]
    for problem in found:
        print(f"FAIL: {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
