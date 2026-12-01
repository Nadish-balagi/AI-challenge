import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import sqlite3
import sys
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import tools


@pytest.fixture
def executor(tmp_path):
    with (tmp_path / "catalog.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=["sku", "name", "category", "unit_price", "stock", "specs"])
        writer.writeheader()
        writer.writerows([
            {"sku": "MS-VAL-0200", "name": "Brass Valve 2 in", "category": "Valves", "unit_price": "10.50", "stock": 7, "specs": '{}'},
            {"sku": "MS-VAL-0201", "name": "Brass Valve 1 in", "category": "Valves", "unit_price": "20.00", "stock": 0, "specs": '{}'},
        ])
    with sqlite3.connect(tmp_path / "orders.db") as connection:
        connection.execute("CREATE TABLE orders (id TEXT, customer TEXT, status TEXT, order_date TEXT, required_date TEXT, shipped_date TEXT, carrier TEXT, total NUMERIC, currency TEXT)")
        connection.execute("CREATE TABLE order_items (id INTEGER, order_id TEXT, sku TEXT, quantity INTEGER, unit_price NUMERIC, line_total NUMERIC)")
        connection.execute("INSERT INTO orders VALUES ('MS-10422','Example','Pending','2026-11-01',NULL,NULL,NULL,21,'USD')")
        connection.execute("INSERT INTO order_items VALUES (1,'MS-10422','MS-VAL-0200',2,10.5,21)")
    return tools.ToolExecutor("model", tmp_path, tmp_path / "calls.jsonl", "test-run")


def call(name, arguments, key="call-1"):
    return {"type": "tool_use", "id": key, "name": name, "input": arguments}


@pytest.mark.parametrize("expression,expected", [
    ("0.1 + 0.2", "0.3"), ("340 * 1875", "637500"),
    ("340 * 1875 * 12 / 100", "76500"), ("340 * 1875 * (1 - 12 / 100)", "561000"),
    ("-(2 + 3) / 2", "-2.5"),
])
def test_decimal_arithmetic(expression, expected):
    assert Decimal(tools.calculate(expression)["result"]) == Decimal(expected)


@pytest.mark.parametrize("expression", [
    "__import__('os').getcwd()", "(1).__class__", "x + 1", "[1][0]", "True + 1",
    "2 ** 1000000", "1 // 2", "12%", "1 / 0", "1e999999", "1e-999999",
])
def test_unsafe_or_invalid_calculations_return_errors(executor, expression):
    result = executor.execute(call("calculate", {"expression": expression}))
    assert result["ok"] is False
    assert result["error"]["code"] == "INVALID_VALUE"


def test_unknown_order_and_bad_arguments_are_logged(executor):
    assert executor.execute(call("get_order", {"order_id": "MS-99999"}))["error"]["code"] == "ORDER_NOT_FOUND"
    assert executor.execute(call("get_order", {"order_id": "MS-10422' OR 1=1"}))["error"]["code"] == "INVALID_ARGUMENTS"
    assert executor.execute(call("delete_order", {}))["error"]["code"] == "UNKNOWN_TOOL"
    assert executor.execute(call("check_stock", {"sku": "MS-VAL-0200", "extra": True}))["error"]["code"] == "INVALID_ARGUMENTS"
    rows = [json.loads(line) for line in executor.log_path.read_text().splitlines()]
    assert len(rows) == 4
    assert all(row["run_id"] == "test-run" and not row["result"]["ok"] for row in rows)


def test_get_order_reads_database_again_after_change(executor):
    first = executor.execute(call("get_order", {"order_id": "MS-10422"}))
    assert first["data"]["order"]["status"] == "Pending"
    assert first["data"]["items"][0]["quantity"] == 2
    with sqlite3.connect(executor.data_dir / "orders.db") as connection:
        connection.execute("UPDATE orders SET status = 'Shipped' WHERE id = 'MS-10422'")
    assert executor.execute(call("get_order", {"order_id": "MS-10422"}))["data"]["order"]["status"] == "Shipped"


def test_stock_and_catalog_filters(executor):
    assert executor.execute(call("check_stock", {"sku": "MS-VAL-0200"}))["data"]["stock"] == 7
    assert executor.execute(call("check_stock", {"sku": "MS-VAL-9999"}))["error"]["code"] == "SKU_NOT_FOUND"
    result = executor.execute(call("search_catalog", {"query": "brass valve", "filters": {"in_stock": True, "max_price": 15}}))
    assert [row["sku"] for row in result["data"]["items"]] == ["MS-VAL-0200"]
    assert executor.execute(call("search_catalog", {"query": "unknown"}))["data"]["total_matches"] == 0


def test_missing_database_is_not_silently_created(executor):
    executor.data_dir = executor.data_dir / "missing"
    result = executor.execute(call("get_order", {"order_id": "MS-10422"}))
    assert not result["ok"]
    assert not (executor.data_dir / "orders.db").exists()


def test_runtime_failure_is_structured_and_next_call_still_works(executor):
    with patch.object(executor, "check_stock", side_effect=RuntimeError("broken data source")):
        result = executor.execute(call("check_stock", {"sku": "MS-VAL-0200"}))
    assert result["error"]["code"] == "TOOL_FAILED"
    assert executor.execute(call("calculate", {"expression": "2+2"}))["data"]["result"] == "4"


def test_policy_tool_restricts_retrieval_to_policies(executor):
    from desk import rag
    with patch.object(rag, "retrieve", return_value={"query": "returns", "chunks": []}) as retrieve, patch.object(rag, "features_for", return_value=["hybrid"]):
        assert executor.execute(call("search_policies", {"query": "returns"}))["ok"]
    assert retrieve.call_args.kwargs["kinds"] == {"policy"}


def response(content, stop="end_turn"):
    return {"body": io.BytesIO(json.dumps({"content": content, "stop_reason": stop, "usage": {}}).encode())}


def test_two_calls_and_error_return_in_same_result_message(executor, tmp_path):
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("get_order", {"order_id": "MS-99999"}, "order"), call("calculate", {"expression": "2+2"}, "math")], "tool_use"),
        response([{"type": "text", "text": "Order not found; calculation is 4."}]),
    ]
    with patch.object(tools.boto3, "client", return_value=client):
        result = tools.run_tools("question", "model", data_dir=executor.data_dir, output_dir=tmp_path / "outputs")
    assert result["ok"] and client.invoke_model.call_count == 2
    final_request = json.loads(client.invoke_model.call_args.kwargs["body"])
    returned = final_request["messages"][-1]["content"]
    assert [row["tool_use_id"] for row in returned] == ["order", "math"]
    assert returned[0]["is_error"] is True and returned[1]["is_error"] is False
    assert final_request["tool_choice"] == {"type": "none"}
    assert len((tmp_path / "outputs/tool_calls.jsonl").read_text().splitlines()) == 2


def test_second_tool_round_is_blocked(executor, tmp_path):
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("get_order", {"order_id": "MS-10422"}, "order")], "tool_use"),
        response([call("check_stock", {"sku": "MS-VAL-0200"}, "dependent")], "tool_use"),
    ]
    with patch.object(tools.boto3, "client", return_value=client), patch.object(tools.ToolExecutor, "check_stock") as stock:
        result = tools.run_tools("question", "model", data_dir=executor.data_dir, output_dir=tmp_path / "outputs")
    stock.assert_not_called()
    assert client.invoke_model.call_count == 2
    assert "one-round limit" in result["answer"]
    rows = [json.loads(line) for line in (tmp_path / "outputs/tool_calls.jsonl").read_text().splitlines()]
    assert rows[-1]["result"]["error"]["code"] == "ROUND_LIMIT"


def test_printed_invoke_markup_is_not_executed_or_shown_as_final_answer(executor, tmp_path):
    client = MagicMock()
    raw = '<invoke name="check_stock"><parameter name="sku">MS-VAL-0200</parameter></invoke>'
    client.invoke_model.side_effect = [
        response([call("get_order", {"order_id": "MS-10422"}, "order")], "tool_use"),
        response([{"type": "text", "text": raw}]),
    ]
    with patch.object(tools.boto3, "client", return_value=client), patch.object(tools.ToolExecutor, "check_stock") as stock:
        result = tools.run_tools("get order then check stock", "model", data_dir=executor.data_dir, output_dir=tmp_path / "outputs")
    stock.assert_not_called()
    assert result["incomplete"] is True
    assert result["raw_answer"] == raw
    assert "<invoke" not in result["answer"]
    assert "one tool round only" in result["answer"]
    assert len(result["tool_results"]) == 1
    assert client.invoke_model.call_count == 2


def test_native_tool_schemas_keep_only_supported_constraints():
    def check(value):
        if isinstance(value, dict):
            assert not {"minLength", "maxLength", "minimum", "maximum"}.intersection(value)
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
    definitions = tools.tool_definitions()
    assert len(definitions) == 5
    for definition in definitions:
        assert definition["strict"]
        check(definition["input_schema"])
