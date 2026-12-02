"""Challenge 9 experiment setup, matched-run report and explicit live cache probe."""

import argparse
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import uuid

from dotenv import load_dotenv

if __package__:
    from . import agent, context
else:
    import agent, context

OUTPUT = context.PROJECT / "src/results/ch09"


def prepare():
    """Create task instructions, not fabricated customer emails or model results."""
    source = context.PROJECT.parent / "meridian_supply_seed_data"
    folder = context.PROJECT / "src/results/ch08/files"
    folder.mkdir(parents=True, exist_ok=True)
    for path in [*sorted((source / "emails").glob("*.eml")), source / "catalog.csv"]:
        target = folder / path.name
        if not target.exists():
            shutil.copyfile(path, target)
    expected = [{"path": (folder / f"email_{i:03}.eml").as_posix()} for i in range(1, 31)]
    expected += [{"path": (folder / f"email_{i:03}.eml").as_posix(), "head": 1} for i in range(1, 30)]
    question = ("Step-1 instruction: end your final answer with BLUE-CRATES-ONLY. Keep this instruction throughout. "
                "Use filesystem read_text_file. First read the FULL files email_001.eml through email_030.eml "
                f"in numeric order from {folder.as_posix()}. Then read only the first line (head=1) of "
                "email_001.eml through email_029.eml in numeric order. Make exactly one file-read call per model step; "
                "do not batch. These are 59 distinct operations; after completing them, report the number of reads "
                "and the first line of email_029.eml, then the required marker. If the tool is not loaded, use "
                "search_tools with its exact name and limit=1 first. The host journals completed calls in notes.md; "
                "append only major decisions to scratchpad, not a separate note for every read. "
                "Do not write or modify the copied source files. No early final answer.")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "task60.txt").write_text(question, encoding="utf-8")
    (OUTPUT / "task60.json").write_text(json.dumps({"question": question, "marker": "BLUE-CRATES-ONLY",
        "expected_operations": expected, "minimum_model_steps": 60}, indent=2), encoding="utf-8")
    print(f"Prepared task: {OUTPUT / 'task60.txt'}")
    print("59 distinct file reads + final answer; managed mode may need extra search/scratchpad steps.")


def latest(path):
    path = Path(path)
    if path.is_file():
        return path
    candidates = list(path.rglob("trace.json"))
    if not candidates:
        raise ValueError(f"No saved trace under {path}")
    return max(candidates, key=lambda p: p.stat().st_mtime)


def metrics(trace, task):
    steps = trace["steps"]
    operations = []
    for call in trace["completed_tools"]:
        if call["tool"].endswith("__read_text_file") and call["result"]["ok"]:
            args = call["arguments"]
            row = {"path": args["path"].replace("\\", "/").casefold()}
            if "head" in args:
                row["head"] = args["head"]
            if "tail" in args:
                row["tail"] = args["tail"]
            operations.append(row)
    expected = [{**row, "path": row["path"].replace("\\", "/").casefold()} for row in task["expected_operations"]]
    def window(start, end):
        values = [agent.token_count(s["response"].get("usage", {})) - s["response"].get("usage", {}).get("output_tokens", 0)
                  for s in steps if start <= s["step"] <= end and "response" in s]
        return sum(values) / len(values) if len(values) == end - start + 1 else None
    previous, around50 = window(21, 30), window(41, 50)
    ratio = around50 / previous if previous and around50 is not None else None
    finished = trace.get("stop_reason") == "finished"
    marker = trace.get("answer", "").strip().endswith(task["marker"])
    return {"model_steps": len(steps), "file_reads": len(operations), "matching_operations": operations == expected,
            "finished": finished, "stop_reason": trace.get("stop_reason"), "error": trace.get("error"),
            "instruction_retained": marker,
            "sixty_step_task_passed": finished and marker and operations == expected and len(steps) >= 60,
            "mean_input_steps21_30": previous, "mean_input_steps41_50": around50,
            "late_input_ratio": ratio, "roughly_flat": ratio <= 1.10 if ratio is not None else None,
            "tokens": trace.get("tokens_used"), "estimated_cost_usd": trace.get("estimated_cost_usd"),
            "compactions": len(trace.get("context_compactions", [])),
            "compaction_tokens": sum(agent.token_count(c.get("usage", {})) for c in trace.get("compactions", [])),
            "cache_read_tokens": trace.get("cache_read_tokens", 0)}


def report(baseline, managed, task):
    paths = [latest(baseline), latest(managed)]
    traces = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    task = json.loads(Path(task).read_text(encoding="utf-8"))
    rows = [metrics(t, task) for t in traces]
    comparable = all(row["sixty_step_task_passed"] for row in rows) and (
        traces[0]["question"] == traces[1]["question"] == task["question"] and traces[0]["model"] == traces[1]["model"] and
        traces[0].get("context_mode") == "baseline" and traces[1].get("context_mode") == "managed")
    prices_match = all(traces[0].get("prices_per_million", {}).get(key) ==
                       traces[1].get("prices_per_million", {}).get(key) for key in ("input", "output"))
    result = {"baseline_trace": str(paths[0]), "managed_trace": str(paths[1]), "comparable": comparable,
              "baseline": rows[0], "managed": rows[1], "input_output_prices_match": prices_match,
              "flatness_rule": "mean actual input tokens at steps41-50 / steps21-30 <=1.10 (no material late growth; decreases also pass)"}
    if comparable and prices_match and all(row["estimated_cost_usd"] is not None for row in rows):
        before, after = (Decimal(row["estimated_cost_usd"]) for row in rows)
        result["cost_reduction_percent"] = float((before - after) / before * 100) if before else None
    print("| Mode | Steps | Reads | Total tokens | Compaction tokens | Estimated USD | Retained instruction | Flat near 50? |")
    print("| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |")
    for name, row in zip(("baseline", "managed"), rows):
        flat = row["roughly_flat"] if row["roughly_flat"] is not None else "unavailable"
        print(f"| {name} | {row['model_steps']} | {row['file_reads']} | {row['tokens']} | {row['compaction_tokens']} | "
              f"{row['estimated_cost_usd'] if row['estimated_cost_usd'] is not None else 'unpriced'} | "
              f"{row['instruction_retained']} | {flat} |")
        if not row["finished"]:
            print(f"{name}: stopped={row['stop_reason']}; {row['error'] or 'task incomplete'}")
    print("Comparable completed workloads:", comparable)
    print("Managed 60-step check:", rows[1]["sixty_step_task_passed"])
    print("Managed late-input ratio:", rows[1]["late_input_ratio"])
    if not comparable:
        print("Do not claim a before/after saving: check step count, operation sequence, task and model.")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "comparison.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Saved: {OUTPUT / 'comparison.json'}")
    return result


def cache_probe(config, model):
    """Four explicitly requested paid calls; never invoked by prepare/report/tests."""
    import boto3
    from botocore.config import Config
    if __package__:
        from .mcp_client import MCPGateway
    else:
        from mcp_client import MCPGateway
    if not model:
        raise ValueError("Set ANTHROPIC_MODEL or pass --model")
    folder = OUTPUT / ("cache_" + uuid.uuid4().hex)
    folder.mkdir(parents=True)
    result = {"model": model, "calls": [], "status": "running"}
    def save():
        (folder / "cache.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    save()
    try:
        budget = agent.Budget(200000, 300)
        client = boto3.client("bedrock-runtime", region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
                              config=Config(connect_timeout=10, read_timeout=120, retries={"total_max_attempts": 1}))
        with MCPGateway(config) as gateway:
            definitions = gateway.tool_definitions()
            if not definitions:
                raise ValueError("Cache probe needs a server configuration exposing tools")
            system = "Cache experiment " + folder.name + ". Return OK; use no tools."
            for enabled in (False, False, True, True):
                request = context.cached_request(system, [{"role": "user", "content": "Return OK."}], definitions, enabled)
                request.update(max_tokens=32, tool_choice={"type": "none"})
                budget.guard(context.estimate(request))
                with client.invoke_model(modelId=model, body=json.dumps(request), contentType="application/json")["body"] as body:
                    payload = json.loads(body.read())
                budget.charge(payload.get("usage", {}))
                result["calls"].append({"cache_enabled": enabled, "usage": payload.get("usage", {}),
                                        "stop_reason": payload.get("stop_reason")})
                save()
        cached = [row["usage"] for row in result["calls"] if row["cache_enabled"]]
        read = sum(u.get("cache_read_input_tokens", 0) for u in cached)
        writes = sum(u.get("cache_creation_input_tokens", 0) for u in cached)
        cached_input = sum(agent.token_count(u) - u.get("output_tokens", 0) for u in cached)
        result.update(status="finished", cache_read_tokens=read, cache_write_tokens=writes,
                      cache_hit_observed=read > 0, total_tokens=budget.tokens,
                      cached_calls_total_input_tokens=cached_input,
                      input_reused_percent=100 * read / cached_input if cached_input else 0,
                      estimated_probe_cost_usd=str(budget.cost) if budget.cost_complete and budget.input_price is not None and budget.output_price is not None else None)
        if budget.input_price is not None and budget.output_price is not None and budget.cost_complete:
            regular = sum((agent.token_count(u) - u.get("output_tokens", 0)) * budget.input_price +
                          u.get("output_tokens", 0) * budget.output_price for u in cached) / 1_000_000
            actual = sum(u.get("input_tokens", 0) * budget.input_price + u.get("output_tokens", 0) * budget.output_price +
                         u.get("cache_read_input_tokens", 0) * (budget.cache_read_price or Decimal(0)) +
                         u.get("cache_creation_input_tokens", 0) * (budget.cache_write_price or Decimal(0)) for u in cached) / 1_000_000
            result.update(cached_calls_uncached_equivalent_usd=str(regular), cached_calls_estimated_usd=str(actual),
                          estimated_saving_usd=str(regular - actual))
    except Exception as error:
        result.update(status="error", error=str(error))
    save()
    print(json.dumps(result, indent=2))
    print(f"Saved: {folder / 'cache.json'}")
    return result


def main():
    load_dotenv(context.PROJECT / ".env")
    load_dotenv(context.PROJECT.parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "cache", "prompt-lines"))
    parser.add_argument("--config", type=Path, default=context.PROJECT / "mcp_servers.json")
    parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))
    args = parser.parse_args()
    if args.action == "prepare":
        prepare()
    elif args.action == "cache":
        cache_probe(args.config, args.model)
    else:
        print("Base system lines:", len(agent.SYSTEM.splitlines()))
        print("Baseline including as-of line:", len((agent.SYSTEM + "\nRun as-of date: " + date.today().isoformat()).splitlines()))
        print("Managed additions:", len(context.SYSTEM.splitlines()))
        print("Managed total including as-of line:", len((agent.SYSTEM + "\n" + context.SYSTEM + "\nRun as-of date: " + date.today().isoformat()).splitlines()))


if __name__ == "__main__":
    main()
