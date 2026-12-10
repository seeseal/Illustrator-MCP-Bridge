"""Tool calls end to end through the SDK, with a fake host instead of Illustrator."""
from illustrator_mcp.host.fake import host_thrown
from illustrator_mcp.results import ExecutionStatus
from illustrator_mcp.tools import EXPECTED_TOOL_NAMES

from conftest import data_of


def test_every_expected_tool_is_registered(fake_ai):
    assert set(fake_ai.client.operations()) >= EXPECTED_TOOL_NAMES


def test_connection_status_answers_without_probe(fake_ai):
    outcome = fake_ai.call("illustrator_connection_status", {"probe": False})
    assert outcome.result.execution == ExecutionStatus.SUCCEEDED
    data = data_of(outcome)
    assert data["layers"]["server"]["status"] == "ok"
    assert data["layers"]["illustrator"]["status"] == "not_probed"
    # Without a probe nothing is sent to the host.
    assert fake_ai.gateway.calls == []


def test_execute_script_returns_host_value(fake_ai):
    fake_ai.answering("app.documents.length;", {"count": 2})
    outcome = fake_ai.call("illustrator_execute_script",
                           {"script": "app.documents.length;", "read_only": True})
    assert outcome.result.execution == ExecutionStatus.SUCCEEDED, outcome.result.error
    assert "app.documents.length;" in fake_ai.scripts()[-1]


def test_execute_script_reports_a_thrown_error(fake_ai):
    fake_ai.answering("throw new Error", lambda call: host_thrown("boom", line=1))
    outcome = fake_ai.call("illustrator_execute_script",
                           {"script": "throw new Error('boom');", "read_only": True})
    assert outcome.result.execution == ExecutionStatus.FAILED
    assert "boom" in outcome.result.error.message


def test_unknown_tool_is_refused(fake_ai):
    try:
        outcome = fake_ai.call("illustrator_no_such_tool", {})
    except Exception as exc:  # the dispatcher may raise instead of returning
        assert "illustrator_no_such_tool" in str(exc)
    else:
        assert outcome.result.execution == ExecutionStatus.FAILED
