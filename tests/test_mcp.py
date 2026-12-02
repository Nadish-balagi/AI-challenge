"""SDK integration tests; no AWS/model calls or network package downloads."""

import asyncio
import json
from pathlib import Path
import sys
from importlib.metadata import version

import pytest

pytest.importorskip("mcp", reason="Install the Challenge 8 dependencies first")
if tuple(map(int, version("mcp").split(".")[:2])) < (2, 3):
    pytest.skip("MCP SDK >=2.3 is required", allow_module_level=True)
from mcp import Client
from mcp.server import MCPServer
import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from desk import mcp_client, mcp_server
from test_tools import executor


def test_server_tools_resources_prompt_and_errors(executor, tmp_path):
    policies = executor.data_dir / "policies"
    policies.mkdir()
    (policies / "returns.md").write_text("# Returns\nUnopened goods: 30 days.")
    server = mcp_server.create_server(executor.data_dir, tmp_path / "outbox", tmp_path / "logs")

    async def check():
        async with Client(server) as client:
            assert client.protocol_version == "2026-07-28"
            listing = await client.list_tools()
            assert {tool.name for tool in listing.tools} == set(mcp_server.SCOPES)
            found = await client.call_tool("get_order", {"order_id": "MS-10422"})
            assert found.structured_content["data"]["order"]["id"] == "MS-10422"
            missing = await client.call_tool("get_order", {"order_id": "MS-99999"})
            assert missing.is_error
            invalid = await client.call_tool("draft_email", {"to": "x\nBcc: y", "subject": "test", "body": "test"})
            assert invalid.is_error and not list((tmp_path / "outbox").rglob("*.json"))
            resources = await client.list_resources()
            assert str(resources.resources[0].uri) == "meridian://policies/returns.md"
            text = await client.read_resource(str(resources.resources[0].uri))
            assert "30 days" in text.contents[0].text
            prompt = await client.get_prompt("delay-apology", {"order_id": "MS-10422"})
            assert "MS-10422" in prompt.messages[0].content.text
            draft = await client.call_tool("draft_email", {"to": "REVIEW", "subject": "test", "body": "Do not send."})
            data = draft.structured_content["data"]
            assert json.loads(Path(data["path"]).read_text())["sent"] is False
    asyncio.run(check())


def test_http_is_self_contained_and_enforces_scopes(executor, tmp_path):
    server = mcp_server.create_server(executor.data_dir, tmp_path / "outbox", tmp_path / "logs")
    app = mcp_server.create_http_app(server, "test-read-only", "test-write-access")

    async def check():
        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as client:
                def request(name, arguments):
                    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                        "name": name, "arguments": arguments, "_meta": {
                            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                            "io.modelcontextprotocol/clientCapabilities": {}}}}
                headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2026-07-28",
                           "Mcp-Method": "tools/call", "Mcp-Name": "calculate"}
                body = request("calculate", {"expression": "2+2"})
                assert (await client.post("/mcp", json=body, headers=headers)).status_code == 401
                headers["Authorization"] = "Bearer wrong"
                assert (await client.post("/mcp", json=body, headers=headers)).status_code == 401
                headers["Authorization"] = "Bearer test-read-only"
                response = await client.post("/mcp", json=body, headers=headers)
                assert response.status_code == 200, response.text
                assert "mcp-session-id" not in response.headers
                assert response.json()["result"]["structuredContent"]["data"]["result"] == "4"
                headers["Mcp-Name"] = "draft_email"
                body = request("draft_email", {"to": "REVIEW", "subject": "test", "body": "test"})
                assert (await client.post("/mcp", json=body, headers=headers)).status_code == 403
                assert not list((tmp_path / "outbox").rglob("*.json"))
                headers["Authorization"] = "Bearer test-write-access"
                response = await client.post("/mcp", json=body, headers=headers)
                assert response.status_code == 200 and not response.json()["result"].get("isError"), response.text
                assert len(list((tmp_path / "outbox").rglob("*.json"))) == 1
    asyncio.run(check())


def test_gateway_uses_unknown_tools_and_returns_errors(tmp_path, monkeypatch):
    """A completely different server needs no registry or agent changes."""
    server = MCPServer("unseen-example")

    @server.tool()
    def echo_experiment(value: str) -> str:
        return value

    # Exercise the real gateway lifecycle in-process, without spawning/installing a package.
    class LocalGateway(mcp_client.MCPGateway):
        async def _connect(self, stack):
            client = await stack.enter_async_context(Client(server))
            listing = await client.list_tools()
            self.clients["unseen"] = client
            self.routes["unseen__echo_experiment"] = (client, listing.tools[0].name)
            self.definitions = [{"name": "unseen__echo_experiment", "input_schema": listing.tools[0].input_schema}]

    with LocalGateway(timeout=10) as gateway:
        result = gateway.execute({"name": "unseen__echo_experiment", "input": {"value": "original instruction"}})
        assert result["ok"] and "original instruction" in json.dumps(result)
        invalid = gateway.execute({"name": "unseen__echo_experiment", "input": {"value": 42}})
        assert invalid["error"]["code"] == "MCP_INVALID_ARGUMENTS"
        assert not gateway.execute({"name": "missing", "input": {}})["ok"]
        assert gateway.report()["model_requests_during_discovery"] == 0
    assert not gateway.thread.is_alive()
