
import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

import boto3

from dotenv import load_dotenv
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    BotoCoreError,
    ConnectTimeoutError,
    ReadTimeoutError,
    ConnectionClosedError,
    EndpointConnectionError,
)

if __package__:
    from .conversation import start_chat
else:
    from conversation import start_chat

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s"
)

MAX_ATTEMPTS = 3
BASE_DELAY = 1

SYSTEM_PROMPT = """
You are Desk, a helpful AI assistant.
Answer questions clearly and accurately.
If you don't know something, say so.
"""


def calculate_cost(input_tokens, output_tokens):

    input_price = os.getenv("ANTHROPIC_INPUT_PRICE_PER_MILLION")
    output_price = os.getenv("ANTHROPIC_OUTPUT_PRICE_PER_MILLION")

    if not input_price or not output_price:
        return None

    try:
        input_price = float(input_price)
        output_price = float(output_price)

        if input_price < 0 or output_price < 0:
            return None

    except ValueError:
        return None

    input_cost = (input_tokens / 1_000_000) * input_price
    output_cost = (output_tokens / 1_000_000) * output_price

    return input_cost + output_cost


def print_usage(response, latency):

    usage = response.get("usage", {})

    input_tokens = usage.get("input_tokens", 0)
    output_tokens = usage.get("output_tokens", 0)

    cost = calculate_cost(input_tokens, output_tokens)

    print("\n" + "-" * 40)
    print("Usage Information")
    print("-" * 40)

    print(f"Input Tokens  : {input_tokens}")
    print(f"Output Tokens : {output_tokens}")
    print(f"Latency       : {latency:.2f} seconds")

    if cost is not None:
        print(f"Estimated Cost: ${cost:.8f}")
    else:
        print("Estimated Cost: Not configured")

    print("-" * 40)


def ask_model(question, model, temperature=None, system_prompt=SYSTEM_PROMPT, citations=None):

    region = os.getenv("AWS_DEFAULT_REGION", "us-east-1")

    try:
        client = boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(
                connect_timeout=10,
                read_timeout=60,
                retries={"total_max_attempts": 1},
            ),
        )
    except BotoCoreError as error:
        logging.error("AWS client setup failed: %s", error)
        return False

    start_time = time.perf_counter()

    for attempt in range(1, MAX_ATTEMPTS + 1):

        try:

            request_body = {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": 1024,
                "system": system_prompt,
                "messages": [
                    {
                        "role": "user",
                        "content": question
                    }
                ]
            }

            if temperature is not None:
                request_body["temperature"] = temperature

            logging.info(
                "Calling Bedrock model %s in %s (attempt %d/%d); "
                "waiting for response...",
                model, region, attempt, MAX_ATTEMPTS,
            )

            response = client.invoke_model(
                modelId=model,
                contentType="application/json",
                accept="application/json",
                body=json.dumps(request_body)
            )

            result = json.loads(response["body"].read())

            latency = time.perf_counter() - start_time

            answer = "".join(
                block["text"]
                for block in result.get("content", [])
                if block.get("type") == "text"
            )

            if citations is not None:
                if __package__:
                    from .rag import cited_answer
                else:
                    from rag import cited_answer
                answer = cited_answer(answer, citations)

            print("\nMr.N:")
            print(answer)

            print_usage(result, latency)

            return True

        except (
            ConnectTimeoutError,
            ReadTimeoutError,
            ConnectionClosedError,
            EndpointConnectionError,
        ) as error:

            logging.warning(
                "Attempt %d/%d failed: %s",
                attempt,
                MAX_ATTEMPTS,
                error
            )

        except ClientError as error:

            error_code = error.response["Error"]["Code"]

            retryable_errors = (
                "ThrottlingException",
                "TooManyRequestsException",
                "ModelNotReadyException",
                "ServiceUnavailableException",
                "InternalServerException"
            )

            if error_code not in retryable_errors:
                logging.error(
                    "Bedrock error [%s]: %s",
                    error_code,
                    error.response["Error"].get("Message")
                )
                return False

            logging.warning(
                "Attempt %d/%d failed: %s",
                attempt,
                MAX_ATTEMPTS,
                error
            )

        except BotoCoreError as error:

            logging.error("AWS connection error: %s", error)
            return False

        except Exception as error:

            logging.error("Unexpected error: %s", error)
            return False

        if attempt == MAX_ATTEMPTS:

            print(
                "\nError: Request failed after "
                f"{MAX_ATTEMPTS} attempts."
            )

            return False

        wait_time = BASE_DELAY * (2 ** (attempt - 1))

        logging.info(
            "Retrying in %d seconds...",
            wait_time
        )

        time.sleep(wait_time)

    return False


def main():

    parser = argparse.ArgumentParser(
        description="Desk - A simple AI assistant"
    )

    subparsers = parser.add_subparsers(
        dest="command",
        required=True
    )

    ask_parser = subparsers.add_parser(
        "ask",
        help="Ask Desk a question"
    )

    ask_parser.add_argument(
        "question",
        help="Your question for Desk"
    )

    chat_parser = subparsers.add_parser(
        "chat",
        help="Start an interactive conversation"
    )

    project = Path(__file__).resolve().parents[2]
    seed = project.parent / "meridian_supply_seed_data"
    tools_parser = subparsers.add_parser("tools", help="Run one direct model/tool round trip (Challenge 6)")
    tools_parser.add_argument("question")
    tools_parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))
    tools_parser.add_argument("--data-dir", type=Path, default=seed)
    tools_parser.add_argument("--debug", action="store_true", help="Print tool arguments and structured results")
    agent_parser = subparsers.add_parser("agent", help="Run the MCP agent with budgeted context and customer memory")
    agent_parser.add_argument("question", nargs="?")
    agent_parser.add_argument("--question-file", type=Path, help="Read the task from a UTF-8 file")
    agent_parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))
    agent_parser.add_argument("--mcp-config", type=Path, default=project / "mcp_servers.json")
    agent_parser.add_argument("--max-steps", type=int, default=30)
    agent_parser.add_argument("--max-tokens", type=int, default=200000)
    agent_parser.add_argument("--timeout", type=float, default=300, help="Wall-clock deadline in seconds")
    agent_parser.add_argument("--max-cost", type=float, help="Estimated USD cap; requires configured input/output token prices")
    agent_parser.add_argument("--as-of", help="YYYY-MM-DD reference date for delay comparisons (default: local run date)")
    agent_parser.add_argument("--context", choices=("baseline", "managed"), default="managed")
    agent_parser.add_argument("--context-threshold", type=int, default=2400, help="Estimated history-token threshold for compaction")
    agent_parser.add_argument("--customer", help="Explicit customer scope for persistent memory")
    agent_parser.add_argument("--cache", action=argparse.BooleanOptionalAction, default=True, help="Cache stable system/tools prefix")
    agent_parser.add_argument("--output-dir", type=Path, help="Results directory (default ch09; --harness uses ch10)")
    agent_parser.add_argument("--harness", action="store_true", help="Use Challenge 10 permissions, sessions, container execution and verification")
    agent_parser.add_argument("--resume", help="Resume a Challenge 10 Run ID under --output-dir")
    agent_parser.add_argument("--mode", choices=("read-only", "ask-on-write", "auto"), help="Implies --harness; default ask-on-write")
    agent_parser.add_argument("--policy", type=Path, help="Implies --harness; default harness_policy.json")
    report_parser = subparsers.add_parser("context-report", help="Compare saved baseline/managed Challenge 9 traces; no model calls")
    report_parser.add_argument("--baseline", type=Path, required=True)
    report_parser.add_argument("--managed", type=Path, required=True)
    report_parser.add_argument("--task", type=Path, default=project / "src/results/ch09/task60.json")
    ingest_parser = subparsers.add_parser("ingest", help="Build fixed and structured indexes for policies, emails, and catalog")
    ingest_parser.add_argument("--data-dir", type=Path, default=seed)
    ask_parser.add_argument("--debug", action="store_true", help="Show standalone query, selected features, chunks, and ranking scores")
    chat_parser.add_argument("--rag", action="store_true", help="Retrieve policies for each chat question")
    chat_parser.add_argument("--debug", action="store_true", help="Show retrieved chunks in RAG chat")
    extract_parser = subparsers.add_parser("extract", help="Extract schema-validated requests from email files")
    extract_parser.add_argument("--emails-dir", type=Path, default=seed / "emails")
    extract_parser.add_argument("--catalog", type=Path, default=seed / "catalog.csv")
    extract_parser.add_argument("--output", type=Path, default=project / "src/results/ch03/results.jsonl")
    extract_parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))
    accuracy_parser = subparsers.add_parser("accuracy", help="Score saved extraction results without model calls")
    accuracy_parser.add_argument("--results", type=Path, default=project / "src/results/ch03/results.jsonl")
    accuracy_parser.add_argument("--labels", type=Path, default=project / "tests/order_labels.json")
    accuracy_parser.add_argument("--catalog", type=Path, default=seed / "catalog.csv")
    eval_parser = subparsers.add_parser("rag-eval", help="Measure retrieval ablations on the 40-question golden set")
    eval_parser.add_argument("--golden", type=Path, default=project / "tests/rag_golden.json")
    eval_parser.add_argument("--output-dir", type=Path, default=project / "src/results/ch05")
    eval_parser.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))
    eval_parser.add_argument("--judge", action="store_true", help="Also generate answers, judge faithfulness, and prepare five manual checks")
    eval_parser.add_argument("--report", action="store_true", help="Print a saved report without model calls")
    workflow_parser = subparsers.add_parser("workflow", help="Run the durable refund workflow (Challenge 11)")
    workflow_sub = workflow_parser.add_subparsers(dest="workflow_command", required=True)
    workflow_home = project / ".harness/ch11"

    def add_workflow_paths(target):
        target.add_argument("--db", type=Path, default=workflow_home / "workflows.sqlite3")
        target.add_argument("--data-dir", type=Path, default=project / ".harness/data")
        target.add_argument("--outbox", type=Path, default=workflow_home / "outbox")
        target.add_argument("--policy", type=Path, default=project / "harness_policy.json")
        target.add_argument("--llm", choices=("rule", "bedrock"), default="rule")
        target.add_argument("--model", default=os.getenv("ANTHROPIC_MODEL"))

    workflow_start = workflow_sub.add_parser("start", help="Start a refund workflow run")
    workflow_start.add_argument("--request", help="Free-text refund request")
    workflow_start.add_argument("--order", help="Order reference such as MS-99001")
    workflow_start.add_argument("--amount", help="Requested refund amount")
    workflow_start.add_argument("--currency", default="INR")
    workflow_start.add_argument("--reason", default="")
    workflow_start.add_argument("--run-id")
    add_workflow_paths(workflow_start)
    for name, help_text in (("resume", "Resume a durable run"), ("status", "Show one run"),
                            ("timeline", "Show steps and events for one run")):
        command = workflow_sub.add_parser(name, help=help_text)
        command.add_argument("run_id")
        add_workflow_paths(command)
    workflow_approve = workflow_sub.add_parser("approve", help="Approve a paused refund and resume")
    workflow_approve.add_argument("run_id")
    workflow_approve.add_argument("--amount", help="Optional lower approved amount")
    workflow_approve.add_argument("--note", default="")
    add_workflow_paths(workflow_approve)
    workflow_edit = workflow_sub.add_parser("edit", help="Approve a paused refund with a lower amount")
    workflow_edit.add_argument("run_id")
    workflow_edit.add_argument("--amount", required=True)
    workflow_edit.add_argument("--note", default="")
    add_workflow_paths(workflow_edit)
    workflow_reject = workflow_sub.add_parser("reject", help="Reject a paused refund and resume")
    workflow_reject.add_argument("run_id")
    workflow_reject.add_argument("--note", default="")
    add_workflow_paths(workflow_reject)
    workflow_wait = workflow_sub.add_parser("wait", help="Keep a worker alive while a run waits for approval")
    workflow_wait.add_argument("run_id")
    workflow_wait.add_argument("--timeout", type=float, default=3600)
    workflow_wait.add_argument("--poll", type=float, default=2)
    add_workflow_paths(workflow_wait)
    workflow_list = workflow_sub.add_parser("list", help="List durable runs")
    add_workflow_paths(workflow_list)
    workflow_sweep = workflow_sub.add_parser("sweep", help="Mark stale running runs as resumable")
    workflow_sweep.add_argument("--older-than", type=float, default=60)
    add_workflow_paths(workflow_sweep)
    workflow_checks = workflow_sub.add_parser("checks", help="Run Challenge 11 offline checks")
    workflow_checks.add_argument("rest", nargs=argparse.REMAINDER)

    for command_parser in (ask_parser, chat_parser):

        command_parser.add_argument("--profile", choices=("selected", "baseline", "advanced"), default="selected",
                                    help="Use measured accepted features, baseline, or all advanced features")

        command_parser.add_argument(
            "--model",
            default=os.getenv("ANTHROPIC_MODEL"),
            help="Model to use"
        )

        command_parser.add_argument(
            "--temperature",
            type=float,
            default=None,
            help="Temperature for models that support it (omitted by default)"
        )

    args = parser.parse_args()

    if args.command == "context-report":
        if __package__:
            from .context_eval import report
        else:
            from context_eval import report
        try:
            report(args.baseline, args.managed, args.task)
        except (OSError, ValueError, KeyError) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if args.command == "workflow":
        if __package__:
            from . import refund_flow
            from .workflow import StepFailed, format_timeline
            if args.workflow_command == "checks":
                from .workflow_checks import main as checks_main
            else:
                checks_main = None
        else:
            import refund_flow
            from workflow import StepFailed, format_timeline
            if args.workflow_command == "checks":
                from workflow_checks import main as checks_main
            else:
                checks_main = None

        def show(run):
            state = json.loads(run["state"])
            print(f"run {run['run_id']} status={run['status']} next={run['next_node']}")
            print(f"  order={state.get('order_id')} amount={state.get('requested_amount')} "
                  f"currency={state.get('currency')} outcome={state.get('outcome')}")
            print(f"  policy={state.get('policy', {}).get('decision')} draft_version={state.get('draft_version')} "
                  f"refund={bool(state.get('refund'))}")
            if state.get("approved_amount"):
                print(f"  approved_amount={state.get('approved_amount')}")
            if state.get("refund"):
                print(f"  recorded_refund={state['refund'].get('amount')} {state['refund'].get('currency')}")
            if run["status"] == "awaiting_approval":
                pause = state.get("_interrupt", {})
                print(f"  approval required: {pause.get('amount')} {pause.get('currency')} "
                      f"for {pause.get('order_id')} ({pause.get('reason')})")
                print(f"  next: desk workflow approve {run['run_id']} --amount {pause.get('amount')} "
                      f"--note \"checked\"")
            if run["error"]:
                print(f"  error: {run['error'].splitlines()[-1]}")

        try:
            if args.workflow_command == "checks":
                sys.exit(checks_main(args.rest or ["all"]))
            engine = refund_flow.build_engine(db=args.db, data_dir=args.data_dir, outbox=args.outbox,
                                              llm=args.llm, policy_path=args.policy, model=args.model)
            if args.workflow_command == "start":
                if args.request:
                    request = args.request
                elif args.order:
                    request = {"order_id": args.order, "amount": args.amount, "currency": args.currency,
                               "reason": args.reason or "customer requested a refund",
                               "text": f"Refund {args.amount or ''} {args.currency} for order {args.order}: "
                                       f"{args.reason or 'customer requested a refund'}"}
                else:
                    parser.error("Supply --request or --order for workflow start")
                show(engine.start(request, run_id=args.run_id))
            elif args.workflow_command == "resume":
                show(engine.resume(args.run_id))
            elif args.workflow_command == "approve":
                show(engine.decide(args.run_id, "approve", amount=args.amount, note=args.note))
            elif args.workflow_command == "edit":
                show(engine.decide(args.run_id, "approve", amount=args.amount, note=args.note or "amount edited"))
            elif args.workflow_command == "reject":
                show(engine.decide(args.run_id, "reject", note=args.note))
            elif args.workflow_command == "wait":
                deadline = time.monotonic() + args.timeout
                print(f"worker pid={os.getpid()} waiting for run {args.run_id}", flush=True)
                while time.monotonic() < deadline:
                    current = engine.store.get_run(args.run_id)
                    if current["status"] != "awaiting_approval":
                        show(current)
                        break
                    time.sleep(args.poll)
                else:
                    print(f"still awaiting approval: {args.run_id}")
                    sys.exit(2)
            elif args.workflow_command == "status":
                show(engine.store.get_run(args.run_id))
            elif args.workflow_command == "timeline":
                print(format_timeline(engine.timeline(args.run_id)))
            elif args.workflow_command == "list":
                for row in engine.store.runs():
                    print(f"{row['run_id']} {row['status']:<18} {row['workflow']:<8} {row['created_at']} "
                          f"{row['next_node'] or ''}")
            elif args.workflow_command == "sweep":
                found = engine.store.sweep(args.older_than)
                print(f"swept {len(found)} stale run(s)")
                for row in found:
                    print(f"  {row['run_id']} {row['status']}")
        except (OSError, ValueError, ImportError, StepFailed) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if args.command == "agent":
        if args.harness or args.resume or args.mode or args.policy:
            if args.context != "managed":
                parser.error("The harness uses managed context; omit --context baseline.")
            if args.resume and (args.mode or args.policy):
                parser.error("Resume restores its saved mode and policy path. Edit that policy file to change permissions before resuming.")
            if args.resume and (args.question or args.question_file):
                parser.error("--resume restores the saved question; do not supply another question.")
            if not args.resume and bool(args.question) == bool(args.question_file):
                parser.error("Supply a question OR --question-file.")
            try:
                question = args.question_file.read_text(encoding="utf-8-sig") if args.question_file else args.question
                if __package__:
                    from .harness_agent import run
                else:
                    from desk.harness_agent import run
                # Preserve earlier challenges' output defaults; harness runs use ch10.
                output = args.output_dir or project / "src/results/ch10"
                run(question, args.model, resume=args.resume, output_dir=output, mode=args.mode or "ask-on-write", policy=args.policy or project / "harness_policy.json",
                    config=args.mcp_config, max_steps=args.max_steps, max_tokens=args.max_tokens,
                    timeout=args.timeout, max_cost=args.max_cost, as_of=args.as_of, customer=args.customer,
                    context_threshold=args.context_threshold, cache=args.cache)
            except (OSError, ValueError, ImportError) as error:
                logging.error("%s", error)
                sys.exit(1)
            return
        if bool(args.question) == bool(args.question_file):
            parser.error("Supply a question OR --question-file.")
        try:
            question = args.question_file.read_text(encoding="utf-8-sig") if args.question_file else args.question
        except (OSError, UnicodeError) as error:
            parser.error(str(error))
        if not args.model:
            parser.error("Set ANTHROPIC_MODEL or pass --model.")
        if __package__:
            from .agent import run_agent
        else:
            from agent import run_agent
        try:
            run_agent(question, args.model, args.max_steps, args.max_tokens,
                      args.timeout, args.max_cost, args.as_of, args.mcp_config, args.output_dir or project / "src/results/ch09",
                      args.context, args.customer, args.context_threshold, args.cache)
        except (OSError, ValueError, ImportError) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if args.command == "tools":
        if not args.model:
            parser.error("Set ANTHROPIC_MODEL or pass --model.")
        if __package__:
            from .tools import run_tools
        else:
            from tools import run_tools
        try:
            result = run_tools(args.question, args.model, args.debug, args.data_dir)
        except (OSError, ValueError) as error:
            logging.error("%s", error)
            sys.exit(1)
        if not result["ok"]:
            sys.exit(1)
        return

    if args.command == "rag-eval":
        if __package__:
            from .rag_eval import evaluate, print_report
        else:
            from rag_eval import evaluate, print_report
        try:
            if args.report:
                print_report(args.output_dir)
            else:
                if not args.model:
                    parser.error("Set ANTHROPIC_MODEL or pass --model for reranking, rewriting, and judging.")
                evaluate(args.model, args.golden, args.output_dir, args.judge)
        except (OSError, ValueError, BotoCoreError, ClientError) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if args.command == "ingest":
        if __package__:
            from .rag import ingest
        else:
            from rag import ingest
        try:
            ingest(args.data_dir)
        except (OSError, ValueError, BotoCoreError, ClientError) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if args.command in ("extract", "accuracy"):
        if __package__:
            from .structured import run_batch, accuracy_report
        else:
            from structured import run_batch, accuracy_report
        try:
            if args.command == "extract":
                if not args.model:
                    parser.error("Model is missing. Set ANTHROPIC_MODEL or pass --model.")
                run_batch(args.emails_dir, args.catalog, args.output, args.model)
            else:
                accuracy_report(args.results, args.labels, args.catalog)
        except (OSError, ValueError, BotoCoreError, ClientError) as error:
            logging.error("%s", error)
            sys.exit(1)
        return

    if not args.model:
        parser.error(
            "Model is missing. Set ANTHROPIC_MODEL "
            "or pass --model."
        )

    if args.temperature is not None and not 0 <= args.temperature <= 1:
        parser.error(
            "Temperature must be between 0 and 1."
        )

    if args.command == "ask":
        if __package__:
            from .rag import grounded_question, SYSTEM_PROMPT as RAG_PROMPT
        else:
            from rag import grounded_question, SYSTEM_PROMPT as RAG_PROMPT
        try:
            question, citations = grounded_question(args.question, args.debug, model=args.model, profile=args.profile)
            success = ask_model(question, args.model, args.temperature, RAG_PROMPT, citations)
        except (OSError, ValueError, BotoCoreError, ClientError) as error:
            logging.error("%s", error)
            success = False

        if not success:
            sys.exit(1)

    elif args.command == "chat":

        start_chat(
            args.model,
            args.temperature,
            rag=args.rag,
            debug=args.debug,
            profile=args.profile,
        )


if __name__ == "__main__":
    main()
