import json
import re
from pathlib import Path

from coglossa_api.openapi import main, openapi_document

COMMITTED = Path(__file__).resolve().parents[2] / "schema" / "openapi.json"


def test_committed_openapi_matches_the_app():
    """Fails when a route or model changes but `make schema` was not run."""
    expected = json.dumps(openapi_document(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    assert COMMITTED.read_text(encoding="utf-8") == expected, (
        "schema/openapi.json is stale — run `make schema` and commit the result"
    )


def test_every_screen_has_its_routes():
    paths = openapi_document()["paths"]
    for path in (
        "/api/health",
        "/api/projects",
        "/api/projects/{project_id}/runs",
        "/api/runs/{run_id}/events",
        "/api/runs/{run_id}/spans",
        "/api/runs/{run_id}/flags/{flag_id}",
        "/api/runs/{run_id}/exports/{kind}",
        "/api/projects/{project_id}/guide",
        "/api/system/doctor",
    ):
        assert path in paths, path


def test_main_writes_the_document(tmp_path):
    out = tmp_path / "openapi.json"
    assert main([str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["info"]["title"] == "Coglossa"


README = Path(__file__).resolve().parents[2] / "README.md"


def test_readme_paragraphs_are_not_ticket_headings():
    """Keep release notes out of the README, but allow inline ticket references."""
    heading = re.compile(r"^(?:#+ +)?(?:CGL-\d+\b|[^\n]*\([^()\n]*CGL-\d+\):)")
    paragraphs = README.read_text(encoding="utf-8").split("\n\n")
    offenders = [p.splitlines()[0] for p in paragraphs if heading.match(p)]
    assert not offenders, f"Move ticket headings to the changelog: {offenders}"


def _readme_route_table() -> str:
    lines = README.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Area | Routes"))
    table = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        table.append(line)
    return "\n".join(table)


def _mentioned(word: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(word)}(?![\w-])", text) is not None


def test_readme_route_table_lists_every_openapi_path():
    """Fails when a route in schema/openapi.json is missing from the README's route table.

    The table abbreviates (`…/edit`, `exports/{html,docx}`), so each path is checked by its last
    fixed segment, and every export kind by name.
    """
    document = json.loads(COMMITTED.read_text(encoding="utf-8"))
    table = _readme_route_table()
    missing = []
    for path in document["paths"]:
        fixed = [s for s in path.split("/") if s and not s.startswith("{")]
        if len(fixed) == 1 and fixed[0] == "api":
            continue
        segment = fixed[-1].removesuffix(".csv")
        if segment.startswith("{"):
            continue
        if segment == "download":
            continue  # `guide/download/{kind}`: each kind is checked below
        if not _mentioned(segment, table):
            missing.append(path)
    kinds = document["components"]["schemas"]["ExportKind"]["enum"]
    missing += [f"exports/{kind}" for kind in kinds if not _mentioned(kind, table)]
    assert not missing, f"README.md's route table is missing: {missing}"
