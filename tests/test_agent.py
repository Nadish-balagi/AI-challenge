import json
from pathlib import Path
import sqlite3
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import agent, tools, operations
from test_tools import executor, response, call


def run(executor, tmp_path, client, **kwargs):
    with patch.object(agent.boto3, "client", return_value=client):
        backend = operations.MeridianExecutor("model", executor.data_dir, tmp_path / "calls.jsonl", outbox=tmp_path / "outbox")
        backend.tool_definitions = lambda: [{k: v for k, v in row.items() if k != "strict"} for row in tools.tool_definitions(backend.definitions)]
        return agent.run_loop("test task", "model", output_dir=tmp_path / "runs", executor=backend, **kwargs)


def test_dependent_loop_reads_results_and_saves_draft(executor, tmp_path):
    with sqlite3.connect(executor.data_dir / "orders.db") as connection:
        connection.execute("UPDATE orders SET required_date='2026-11-01'")
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("list_orders", {"customer": "Example", "as_of": "2026-12-02"}, "list")], "tool_use"),
        response([call("get_order", {"order_id": "MS-10422"}, "order"), call("search_policies", {"query": "delay policy"}, "policy")], "tool_use"),
        response([call("check_stock", {"sku": "MS-VAL-0200"}, "stock")], "tool_use"),
        response([call("draft_email", {"to": "Example", "subject": "MS-10422 apology", "body": "Address needed before sending. Stock snapshot 7; requested 2. Contact Operations [policy#1]."}, "draft")], "tool_use"),
        response([{"type": "text", "text": "Draft saved locally. It was not sent."}]),
    ]
    with patch.object(operations.MeridianExecutor, "search_policies", return_value={"chunks": [{"id": "policy#1", "text": "Contact Operations"}]}):
        trace = run(executor, tmp_path, client, as_of="2026-12-02")
    assert trace["stop_reason"] == "finished"
    assert len(trace["steps"]) == 5
    drafts = list((tmp_path / "outbox").rglob("*.json"))
    assert len(drafts) == 1
    assert json.loads(drafts[0].read_text())["sent"] is False
    third = json.loads(client.invoke_model.call_args_list[2].kwargs["body"])
    assert third["messages"][-1]["content"][0]["tool_use_id"] == "order"
    assert "trace.txt" in list((tmp_path / "runs").rglob("trace.txt"))[0].name


def test_repeat_detector_ignores_call_id(executor, tmp_path):
    client = MagicMock()
    client.invoke_model.side_effect = [response([call("calculate", {"expression": "2+2"}, key)], "tool_use") for key in ("first", "second")]
    trace = run(executor, tmp_path, client)
    assert trace["stop_reason"] == "repeated_call"
    assert len(trace["completed_tools"]) == 1


def test_step_limit_reports_completed_work(executor, tmp_path):
    client = MagicMock()
    client.invoke_model.return_value = response([call("calculate", {"expression": "2+2"})], "tool_use")
    trace = run(executor, tmp_path, client, max_steps=1)
    assert trace["stop_reason"] == "max_steps"
    assert "Completed 1 tool calls" in trace["answer"]
    assert client.invoke_model.call_count == 1


def test_tiny_token_budget_stops_before_model_call(executor, tmp_path):
    client = MagicMock()
    trace = run(executor, tmp_path, client, max_tokens=1)
    assert trace["stop_reason"] == "token_budget"
    client.invoke_model.assert_not_called()


def test_actual_response_usage_counts_towards_token_budget(executor, tmp_path):
    client = MagicMock()
    payload = response([call("calculate", {"expression": "2+2"})], "tool_use")
    content = json.loads(payload["body"].getvalue())
    content["usage"] = {"input_tokens": 200000, "output_tokens": 1}
    import io
    client.invoke_model.return_value = {"body": io.BytesIO(json.dumps(content).encode())}
    trace = run(executor, tmp_path, client)
    assert trace["stop_reason"] == "token_budget"
    assert trace["tokens_used"] == 200001
    assert not trace["completed_tools"]


def test_cost_budget_and_missing_price_configuration(executor, tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_INPUT_PRICE_PER_MILLION", raising=False)
    monkeypatch.delenv("ANTHROPIC_OUTPUT_PRICE_PER_MILLION", raising=False)
    with pytest.raises(ValueError, match="needs both"):
        agent.Budget(10000, 30, max_cost=1)
    monkeypatch.setenv("ANTHROPIC_INPUT_PRICE_PER_MILLION", "1000000")
    monkeypatch.setenv("ANTHROPIC_OUTPUT_PRICE_PER_MILLION", "1000000")
    budget = agent.Budget(10000, 30, max_cost=2)
    budget.charge({"input_tokens": 1, "output_tokens": 2})
    with pytest.raises(agent.Stop, match="cost_budget"):
        budget.guard()


def test_wall_clock_timeout_returns_control():
    started = time.monotonic()
    with pytest.raises(agent.Stop, match="timeout"):
        agent.bounded_call(lambda: time.sleep(1), .01)
    assert time.monotonic() - started < .8


def test_timeout_starts_no_followup_calls(executor, tmp_path):
    with patch.object(agent, "bounded_call", side_effect=agent.Stop("timeout")):
        trace = run(executor, tmp_path, MagicMock())
    assert trace["stop_reason"] == "timeout"
    assert not trace["completed_tools"]
    assert trace["unconfirmed_model_usage"] is True
    assert "unconfirmed" in trace["answer"]


def test_draft_validation_and_expired_deadline(executor, tmp_path):
    tool = operations.MeridianExecutor("model", executor.data_dir, tmp_path / "calls.jsonl", outbox=tmp_path / "outbox")
    result = tool.execute(call("draft_email", {"to": "Example\nBcc: other", "subject": "subject", "body": "body"}))
    assert result["error"]["code"] == "INVALID_ARGUMENTS"
    tool.deadline = 0
    result = tool.execute(call("draft_email", {"to": "Example", "subject": "subject", "body": "body"}))
    assert result["error"]["code"] == "TIMEOUT"
    assert not list((tmp_path / "outbox").rglob("*.json"))


def test_list_orders_filters_and_paginates(executor, tmp_path):
    with sqlite3.connect(executor.data_dir / "orders.db") as connection:
        connection.execute("UPDATE orders SET required_date='2026-11-01'")
        connection.execute("INSERT INTO orders VALUES ('MS-10423','Example','Pending','2026-11-01','2026-11-25',NULL,NULL,1,'USD')")
        connection.execute("INSERT INTO orders VALUES ('MS-10424','Example','Cancelled','2026-11-01','2026-11-01',NULL,NULL,1,'USD')")
    tool = operations.MeridianExecutor("model", executor.data_dir, tmp_path / "calls.jsonl")
    first = tool.list_orders("example", "2026-12-02", limit=1)
    assert first["total_matches"] == 2 and first["next_offset"] == 1
    assert first["orders"][0]["delay_days"] == 31
    second = tool.list_orders("Example", "2026-12-02", offset=1, limit=1)
    assert second["next_offset"] is None
    assert not tool.list_orders("Example' OR 1=1 --", "2026-12-02")["orders"]


def test_challenge6_still_has_five_tools_and_no_draft():
    assert len(tools.tool_definitions()) == 5
    assert "draft_email" not in tools.ToolExecutor.definitions
    assert len(operations.MeridianExecutor.definitions) == 7


def test_standard_tool_mode_still_validates_arguments_before_writing(executor, tmp_path):
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("draft_email", {"to": "Example\nBcc: other", "subject": "test", "body": "body"})], "tool_use"),
        response([{"type": "text", "text": "The draft arguments were rejected; no draft was saved."}]),
    ]
    trace = run(executor, tmp_path, client)
    sent = json.loads(client.invoke_model.call_args_list[0].kwargs["body"])
    assert len(sent["tools"]) == 7
    assert all("strict" not in definition and "input_schema" in definition for definition in sent["tools"])
    assert trace["completed_tools"][0]["result"]["error"]["code"] == "INVALID_ARGUMENTS"
    assert not list((tmp_path / "outbox").rglob("*.json"))
    assert all(definition["strict"] for definition in tools.tool_definitions())


def test_external_integrations_deliberately_remain_unsupported(executor, tmp_path):
    tool = operations.MeridianExecutor("model", executor.data_dir, tmp_path / "calls.jsonl")
    assert not {"github", "slack", "carrier", "ide"}.intersection(tool.definitions)
    result = tool.execute(call("github_create_issue", {"title": "test"}))
    assert result["error"]["code"] == "UNKNOWN_TOOL"
