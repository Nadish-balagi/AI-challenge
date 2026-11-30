import copy
import io
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import structured as s


def example():
    return {"customer": "Example", "intent": "order", "additional_intents": [],
            "line_items": [{"sku": "MS-VAL-0200", "description": None, "quantity": 2, "unit": "each"}],
            "requested_date": None, "urgency": "normal", "confidence": 0.9}


def response(raw, stop="end_turn"):
    return {"body": io.BytesIO(json.dumps({"content": [{"type": "text", "text": raw}],
                                          "stop_reason": stop, "usage": {}}).encode())}


@pytest.mark.parametrize("change", [
    {"confidence": 2}, {"confidence": float("nan")}, {"requested_date": "2026-02-30"},
    {"additional_intents": ["order"]}, {"additional_intents": ["complaint"]},
    {"line_items": [{"sku": None, "description": None, "quantity": 2, "unit": "each"}]},
    {"line_items": [{"sku": "MS-VAL-0200", "description": None, "quantity": "two", "unit": "each"}]},
    {"line_items": [{"sku": "MS-VAL-0200", "description": None, "quantity": -1, "unit": "each"}]},
    {"extra": "not allowed"},
])
def test_invalid_fields_rejected(change):
    with pytest.raises(ValidationError):
        s.OrderRequest.model_validate({**example(), **change})


def test_schema_mode_and_repair_errors():
    client = MagicMock()
    client.invoke_model.side_effect = [response("```json\n{}\n```"), response(json.dumps(example()))]
    result = s.extract_email(client, "model", "Please buy MS-VAL-0200", {"MS-VAL-0200"})
    assert result["status"] == "validated"
    assert len(result["attempts"]) == 2
    body = json.loads(client.invoke_model.call_args.kwargs["body"])
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "Validation failed:" in body["messages"][-1]["content"]
    assert body["output_config"]["format"]["schema"]["additionalProperties"] is False


def test_two_repairs_then_review():
    client = MagicMock()
    client.invoke_model.side_effect = [response("{}") for _ in range(3)]
    result = s.extract_email(client, "model", "email", set())
    assert client.invoke_model.call_count == 3
    assert result["status"] == "needs_review"
    assert result["email"] == "email"
    assert all("error" in attempt for attempt in result["attempts"])


def test_truncation_and_unknown_sku_are_not_accepted():
    client = MagicMock()
    bad = example()
    bad["line_items"][0]["sku"] = "MS-VAL-9999"
    client.invoke_model.side_effect = [response(json.dumps(example()), "max_tokens"),
                                       response(json.dumps(bad)), response(json.dumps(example()))]
    result = s.extract_email(client, "model", "MS-VAL-0200", {"MS-VAL-0200"})
    assert result["status"] == "validated"
    assert result["attempts"][1]["unknown_skus"] == ["MS-VAL-9999"]
    assert result["attempts"][1]["invented_skus"] == ["MS-VAL-9999"]


def test_existing_but_ungrounded_sku_rejected():
    client = MagicMock()
    client.invoke_model.side_effect = [response(json.dumps(example())) for _ in range(3)]
    result = s.extract_email(client, "model", "two brass valves", {"MS-VAL-0200"})
    assert result["status"] == "needs_review"
    assert result["attempts"][0]["unknown_skus"] == []
    assert result["attempts"][0]["invented_skus"] == ["MS-VAL-0200"]


def test_api_error_goes_to_review_without_repairs():
    client = MagicMock()
    client.invoke_model.side_effect = ClientError({"Error": {"Code": "ValidationException", "Message": "unsupported model"}}, "InvokeModel")
    result = s.extract_email(client, "model", "email", set())
    assert result["status"] == "needs_review"
    assert client.invoke_model.call_count == 1


def test_batch_routes_every_email(tmp_path):
    emails = tmp_path / "emails"
    emails.mkdir()
    for name in ("a.eml", "b.eml"):
        (emails / name).write_text("Please order MS-VAL-0200", encoding="utf-8")
    catalog = tmp_path / "catalog.csv"
    catalog.write_text("sku\nMS-VAL-0200\n", encoding="utf-8")
    client = MagicMock()
    client.invoke_model.side_effect = [response(json.dumps(example())), *[response("{}") for _ in range(3)]]
    output = tmp_path / "results.jsonl"
    with patch.object(s.boto3, "client", return_value=client):
        s.run_batch(emails, catalog, output, "model")
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [row["status"] for row in rows] == ["validated", "needs_review"]
    assert len((tmp_path / "needs_review.jsonl").read_text().splitlines()) == 1


def test_accuracy_counts_review_and_detects_swapped_quantities(tmp_path, capsys):
    first = example()
    first["line_items"].append({"sku": "MS-VAL-0201", "description": None, "quantity": 5, "unit": "each"})
    label = {key: value for key, value in first.items() if key != "confidence"}
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"a.eml": label, "b.eml": label}))
    swapped = copy.deepcopy(first)
    swapped["line_items"][0]["quantity"], swapped["line_items"][1]["quantity"] = 5, 2
    results = tmp_path / "results.jsonl"
    results.write_text(json.dumps({"email_id": "a.eml", "status": "validated", "data": swapped, "attempts": []}) + "\n" +
                       json.dumps({"email_id": "b.eml", "status": "needs_review", "data": None, "attempts": []}) + "\n")
    catalog = tmp_path / "catalog.csv"
    catalog.write_text("sku\nMS-VAL-0200\nMS-VAL-0201\n")
    s.accuracy_report(results, labels, catalog)
    report = capsys.readouterr().out
    assert "1/2" in report
    quantity_line = next(line for line in report.splitlines() if "line_items.quantity" in line)
    assert "0/2" in quantity_line


def test_fifteen_manual_labels_are_valid():
    labels = json.loads(s.LABELS.read_text())
    assert len(labels) == 15
    for data in labels.values():
        s.OrderRequest.model_validate({**data, "confidence": 1.0})
