"""Meridian operations over MCP stdio or authenticated Streamable HTTP."""

import argparse
import hmac
import json
import os
from pathlib import Path
import uuid

from dotenv import load_dotenv
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
import uvicorn

from .operations import MeridianExecutor, OUTBOX
from . import tools

READ = "meridian:read"
WRITE = "meridian:write"
SCOPES = {name: WRITE if name == "draft_email" else READ for name in MeridianExecutor.definitions}
OUTPUT = tools.PROJECT / "src/results/ch08"


class BearerScopes(BaseHTTPMiddleware):
    """Local pre-issued tokens; not an OAuth issuer or interactive login flow."""

    def __init__(self, app, read_token, write_token):
        super().__init__(app)
        if not read_token or not write_token or read_token == write_token:
            raise ValueError("Set distinct, nonempty MERIDIAN_READ_TOKEN and MERIDIAN_WRITE_TOKEN")
        self.read_token, self.write_token = read_token, write_token

    async def dispatch(self, request, call_next):
        value = request.headers.get("authorization", "")
        token = value[7:] if value.startswith("Bearer ") else ""
        scopes = set()
        if hmac.compare_digest(token.encode(), self.read_token.encode()):
            scopes = {READ}
        elif hmac.compare_digest(token.encode(), self.write_token.encode()):
            scopes = {READ, WRITE}
        if not scopes:
            return JSONResponse({"error": "invalid_token"}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="meridian-ops"'})
        if request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, UnicodeDecodeError):
                return JSONResponse({"error": "invalid_json"}, status_code=400)
            if not isinstance(body, dict):
                return JSONResponse({"error": "expected_single_jsonrpc_message"}, status_code=400)
            if isinstance(body, dict) and body.get("method") == "tools/call":
                params = body.get("params") or {}
                name = params.get("name") if isinstance(params, dict) else None
                if not isinstance(name, str):
                    return JSONResponse({"error": "invalid_tool_name"}, status_code=400)
                if SCOPES.get(name, READ) not in scopes:
                    return JSONResponse({"error": "insufficient_scope", "required_scope": WRITE}, status_code=403,
                                        headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{WRITE}"'})
        return await call_next(request)


def create_server(data_dir=tools.DATA, outbox=OUTBOX, output_dir=OUTPUT, model=None):
    server = MCPServer("meridian-ops", version="0.1.0", instructions=(
        "Meridian's local seeded records, not live tracking or warehouse inventory. "
        "Stock must cover the ordered quantity. Drafts are local files and are never sent. "
        "Missing recipient addresses need review. Do not invent policy clauses."
    ))
    data_dir, outbox, output_dir = Path(data_dir), Path(outbox), Path(output_dir)

    def execute(name, arguments):
        executor = MeridianExecutor(model or os.getenv("ANTHROPIC_MODEL"), data_dir,
                                 output_dir / "server_calls.jsonl", uuid.uuid4().hex, outbox=outbox)
        result = executor.execute({"id": uuid.uuid4().hex, "name": name, "input": arguments})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
                              structured_content=result, is_error=not result["ok"],
                              _meta={"desk/usage": executor.extra_usage})

    def check_stock(sku: str) -> CallToolResult:
        return execute("check_stock", {"sku": sku})

    def get_order(order_id: str) -> CallToolResult:
        return execute("get_order", {"order_id": order_id})

    def search_catalog(query: str, filters: tools.CatalogFilters | None = None) -> CallToolResult:
        return execute("search_catalog", {"query": query, "filters": filters.model_dump() if filters else {}})

    def calculate(expression: str) -> CallToolResult:
        return execute("calculate", {"expression": expression})

    def search_policies(query: str) -> CallToolResult:
        return execute("search_policies", {"query": query})

    def list_orders(customer: str, as_of: str, min_delay_days: int = 5, offset: int = 0, limit: int = 20) -> CallToolResult:
        return execute("list_orders", {"customer": customer, "as_of": as_of, "min_delay_days": min_delay_days,
                                       "offset": offset, "limit": limit})

    def draft_email(to: str, subject: str, body: str) -> CallToolResult:
        return execute("draft_email", {"to": to, "subject": subject, "body": body})

    for function in (check_stock, get_order, search_catalog, calculate, search_policies, list_orders, draft_email):
        name = function.__name__
        server.add_tool(function, name=name,
                        description=MeridianExecutor.definitions[name][1] + f" HTTP scope: {SCOPES[name]}.",
                        annotations=ToolAnnotations(read_only_hint=SCOPES[name] == READ,
                                                    destructive_hint=False, open_world_hint=False))

    # Enumerate only real policy files; URIs cannot escape this allow-list.
    for path in sorted((data_dir / "policies").glob("*.md")):
        def reader(file):
            def read() -> str:
                return file.read_text(encoding="utf-8")
            return read
        server.resource(f"meridian://policies/{path.name}", name=path.name, mime_type="text/markdown")(reader(path))

    @server.prompt(name="delay-apology")
    def delay_apology(order_id: str) -> str:
        """Read an order, check its items and policy, then save an unsent apology draft."""
        tools.OrderArgs(order_id=order_id)
        return (f"Get order {order_id}, check stock for its items, and save one short apology draft "
                "quoting a relevant retrieved policy clause with its citation. "
                "Mark missing recipient addresses for review. Send nothing.")

    return server


def create_http_app(server, read_token=None, write_token=None):
    read_token = read_token or os.getenv("MERIDIAN_READ_TOKEN")
    write_token = write_token or os.getenv("MERIDIAN_WRITE_TOKEN")
    if not read_token or not write_token or read_token == write_token:
        raise ValueError("Set distinct, nonempty MERIDIAN_READ_TOKEN and MERIDIAN_WRITE_TOKEN, then restart the server")
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    app.add_middleware(BearerScopes, read_token=read_token, write_token=write_token)
    return app


def main():
    load_dotenv(tools.PROJECT / ".env")
    load_dotenv(tools.PROJECT.parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transport", choices=("stdio", "http"), default="stdio")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", type=Path, default=tools.DATA)
    args = parser.parse_args()
    server = create_server(args.data_dir)
    if args.transport == "http":
        uvicorn.run(create_http_app(server), host="127.0.0.1", port=args.port)
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
