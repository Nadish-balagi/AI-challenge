"""Generic MCP discovery/dispatch. No Meridian tool names or implementations."""

import asyncio
from concurrent.futures import Future
from contextlib import AsyncExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading

from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
import httpx2
from jsonschema import Draft202012Validator, ValidationError

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT / "mcp_servers.json"


def alias(server, name):
    """Provider-safe, collision-checked names without teaching business names to the host."""
    raw = f"{server}__{name}"
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", raw)
    if clean != raw or len(clean) > 64:
        clean = clean[:51] + "_" + hashlib.sha256(raw.encode()).hexdigest()[:12]
    return clean


class MCPGateway:
    def __init__(self, config=DEFAULT_CONFIG, timeout=300):
        self.config = Path(config)
        self.timeout = timeout
        self.ready = Future()
        self.routes, self.clients, self.inventory, self.definitions = {}, {}, [], []
        self.extra_usage = []

    def __enter__(self):
        self.thread = threading.Thread(target=lambda: asyncio.run(self._serve()), daemon=True)
        self.thread.start()
        try:
            self.ready.result(timeout=self.timeout)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if getattr(self, "loop", None) and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.jobs.put_nowait, None)
        if getattr(self, "thread", None):
            self.thread.join(timeout=3)

    async def _serve(self):
        self.loop, self.jobs = asyncio.get_running_loop(), asyncio.Queue()
        try:
            async with AsyncExitStack() as stack:
                # Enter and close transport cancellation scopes in this same task.
                async with asyncio.timeout(self.timeout):
                    await self._connect(stack)
                self.ready.set_result(True)
                while (job := await self.jobs.get()) is not None:
                    operation, future = job
                    try:
                        result = await asyncio.wait_for(operation(), self.timeout)
                    except Exception as error:
                        if not future.cancelled():
                            future.set_exception(error)
                    else:
                        if not future.cancelled():
                            future.set_result(result)
        except BaseException as error:
            if not self.ready.done():
                self.ready.set_exception(error)

    async def _connect(self, stack):
        config = json.loads(self.config.read_text(encoding="utf-8-sig"))
        servers = config.get("mcpServers", {})
        if not servers:
            raise ValueError("Config needs a nonempty mcpServers object")
        for name, spec in servers.items():
            def expand(value):
                return value.replace("${python}", sys.executable).replace("${project}", str(PROJECT)).replace("${workspace}", str(PROJECT.parent))
            if "url" in spec:
                headers = {}
                if variable := spec.get("token_env"):
                    if not os.getenv(variable):
                        raise ValueError(f"Missing token environment variable: {variable}")
                    headers["Authorization"] = "Bearer " + os.environ[variable]
                http = await stack.enter_async_context(httpx2.AsyncClient(headers=headers,
                    timeout=httpx2.Timeout(30, read=self.timeout)))
                transport = streamable_http_client(spec["url"], http_client=http)
            else:
                env = {}
                for variable in spec.get("env_vars", []):
                    if variable not in os.environ:
                        raise ValueError(f"Missing environment variable: {variable}")
                    env[variable] = os.environ[variable]
                transport = StdioServerParameters(command=expand(spec["command"]),
                    args=[expand(arg) for arg in spec.get("args", [])], env=env, cwd=str(PROJECT))
            client = await stack.enter_async_context(Client(transport))
            if spec.get("required_protocol") and client.protocol_version != spec["required_protocol"]:
                raise ValueError(f"{name}: expected MCP {spec['required_protocol']}, got {client.protocol_version}")
            self.clients[name] = client
            entries = await self._list(client, "tools") if client.server_capabilities.tools is not None else []
            for tool in entries:
                key = alias(name, tool.name)
                if key in self.routes:
                    raise ValueError(f"Duplicate MCP tool alias: {key}")
                self.routes[key] = (client, tool.name)
                self.definitions.append({"name": key, "description": f"Server {name}. " + (tool.description or ""),
                                         "input_schema": tool.input_schema})
            self.inventory.append({"server": name, "protocol_version": client.protocol_version,
                                   "tool_count": len(entries), "tools": [tool.name for tool in entries],
                                   "resources": [str(row.uri) for row in await self._list(client, "resources")]
                                       if client.server_capabilities.resources is not None else [],
                                   "prompts": [row.name for row in await self._list(client, "prompts")]
                                       if client.server_capabilities.prompts is not None else [],
                                   "capabilities": client.server_capabilities.model_dump(mode="json", exclude_none=True)})

    @staticmethod
    async def _list(client, kind):
        rows, cursor, seen = [], None, set()
        while True:
            page = await getattr(client, "list_" + kind)(cursor=cursor)
            rows.extend(getattr(page, kind))
            cursor = page.next_cursor
            if cursor is None:
                return rows
            if cursor in seen:
                raise ValueError("MCP server repeated a pagination cursor")
            seen.add(cursor)

    def read_resource(self, server, uri):
        result = self._submit(lambda: self.clients[server].read_resource(uri))
        return result.model_dump(mode="json", by_alias=True, exclude_none=True)

    def get_prompt(self, server, name, arguments):
        result = self._submit(lambda: self.clients[server].get_prompt(name, arguments))
        return result.model_dump(mode="json", by_alias=True, exclude_none=True)

    def _submit(self, operation):
        future = Future()
        self.loop.call_soon_threadsafe(self.jobs.put_nowait, (operation, future))
        return future.result(timeout=self.timeout)

    def tool_definitions(self):
        # Standard provider tool calling; the remote server validates arguments.
        return self.definitions

    def execute(self, call):
        try:
            client, name = self.routes[call["name"]]
            definition = next(row for row in self.definitions if row["name"] == call["name"])
            Draft202012Validator(definition["input_schema"]).validate(call.get("input", {}))
            result = self._submit(lambda: client.call_tool(name, call.get("input", {})))
            self.extra_usage.extend((result.meta or {}).get("desk/usage", []))
            data = result.structured_content
            if data is None:
                data = {"content": [block.model_dump(mode="json", by_alias=True) for block in result.content]}
            # MCP itself defines isError; application payload shapes need no business-specific handling.
            if result.is_error:
                return {"ok": False, "error": {"code": "MCP_TOOL_ERROR", "message": "Remote tool reported failure", "details": data}}
            return {"ok": True, "data": data}
        except ValidationError as error:
            return {"ok": False, "error": {"code": "MCP_INVALID_ARGUMENTS", "message": error.message}}
        except Exception as error:
            return {"ok": False, "error": {"code": "MCP_CALL_FAILED", "message": str(error)}}

    def report(self):
        serialized = json.dumps(self.definitions, ensure_ascii=False)
        return {"servers": self.inventory, "server_count": len(self.clients), "tool_count": len(self.definitions),
                "tool_schema_characters": len(serialized), "tool_schema_tokens_estimate": (len(serialized) + 3) // 4,
                "estimate_method": "characters / 4, rounded up; not a provider token count",
                "model_requests_during_discovery": 0, "model_tokens_billed_during_discovery": 0}
