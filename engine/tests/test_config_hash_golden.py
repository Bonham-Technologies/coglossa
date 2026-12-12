"""Every existing config keeps its hash and snapshot byte for byte (CGL-196).

The digests below were recorded on main before `routes` existed: a run or bench result made
with one of these configs must not read as made with other settings, and its stored snapshot
must stay what it was. A new setting is left out of dumps while unset, so these never move.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from coglossa.config import CoglossaConfig, config_hash, load_config
from tests.conftest import BASE_CONFIG

REPO = Path(__file__).resolve().parents[2]

# path relative to the repository -> (config hash, sha256 of the snapshot JSON)
REPO_CONFIGS: dict[str, tuple[str, str]] = {
    "bench/m6-calibration/coglossa.gemma-pipeline.yaml": (
        "f1b863cded9e2f61",
        "7c9fcd78b96d5d0391de01021dd98430dbcb5316db96089ff26150cafce1638a",
    ),
    "bench/m6-calibration/coglossa.gemma-scoring.yaml": (
        "b391e6b046907b11",
        "d43596cc61b44f0ed943a32a3156382b514dbf7e8b7532b8fee1d11225a82dd2",
    ),
    "bench/m6-calibration/coglossa.qwen-pipeline.yaml": (
        "b77dd908c9ffb2a8",
        "85b63a5226a85cbe7efc37c6fef79f7c57519ccaa5b01ea44b27c2257f6bb59d",
    ),
    "bench/m6-calibration/coglossa.qwen-scoring.yaml": (
        "18b2531f76ef9984",
        "a5ad7fbe5f54c335415509f1bb7b1a9e7cf0af4c3ce82e662ac494aa02db785c",
    ),
    "bench/m6-calibration/coglossa.qwen-tuned.yaml": (
        "1fe0ae2c23c22a22",
        "61f53f389048578558ca479f586a7afcce2c2f92516bdb7396bb710c56f729ee",
    ),
    "deploy/config/coglossa.demo.yaml": (
        "232039e09156a499",
        "f382feea99f61fe8de669061570b27c845b261170faa96b8a933da0e76379c54",
    ),
    "deploy/config/coglossa.example.yaml": (
        "414560d63bdd7963",
        "dc4ea898fb36ac3e9d76d7ab42135224a8157d93ff052c56d81714cbe3dbd516",
    ),
    "deploy/hosted/coglossa.hosted.yaml": (
        "80c98d83c811c86d",
        "a066e55eee2365738a9b063c21b23a1c2754389231d4b39d88413be15b8c84ff",
    ),
    "engine/coglossa.example.yaml": (
        "28012c59c18b85a2",
        "a084f260c3d34286ba579f39667bd568f28819828bb38efe43164eb0fce0f5f4",
    ),
}

_MODELS = {
    **BASE_CONFIG["models"],
    "model-c": {"backend": "fake", "context_window": 32768},
    "vision": {"backend": "fake", "context_window": 8192},
}
_FULL_ROLES = {
    **BASE_CONFIG["roles"],
    "judge": {"model": "model-c", "max_output_tokens": 4000},
    "roundtrip": {"model": "model-c"},
}

# configs the tests build, by name -> the config, its hash, the snapshot's sha256
TEST_CONFIGS: dict[str, tuple[dict[str, Any], str, str]] = {
    "base": (
        BASE_CONFIG,
        "dfc0dcacda21530e",
        "a9e24c896ce6b4ace7c3c8d3d19fa0054b55d5fc2f34576aade85876de568265",
    ),
    "judged": (
        {**BASE_CONFIG, "models": _MODELS, "roles": _FULL_ROLES},
        "ac17971eea01747d",
        "858c28e1e23a896deea389e3011a47612b986149a30cf5d4a2b3f790010283ed",
    ),
    "plain-and-extra": (
        {
            **BASE_CONFIG,
            "models": _MODELS,
            "roles": {
                **BASE_CONFIG["roles"],
                "literal_translator": {
                    "model": "model-c",
                    "output": "plain",
                    "prompt": "translategemma",
                    "segments_per_call": 4,
                },
                "extra_translators": [
                    {"name": "third", "prompt": "contextual", "model": "model-a"},
                ],
            },
        },
        "922ecceb97f431c5",
        "1074d5b03b8a1cbb9bef5bd754071cd83ce2ef8eb610201d46a9b826db5f4434",
    ),
    "ocr-refine-memory-subtitles": (
        {
            **BASE_CONFIG,
            "models": _MODELS,
            "roles": {**_FULL_ROLES, "ocr": {"model": "vision"}, "refine": {"model": "model-b"}},
            "profiles": {"refine": {"long-form": True}},
            "memory": {"examples": 3},
            "subtitles": {"max_lines": 3},
            "backends": {"fake": {"base_url": "http://127.0.0.1:9/v1", "stream": False}},
        },
        "2825058324959289",
        "0b755ae2236e31583bc26bcd85e75fa8916fd93d68fbac3029f999afe3af79be",
    ),
}


def _env_names(node: Any) -> set[str]:
    """Every environment variable a config file names, so loading it finds them set."""
    names: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "extra_headers_env" and isinstance(value, dict):
                names.update(v for v in value.values() if isinstance(v, str))
            elif key.endswith("_env") and isinstance(value, str):
                names.add(value)
            else:
                names |= _env_names(value)
    elif isinstance(node, list):
        for item in node:
            names |= _env_names(item)
    return names


_PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _loadable(path: Path, tmp_path: Path) -> Path:
    """The hosted config is a template its deployment fills in: fill it with fixed values."""
    text = path.read_text(encoding="utf-8")
    if not _PLACEHOLDER.search(text):
        return path
    filled = tmp_path / path.name
    filled.write_text(_PLACEHOLDER.sub(r"https://\1.invalid", text), encoding="utf-8")
    return filled


def _snapshot_digest(cfg: CoglossaConfig) -> str:
    # paths a config names are resolved against its file: spell them from the repository root,
    # so the digest is the same in every checkout
    text = json.dumps(cfg.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.replace(str(REPO), "<repo>").encode("utf-8")).hexdigest()


def _repo_config_paths() -> list[str]:
    found = sorted(
        str(p.relative_to(REPO))
        for pattern in ("deploy/**/coglossa*.yaml", "engine/coglossa*.yaml", "bench/**/*.yaml")
        for p in REPO.glob(pattern)
        if "roles" in (yaml.safe_load(p.read_text(encoding="utf-8")) or {})
    )
    return found


def test_every_repo_config_is_listed():
    assert sorted(REPO_CONFIGS) == _repo_config_paths()


@pytest.mark.parametrize("rel", sorted(REPO_CONFIGS))
def test_a_repo_config_keeps_its_hash_and_snapshot(rel, monkeypatch, tmp_path):
    path = _loadable(REPO / rel, tmp_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    # every variable it names, defaults included (e.g. the S3 keys), set
    for name in _env_names(CoglossaConfig.model_validate(raw).model_dump(mode="json")):
        monkeypatch.setenv(name, "set-for-the-test")
    cfg, _ = load_config(path)
    assert (config_hash(cfg), _snapshot_digest(cfg)) == REPO_CONFIGS[rel]


@pytest.mark.parametrize("name", sorted(TEST_CONFIGS))
def test_a_test_config_keeps_its_hash_and_snapshot(name):
    data, expected_hash, expected_snapshot = TEST_CONFIGS[name]
    cfg = CoglossaConfig.model_validate(data)
    assert (config_hash(cfg), _snapshot_digest(cfg)) == (expected_hash, expected_snapshot)
    assert CoglossaConfig.model_validate(cfg.model_dump(mode="json")) == cfg
