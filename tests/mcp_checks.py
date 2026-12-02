"""Challenge 8 commands: setup, discovery, direct calls and HTTP permissions. No LLM."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.error
import urllib.request

PROJECT = Path(__file__).resolve().parents[1]
OUTPUT = PROJECT / "src/results/ch08"
sys.path.insert(0, str(PROJECT / "src"))


def response_body(response):
    raw = response.read().decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except ValueError:
        return {"non_json_body": raw[:2000]}


def auth_checks(url):
    read, write = os.environ["MERIDIAN_READ_TOKEN"], os.environ["MERIDIAN_WRITE_TOKEN"]
    cases = [("no token", None, "calculate", {"expression": "2+2"}, 401),
             ("invalid token", "not-a-valid-token", "calculate", {"expression": "2+2"}, 401),
             ("read token, read tool", read, "get_order", {"order_id": "MS-10422"}, 200),
             ("read token, write tool", read, "draft_email", {"to": "REVIEW", "subject": "Scope test", "body": "Must not be saved."}, 403),
             ("write token, write tool", write, "draft_email", {"to": "REVIEW", "subject": "MCP permission test", "body": "Local authorization test. Do not send."}, 200)]
    rows = []
    for number, (label, token, name, arguments, expected) in enumerate(cases, 1):
        body = {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {
            "name": name, "arguments": arguments, "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {}}}}
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call", "Mcp-Name": name}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(url, json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status, result = response.status, response_body(response)
                assert not response.headers.get("Mcp-Session-Id"), "Unexpected HTTP session"
        except urllib.error.HTTPError as error:
            status, result = error.code, response_body(error)
        if status != expected:
            raise SystemExit(f"FAIL {label}: expected HTTP {expected}, received HTTP {status}. "
                             f"Response: {json.dumps(result)}. "
                             "For HTTP 500, inspect the server terminal; restart it after code or .env changes.")
        if expected == 200:
            assert "error" not in result and not result["result"].get("isError"), result
            assert result["result"]["structuredContent"]["ok"], result
        rows.append({"check": label, "status": status, "passed": True, "response": result})
        print(f"{label}: HTTP {status} PASS")
    return {"protocol_version": "2026-07-28", "initialize_requests_sent": 0, "checks": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="Copy seed emails into the third-party server's sandbox")
    parser.add_argument("--five-config", action="store_true", help="Write a config for five filesystem server processes")
    parser.add_argument("--config", type=Path, default=PROJECT / "mcp_servers.json")
    parser.add_argument("--count-tokens", action="store_true", help="Also ask Bedrock CountTokens for schema overhead; no generation")
    parser.add_argument("--auth", metavar="URL", help="Check HTTP 401, read access, 403, and unsent write access")
    parser.add_argument("--call", help="Discovered tool alias, e.g. meridian__get_order")
    parser.add_argument("--arguments", default="{}", help="JSON object of tool/prompt arguments")
    parser.add_argument("--arg", action="append", default=[], help="One key=value argument; repeat as needed (PowerShell friendly)")
    parser.add_argument("--server", default="meridian")
    parser.add_argument("--resource", help="Read one MCP resource URI")
    parser.add_argument("--prompt", help="Render one MCP prompt")
    parser.add_argument("--output", type=Path, default=OUTPUT / "mcp_check.json")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv(PROJECT / ".env")
    load_dotenv(PROJECT.parent / ".env")
    arguments = json.loads(args.arguments)
    for item in args.arg:
        key, value = item.split("=", 1)
        try:
            arguments[key] = json.loads(value)
        except ValueError:
            arguments[key] = value
    if args.prepare:
        folder = OUTPUT / "files"
        folder.mkdir(parents=True, exist_ok=True)
        emails = sorted((PROJECT.parent / "meridian_supply_seed_data/emails").glob("*.eml"))
        if not emails:
            raise ValueError("No seed emails found")
        for source in emails:
            target = folder / source.name
            if not target.exists():
                shutil.copyfile(source, target)
        print(f"Prepared {len(emails)} email copies: {folder}")
        return
    if args.five_config:
        spec = json.loads((PROJECT / "mcp_servers.json").read_text())["mcpServers"]["filesystem"]
        config = {"mcpServers": {f"files{i}": spec for i in range(1, 6)}}
        OUTPUT.mkdir(parents=True, exist_ok=True)
        path = OUTPUT / "five_servers.json"
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        print(f"Saved: {path}")
        return
    if args.auth:
        result = auth_checks(args.auth)
    else:
        from desk.mcp_client import MCPGateway
        with MCPGateway(args.config) as gateway:
            result = {"discovery": gateway.report()}
            if args.count_tokens:
                import boto3
                from botocore.config import Config
                base = {"anthropic_version": "bedrock-2023-05-31", "max_tokens": 1,
                        "messages": [{"role": "user", "content": "."}]}
                def count(body):
                    return client.count_tokens(modelId=model, input={"invokeModel": {"body": json.dumps(body).encode()}})["inputTokens"]
                try:
                    client = boto3.client("bedrock-runtime", region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
                                          config=Config(connect_timeout=10, read_timeout=30, retries={"total_max_attempts": 1}))
                    model = os.environ["ANTHROPIC_MODEL"]
                    without = count(base)
                    with_tools = count({**base, "tools": gateway.tool_definitions(), "tool_choice": {"type": "auto"}})
                    result["provider_token_measurement"] = {"status": "measured", "model": model,
                        "without_tools": without, "with_tools": with_tools, "tool_overhead_tokens": with_tools - without,
                        "method": "Bedrock CountTokens difference with identical '.' placeholder, before a real user task"}
                except Exception as error:
                    result["provider_token_measurement"] = {"status": "unavailable", "error": str(error),
                        "note": "Only the character-based estimate is available; do not report it as an exact token count"}
            if args.call:
                result["tool_result"] = gateway.execute({"name": args.call, "input": arguments})
            if args.resource:
                result["resource_result"] = gateway.read_resource(args.server, args.resource)
            if args.prompt:
                result["prompt_result"] = gateway.get_prompt(args.server, args.prompt, arguments)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        if args.call and not result["tool_result"]["ok"]:
            raise RuntimeError("Tool call failed; see printed structured error")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved: {args.output}")


if __name__ == "__main__":
    main()
