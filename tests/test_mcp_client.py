"""Integration tests for the stdio MCP client against the good server."""

from __future__ import annotations

import os
import sys

import pytest

from gauntlet.mcp_client import MCPStdioClient

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "examples")
GOOD = [sys.executable, os.path.join(EXAMPLES, "server_good.py")]


@pytest.fixture()
def client():
    c = MCPStdioClient(GOOD, timeout=15.0)
    c.start()
    try:
        yield c
    finally:
        c.close()


def test_handshake(client):
    info = client.initialize()
    assert info["protocolVersion"]
    assert info["serverInfo"]["name"] == "example-good"


def test_list_tools(client):
    client.initialize()
    tools = client.list_tools()
    names = {t["name"] for t in tools}
    assert {"add", "greet", "clamp"} <= names
    add = next(t for t in tools if t["name"] == "add")
    assert "inputSchema" in add and "outputSchema" in add


def test_call_valid(client):
    client.initialize()
    out = client.call_tool("add", {"a": 2, "b": 3})
    assert out.error is None and not out.crashed and not out.timed_out
    assert out.result["structuredContent"] == {"sum": 5}
    assert out.result["isError"] is False


def test_call_invalid_is_rejected_cleanly(client):
    client.initialize()
    out = client.call_tool("add", {"a": 2})  # missing b
    # good server returns a normal result with isError=True (not a crash)
    assert not out.crashed and not out.timed_out
    assert out.result is not None and out.result.get("isError") is True


def test_unknown_tool_returns_jsonrpc_error(client):
    client.initialize()
    out = client.call_tool("does_not_exist", {})
    assert out.error is not None
    assert out.error.code == -32602


def test_process_is_alive_during_session(client):
    client.initialize()
    assert client.alive
