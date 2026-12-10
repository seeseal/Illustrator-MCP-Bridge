"""The catalog and its front door (search / schema / invoke), against the fake host."""
import json
import shutil
import subprocess

import jsonschema
import pytest

from illustrator_mcp import catalog
from illustrator_mcp.results import ExecutionStatus

from conftest import data_of


def test_catalog_is_large_and_well_formed():
    entries = catalog.load()
    assert len(entries) >= 120
    for entry in entries.values():
        jsonschema.Draft202012Validator.check_schema(entry.schema)
        for key in entry.required:
            assert key in entry.properties, (entry.name, key)
        if entry.test is not None:
            assert catalog.validate(entry, entry.test) is None, entry.name
        for step, args in entry.setup:
            assert catalog.get(step) is not None, (entry.name, step)
            assert catalog.validate(catalog.get(step), args) is None, (entry.name, step)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_every_built_script_parses(tmp_path):
    # ExtendScript is ES3; node accepts it, so a syntax slip in any body fails here.
    for entry in catalog.load().values():
        source = catalog.build_script(entry, entry.test or {})
        f = tmp_path / f"{entry.name}.js"
        f.write_text(source, encoding="utf-8")
        result = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert result.returncode == 0, (entry.name, result.stderr[-400:])


def test_search_ranks_by_words():
    assert catalog.search("export png")[0].name == "export_png"
    assert "round_corners" in [e.name for e in catalog.search("round corners")]
    assert all(e.category == "text" for e in catalog.search("", category="text", limit=50))


def test_lifecycle_tools_report_ok():
    # The lifecycle wrapper moves the document pin only for a result with ok: true.
    assert "{ok: true, data: (function (args)" in catalog.build_script(catalog.get("create_document"), {})
    assert "{ok: true, data:" not in catalog.build_script(catalog.get("create_text"), {"contents": "x", "x": 0, "y": 0})


def test_search_tool_without_host(fake_ai):
    outcome = fake_ai.call("illustrator_search_tools", {"query": "drop shadow"})
    assert outcome.result.execution == ExecutionStatus.SUCCEEDED
    assert data_of(outcome)["matches"][0]["name"] == "drop_shadow"
    assert fake_ai.gateway.calls == []


def test_search_with_empty_query_lists_categories(fake_ai):
    data = data_of(fake_ai.call("illustrator_search_tools", {}))
    assert data["total"] >= 120 and "text" in data["categories"]


def test_schema_tool(fake_ai):
    data = data_of(fake_ai.call("illustrator_get_tool_schema", {"name": "create_text"}))
    assert data["inputSchema"]["properties"]["contents"]
    assert data["example"]["name"] == "create_text"


def test_schema_tool_suggests_names(fake_ai):
    outcome = fake_ai.call("illustrator_get_tool_schema", {"name": "create_rect"})
    assert outcome.result.execution == ExecutionStatus.FAILED


def test_invoke_refuses_bad_arguments_before_the_host(fake_ai):
    outcome = fake_ai.call("illustrator_invoke_tool", {"name": "create_rectangle", "arguments": {"x": "left"}})
    assert outcome.result.execution == ExecutionStatus.FAILED
    assert "Invalid arguments" in outcome.result.error.message
    assert all(not s.rstrip().endswith("));") or "CAT" not in s for s in fake_ai.scripts())


def test_invoke_unknown_name(fake_ai):
    outcome = fake_ai.call("illustrator_invoke_tool", {"name": "no_such_op"})
    assert outcome.result.execution == ExecutionStatus.FAILED
    assert "illustrator_search_tools" in outcome.result.error.message


def test_invoke_runs_the_catalog_body(fake_ai):
    fake_ai.answering("CAT.paint", json.dumps({"name": "card", "type": "PathItem"}))
    outcome = fake_ai.call("illustrator_invoke_tool", {"name": "create_rectangle", "arguments": {
        "x": 10, "y": 10, "width": 50, "height": 20, "name": "card"}})
    assert outcome.result.execution == ExecutionStatus.SUCCEEDED, outcome.result.error
    sent = [s for s in fake_ai.scripts() if "CAT.paint" in s][-1]
    assert "width" in sent and "CAT.fail" in sent


def test_panel_heartbeat_states(tmp_path, monkeypatch):
    from illustrator_mcp.tools import catalog_tools
    monkeypatch.setenv("ILLUSTRATOR_MCP_TOKEN_DIR", str(tmp_path))
    assert catalog_tools.panel_heartbeat()["state"] == "absent"
    record = {"writtenAtMs": 1_000_000, "intervalMs": 5000, "status": "retrying", "endpoint": "ws://127.0.0.1:8081"}
    (tmp_path / "panel-heartbeat.json").write_text(json.dumps(record), encoding="utf-8")
    assert catalog_tools.panel_heartbeat(now_ms=1_004_000)["state"] == "fresh"
    assert catalog_tools.panel_heartbeat(now_ms=1_100_000)["state"] == "stale"
    record["status"] = "unloaded"
    (tmp_path / "panel-heartbeat.json").write_text(json.dumps(record), encoding="utf-8")
    assert catalog_tools.panel_heartbeat(now_ms=1_001_000)["state"] == "stale"


def test_verify_without_panel_says_what_to_do(fake_ai, monkeypatch, tmp_path):
    from illustrator_mcp.tools import catalog_tools
    monkeypatch.setenv("ILLUSTRATOR_MCP_TOKEN_DIR", str(tmp_path))
    monkeypatch.setattr(catalog_tools, "_illustrator_running", lambda: True)

    async def blocked():
        return {"ready": False, "blockedAt": "panel", "recovery": []}
    monkeypatch.setattr(catalog_tools, "_status", blocked)
    outcome = fake_ai.call("illustrator_verify_connection", {"launch": False, "wait_seconds": 0})
    data = data_of(outcome)
    assert data["ready"] is False and data["userActionRequired"] is True and data["retry"] is False
    assert "MCP Control" in data["nextStep"]
