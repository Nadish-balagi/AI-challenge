"""Event-backed harness runner. The Challenge 7 loop remains available unchanged."""
from datetime import date
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import re
import time
import uuid

import boto3
from botocore.config import Config
from .agent import Budget, Stop, SYSTEM, PROJECT, bounded_call, token_count
from . import context
from .harness import Runtime, POLICY
from .session import Session, atomic_json, digest

OUTPUT = PROJECT / "src/results/ch10"


def loop(session, gateway, settings, restored=None, client=None, approve=None):
    """Checkpoint phase boundaries; resume pending native tool-result batches first."""
    model, question = settings["model"], settings["question"]
    budget = Budget(settings["max_tokens"], settings["timeout"], settings.get("max_cost"))
    if settings.get("cache") and budget.max_cost is not None and (
            budget.cache_write_price is None or budget.cache_read_price is None):
        raise ValueError("Cached cost limits require cache read/write rates")
    engine = context.ContextEngine(gateway, session.folder, question, settings.get("customer"), settings["as_of"],
                                   settings["context_threshold"], restore=bool(restored))
    runtime = Runtime(engine, session, settings["policy"], settings["mode"], approve=approve)
    runtime.guard = budget.guard
    system = SYSTEM + "\n" + context.SYSTEM + runtime.system() + f"\nRun as-of date: {settings['as_of']}"
    if restored:
        state = restored
        engine.import_state(state["context"])
        runtime.restore(state["runtime"])
        saved = state["budget"]
        budget.tokens, budget.cost = saved["tokens"], Decimal(saved["cost"])
        budget.cache_read_tokens, budget.cache_write_tokens = saved["reads"], saved["writes"]
        budget.cost_complete = saved["complete"]
        for key, value in saved["prices"].items():
            setattr(budget, key, Decimal(value) if value is not None else None)
        trace = state["trace"]
        trace.pop("answer", None)
        trace.pop("error", None)
        trace["stop_reason"] = "running"
        session.event("resumed", pid=os.getpid(), next_step=state["next_step"], phase=state["phase"])
    else:
        trace = {"run_id": session.folder.name, "question": question, "model": model, "steps": [], "completed_tools": [],
                 "as_of": settings["as_of"], "context_mode": "managed", "compactions": [], "stop_reason": "running",
                 "limits": {k: settings[k] for k in ("max_steps", "max_tokens", "timeout")}}
        state = {"settings": settings, "trace": trace, "messages": [{"role": "user", "content": question}],
                 "next_step": 1, "phase": "model", "calls": [], "results": [], "cursor": 0, "seen": [], "finish_repairs": 0}
    trace["pid"] = os.getpid()
    trace["system_prompt_lines"] = len(system.splitlines())
    trace["discovery"] = gateway.report() if hasattr(gateway, "report") else {}

    def note(text):
        print(text, flush=True)
        with (session.folder / "trace.txt").open("a", encoding="utf-8") as file:
            file.write(text + "\n")
            file.flush()
        session.event("trace", text=text)

    def save():
        trace.update(tokens_used=budget.tokens, estimated_cost_usd=str(budget.cost) if
                     budget.input_price is not None and budget.output_price is not None and budget.cost_complete else None,
                     cache_read_tokens=budget.cache_read_tokens, cache_write_tokens=budget.cache_write_tokens,
                     context_compactions=engine.compactions, messages=state["messages"])
        state.update(context=engine.export_state(), runtime=runtime.state,
                     budget={"tokens": budget.tokens, "cost": str(budget.cost), "reads": budget.cache_read_tokens,
                             "writes": budget.cache_write_tokens, "complete": budget.cost_complete,
                             "prices": {k: str(getattr(budget, k)) if getattr(budget, k) is not None else None for k in
                                        ("input_price", "output_price", "cache_read_price", "cache_write_price")}})
        session.checkpoint(state)
        atomic_json(session.folder / "trace.json", trace)

    def invoke(request, key):
        saved = session.find("model_response", key)
        if saved:
            if saved["request_hash"] != digest(request):
                raise ValueError("Recorded model request differs; cannot safely replay")
            payload = saved["payload"]
        else:
            if session.find("model_started", key):
                trace["unconfirmed_prior_model_usage"] = True
                session.event("model_retry_after_interruption", key=key)
            session.event("model_started", key=key, request_hash=digest(request))
            def call():
                response = client.invoke_model(modelId=model, contentType="application/json", accept="application/json", body=json.dumps(request))
                with response["body"] as body:
                    return json.loads(body.read())
            payload = bounded_call(call, budget.deadline - time.monotonic())
            session.event("model_response", key=key, request_hash=digest(request), payload=payload)
        budget.charge(payload.get("usage", {}))
        return payload

    note(f"Agent PID: {os.getpid()} | Run: {session.folder.name} | Harness: {settings['mode']}")
    save()
    try:
        runtime.preflight(question)
        client = client or boto3.client("bedrock-runtime", region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
                                       config=Config(connect_timeout=10, read_timeout=180, retries={"total_max_attempts": 1}))
        while state["next_step"] <= settings["max_steps"]:
            step = state["next_step"]
            budget.guard()
            if state["phase"] == "model":
                compact_calls = 0
                def summarize(request):
                    nonlocal compact_calls
                    compact_calls += 1
                    budget.guard(context.estimate(request))
                    note(f"COMPACTION before step {step}")
                    result = invoke(request, f"compact-{step}-{compact_calls}")
                    trace["compactions"].append({"before_model_step": step, "usage": result.get("usage", {})})
                    return result
                state["messages"] = engine.compact(state["messages"], summarize)
                state["phase"] = "request"
                save()
            if state["phase"] == "request":
                request = context.cached_request(system, state["messages"], runtime.definitions(), settings["cache"])
                estimated = context.estimate(request)
                budget.guard(estimated)
                request["max_tokens"] = min(4096, settings["max_tokens"] - budget.tokens - estimated)
                # Persist the exact request, including signed history and instructions.
                state["request"] = request
                state["phase"] = "invoke"
                save()
            if state["phase"] == "invoke":
                request = state["request"]
                note(f"STEP {step}: calling model, estimated input={context.estimate(request)} tokens")
                payload = invoke(request, f"step-{step}")
                record = {"step": step, "response": payload, "tools": [], "budget_meter": context.meter(request)}
                trace["steps"].append(record)
                state["payload"] = payload
                state["phase"] = "response"
                state.pop("request", None)
                note(f"STEP {step}: tokens={token_count(payload.get('usage', {}))} total={budget.tokens}")
                save()
            if state["phase"] == "response":
                budget.guard()
                payload = state["payload"]
                if payload.get("stop_reason") not in {"end_turn", "tool_use"}:
                    raise Stop("incomplete_model_response")
                content = payload.get("content", [])
                calls = [b for b in content if b.get("type") == "tool_use"]
                state["messages"].append({"role": "assistant", "content": content})
                if not calls:
                    answer = "\n".join(b["text"] for b in content if b.get("type") == "text").strip()
                    if not answer or re.search(r"<\s*(?:invoke|tool_call|tool_use)\b", answer, re.I):
                        raise Stop("invalid_final_answer")
                    report = runtime.stop()
                    budget.guard()
                    if report["passed"]:
                        trace.update(stop_reason="finished", answer=answer, verification=report)
                        state["phase"] = "finished"
                        break
                    if state["finish_repairs"]:
                        trace["verification"] = report
                        raise Stop("verification_failed")
                    state["finish_repairs"] += 1
                    state["messages"].append({"role": "user", "content": "Runtime verification has not passed. " + json.dumps(report) +
                                              " Run verify_task after correcting the issue. If impossible, report incomplete work."})
                    state["next_step"] += 1
                    state["phase"] = "model"
                    save()
                    continue
                ids = [c.get("id") for c in calls]
                previous_ids = {block.get("id") for row in trace["steps"][:-1]
                                for block in row.get("response", {}).get("content", []) if block.get("type") == "tool_use"}
                if not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(ids) or previous_ids.intersection(ids):
                    raise Stop("invalid_tool_call_ids")
                state.update(calls=calls, results=[], cursor=0, phase="tools")
                save()
            if state["phase"] == "tools":
                while state["cursor"] < len(state["calls"]):
                    budget.guard()
                    call = state["calls"][state["cursor"]]
                    key = digest([engine.repeat_key(call), runtime.state["revision"] if call["name"] == "verify_task" else None])
                    if key in state["seen"]:
                        raise Stop("repeated_call")
                    note(f"  START {call['name']} {json.dumps(call.get('input', {}), ensure_ascii=False)}")
                    # Approval intentionally blocks the terminal (Challenge 10 Break It).
                    # Check the budget again after approval before performing the action.
                    runtime.guard = budget.guard
                    result, extras = runtime.execute(call)
                    for usage in extras:
                        budget.charge(usage)
                    actual = session.find("action_finished", call["id"])
                    executed = actual["call"] if actual else call
                    item = {"tool": executed["name"], "arguments": executed.get("input", {}), "result": result,
                            "result_size_bytes": len(json.dumps(result).encode()), "state": "completed"}
                    trace["steps"][-1]["tools"].append(item)
                    trace["completed_tools"].append(item)
                    state["seen"].append(key)
                    state["results"].append({"type": "tool_result", "tool_use_id": call["id"],
                                             "content": json.dumps(result, ensure_ascii=False), "is_error": not result["ok"]})
                    state["cursor"] += 1
                    note(f"  {call['name']} -> {'ok' if result['ok'] else result['error']['code']} ({item['result_size_bytes']} bytes)")
                    save()
                state["messages"].append({"role": "user", "content": state["results"]})
                state["next_step"] += 1
                state["phase"] = "model"
                save()
        else:
            raise Stop("max_steps")
    except (Stop, PermissionError) as error:
        trace["stop_reason"] = "permission_gate" if isinstance(error, PermissionError) else str(error)
        trace["error"] = str(error)
    except Exception as error:
        trace.update(stop_reason="error", error=str(error))
    if trace["stop_reason"] != "finished":
        # Stop callbacks still run on budget/error exits, without scheduling new tools.
        try:
            runtime.stop(trace["stop_reason"])
        except Exception as error:
            session.event("stop_hook_error", message=str(error))
    if "answer" not in trace:
        trace["answer"] = f"Stopped: {trace['stop_reason']}. Completed {len(trace['completed_tools'])} tool calls. Task is incomplete."
        if trace.get("error"):
            trace["answer"] += "\n" + trace["error"]
    session.event("stopped", reason=trace["stop_reason"], answer=trace["answer"])
    note("\n" + trace["answer"])
    note(f"Trace: {session.folder / 'trace.txt'}")
    save()
    return trace


def run(question=None, model=None, *, resume=None, output_dir=OUTPUT, mode="ask-on-write", policy=POLICY,
        config=PROJECT / "mcp_servers.json", max_steps=30, max_tokens=200000, timeout=300, max_cost=None,
        as_of=None, customer=None, context_threshold=2400, cache=True):
    from .mcp_client import MCPGateway
    if max_steps < 1 or max_tokens < 1 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Step/token limits and timeout must be positive")
    if max_cost is not None and (not math.isfinite(max_cost) or max_cost <= 0):
        raise ValueError("Cost limit must be positive and finite")
    run_id = resume or uuid.uuid4().hex
    if resume and not (Path(output_dir) / resume / "events.jsonl").exists():
        raise ValueError("Session not found under --output-dir")
    with Session(output_dir, run_id) as session:
        restored = session.restore() if resume else None
        if resume:
            if not restored:
                raise ValueError("No complete checkpoint is available")
            if restored["phase"] == "finished":
                print("Session already finished.\n" + restored["trace"]["answer"])
                return restored["trace"]
            settings = restored["settings"]
            # Authorization policy and project instructions are operator-controlled
            # files, reloaded on resume. A changed policy invalidates saved grants.
        else:
            if not question or not model:
                raise ValueError("Question and model are required for a new session")
            settings = {"question": question, "model": model, "config": str(Path(config).resolve()),
                        "max_steps": max_steps, "max_tokens": max_tokens, "timeout": timeout, "max_cost": max_cost,
                        "as_of": as_of or date.today().isoformat(), "customer": customer, "context_threshold": context_threshold,
                        "cache": cache, "policy": str(Path(policy).resolve()), "mode": mode}
            date.fromisoformat(settings["as_of"])
        with MCPGateway(settings["config"], timeout=settings["timeout"]) as gateway:
            return loop(session, gateway, settings, restored)
