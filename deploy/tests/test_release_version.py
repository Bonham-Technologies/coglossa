"""Tests deploy/check_release_version.py, the release gate's version check (CGL-166): a tag passes
only when every shipped package names its version, and a mismatch in any one of them (the API,
the web app, the scorer, the engine or a runtime __version__) fails it, naming the file.
Usage: python3 deploy/tests/test_release_version.py"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "deploy" / "check_release_version.py"

TREE = {
    "engine/pyproject.toml": '[project]\nname = "coglossa"\nversion = "{v}"\n',
    "engine/coglossa/__init__.py": '"""Coglossa."""\n\n__version__ = "{v}"\n',
    "api/pyproject.toml": '[project]\nname = "coglossa-api"\nversion = "{v}"\n',
    "scorer/pyproject.toml": '[project]\nname = "coglossa-scorer"\nversion = "{v}"\n',
    "scorer/coglossa_scorer/__init__.py": '__version__ = "{v}"\n',
    "web/package.json": '{{\n  "name": "coglossa-web",\n  "version": "{v}"\n}}\n',
}


def run(tag: str, root: Path | None = None) -> subprocess.CompletedProcess[str]:
    args = [sys.executable, "-I", str(SCRIPT), tag]
    if root is not None:
        args += ["--root", str(root)]
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
    return subprocess.run(args, capture_output=True, text=True, env=env, check=False)


class ReleaseVersionGate(unittest.TestCase):
    def tree(self, version: str = "1.2.3", **override: str) -> Path:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, template in TREE.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(template.format(v=override.get(name, version)))
        return root

    def test_every_package_at_the_tag_version_passes(self) -> None:
        result = run("v1.2.3", self.tree())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_each_package_at_another_version_fails_naming_it(self) -> None:
        for name in TREE:
            with self.subTest(name):
                result = run("v1.2.3", self.tree(**{name: "1.2.2"}))
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"does not match {name} version 1.2.2", result.stderr)
                self.assertEqual(result.stderr.count("FAIL: "), 1, result.stderr)

    def test_api_web_and_scorer_are_checked_not_only_the_engine(self) -> None:
        root = self.tree(
            **{"api/pyproject.toml": "0.9.0", "web/package.json": "0.9.0"},
            **{"scorer/pyproject.toml": "0.9.0"},
        )
        result = run("v1.2.3", root)
        self.assertEqual(result.returncode, 1)
        for name in ("api/pyproject.toml", "web/package.json", "scorer/pyproject.toml"):
            self.assertIn(name, result.stderr)

    def test_a_tag_naming_another_version_fails(self) -> None:
        result = run("v1.2.4", self.tree())
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("FAIL: "), len(TREE), result.stderr)

    def test_a_tag_without_the_v_fails(self) -> None:
        for tag in ("1.2.3", "v"):
            with self.subTest(tag):
                result = run(tag, self.tree())
                self.assertEqual(result.returncode, 1)
                self.assertIn("is not v<version>", result.stderr)

    def test_a_missing_package_file_or_version_fails(self) -> None:
        root = self.tree()
        (root / "web/package.json").unlink()
        (root / "api/pyproject.toml").write_text('[project]\nname = "coglossa-api"\n')
        result = run("v1.2.3", root)
        self.assertEqual(result.returncode, 1)
        self.assertIn("web/package.json is missing", result.stderr)
        self.assertIn("api/pyproject.toml names no version", result.stderr)

    def test_in_actions_mismatches_are_error_annotations(self) -> None:
        root = self.tree(**{"web/package.json": "1.0.0"})
        env = {**os.environ, "GITHUB_ACTIONS": "true"}
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "v1.2.3", "--root", str(root)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("::error::tag v1.2.3 does not match web/package.json", result.stderr)

    def test_this_repository_agrees_with_itself(self) -> None:
        # Every package names the engine's version, so tagging it would pass the gate.
        text = (REPO / "engine/pyproject.toml").read_text()
        version = re.search(r'^version = "([^"]+)"$', text, re.M)[1]
        result = run(f"v{version}")
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
