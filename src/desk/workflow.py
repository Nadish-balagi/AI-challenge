"""Durable workflow runtime on SQLite: persisted state, replay, retries, approvals."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import traceback
import uuid

if __package__:
    from .session import digest
else:
    from session import digest


def utcnow():
    return datetime.now(timezone.utc).isoformat()


class Interrupt(Exception):
    def __init__(self, node, payload):
        self.node = node
        self.payload = payload
        super().__init__(f"Workflow paused at {node}: {payload.get('kind', 'interrupt')}")


class SimulatedCrash(Exception):
    pass


class PermanentError(Exception):
    pass


class StepFailed(Exception):
    pass


class Store:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout=30000")
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
        finally:
            connection.close()

    def initialize(self):
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    workflow TEXT NOT NULL,
                    request TEXT NOT NULL,
                    status TEXT NOT NULL,
                    state TEXT NOT NULL,
                    next_node TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    heartbeat_ts REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS steps (
                    run_id TEXT NOT NULL,
                    node TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    output TEXT,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    position INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (run_id, node, attempt)
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    node TEXT,
                    data TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    run_id TEXT NOT NULL,
                    node TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    amount TEXT,
                    note TEXT,
                    decided_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, node)
                );
                CREATE TABLE IF NOT EXISTS side_effects (
                    run_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    result TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, key)
                );
                CREATE INDEX IF NOT EXISTS runs_status ON runs(status);
                CREATE INDEX IF NOT EXISTS events_run ON events(run_id, seq);
                CREATE INDEX IF NOT EXISTS steps_run ON steps(run_id, node, attempt);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(steps)")}
            if "position" not in columns:
                db.execute("ALTER TABLE steps ADD COLUMN position INTEGER NOT NULL DEFAULT 0")

    def create_run(self, run_id, workflow, request, state):
        stamp = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO runs
                (run_id, workflow, request, status, state, next_node, created_at, updated_at, heartbeat_ts)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (run_id, workflow, json.dumps(request, ensure_ascii=False), "running",
                 json.dumps(state, ensure_ascii=False), None, stamp, stamp, time.time()))
            db.execute("COMMIT")
        self.add_event(run_id, "run_created", None, {"workflow": workflow})

    def get_run(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown run: {run_id}")
        return dict(row)

    def save_state(self, run_id, state, status=None, next_node=None, error=None):
        stamp = utcnow()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE runs SET state=?, status=COALESCE(?, status), next_node=?,
                error=?, updated_at=?, heartbeat_ts=? WHERE run_id=?""",
                (json.dumps(state, ensure_ascii=False), status, next_node, error, stamp, time.time(), run_id))
            db.execute("COMMIT")

    def add_event(self, run_id, kind, node, data):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO events (run_id, at, kind, node, data) VALUES (?,?,?,?,?)",
                       (run_id, utcnow(), kind, node, json.dumps(data or {}, ensure_ascii=False)))
            db.execute("COMMIT")

    def events(self, run_id):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def completed_step(self, run_id, node):
        with self.connect() as db:
            row = db.execute("""SELECT output FROM steps WHERE run_id=? AND node=? AND status='done'
                ORDER BY attempt DESC LIMIT 1""", (run_id, node)).fetchone()
        return None if row is None else json.loads(row["output"])

    def next_attempt(self, run_id, node):
        with self.connect() as db:
            row = db.execute("SELECT COALESCE(MAX(attempt), 0) FROM steps WHERE run_id=? AND node=?",
                             (run_id, node)).fetchone()
        return int(row[0]) + 1

    def next_position(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT COALESCE(MAX(position), 0) FROM steps WHERE run_id=?",
                             (run_id,)).fetchone()
        return int(row[0]) + 1

    def finish_step(self, run_id, node, attempt, status, output=None, error=None, started=None, position=0):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO steps
                (run_id, node, attempt, status, output, error, started_at, finished_at, position)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (run_id, node, attempt, status,
                 None if output is None else json.dumps(output, ensure_ascii=False),
                 error, started or utcnow(), utcnow(), position))
            db.execute("COMMIT")

    def steps(self, run_id):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM steps WHERE run_id=? ORDER BY position, node, attempt",
                              (run_id,)).fetchall()
        return [dict(row) for row in rows]

    def record_approval(self, run_id, node, decision, amount=None, note=""):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO approvals (run_id, node, decision, amount, note, decided_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT(run_id, node) DO UPDATE SET
                decision=excluded.decision, amount=excluded.amount, note=excluded.note,
                decided_at=excluded.decided_at""",
                (run_id, node, decision, amount, note, utcnow()))
            db.execute("COMMIT")
        self.add_event(run_id, "approval_recorded", node,
                       {"decision": decision, "amount": amount, "note": note})

    def approval(self, run_id, node):
        with self.connect() as db:
            row = db.execute("SELECT * FROM approvals WHERE run_id=? AND node=?", (run_id, node)).fetchone()
        return None if row is None else dict(row)

    def effect(self, run_id, key):
        with self.connect() as db:
            row = db.execute("SELECT result FROM side_effects WHERE run_id=? AND key=?",
                             (run_id, key)).fetchone()
        return None if row is None else json.loads(row["result"])

    def save_effect(self, run_id, key, result):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT OR IGNORE INTO side_effects (run_id, key, result, created_at)
                VALUES (?,?,?,?)""",
                (run_id, key, json.dumps(result, ensure_ascii=False), utcnow()))
            db.execute("COMMIT")

    def runs(self):
        with self.connect() as db:
            rows = db.execute("""SELECT run_id, workflow, status, next_node, created_at, updated_at, error
                FROM runs ORDER BY created_at""").fetchall()
        return [dict(row) for row in rows]

    def sweep(self, older_than=60):
        cutoff = time.time() - older_than
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            found = [dict(row) for row in db.execute(
                "SELECT run_id, status FROM runs WHERE status='running' AND heartbeat_ts < ?", (cutoff,))]
            for row in found:
                db.execute("UPDATE runs SET status='resumable', updated_at=? WHERE run_id=?",
                           (utcnow(), row["run_id"]))
            db.execute("COMMIT")
        for row in found:
            self.add_event(row["run_id"], "swept", None, {"previous": row["status"], "status": "resumable"})
        return found


class Context:
    def __init__(self, engine, run_id, state, node, attempt):
        self.engine = engine
        self.run_id = run_id
        self.state = state
        self.node = node
        self.attempt = attempt
        self.store = engine.store

    @property
    def data_dir(self):
        return self.engine.services.get("data_dir")

    @property
    def outbox(self):
        return self.engine.services.get("outbox")

    def event(self, kind, data=None):
        self.store.add_event(self.run_id, kind, self.node, data or {})

    def effect(self, key, call):
        previous = self.store.effect(self.run_id, key)
        if previous is not None:
            self.event("effect_replayed", {"key": key, "result": previous})
            return previous, True
        result = call()
        if self.engine.services.get("crash_after_effect") == key:
            raise SimulatedCrash(f"Crash injected after effect {key} before checkpoint")
        self.store.save_effect(self.run_id, key, result)
        self.event("effect_committed", {"key": key, "result": result})
        return result, False


class Workflow:
    name = "workflow"
    max_attempts = 3
    retry_backoff = 0.25

    def nodes(self):
        raise NotImplementedError

    def plan(self, state):
        raise NotImplementedError


class Engine:
    def __init__(self, store, workflow, **services):
        self.store = store
        self.workflow = workflow
        self.services = services

    def start(self, request, run_id=None, state=None):
        run_id = run_id or uuid.uuid4().hex
        initial = {"request": request, "_done": [], **(state or {})}
        self.store.create_run(run_id, self.workflow.name, request, initial)
        return self.run(run_id)

    def run(self, run_id):
        run = self.store.get_run(run_id)
        if run["status"] == "completed":
            return run
        if run["status"] == "awaiting_approval":
            node = run.get("next_node") or "await_approval"
            if self.store.approval(run_id, node) is None:
                return run
        state = json.loads(run["state"])
        state.setdefault("_done", [])
        state.pop("_interrupt", None)
        self.store.save_state(run_id, state, status="running", error=None)
        self.store.add_event(run_id, "run_resumed", None, {"from": run["status"]})
        while True:
            batch = [node for node in self.workflow.plan(state) if node not in state["_done"]]
            if not batch:
                break
            try:
                updates = self._execute_batch(run_id, batch, state)
            except Interrupt as pause:
                state["_interrupt"] = pause.payload
                self.store.save_state(run_id, state, status="awaiting_approval", next_node=pause.node)
                self.store.add_event(run_id, "run_paused", pause.node, pause.payload)
                return self.store.get_run(run_id)
            except SimulatedCrash as crash:
                self.store.save_state(run_id, state, status="crashed", next_node=batch[0], error=str(crash))
                self.store.add_event(run_id, "run_crashed", batch[0], {"error": str(crash)})
                raise
            except Exception as error:
                self.store.save_state(run_id, state, status="failed", next_node=batch[0],
                                      error=traceback.format_exc())
                self.store.add_event(run_id, "run_failed", batch[0], {"error": str(error)})
                raise
            for node, update in updates.items():
                state.update(update or {})
                if node not in state["_done"]:
                    state["_done"].append(node)
            self.store.save_state(run_id, state, status="running", next_node=None)
        self.store.save_state(run_id, state, status="completed", next_node=None)
        self.store.add_event(run_id, "run_completed", None,
                             {"steps": state["_done"], "outcome": state.get("outcome")})
        return self.store.get_run(run_id)

    def resume(self, run_id):
        return self.run(run_id)

    def decide(self, run_id, decision, amount=None, note=""):
        if decision not in {"approve", "reject"}:
            raise ValueError("Decision must be approve or reject")
        run = self.store.get_run(run_id)
        if run["status"] != "awaiting_approval":
            raise ValueError(f"Run is not awaiting approval (status={run['status']})")
        state = json.loads(run["state"])
        requested = state.get("requested_amount")
        if amount is not None:
            if decision != "approve":
                raise ValueError("Only approvals may change an amount")
            try:
                edited = Decimal(str(amount))
            except InvalidOperation as error:
                raise ValueError("Approved amount must be a number") from error
            if not edited.is_finite() or edited <= 0:
                raise ValueError("Approved amount must be positive")
            if requested is not None and edited > Decimal(str(requested)):
                raise ValueError("An approval edit may only reduce the requested amount")
            amount = str(edited)
        self.store.record_approval(run_id, "await_approval", decision, amount, note)
        return self.run(run_id)

    def _execute_batch(self, run_id, batch, state):
        base = self.store.next_position(run_id)
        if len(batch) == 1:
            return {batch[0]: self._run_node(run_id, batch[0], state, base)}
        updates = {}
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            futures = {pool.submit(self._run_node, run_id, node, dict(state), base + index): node
                       for index, node in enumerate(batch)}
            for future in futures:
                node = futures[future]
                updates[node] = future.result()
        return updates

    def _run_node(self, run_id, node, state, position):
        cached = self.store.completed_step(run_id, node)
        if cached is not None:
            self.store.add_event(run_id, "step_replayed", node, {})
            return cached
        function = self.workflow.nodes()[node]
        attempts = self.workflow.max_attempts
        first_attempt = self.store.next_attempt(run_id, node)
        for attempt in range(first_attempt, first_attempt + attempts):
            started = utcnow()
            context = Context(self, run_id, dict(state), node, attempt)
            try:
                update = function(context) or {}
                json.dumps(update, allow_nan=False)
                self.store.finish_step(run_id, node, attempt, "done", update, started=started,
                                       position=position)
                self.store.add_event(run_id, "step_completed", node, {"attempt": attempt})
            except Interrupt:
                self.store.finish_step(run_id, node, attempt, "interrupted", error="approval required",
                                      started=started, position=position)
                raise
            except SimulatedCrash:
                self.store.finish_step(run_id, node, attempt, "crashed", error="simulated crash",
                                      started=started, position=position)
                raise
            except PermanentError as error:
                self.store.finish_step(run_id, node, attempt, "failed", error=str(error), started=started,
                                       position=position)
                self.store.add_event(run_id, "step_failed", node,
                                     {"attempt": attempt, "permanent": True, "error": str(error)})
                raise StepFailed(str(error)) from error
            except Exception as error:
                self.store.finish_step(run_id, node, attempt, "failed", error=str(error), started=started,
                                       position=position)
                self.store.add_event(run_id, "step_failed", node,
                                     {"attempt": attempt, "permanent": False, "error": str(error)})
                if attempt == first_attempt + attempts - 1:
                    raise StepFailed(f"{node} failed after {attempts} attempts: {error}") from error
                time.sleep(self.workflow.retry_backoff * (2 ** (attempt - first_attempt)))
            else:
                if self.services.get("crash_after") == node:
                    raise SimulatedCrash(f"Crash injected after step {node}")
                return update
        raise StepFailed(f"{node} exhausted retries")

    def timeline(self, run_id):
        run = self.store.get_run(run_id)
        steps = self.store.steps(run_id)
        events = self.store.events(run_id)
        return {"run": run, "state": json.loads(run["state"]), "steps": steps, "events": events}


def format_timeline(report):
    run = report["run"]
    lines = [f"Run {run['run_id']} [{run['status']}] workflow={run['workflow']}"]
    for step in report["steps"]:
        lines.append(f"  step {step['node']:<18} attempt={step['attempt']} {step['status']}"
                     + (f" error={step['error']}" if step["error"] else ""))
    for event in report["events"]:
        data = json.dumps(event["data"], ensure_ascii=False)
        if len(data) > 160:
            data = data[:157] + "..."
        lines.append(f"  event {event['seq']:>3} {event['kind']:<18} {event['node'] or '-':<16} {data}")
    return "\n".join(lines)
