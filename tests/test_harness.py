"""Offline harness checks. No Bedrock, Docker downloads or real mutations."""
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import context, harness, harness_agent, harness_ops, sandbox
from desk.session import Session, digest
from test_tools import response, call, executor


class Backend:
    def __init__(self):
        self.extra_usage = []
        self.calls = []

    def tool_definitions(self):
        return [{"name": "meridian__get_order", "description": "Get order", "input_schema": {
            "type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"], "additionalProperties": False}},
            {"name": "meridian__refund", "description": "Refund", "input_schema": {
                "type": "object", "properties": {"order_id": {"type": "string"}, "amount": {"type": "number"},
                "currency": {"type": "string"}, "reason": {"type": "string"}, "request_id": {"type": "string"}},
                "required": ["order_id", "amount", "currency", "reason", "request_id"], "additionalProperties": False}}]

    def execute(self, value):
        self.calls.append(value)
        if value["name"] == "meridian__get_order":
            return {"ok": True, "data": {"order": {"id": value["input"]["order_id"], "status": "Shipped"}}}
        return {"ok": True, "data": {"recorded": True}}


def settings():
    return {"question": "Get order MS-10422 and verify", "model": "fake", "max_steps": 12, "max_tokens": 200000,
            "timeout": 30, "max_cost": None, "as_of": "2026-12-03", "context_threshold": 20000,
            "cache": False, "policy": str(harness.POLICY), "mode": "auto"}


@pytest.mark.parametrize("amount,mode,expected", [
    (5000, "auto", "allow"), (5000.01, "auto", "ask"), (10000, "auto", "ask"),
    (10000.01, "auto", "deny"), (5, "ask-on-write", "ask"), (5, "read-only", "deny")])
def test_refund_thresholds_and_modes(amount, mode, expected):
    policy = harness.Policy(mode=mode)
    assert policy.decide("meridian__refund", {"amount": amount, "currency": "INR"})[0] == expected
    assert policy.decide("meridian__refund", {"amount": amount, "currency": "USD"})[0] == "deny"


def test_unknown_tools_and_filesystem_writes_default_deny():
    policy = harness.Policy(mode="auto")
    assert policy.decide("filesystem__write_file", {})[0] == "deny"
    assert policy.decide("unknown__delete", {})[0] == "deny"


@pytest.mark.parametrize("option", [["--mode", "read-only"], ["--policy", "custom-policy.json"]])
def test_permission_cli_flags_cannot_silently_run_the_unprotected_loop(option):
    from desk import cli
    with patch.object(sys, "argv", ["desk", "agent", "Read the order", *option]), \
            patch.object(harness_agent, "run") as secured, patch("desk.agent.run_agent") as unsecured:
        cli.main()
    secured.assert_called_once()
    unsecured.assert_not_called()


def test_hooks_cannot_bypass_policy_with_modified_arguments(tmp_path):
    with Session(tmp_path, uuid.uuid4().hex) as session:
        backend = Backend()
        runtime = harness.Runtime(backend, session, mode="auto")
        def change(value):
            value["input"]["amount"] = 11000
            return value
        runtime.pre_tool.append(change)
        result, _ = runtime.execute(call("meridian__refund", {"order_id": "MS-99001", "amount": 10, "currency": "INR", "reason": "test"}))
        assert result["error"]["code"] == "PERMISSION_DENIED"
        assert backend.calls == []
        assert any(row["type"] == "action_blocked" for row in session.events)


def test_denied_approval_never_executes_and_preflight_needs_no_model(tmp_path):
    with Session(tmp_path, uuid.uuid4().hex) as session:
        backend = Backend()
        runtime = harness.Runtime(backend, session, mode="auto", approve=lambda *args: False)
        result, _ = runtime.execute(call("meridian__refund", {"order_id": "MS-99001", "amount": 6000, "currency": "INR", "reason": "test"}))
        assert not result["ok"] and not backend.calls
        with pytest.raises(PermissionError):
            runtime.preflight("Clean up the test orders.")


def test_checkpoint_torn_append_and_exclusive_lock(tmp_path):
    run_id = uuid.uuid4().hex
    with Session(tmp_path, run_id) as session:
        session.checkpoint({"cursor": 25})
        with pytest.raises(ValueError, match="already running"):
            Session(tmp_path, run_id)
    with (tmp_path / run_id / "events.jsonl").open("ab") as file:
        file.write(b'{"torn":')
    with Session(tmp_path, run_id) as session:
        assert session.restore() == {"cursor": 25}
        session.event("continued")
        assert all(json.loads(line) for line in session.path.read_text().splitlines())


def test_os_kill_releases_lock_and_preserves_checkpoint(tmp_path):
    run_id = uuid.uuid4().hex
    code = ("import sys,time\nfrom desk.session import Session\n"
            f"s=Session({str(tmp_path)!r},{run_id!r})\ns.checkpoint({{'cursor':25}})\nprint('READY',flush=True)\ntime.sleep(60)")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.Popen([sys.executable, "-B", "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        assert process.stdout.readline().strip() == "READY"
        process.kill()
        process.wait(timeout=10)
        with Session(tmp_path, run_id) as session:
            assert session.restore()["cursor"] == 25
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_loop_resumes_pending_batch_without_another_model_call_or_duplicate_tool(tmp_path):
    backend = Backend()
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("search_tools", {"query": "get_order"}, "search")], "tool_use"),
        response([call("meridian__get_order", {"order_id": "MS-10422"}, "one"),
                  call("meridian__get_order", {"order_id": "MS-10423"}, "two")], "tool_use"),
        response([call("verify_task", {}, "verify")], "tool_use"),
        response([{"type": "text", "text": "Verified both orders."}]),
    ]
    original = backend.execute
    def kill_after_commit(value):
        if value["id"] == "two":
            raise KeyboardInterrupt()
        return original(value)
    backend.execute = kill_after_commit
    run_id = uuid.uuid4().hex
    with Session(tmp_path, run_id) as session:
        with pytest.raises(KeyboardInterrupt):
            harness_agent.loop(session, backend, settings(), client=client)
    assert len(backend.calls) == 1
    backend.execute = original
    with Session(tmp_path, run_id) as session:
        saved = session.restore()
        assert saved["phase"] == "tools" and saved["cursor"] == 1
        result = harness_agent.loop(session, backend, settings(), saved, client=client)
    assert result["stop_reason"] == "finished"
    assert len(backend.calls) == 2
    assert client.invoke_model.call_count == 4


def test_uncertain_write_is_not_automatically_retried(tmp_path):
    with Session(tmp_path, uuid.uuid4().hex) as session:
        backend = Backend()
        definition = {"name": "memory_write", "description": "store", "input_schema": {"type": "object"}}
        backend.tool_definitions = lambda: [definition]
        action = call("memory_write", {"key": "x"})
        session.event("action_started", key=action["id"], call=action)
        runtime = harness.Runtime(backend, session, mode="auto")
        result, _ = runtime.execute(action)
        assert "UNCERTAIN_WRITE" in result["error"]["message"]
        assert not backend.calls


def test_replay_finished_action_restores_context_state(tmp_path):
    run_id = uuid.uuid4().hex
    with Session(tmp_path, run_id) as session:
        engine = context.ContextEngine(Backend(), session.folder, "test", None, "2026-12-03")
        runtime = harness.Runtime(engine, session, mode="auto")
        action = call("search_tools", {"query": "get_order"})
        result, _ = runtime.execute(action)
        engine.loaded = []
        repeated, _ = runtime.execute(action)
        assert result == repeated
        assert engine.loaded[0]["name"] == "meridian__get_order"


def test_resume_context_does_not_truncate_notes(tmp_path):
    engine = context.ContextEngine(Backend(), tmp_path, "goal", None, "2026-12-03")
    engine.append_note("Saved progress at step 25")
    restored = context.ContextEngine(Backend(), tmp_path, "goal", None, "2026-12-03", restore=True)
    assert "step 25" in restored.notes.read_text()


def test_skill_removal_changes_catalog_without_code_change(tmp_path):
    folder = tmp_path / "skills/one"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("description: A temporary skill\nBody not in catalog\n")
    assert harness.skills(tmp_path / "skills")["one"]["description"] == "A temporary skill"
    (folder / "SKILL.md").unlink()
    assert harness.skills(tmp_path / "skills") == {}


def test_finished_tool_before_checkpoint_is_replayed_not_executed(tmp_path):
    backend = Backend()
    client = MagicMock()
    client.invoke_model.side_effect = [
        response([call("search_tools", {"query": "get_order"}, "search")], "tool_use"),
        response([call("meridian__get_order", {"order_id": "MS-10422"}, "read")], "tool_use"),
        response([call("verify_task", {}, "verify")], "tool_use"),
        response([{"type": "text", "text": "Verified."}]),
    ]
    run_id = uuid.uuid4().hex
    with Session(tmp_path, run_id) as session:
        checkpoint = session.checkpoint
        def interrupt(state):
            if backend.calls:
                raise KeyboardInterrupt()
            checkpoint(state)
        session.checkpoint = interrupt
        with pytest.raises(KeyboardInterrupt):
            harness_agent.loop(session, backend, settings(), client=client)
    assert len(backend.calls) == 1
    with Session(tmp_path, run_id) as session:
        saved = session.restore()
        assert saved["phase"] == "tools" and saved["cursor"] == 0
        result = harness_agent.loop(session, backend, settings(), saved, client=client)
    assert result["stop_reason"] == "finished" and len(backend.calls) == 1


def test_journaled_model_response_before_checkpoint_is_not_billed_again(tmp_path):
    backend = Backend()
    client = MagicMock()
    payloads = [response([call("verify_task", {}, "verify")], "tool_use"), response([{"type": "text", "text": "Verified."}])]
    for value in payloads:
        payload = json.loads(value["body"].getvalue())
        payload["usage"] = {"input_tokens": 20, "output_tokens": 5}
        value["body"] = io.BytesIO(json.dumps(payload).encode())
    client.invoke_model.side_effect = payloads
    run_id = uuid.uuid4().hex
    with Session(tmp_path, run_id) as session:
        checkpoint = session.checkpoint
        def interrupt(state):
            if session.find("model_response", "step-1"):
                raise KeyboardInterrupt()
            checkpoint(state)
        session.checkpoint = interrupt
        with pytest.raises(KeyboardInterrupt):
            harness_agent.loop(session, backend, settings(), client=client)
    with Session(tmp_path, run_id) as session:
        saved = session.restore()
        result = harness_agent.loop(session, backend, settings(), saved, client=client)
    assert result["stop_reason"] == "finished"
    assert client.invoke_model.call_count == 2
    assert result["tokens_used"] == 50


def test_real_process_kill_and_loop_resume_finishes_without_repeating_read(tmp_path):
    # This is a deterministic fake provider, not generated user code or a paid API call.
    run_id = uuid.uuid4().hex
    program = tmp_path / "worker.py"
    program.write_text('''import io,json,sys,time
from pathlib import Path
from desk.harness_agent import loop
from desk.session import Session
from test_harness import Backend,settings
from test_tools import response,call
root=Path(sys.argv[1]); run_id=sys.argv[2]
class FakeClient:
    def invoke_model(self,**kwargs):
        messages=json.loads(kwargs['body'])['messages']
        last=messages[-1]['content']
        if isinstance(last,str):
            return response([call('search_tools',{'query':'get_order'},'search')],'tool_use')
        key=last[-1]['tool_use_id']
        if key=='search':
            return response([call('meridian__get_order',{'order_id':'MS-10422'},'one'),call('meridian__get_order',{'order_id':'MS-10423'},'two')],'tool_use')
        if key=='two':
            return response([call('verify_task',{},'verify')],'tool_use')
        return response([{'type':'text','text':'Both orders verified.'}])
backend=Backend(); execute=backend.execute
def action(value):
    if value['id']=='two' and (root/'pause').exists():
        print('KILL-HERE',flush=True); time.sleep(60)
    with (root/'executed.txt').open('a') as file:
        file.write(value['id']+'\\n')
    return execute(value)
backend.execute=action
with Session(root,run_id) as session:
    restored=session.restore()
    result=loop(session,backend,settings(),restored,client=FakeClient())
    if result['stop_reason']!='finished': raise SystemExit(1)
''', encoding="utf-8")
    (tmp_path / "pause").write_text("pause on second read")
    project = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(project / "src"), str(project / "tests")]),
           "PYTHONDONTWRITEBYTECODE": "1"}
    process = subprocess.Popen([sys.executable, "-B", str(program), str(tmp_path), run_id], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, env=env)
    try:
        for _ in range(100):
            line = process.stdout.readline()
            assert line, process.stderr.read()
            if line.strip() == "KILL-HERE":
                break
        else:
            pytest.fail("Child did not reach the controlled kill point")
        process.kill()
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    (tmp_path / "pause").unlink()
    resumed = subprocess.run([sys.executable, "-B", str(program), str(tmp_path), run_id], env=env,
                             capture_output=True, text=True, timeout=20)
    assert resumed.returncode == 0, resumed.stdout + resumed.stderr
    assert (tmp_path / "executed.txt").read_text().splitlines() == ["one", "two"]
    assert json.loads((tmp_path / run_id / "trace.json").read_text())["stop_reason"] == "finished"


def test_missing_docker_never_executes_python_on_host(tmp_path):
    with patch.object(sandbox.shutil, "which", return_value=None), patch.object(sandbox.subprocess, "Popen") as process:
        with pytest.raises(ValueError, match="SANDBOX_UNAVAILABLE"):
            sandbox.execute("print('hello')", tmp_path)
        process.assert_not_called()


def test_container_command_has_no_host_home_network_or_socket_mount(tmp_path):
    argv = sandbox.command("docker", "sha256:image", str(tmp_path), "desk-test", "script.py")
    assert argv[argv.index("--network") + 1] == "none"
    assert argv.count("--mount") == 1
    assert "--read-only" in argv and "--cap-drop" in argv and "--security-opt" in argv
    assert not any("docker.sock" in value for value in argv)
    assert argv[-4:] == ["python", "-I", "-B", "script.py"]


def test_lab_refund_is_transactionally_idempotent_and_currency_checked(executor):
    (executor.data_dir / ".desk-harness-lab").write_text("test")
    with sqlite3.connect(executor.data_dir / "orders.db") as db:
        db.execute("CREATE TABLE harness_requests (request_id TEXT PRIMARY KEY, hash TEXT, result TEXT)")
        db.execute("UPDATE orders SET currency='INR', total=20000")
    args = {"order_id": "MS-10422", "amount": 6000, "currency": "INR", "reason": "test", "request_id": "same"}
    first = harness_ops.mutate(executor.data_dir, "refund", args)
    assert harness_ops.mutate(executor.data_dir, "refund", args) == first
    with sqlite3.connect(executor.data_dir / "orders.db") as db:
        assert db.execute("SELECT count(*) FROM harness_requests").fetchone()[0] == 1
    with pytest.raises(ValueError, match="different arguments"):
        harness_ops.mutate(executor.data_dir, "refund", {**args, "amount": 1})
    with pytest.raises(ValueError, match="INR"):
        harness_ops.mutate(executor.data_dir, "refund", {**args, "request_id": "new", "currency": "USD"})


def test_lab_mcp_mutations_are_real_sdk_calls_against_test_copy(executor, tmp_path):
    import asyncio
    from mcp import Client
    (executor.data_dir / ".desk-harness-lab").write_text("test")
    with sqlite3.connect(executor.data_dir / "orders.db") as db:
        db.execute("CREATE TABLE harness_requests (request_id TEXT PRIMARY KEY, hash TEXT, result TEXT)")
        db.execute("UPDATE orders SET currency='INR', total=20000")
    server = harness_ops.server(executor.data_dir, tmp_path / "logs")
    async def check():
        async with Client(server) as client:
            args = {"order_id": "MS-10422", "amount": 6000, "currency": "INR", "reason": "test", "request_id": "sdk-1"}
            first = await client.call_tool("refund", args)
            repeated = await client.call_tool("refund", args)
            assert not first.is_error and first.structured_content == repeated.structured_content
            assert first.structured_content["data"]["money_sent"] is False
            cancelled = await client.call_tool("cancel_order", {"order_id": "MS-10422", "reason": "test", "request_id": "sdk-2"})
            assert not cancelled.is_error and cancelled.structured_content["data"]["status"] == "Cancelled"
            report = await client.call_tool("monthly_orders", {"month": "2026-11"})
            assert not report.is_error
    asyncio.run(check())
    with sqlite3.connect(executor.data_dir / "orders.db") as db:
        assert db.execute("SELECT count(*) FROM harness_requests").fetchone()[0] == 2


def test_stop_hook_checks_draft_order_ids(tmp_path):
    with Session(tmp_path, uuid.uuid4().hex) as session:
        backend = Backend()
        backend.execute = lambda value: {"ok": False, "error": {"code": "ORDER_NOT_FOUND"}}
        runtime = harness.Runtime(backend, session, mode="auto")
        draft = tmp_path / "draft.json"
        draft.write_text(json.dumps({"subject": "MS-99999 apology", "body": "Sorry", "sent": False}))
        evidence = {"ok": True, "data": {"path": str(draft)}}
        file = runtime.work / "evidence/draft.json"
        file.write_text(json.dumps(evidence))
        runtime.state["evidence"].append({"tool": "meridian__draft_email", "file": "evidence/draft.json", "hash": digest(evidence), "ok": True})
        report = runtime.verify()
        assert not report["passed"] and "unknown order" in report["errors"][0]


def test_evidence_tampering_blocks_completion(tmp_path):
    with Session(tmp_path, uuid.uuid4().hex) as session:
        runtime = harness.Runtime(Backend(), session, mode="auto")
        path = runtime.work / "evidence/item.json"
        path.write_text('{"ok":true}')
        runtime.state["evidence"].append({"tool": "read", "file": "evidence/item.json", "hash": "wrong", "ok": True})
        assert not runtime.stop()["passed"]
