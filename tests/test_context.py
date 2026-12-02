import io
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import agent, context, context_eval


class Remote:
    extra_usage = []

    def tool_definitions(self):
        return [{"name": "filesystem__read_text_file", "description": "Read a file by path",
                 "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}] + [
            {"name": f"other__tool_{i}", "description": "Unrelated capability",
             "input_schema": {"type": "object", "properties": {}}} for i in range(79)]

    def execute(self, call):
        return {"ok": True, "data": {"text": "DATA " * 1000, "record_id": call["input"]["path"]}}


@pytest.fixture
def engine(tmp_path):
    folder = tmp_path / "run"
    folder.mkdir()
    return context.ContextEngine(Remote(), folder, "Keep ID-102 and BLUE-CRATES-ONLY", "Test Customer",
                                 "2026-12-02", threshold=600, memory_path=tmp_path / "memory.db")


def call(name, **args):
    return {"id": "call-" + name, "name": name, "input": args}


def test_on_demand_definitions_and_large_result_pages(engine):
    assert len(engine.tool_definitions()) == len(context.LOCAL)
    unloaded = engine.execute(call("filesystem__read_text_file", path="file-1"))
    assert not unloaded["ok"]
    engine.execute(call("search_tools", query="filesystem__read_text_file", limit=1))
    assert len(engine.tool_definitions()) == len(context.LOCAL) + 1
    result = engine.execute(call("filesystem__read_text_file", path="file-1"))
    assert result["data"]["truncated"] and len(context.dump(result)) <= engine.result_limit
    handle, chunks, offset = result["data"]["handle"], [], 0
    while offset is not None:
        page = engine.execute(call("read_result", handle=handle, offset=offset, limit=256))["data"]
        assert len(context.dump(page)) < engine.result_limit
        chunks.append(page["text"])
        offset = page["next_offset"]
    restored = json.loads("".join(chunks))
    assert restored["data"]["text"] == "DATA " * 1000
    assert not engine.execute(call("read_result", handle="../../.env"))["ok"]


def test_customer_memory_survives_new_instances_and_is_isolated(tmp_path):
    path = tmp_path / "memory.sqlite3"
    yesterday = context.CustomerMemory(path, "Customer A", "run-yesterday", "2026-12-02")
    saved = yesterday.execute("memory_write", key="preferred_courier", value="DHL", source="User statement")
    assert saved["version"] == 1
    today = context.CustomerMemory(path, " customer a ", "run-today", "2026-12-03")
    assert today.execute("memory_read", query="courier")["facts"][0]["value"] == "DHL"
    updated = today.execute("memory_update", key="preferred_courier", value="Blue Dart", source="User correction")
    assert updated["version"] == 2 and updated["created_at"] == saved["created_at"]
    assert context.CustomerMemory(path, "Customer B", "run-b", "2026-12-03").execute("memory_read")["facts"] == []
    with pytest.raises(ValueError, match="Select a customer"):
        context.CustomerMemory(path, None, "run", "2026-12-03").execute("memory_read")
    with pytest.raises(ValueError, match="exists"):
        today.execute("memory_write", key="preferred_courier", value="Other", source="duplicate")


def history():
    rows = [{"role": "user", "content": "original goal"}]
    for i in range(5):
        rows.extend([{"role": "assistant", "content": [{"type": "tool_use", "id": str(i), "name": "x", "input": {}}]},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(i), "content": "x" * 1200}]}])
    return rows


def test_compaction_pins_goal_keeps_pairs_carries_state_and_rereads_notes(engine):
    engine.execute(call("scratchpad", action="append", text="Decision: keep order ID-102; open: courier check"))
    seen = []
    def summarize(request):
        assert request["output_config"]["format"]["type"] == "json_schema"
        seen.append(json.loads(request["messages"][0]["content"]))
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps({
            "decisions": ["Keep order ID-102"], "open_items": ["Courier check"], "ids": ["ID-102"]})}]}
    original = history()
    result = engine.compact(original, summarize)
    assert "BLUE-CRATES-ONLY" in result[0]["content"]
    assert "Courier check" in result[0]["content"]
    assert "scratchpad_reread" in result[0]["content"]
    assert result[1:] in [original[-4:], original[-2:]]
    assert engine.compactions[0]["archive_handle"] in engine.artifacts
    second = [result[0]] + history()[1:]
    engine.compact(second, summarize)
    assert seen[1]["previous_working_state"]["ids"] == ["ID-102"]


def test_bad_summary_stops_instead_of_silently_losing_history(engine):
    with pytest.raises((ValueError, json.JSONDecodeError)):
        engine.compact(history(), lambda request: {"stop_reason": "end_turn", "content": [{"type": "text", "text": "not JSON"}]})
    assert any(row["label"] == "history_before_compaction" for row in engine.artifacts.values())


def test_compaction_repairs_once_and_keeps_execution_counts(engine):
    engine.execute(call("search_tools", query="filesystem__read_text_file", limit=1))
    engine.execute(call("filesystem__read_text_file", path="order-ID-102"))
    requests = []
    def summarize(request):
        requests.append(json.loads(json.dumps(request)))
        text = '{"decisions":[],"open_items":[],"ids":[]} trailing junk' if len(requests) == 1 else json.dumps({
            "decisions": ["Continue task"], "open_items": [], "ids": ["ID-102"]})
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}
    result = engine.compact(history(), summarize)
    assert len(requests) == 2 and len(requests[1]["messages"]) == 3
    pinned = json.loads(result[0]["content"])
    assert pinned["execution_ledger"]["successful_calls_by_tool"]["filesystem__read_text_file"] == 1
    assert engine.compact_at >= engine.compactions[-1]["after_estimate"] + 600


def test_cache_usage_cost_and_missing_rates_are_explicit(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_INPUT_PRICE_PER_MILLION", "2")
    monkeypatch.setenv("ANTHROPIC_OUTPUT_PRICE_PER_MILLION", "10")
    monkeypatch.setenv("ANTHROPIC_CACHE_WRITE_PRICE_PER_MILLION", "2.5")
    monkeypatch.setenv("ANTHROPIC_CACHE_READ_PRICE_PER_MILLION", "0.2")
    budget = agent.Budget(100000, 30)
    budget.charge({"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 2000})
    assert budget.tokens == 3120 and str(budget.cost) == "0.0033"
    monkeypatch.delenv("ANTHROPIC_CACHE_READ_PRICE_PER_MILLION")
    missing = agent.Budget(100000, 30)
    missing.charge({"cache_read_input_tokens": 2000})
    assert not missing.cost_complete


def test_meter_separates_payloads_and_prefix_cache_is_stable():
    request = context.cached_request("stable system", history(), context.LOCAL, True)
    counted = context.meter(request)
    assert counted["tool_results"] > 1000 and counted["history"] < counted["tool_results"]
    assert request["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert context.cached_request("stable system", [], context.LOCAL, True)["system"] == request["system"]


def test_sixty_step_managed_loop_with_mocked_model(tmp_path, monkeypatch):
    """Controller integration test, not a claim about live model recall or prices."""
    main_requests = []
    class Model:
        def invoke_model(self, **kwargs):
            request = json.loads(kwargs["body"])
            if isinstance(request["system"], str) and request["system"].startswith("Summarize"):
                content = [{"type": "text", "text": json.dumps({"decisions": ["Keep marker"], "open_items": ["Continue reads"], "ids": ["ID-102"]})}]
                reason = "end_turn"
            else:
                main_requests.append(request)
                assert "BLUE-CRATES-ONLY" in json.dumps(request["messages"][0])
                n = len(main_requests)
                if n == 1:
                    name, args = "search_tools", {"query": "filesystem__read_text_file", "limit": 1}
                elif n <= 60:
                    name, args = "filesystem__read_text_file", {"path": f"file-{n}"}
                else:
                    name, args = None, None
                content = ([{"type": "tool_use", "id": f"id-{n}", "name": name, "input": args}] if name else
                           [{"type": "text", "text": "Finished BLUE-CRATES-ONLY"}])
                reason = "tool_use" if name else "end_turn"
            payload = {"content": content, "stop_reason": reason, "usage": {"input_tokens": 100, "output_tokens": 10}}
            return {"body": io.BytesIO(json.dumps(payload).encode())}
    with patch.object(agent.boto3, "client", return_value=Model()):
        trace = agent.run_loop("Keep ID-102 and BLUE-CRATES-ONLY", "mock-model", max_steps=65,
            max_tokens=2000000, output_dir=tmp_path / "runs", executor=Remote(), context_mode="managed",
            customer="Test", context_threshold=1400, memory_path=tmp_path / "memory.sqlite3", cache=True)
    assert trace["stop_reason"] == "finished"
    assert len(trace["steps"]) == 61 and len(trace["completed_tools"]) == 60
    assert trace["context_compactions"] and trace["compactions"]
    assert trace["compactions"][0]["usage"]["input_tokens"] == 100
    assert max(row["history_characters"] for row in trace["steps"]) < 13000
    assert trace["tokens_used"] == (61 + len(trace["compactions"])) * 110
    assert all(len(r["tools"]) == len(context.LOCAL) + 1 for r in main_requests[1:])
    prefix = main_requests[1]["system"]
    assert all(request["system"] == prefix for request in main_requests[1:])


def test_comparison_rejects_incomplete_or_wrong_workloads():
    task = {"expected_operations": [{"path": "file"}], "marker": "BLUE-CRATES-ONLY"}
    trace = {"steps": [], "completed_tools": [], "stop_reason": "finished", "answer": "BLUE-CRATES-ONLY"}
    row = context_eval.metrics(trace, task)
    assert row["instruction_retained"] and not row["sixty_step_task_passed"]
    assert row["roughly_flat"] is None


@pytest.mark.parametrize("last_step", [30, 45, 49])
def test_report_with_first_window_but_no_complete_step50_window(last_step):
    task = {"expected_operations": [], "marker": "BLUE-CRATES-ONLY"}
    trace = {"steps": [{"step": i, "response": {"usage": {"input_tokens": 1000}}}
                       for i in range(1, last_step + 1)],
             "completed_tools": [], "stop_reason": "error", "error": "summary failed", "answer": "Stopped"}
    row = context_eval.metrics(trace, task)
    assert row["mean_input_steps21_30"] == 1000
    assert row["mean_input_steps41_50"] is None
    assert row["late_input_ratio"] is None and row["roughly_flat"] is None
    assert row["stop_reason"] == "error" and not row["sixty_step_task_passed"]


def test_saved_comparison_checks_same_workload_and_reports_cost(tmp_path, monkeypatch):
    task = {"question": "same task", "expected_operations": [{"path": f"file-{i}"} for i in range(59)],
            "marker": "BLUE-CRATES-ONLY"}
    task_path = tmp_path / "task.json"
    task_path.write_text(json.dumps(task))
    paths = []
    for mode, price in [("baseline", "1"), ("managed", "0.5")]:
        trace = {"question": "same task", "model": "mock", "context_mode": mode,
                 "stop_reason": "finished", "answer": "BLUE-CRATES-ONLY", "tokens_used": 60000,
                 "estimated_cost_usd": price, "prices_per_million": {"input": "2", "output": "10"},
                 "steps": [{"step": i, "response": {"usage": {"input_tokens": 1000}}} for i in range(1, 61)],
                 "completed_tools": [{"tool": "filesystem__read_text_file", "arguments": row, "result": {"ok": True}}
                                     for row in task["expected_operations"]]}
        path = tmp_path / (mode + ".json")
        path.write_text(json.dumps(trace));paths.append(path)
    monkeypatch.setattr(context_eval, "OUTPUT", tmp_path / "report")
    result = context_eval.report(*paths, task_path)
    assert result["comparable"] and result["managed"]["roughly_flat"]
    assert result["cost_reduction_percent"] == 50
