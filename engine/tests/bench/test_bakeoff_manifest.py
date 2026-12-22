"""The bake-off suite's manifest (CGL-230) validates against the suite's own schema,
bench/bakeoff/schema/suite-manifest.schema.json.

The engine has no JSON Schema library, so `validate` below covers the keywords that schema uses
and refuses any other, so a keyword it does not know fails here instead of passing unchecked.
"""

import copy
import json
import re
from pathlib import Path

import pytest

from coglossa.bench.bakeoff import load_suite

BAKEOFF = Path(__file__).resolve().parents[3] / "bench" / "bakeoff"
SCHEMA = json.loads((BAKEOFF / "schema" / "suite-manifest.schema.json").read_text("utf-8"))
MANIFEST = json.loads((BAKEOFF / "manifest.json").read_text("utf-8"))
ANNOTATIONS = {"$schema", "$id", "title", "description"}
TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
}


def _is(value, kind: str) -> bool:
    if kind in {"integer", "number"} and isinstance(value, bool):
        return False
    return isinstance(value, TYPES[kind])


def validate(value, schema: dict, where: str = "$") -> list[str]:
    """Every error of `value` against `schema`, for the keywords the manifest schema uses."""
    errors: list[str] = []
    for key, rule in schema.items():
        if key in ANNOTATIONS or key == "properties":
            continue  # applied below, and with additionalProperties
        if key == "type":
            if not _is(value, rule):
                return [f"{where}: not {rule}"]
        elif key == "required":
            errors += [f"{where}: {name} is missing" for name in rule if name not in value]
        elif key == "additionalProperties":
            if rule is False:
                known = schema.get("properties", {})
                errors += [f"{where}: {name} is not allowed" for name in value if name not in known]
        elif key == "enum":
            if value not in rule:
                errors.append(f"{where}: {value!r} is not one of {rule}")
        elif key == "const":
            if value != rule:
                errors.append(f"{where}: must be {rule!r}")
        elif key == "minimum":
            if value < rule:
                errors.append(f"{where}: below {rule}")
        elif key == "maximum":
            if value > rule:
                errors.append(f"{where}: above {rule}")
        elif key == "minLength":
            if len(value) < rule:
                errors.append(f"{where}: shorter than {rule}")
        elif key == "minItems":
            if len(value) < rule:
                errors.append(f"{where}: fewer than {rule} items")
        elif key == "pattern":
            if not re.search(rule, value):
                errors.append(f"{where}: does not match {rule}")
        elif key == "items":
            for n, item in enumerate(value):
                errors += validate(item, rule, f"{where}[{n}]")
        else:
            raise AssertionError(f"the schema uses {key!r}, which this validator does not know")
    for name, sub in schema.get("properties", {}).items():
        if isinstance(value, dict) and name in value:
            errors += validate(value[name], sub, f"{where}.{name}")
    return errors


def test_the_manifest_validates_against_its_schema():
    assert validate(MANIFEST, SCHEMA) == []


def test_the_schema_stands_on_its_own():
    """It describes this repository's suite, for a reader who has only this repository."""
    assert SCHEMA["$id"].startswith("https://github.com/Bonham-Technologies/coglossa/")
    assert set(SCHEMA["required"]) == set(SCHEMA["properties"]) == set(MANIFEST)
    root = BAKEOFF.parents[1]
    texts = [p for p in BAKEOFF.rglob("*") if p.is_file()] + [root / "docs" / "model-bakeoff.md"]
    for path in texts:
        assert not re.search(r"bonham-ops|BORG-\d", path.read_text("utf-8")), path


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda m: m["settings"]["provider_routing"].update(allow_fallbacks=True), "must be False"),
        (lambda m: m.pop("add_model_command"), "add_model_command is missing"),
        (lambda m: m.update(unit="1,000 words"), "must be '1,000 words translated'"),
        (lambda m: m["settings"].update(reasoning_effort="lots"), "is not one of"),
        (lambda m: m["settings"].update(temperature=3), "above 2"),
        (lambda m: m["dataset"].update(redistributable=False), "must be True"),
        (lambda m: m.update(add_model_command="run --model x"), "does not match"),
        (lambda m: m.update(suite_version=0), "below 1"),
        (lambda m: m.update(suite_version=True), "not integer"),
        (lambda m: m.update(extra="x"), "extra is not allowed"),
        (lambda m: m.update(metrics=[]), "fewer than 1 items"),
        (lambda m: m["metrics"][0].update(name=""), "shorter than 1"),
        (lambda m: m.update(grader={"kind": "metric"}), "note is missing"),
        (lambda m: m["grader"].update(kind="blind-model"), "must be 'metric'"),
    ],
)
def test_the_validator_refuses_a_bad_manifest(change, error):
    bad = copy.deepcopy(MANIFEST)
    change(bad)
    assert any(error in e for e in validate(bad, SCHEMA)), validate(bad, SCHEMA)


def test_the_validator_refuses_a_keyword_it_does_not_know():
    with pytest.raises(AssertionError, match="maxLength"):
        validate("x", {"maxLength": 3})


def test_the_suite_reads_its_shared_fields_from_the_manifest():
    suite = load_suite(BAKEOFF / "suite.yaml")
    assert (suite.name, suite.version) == ("coglossa-translation", 1)
    assert suite.manifest == MANIFEST
    assert suite.settings["reasoning_effort"] == "low"
    floor = MANIFEST["quality_floor"]
    assert floor["metric"] in {m["name"] for m in MANIFEST["metrics"]}
    chrf = next(m for m in MANIFEST["metrics"] if m["name"] == floor["metric"])
    assert chrf["higher_is_better"]  # the ledger's score is the floor metric, 0 to 100
    assert MANIFEST["dataset"]["items"] == sum(
        g.lines for g in suite.groups if not g.document
    ) + sum(1 for g in suite.groups if g.document)


def test_the_manifest_states_the_scoring_rules():
    text = next(m["description"] for m in MANIFEST["metrics"] if m["name"] == "chrF")
    for rule in ("incomplete", "counts 0", "coverage", "left out of every ranking", "ranked apart"):
        assert rule in text, rule


def test_the_commands_run_from_the_repository_root():
    for key in ("run_command", "add_model_command"):
        assert "coglossa bench bakeoff bench/bakeoff/suite.yaml" in MANIFEST[key]
    assert MANIFEST["add_model_command"].endswith("--model {model}")
