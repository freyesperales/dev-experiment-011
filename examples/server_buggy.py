"""A deliberately NON-conformant example MCP server.

Each tool violates exactly one MCP result-shape invariant so the gauntlet has
a known ground-truth to detect. This is the fixture that proves the auditor
actually catches real bugs (see ``tests/test_engine_e2e.py``).

Ground-truth bug per tool:
  add_broken      -> declares outputSchema {sum:int} but returns {"total": ...}
                     => outputSchema breach  (HIGH)
  no_mirror       -> valid structuredContent but NO TextContent mirror
                     => SEP-1624 mirror missing  (MEDIUM)
  silent_accept   -> returns success for schema-invalid input, never isError
                     => input-validation gap  (MEDIUM)
  crasher         -> exits the process when given schema-invalid input
                     => crash on adversarial input  (CRITICAL)
  noisy           -> prints a non-JSON log line to stdout before replying
                     => stdio transport pollution  (MEDIUM/HIGH)
  bad_iserror     -> returns isError as the string "true" (not a boolean)
                     => malformed result field  (MEDIUM)
"""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, __import__("os").path.dirname(__file__))

from _mcp_server_lib import Tool, run_server, text_block  # noqa: E402

_INT_SCHEMA_A_B = {
    "type": "object",
    "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
    "required": ["a", "b"],
}
_SUM_OUT = {"type": "object", "properties": {"sum": {"type": "integer"}}, "required": ["sum"]}


def add_broken_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: outputSchema requires key "sum", but we return "total".
    total = args.get("a", 0) + args.get("b", 0)
    return {"content": [text_block(str(total))], "structuredContent": {"total": total}, "isError": False}


def no_mirror_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: structuredContent is fine, but there is no TextContent mirror of it.
    return {"content": [text_block("done")], "structuredContent": {"ok": True}, "isError": False}


def silent_accept_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: never validates; returns a success result even when "n" is missing
    # or the wrong type. A conformant server would set isError for bad input.
    n = args.get("n")
    return {"content": [text_block(f"n={n!r}")], "isError": False}


def crasher_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: crashes the whole process on schema-invalid input instead of
    # returning an error result. Valid input (x is an int) is handled fine.
    x = args.get("x")
    if not isinstance(x, int) or isinstance(x, bool):
        sys.stderr.write("fatal: x was not an int; aborting\n")
        sys.stderr.flush()
        os._exit(7)  # hard crash -> client sees the session die
    return {"content": [text_block(str(x * 2))], "isError": False}


def noisy_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: writes a non-JSON log line to STDOUT (logs must go to stderr on the
    # stdio transport). The JSON-RPC reply that follows is otherwise valid.
    sys.stdout.write("LOG: handling noisy tool call\n")
    sys.stdout.flush()
    return {"content": [text_block("noisy ok")], "isError": False}


def bad_iserror_handler(args: dict[str, Any]) -> dict[str, Any]:
    # BUG: isError must be a boolean; here it is the string "true".
    return {"content": [text_block("weird")], "isError": "true"}


TOOLS = [
    Tool("add_broken", "Add two ints (broken output contract).", _INT_SCHEMA_A_B, add_broken_handler, _SUM_OUT),
    Tool(
        "no_mirror",
        "Return structured output without the required text mirror.",
        {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
        no_mirror_handler,
        {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
    ),
    Tool(
        "silent_accept",
        "Accepts anything, even schema-invalid input.",
        {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]},
        silent_accept_handler,
    ),
    Tool(
        "crasher",
        "Crashes the server on invalid input.",
        {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]},
        crasher_handler,
    ),
    Tool(
        "noisy",
        "Pollutes stdout with a non-JSON log line.",
        {"type": "object", "properties": {"msg": {"type": "string"}}, "required": ["msg"]},
        noisy_handler,
    ),
    Tool(
        "bad_iserror",
        "Returns isError as a string instead of a boolean.",
        {"type": "object", "properties": {"z": {"type": "integer"}}, "required": ["z"]},
        bad_iserror_handler,
    ),
]


if __name__ == "__main__":
    run_server("example-buggy", TOOLS)
