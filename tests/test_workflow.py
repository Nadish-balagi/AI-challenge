"""Offline Challenge 11 checks. No model or payment calls."""
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import harness_ops, refund_flow
from desk.workflow import SimulatedCrash


@pytest.fixture
def lab(tmp_path):
    data = harness_ops.prepare(tmp_path / "data")
    return tmp_path, data


def engine(root, data, **services):
    return refund_flow.build_engine(db=root / "runs.sqlite3", data_dir=data,
                                    outbox=root / "outbox", llm="rule",
                                    policy_path=Path(__file__).resolve().parents[1] / "harness_policy.json",
                                    **services)


def request(order_id="MS-99001", amount="6000"):
    return {"order_id": order_id, "amount": amount, "currency": "INR",
            "reason": "damaged item on arrival",
            "text": f"Please refund {amount} INR for order {order_id} because it arrived damaged"}


def refunds(data, order_id):
    with sqlite3.connect(data / "orders.db") as db:
        rows = [json.loads(row[0]) for row in db.execute("SELECT result FROM harness_requests")]
    return [row for row in rows if row.get("operation") == "refund" and row.get("order_id") == order_id]


def test_pause_restart_approve_executes_once(lab):
    root, data = lab
    first = engine(root, data)
    run = first.start(request())
    assert run["status"] == "awaiting_approval"
    assert refunds(data, "MS-99001") == []
    state = json.loads(run["state"])
    assert state["policy"]["decision"] == "ask"
    assert state["policy_evidence"]

    restarted = engine(root, data)
    assert restarted.resume(run["run_id"])["status"] == "awaiting_approval"
    finished = restarted.decide(run["run_id"], "approve", note="checked")
    assert finished["status"] == "completed"
    rows = refunds(data, "MS-99001")
    assert len(rows) == 1 and rows[0]["amount"] == "6000" and rows[0]["money_sent"] is False


def test_approval_can_reduce_amount(lab):
    root, data = lab
    instance = engine(root, data)
    run = instance.start(request(amount="6000"))
    finished = instance.decide(run["run_id"], "approve", amount="2500")
    assert finished["status"] == "completed"
    rows = refunds(data, "MS-99001")
    assert len(rows) == 1 and rows[0]["amount"] == "2500"
    notice = json.loads(next((root / "outbox").glob("*/notification_*.json")).read_text(encoding="utf-8"))
    body = notice["body"]
    assert "INR 2500.00" in body and "INR 6000.00" not in body
    assert notice["refund"]["amount"] == "2500" and notice["sent"] is False


def test_crash_after_effect_recovers_without_duplicate(lab):
    root, data = lab
    crashing = engine(root, data, crash_after_effect="refund")
    run = crashing.start(request())
    with pytest.raises(SimulatedCrash):
        crashing.decide(run["run_id"], "approve")
    assert refunds(data, "MS-99001")[0]["amount"] == "6000"
    resumed = engine(root, data).resume(run["run_id"])
    assert resumed["status"] == "completed"
    assert len(refunds(data, "MS-99001")) == 1


def test_same_request_has_same_logical_step_order(lab):
    root, data = lab
    sequences = []
    for _ in range(3):
        instance = engine(root, data)
        run = instance.start(request())
        sequences.append(json.loads(run["state"])["_done"])
    assert sequences[0] == sequences[1] == sequences[2]
    assert sequences[0][-1] == "critique_email_2"
