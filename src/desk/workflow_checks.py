"""Offline Challenge 11 checks: ordering, approvals, edits, crash resume, retries."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import shutil
import sqlite3
import time

if __package__:
    from . import harness_ops, refund_flow
    from .workflow import StepFailed, SimulatedCrash, format_timeline
else:
    import harness_ops
    import refund_flow
    from workflow import StepFailed, SimulatedCrash, format_timeline

PROJECT = Path(__file__).resolve().parents[2]
DATA = PROJECT / ".harness/data"
HOME = PROJECT / ".harness/ch11"
DB = HOME / "checks.sqlite3"
OUTBOX = HOME / "checks_outbox"
POLICY = PROJECT / "harness_policy.json"
PREFIX = "MS-991"
SEED = [
    "MS-99100", "MS-99101", "MS-99102", "MS-99103", "MS-99104",
    "MS-99105", "MS-99106", "MS-99107", "MS-99108", "MS-99109",
    "MS-99120", "MS-99121", "MS-99122", "MS-99123",
    "MS-99130", "MS-99131", "MS-99140", "MS-99141",
]
FAILURES = []


def check(name, condition, detail=""):
    print(f"  {'PASS' if condition else 'FAIL'} {name}" + (f" :: {detail}" if detail else ""))
    if not condition:
        FAILURES.append(name)
    return condition


def prepare():
    harness_ops.prepare(DATA)
    with sqlite3.connect(DATA / "orders.db") as db:
        rows = [row[0] for row in db.execute("SELECT result FROM harness_requests")]
        for payload in rows:
            try:
                value = json.loads(payload)
            except (TypeError, ValueError):
                continue
            if str(value.get("order_id", "")).startswith(PREFIX):
                db.execute("DELETE FROM harness_requests WHERE result=?", (payload,))
        db.execute("DELETE FROM orders WHERE id LIKE ?", (PREFIX + "%",))
        for order_id in SEED:
            db.execute("""INSERT INTO orders
                (id,customer,status,order_date,required_date,total,currency)
                VALUES (?, 'Ch11 Workflow Test','Confirmed','2026-12-01','2026-12-02',20000,'INR')""",
                (order_id,))
        db.commit()
    return DATA


def fresh():
    HOME.mkdir(parents=True, exist_ok=True)
    for path in (DB, DB.with_suffix(".sqlite3-wal"), DB.with_suffix(".sqlite3-shm")):
        path.unlink(missing_ok=True)
    shutil.rmtree(OUTBOX, ignore_errors=True)


def engine(**services):
    return refund_flow.build_engine(db=DB, data_dir=DATA, outbox=OUTBOX, llm="rule",
                                    policy_path=POLICY, **services)


def request(order_id, amount, currency="INR", reason="damaged item on arrival"):
    return {"order_id": order_id, "amount": str(amount), "currency": currency, "reason": reason,
            "text": f"Please refund {amount} {currency} for order {order_id} because {reason}"}


def refund_rows(order_id=None):
    with sqlite3.connect(DATA / "orders.db") as db:
        rows = [row[0] for row in db.execute("SELECT result FROM harness_requests")]
    results = [json.loads(row) for row in rows]
    results = [row for row in results if row.get("operation") == "refund"]
    if order_id:
        results = [row for row in results if row.get("order_id") == order_id]
    return results


def request_count(order_id):
    with sqlite3.connect(DATA / "orders.db") as db:
        rows = [row[0] for row in db.execute("SELECT result FROM harness_requests")]
    return sum(1 for row in rows if json.loads(row).get("order_id") == order_id)


def step_rows(run_id, db_path=DB):
    with sqlite3.connect(db_path) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT node, attempt, status FROM steps WHERE run_id=? ORDER BY position, node, attempt",
            (run_id,))]


def run_ordering(count=10):
    print(f"\n[ordering] {count} refund runs: pause before effect, exactly one effect")
    order = prepare()
    engine_instance = engine()
    completed = 0
    for index in range(count):
        order_id = f"MS-9910{index}"
        run = engine_instance.start(request(order_id, 6000), state={"label": f"ordering-{index}"})
        paused = run["status"] == "awaiting_approval"
        before = len(refund_rows(order_id))
        resumed = engine_instance.resume(run["run_id"])
        still_paused = resumed["status"] == "awaiting_approval" and len(refund_rows(order_id)) == before
        finished = engine_instance.decide(run["run_id"], "approve", note="ordering check")
        rows = step_rows(run["run_id"])
        nodes = [row["node"] for row in rows if row["status"] == "done"]
        ok = (paused and still_paused and finished["status"] == "completed"
              and len(refund_rows(order_id)) == 1 and "execute_refund" in nodes
              and "notify_customer" in nodes
              and nodes.index("execute_refund") < nodes.index("notify_customer"))
        completed += int(ok)
        print(f"  run {index + 1:>2} {run['run_id'][:10]} paused={paused} "
              f"resume_without_decision_stayed_paused={still_paused} final={finished['status']} "
              f"refunds={len(refund_rows(order_id))}")
        print(f"       steps={nodes}")
    check("ten runs paused then completed", completed == count, f"{completed}/{count}")
    total = len([row for row in refund_rows() if row["order_id"].startswith("MS-991")])
    check("one ledger row per order", total == count, f"{total} refund rows")
    notifications = list(OUTBOX.glob("*/notification_*.json")) if OUTBOX.exists() else []
    check("one notification per run", len(notifications) == count, f"{len(notifications)} files")


def run_same_request(count=10):
    print(f"\n[same-request] {count} completed runs with the same order and amount")
    root = HOME / "same_request"
    shutil.rmtree(root, ignore_errors=True)
    sequences = []
    for index in range(count):
        folder = root / f"run_{index:02d}"
        data = harness_ops.prepare(folder / "data")
        db = folder / "run.sqlite3"
        outbox = folder / "outbox"
        instance = refund_flow.build_engine(db=db, data_dir=data, outbox=outbox, llm="rule",
                                            policy_path=POLICY)
        run = instance.start(request("MS-99001", 6000), state={"label": "same-request"})
        finished = instance.decide(run["run_id"], "approve", note="same-request check")
        nodes = [row["node"] for row in step_rows(run["run_id"], db) if row["status"] == "done"]
        sequences.append(nodes)
        with sqlite3.connect(data / "orders.db") as orders:
            rows = [json.loads(row[0]) for row in orders.execute("SELECT result FROM harness_requests")]
        refunds = [row for row in rows if row.get("operation") == "refund" and row.get("order_id") == "MS-99001"]
        print(f"  run {index + 1:>2} {run['run_id'][:10]} final={finished['status']} refunds={len(refunds)}")
    first = sequences[0] if sequences else []
    check("same completed step order in every run", bool(first) and all(sequence == first for sequence in sequences),
          f"{sum(sequence == first for sequence in sequences)}/{count}")
    check("same request executes refund once per fresh database",
          all(sequence.count("execute_refund") == 1 for sequence in sequences),
          f"runs={len(sequences)}")
    print(f"       steps={first}")


def run_edit():
    print("\n[edit] approval changes the amount before the effect")
    prepare()
    engine_instance = engine()
    run = engine_instance.start(request("MS-99120", 6000))
    check("paused for approval", run["status"] == "awaiting_approval", run["run_id"])
    finished = engine_instance.decide(run["run_id"], "approve", amount="2500", note="reduced by manager")
    rows = refund_rows("MS-99120")
    check("completed", finished["status"] == "completed", finished["status"])
    check("effect used edited amount", len(rows) == 1 and Decimal(rows[0]["amount"]) == Decimal("2500"),
          rows[0]["amount"] if rows else "no row")
    check("ledger has one request", request_count("MS-99120") == 1, str(request_count("MS-99120")))


def run_policy_deny():
    print("\n[deny] policy denies above INR 10000 without pausing")
    prepare()
    engine_instance = engine()
    run = engine_instance.start(request("MS-99121", 20000))
    check("completed without approval", run["status"] == "completed", run["status"])
    state = json.loads(run["state"])
    check("outcome recorded", state.get("outcome") == "deny", str(state.get("outcome")))
    check("no refund ledger row", request_count("MS-99121") == 0, str(request_count("MS-99121")))
    check("no approval row", engine_instance.store.approval(run["run_id"], "await_approval") is None)
    check("customer notice is not sent", not any(
        json.loads(path.read_text(encoding="utf-8"))["sent"]
        for path in OUTBOX.glob(f"{run['run_id']}/notification_*.json")))


def run_reject():
    print("\n[reject] human rejection stops before the effect")
    prepare()
    engine_instance = engine()
    run = engine_instance.start(request("MS-99122", 6000))
    finished = engine_instance.decide(run["run_id"], "reject", note="not eligible")
    check("completed", finished["status"] == "completed", finished["status"])
    check("no refund ledger row", request_count("MS-99122") == 0, str(request_count("MS-99122")))
    notice = next(OUTBOX.glob(f"{run['run_id']}/notification_*.json"))
    payload = json.loads(notice.read_text(encoding="utf-8"))
    check("notice says rejected", payload["outcome"] == "rejected", payload["outcome"])


def run_non_inr():
    print("\n[currency] non-INR refund is denied, never converted")
    prepare()
    engine_instance = engine()
    run = engine_instance.start(request("MS-99123", 600, currency="USD"))
    state = json.loads(run["state"])
    check("completed", run["status"] == "completed", run["status"])
    check("denied by currency rule", state["policy"]["rule"] == "currency", state["policy"]["rule"])
    check("no refund ledger row", request_count("MS-99123") == 0)


def crash_after_effect():
    print("\n[crash-after-effect] effect wrote, checkpoint not saved")
    prepare()
    engine_instance = engine(crash_after_effect="refund")
    run = engine_instance.start(request("MS-99130", 6000))
    try:
        engine_instance.decide(run["run_id"], "approve", note="crash test")
        check("expected crash", False)
        return
    except SimulatedCrash:
        pass
    crashed = engine_instance.store.get_run(run["run_id"])
    check("run marked crashed", crashed["status"] == "crashed", crashed["status"])
    check("one ledger row written", request_count("MS-99130") == 1, str(request_count("MS-99130")))
    check("step not marked done", all(row["status"] != "done" for row in step_rows(run["run_id"])
                                     if row["node"] == "execute_refund"))
    resumed = engine(crash_after_effect=None).resume(run["run_id"])
    check("resume completed", resumed["status"] == "completed", resumed["status"])
    check("still exactly one ledger row", request_count("MS-99130") == 1, str(request_count("MS-99130")))
    state = json.loads(resumed["state"])
    check("effect result recovered", bool(state.get("refund")), json.dumps(state.get("refund")))
    check("no effect checkpoint existed, so mutate was re-called",
          state.get("refund_replayed") is False, str(state.get("refund_replayed")))


def crash_after_step():
    print("\n[crash-after-step] step done but run checkpoint lost")
    prepare()
    engine_instance = engine(crash_after="execute_refund")
    run = engine_instance.start(request("MS-99131", 6000))
    try:
        engine_instance.decide(run["run_id"], "approve", note="crash test")
        check("expected crash", False)
        return
    except SimulatedCrash:
        pass
    check("one ledger row written", request_count("MS-99131") == 1, str(request_count("MS-99131")))
    check("step was saved before crash", any(row["node"] == "execute_refund" and row["status"] == "done"
                                             for row in step_rows(run["run_id"])))
    resumed = engine(crash_after=None).resume(run["run_id"])
    check("resume completed", resumed["status"] == "completed", resumed["status"])
    check("still exactly one ledger row", request_count("MS-99131") == 1, str(request_count("MS-99131")))
    state = json.loads(resumed["state"])
    replayed_step = any(event["kind"] == "step_replayed" and event["node"] == "execute_refund"
                        for event in engine(crash_after=None).store.events(run["run_id"]))
    check("cached step reused without a second mutate", replayed_step and bool(state.get("refund")),
          f"step_replayed={replayed_step} refund={bool(state.get('refund'))}")


def run_retry():
    print("\n[retry] transient policy failure retries with backoff, then succeeds")
    prepare()
    engine_instance = engine()
    original = engine_instance.workflow.policy_check
    calls = {"n": 0}

    def flaky(context):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("policy index temporarily unavailable")
        return original(context)

    engine_instance.workflow.policy_check = flaky
    started = time.perf_counter()
    run = engine_instance.start(request("MS-99140", 600))
    elapsed = time.perf_counter() - started
    attempts = [(row["attempt"], row["status"]) for row in step_rows(run["run_id"])
                if row["node"] == "policy_check"]
    check("completed after retries", run["status"] == "completed", run["status"])
    check("two failed attempts then one success", attempts == [(1, "failed"), (2, "failed"), (3, "done")],
          str(attempts))
    check("backoff waited", elapsed >= 0.5, f"{elapsed:.2f}s")
    check("effect still once", request_count("MS-99140") == 1, str(request_count("MS-99140")))


def run_failed_resume():
    print("\n[failed-resume] exhausted retries stop with no effect; fixing and resuming works")
    prepare()
    engine_instance = engine()
    original = engine_instance.workflow.fetch_order

    def broken(context):
        raise RuntimeError("orders database offline")

    engine_instance.workflow.fetch_order = broken
    try:
        engine_instance.start(request("MS-99141", 600))
        check("expected failure", False)
        return
    except StepFailed:
        pass
    failed = [row for row in engine_instance.store.runs() if row["status"] == "failed"]
    run_id = failed[-1]["run_id"] if failed else None
    check("run marked failed", run_id is not None, str(run_id))
    if run_id:
        attempts = [(row["attempt"], row["status"]) for row in step_rows(run_id)
                    if row["node"] == "fetch_order"]
        check("three failed attempts", attempts == [(1, "failed"), (2, "failed"), (3, "failed")],
              str(attempts))
    check("no refund row", request_count("MS-99141") == 0)
    engine_instance.workflow.fetch_order = original
    resumed = engine_instance.resume(run_id)
    check("resume completed", resumed["status"] == "completed", resumed["status"])
    check("one refund row after resume", request_count("MS-99141") == 1,
          str(request_count("MS-99141")))


def show_timeline():
    prepare()
    engine_instance = engine()
    run = engine_instance.start(request("MS-99109", 6000))
    engine_instance.decide(run["run_id"], "approve", note="timeline")
    print(format_timeline(engine_instance.timeline(run["run_id"])))


def show_values():
    print("\n[values]")
    with sqlite3.connect(DATA / "orders.db") as orders:
        count = orders.execute("SELECT count(*) FROM orders").fetchone()[0]
    print(f"  orders in lab: {count}")
    print(f"  checks db: {DB}")
    print(f"  checks outbox: {OUTBOX}")
    print(f"  refund rules: {refund_flow.load_rules(POLICY)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="all",
                        choices=("prepare", "ordering", "same", "edit", "deny", "reject", "currency",
                                 "crash", "retry", "failed", "timeline", "values", "all"))
    parser.add_argument("--runs", type=int, default=10)
    args = parser.parse_args(argv)
    if args.command == "prepare":
        print(prepare())
        return 0
    if args.command == "crash":
        fresh()
        crash_after_effect()
        crash_after_step()
    elif args.command == "retry":
        fresh()
        run_retry()
    elif args.command == "failed":
        fresh()
        run_failed_resume()
    elif args.command == "timeline":
        fresh()
        show_timeline()
    elif args.command == "values":
        show_values()
    elif args.command == "all":
        fresh()
        run_ordering(args.runs)
        run_same_request(args.runs)
        run_edit()
        run_policy_deny()
        run_reject()
        run_non_inr()
        crash_after_effect()
        crash_after_step()
        run_retry()
        run_failed_resume()
        show_values()
    else:
        fresh()
        {"ordering": lambda: run_ordering(args.runs), "same": lambda: run_same_request(args.runs),
         "edit": run_edit, "deny": run_policy_deny,
         "reject": run_reject, "currency": run_non_inr}[args.command]()
    print(f"\n{'PASS' if not FAILURES else 'FAIL'}: {len(FAILURES)} failure(s)")
    for name in FAILURES:
        print(f"  - {name}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())

