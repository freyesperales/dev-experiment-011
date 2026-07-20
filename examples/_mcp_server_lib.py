"""A tiny, dependency-free MCP stdio server framework for the examples.

This exists so the example servers (``server_good.py`` / ``server_buggy.py``)
share one honest handshake implementation and differ *only* in their tool
behaviour. It is intentionally separate from the ``gauntlet`` package: the
system-under-test must not import the auditor.

The framework speaks newline-delimited JSON-RPC 2.0 on stdio and dispatches
``initialize``, ``notifications/initialized``, ``tools/list`` and
``tools/call``. Tool handlers return the **raw** ``result`` object, which lets a
deliberately buggy server emit malformed shapes on purpose.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, Callable

PROTOCOL_VERSION = "2025-06-18"

Handler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Handler
    output_schema: dict[str, Any] | None = None

    def descriptor(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }
        if self.output_schema is not None:
            d["outputSchema"] = self.output_schema
        return d


# -- content-block helpers (used by conformant handlers) ----------------
def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def ok_result(content_text: str) -> dict[str, Any]:
    """A conformant success result with a single text content block."""
    return {"content": [text_block(content_text)], "isError": False}


def structured_result(structured: Any, *, mirror: bool = True) -> dict[str, Any]:
    """A conformant result carrying ``structuredContent``.

    Per SEP-1624 the serialized JSON is also mirrored into a TextContent block
    for pre-structuredContent clients; ``mirror=False`` lets a buggy server
    skip that on purpose.
    """
    content = [text_block(json.dumps(structured))] if mirror else []
    if not content:
        content = [text_block("(structured output)")]
    return {"content": content, "structuredContent": structured, "isError": False}


def error_result(message: str) -> dict[str, Any]:
    """A conformant tool-execution error (isError=true, not a JSON-RPC error)."""
    return {"content": [text_block(message)], "isError": True}


class Server:
    """A minimal MCP stdio server. Register tools, then :meth:`run`."""

    def __init__(self, name: str, tools: list[Tool]):
        self.name = name
        self.tools = {t.name: t for t in tools}

    # -- wire I/O -------------------------------------------------------
    def _write(self, message: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()

    def _reply(self, req_id: Any, result: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _error(self, req_id: Any, code: int, message: str) -> None:
        self._write({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    # -- dispatch -------------------------------------------------------
    def run(self) -> None:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # a conformant server ignores unparseable input silently
            self._dispatch(msg)

    def _dispatch(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            self._reply(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": self.name, "version": "0.1.0"},
                },
            )
        elif method == "notifications/initialized":
            return  # notification: no response
        elif method == "tools/list":
            self._reply(req_id, {"tools": [t.descriptor() for t in self.tools.values()]})
        elif method == "tools/call":
            self._handle_call(msg)
        elif req_id is not None:
            self._error(req_id, -32601, f"method not found: {method}")

    def _handle_call(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        params = msg.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = self.tools.get(name)
        if tool is None:
            self._error(req_id, -32602, f"unknown tool: {name}")
            return
        # The handler decides the result shape (buggy servers may misbehave, or
        # even raise / exit to simulate a crash). We surface uncaught handler
        # errors as a JSON-RPC error only for the *good* server via its own
        # try/except inside the handler; here we let exceptions propagate so a
        # crash truly crashes, which is what a crash-conformance test needs.
        result = tool.handler(arguments)
        self._reply(req_id, result)


def run_server(name: str, tools: list[Tool]) -> None:  # pragma: no cover - entrypoint
    Server(name, tools).run()
