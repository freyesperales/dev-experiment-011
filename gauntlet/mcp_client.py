"""A minimal Model Context Protocol client over the stdio transport.

The MCP stdio transport is newline-delimited JSON-RPC 2.0: the client writes
one JSON object per line to the server's stdin and reads one JSON object per
line from its stdout. (Unlike the Streamable-HTTP transport, stdio uses **no**
``Content-Length`` framing.) Anything the server prints that is *not* a JSON-RPC
message on stdout is a transport violation — servers are required to keep logs
on stderr.

We deliberately implement just the slice a conformance auditor needs:

* the ``initialize`` / ``notifications/initialized`` handshake,
* ``tools/list``,
* ``tools/call``,

with per-request timeouts and full capture of stderr and of any non-JSON
stdout noise, so the engine can turn transport misbehaviour into findings.

Reads happen on a background thread feeding a queue. This avoids ``select`` on
pipes (which does not work on Windows) and lets us bound every ``recv`` with a
timeout instead of hanging forever on a wedged server.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
"""Protocol version we advertise. Servers negotiate their own in the reply."""

DEFAULT_TIMEOUT = 15.0


class MCPError(Exception):
    """Base class for client-side transport / protocol failures."""


class MCPTimeout(MCPError):
    """No response arrived for a request within the timeout window."""


class MCPServerCrashed(MCPError):
    """The server process exited before answering (or mid-session)."""


class MCPProtocolError(MCPError):
    """A response violated JSON-RPC framing (bad JSON, missing fields, ...)."""


@dataclass
class JsonRpcErrorObj:
    """A JSON-RPC ``error`` member returned in place of a result."""

    code: int
    message: str
    data: Any = None


@dataclass
class CallOutcome:
    """The complete result of a single ``tools/call``.

    Exactly one of ``result`` / ``error`` is populated when the call completed
    at the protocol level. ``crashed`` / ``timed_out`` / ``non_json_stdout``
    capture transport-level misbehaviour that the engine grades as findings.
    """

    result: dict[str, Any] | None = None
    error: JsonRpcErrorObj | None = None
    crashed: bool = False
    timed_out: bool = False
    non_json_stdout: list[str] = field(default_factory=list)
    stderr_tail: str = ""


class MCPStdioClient:
    """Speaks newline-delimited JSON-RPC to a subprocess MCP server."""

    def __init__(self, command: list[str], timeout: float = DEFAULT_TIMEOUT, cwd: str | None = None):
        if not command:
            raise ValueError("command must be a non-empty argv list")
        self.command = command
        self.timeout = timeout
        self.cwd = cwd
        self._proc: subprocess.Popen[str] | None = None
        self._stdout_q: "queue.Queue[str | None]" = queue.Queue()
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._stderr_lines: list[str] = []
        self._noise: list[str] = []  # non-JSON stdout lines seen
        self._next_id = 0

    # -- lifecycle ------------------------------------------------------
    def __enter__(self) -> "MCPStdioClient":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def start(self) -> None:
        # Text mode with universal newlines: reads normalise \r\n -> \n, and we
        # strip line endings manually as a belt-and-braces measure so a Windows
        # child's CRLF cannot corrupt our newline-delimited JSON framing.
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.cwd,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._pump_stdout, daemon=True)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._pump_stderr, daemon=True)
        self._stderr_reader.start()

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:  # pragma: no cover - very rare
                pass
        self._proc = None

    # -- reader threads -------------------------------------------------
    def _pump_stdout(self) -> None:
        assert self._proc and self._proc.stdout
        for raw in self._proc.stdout:
            line = raw.strip("\r\n")
            if line.strip() == "":
                continue
            self._stdout_q.put(line)
        self._stdout_q.put(None)  # sentinel: stream closed

    def _pump_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        for raw in self._proc.stderr:
            self._stderr_lines.append(raw.rstrip("\r\n"))

    # -- low-level send/recv -------------------------------------------
    def _send(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise MCPServerCrashed("server stdin is not available")
        if proc.poll() is not None:
            raise MCPServerCrashed(f"server exited with code {proc.returncode} before send")
        try:
            proc.stdin.write(json.dumps(message) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise MCPServerCrashed(f"failed to write to server: {exc}") from exc

    def _recv_matching(self, want_id: int, timeout: float) -> dict[str, Any]:
        """Read lines until a response with ``id == want_id`` arrives.

        Notifications and log lines from the server (which carry no matching
        ``id``) are skipped. Non-JSON stdout is recorded as protocol noise and
        skipped. Raises on timeout / crash / malformed framing.
        """
        import time

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPTimeout(f"no response to id={want_id} within {timeout}s")
            try:
                line = self._stdout_q.get(timeout=remaining)
            except queue.Empty:
                raise MCPTimeout(f"no response to id={want_id} within {timeout}s")
            if line is None:
                code = self._proc.returncode if self._proc else None
                raise MCPServerCrashed(f"server closed stdout (exit code {code})")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                self._noise.append(line)
                continue
            if not isinstance(msg, dict):
                self._noise.append(line)
                continue
            if msg.get("id") == want_id and ("result" in msg or "error" in msg):
                return msg
            # A response to a different id, or a notification: ignore & continue.

    def _request(self, method: str, params: dict[str, Any] | None, timeout: float | None = None) -> dict[str, Any]:
        self._next_id += 1
        req_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        return self._recv_matching(req_id, timeout if timeout is not None else self.timeout)

    def _notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    # -- MCP methods ----------------------------------------------------
    def initialize(self) -> dict[str, Any]:
        """Run the initialize handshake; return the server's ``result``."""
        reply = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "gauntlet", "version": "0.1.0"},
            },
        )
        if "error" in reply:
            err = reply["error"]
            raise MCPProtocolError(f"initialize failed: {err}")
        result = reply.get("result")
        if not isinstance(result, dict) or "protocolVersion" not in result:
            raise MCPProtocolError(f"initialize result missing protocolVersion: {result!r}")
        self._notify("notifications/initialized")
        return result

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the ``tools`` array from ``tools/list`` (handles pagination)."""
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(100):  # pagination guard
            params = {"cursor": cursor} if cursor else {}
            reply = self._request("tools/list", params)
            if "error" in reply:
                raise MCPProtocolError(f"tools/list failed: {reply['error']}")
            result = reply.get("result", {})
            batch = result.get("tools", [])
            if not isinstance(batch, list):
                raise MCPProtocolError(f"tools/list returned non-list tools: {batch!r}")
            tools.extend(batch)
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: float | None = None) -> CallOutcome:
        """Call one tool, returning a :class:`CallOutcome`.

        Transport failures are captured in the outcome (not raised) so the
        engine can classify them as findings and keep fuzzing the next case.
        """
        before_noise = len(self._noise)
        try:
            reply = self._request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        except MCPTimeout:
            return CallOutcome(timed_out=True, stderr_tail=self._stderr_tail(), non_json_stdout=self._noise[before_noise:])
        except MCPServerCrashed:
            return CallOutcome(crashed=True, stderr_tail=self._stderr_tail(), non_json_stdout=self._noise[before_noise:])

        noise = self._noise[before_noise:]
        if "error" in reply:
            e = reply["error"]
            err = JsonRpcErrorObj(code=e.get("code", 0), message=e.get("message", ""), data=e.get("data"))
            return CallOutcome(error=err, stderr_tail=self._stderr_tail(), non_json_stdout=noise)
        return CallOutcome(result=reply.get("result"), stderr_tail=self._stderr_tail(), non_json_stdout=noise)

    # -- diagnostics ----------------------------------------------------
    def _stderr_tail(self, n: int = 12) -> str:
        return "\n".join(self._stderr_lines[-n:])

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None


def default_command() -> list[str]:  # pragma: no cover - convenience
    """A sensible python invocation for spawning sibling example servers."""
    return [sys.executable]
