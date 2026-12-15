"""The LLM layer does not depend on the report schema (CGL-222)."""

import ast
from pathlib import Path

import coglossa.llm
from coglossa.schema import LLMCallRecord, Usage


def _imported_modules() -> set[str]:
    modules: set[str] = set()
    for source in Path(coglossa.llm.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
                if node.module == "coglossa.schema":
                    modules.update(f"coglossa.schema.{a.name}" for a in node.names)
            elif isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
    return modules


def test_llm_package_does_not_import_the_report_schema():
    modules = _imported_modules()
    assert "coglossa.schema.report" not in modules
    assert "coglossa.schema.common" in modules


def test_call_record_and_usage_live_in_common_and_report_still_exports_them():
    from coglossa.schema import report

    assert LLMCallRecord.__module__ == "coglossa.schema.common"
    assert Usage.__module__ == "coglossa.schema.common"
    assert report.LLMCallRecord is LLMCallRecord
    assert report.Usage is Usage
