"""A fully conformant example MCP server. Running gauntlet against it should
produce a perfect score with zero findings.

    python examples/server_good.py        # (spawned by gauntlet, speaks stdio)

Every tool here:
* validates its own arguments and returns ``isError`` cleanly on bad input,
* returns a well-formed ``content`` array,
* when it declares an ``outputSchema``, returns ``structuredContent`` that
  conforms AND mirrors it into a TextContent block (SEP-1624).
"""

from __future__ import annotations

import sys
from typing import Any

# Make sibling module importable when run as a script.
sys.path.insert(0, __import__("os").path.dirname(__file__))

from _mcp_server_lib import Tool, error_result, ok_result, run_server, structured_result  # noqa: E402


def _require(args: dict[str, Any], key: str, types: tuple[type, ...]) -> Any:
    if key not in args:
        raise KeyError(f"missing required argument {key!r}")
    val = args[key]
    if not isinstance(val, types):
        raise TypeError(f"argument {key!r} has wrong type")
    return val


def add_handler(args: dict[str, Any]) -> dict[str, Any]:
    # additionalProperties is false in the schema, so a conformant server
    # rejects unknown keys rather than silently ignoring them.
    extra = set(args) - {"a", "b"}
    if extra:
        return error_result(f"unexpected arguments: {sorted(extra)}")
    try:
        a = _require(args, "a", (int,))
        b = _require(args, "b", (int,))
        if isinstance(a, bool) or isinstance(b, bool):
            return error_result("a and b must be integers, not booleans")
    except (KeyError, TypeError) as exc:
        return error_result(str(exc))
    return structured_result({"sum": a + b})


def greet_handler(args: dict[str, Any]) -> dict[str, Any]:
    try:
        name = _require(args, "name", (str,))
    except (KeyError, TypeError) as exc:
        return error_result(str(exc))
    formal = args.get("formal", False)
    if not isinstance(formal, bool):
        return error_result("formal must be a boolean")
    greeting = f"Good day, {name}." if formal else f"Hi {name}!"
    return ok_result(greeting)


def clamp_handler(args: dict[str, Any]) -> dict[str, Any]:
    try:
        value = _require(args, "value", (int, float))
        lo = _require(args, "lo", (int, float))
        hi = _require(args, "hi", (int, float))
    except (KeyError, TypeError) as exc:
        return error_result(str(exc))
    if any(isinstance(x, bool) for x in (value, lo, hi)):
        return error_result("numeric arguments must not be booleans")
    if lo > hi:
        return error_result("lo must be <= hi")
    clamped = max(lo, min(hi, value))
    return structured_result({"clamped": float(clamped)})


TOOLS = [
    Tool(
        name="add",
        description="Add two integers and return their sum.",
        input_schema={
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
            "additionalProperties": False,
        },
        output_schema={
            "type": "object",
            "properties": {"sum": {"type": "integer"}},
            "required": ["sum"],
        },
        handler=add_handler,
    ),
    Tool(
        name="greet",
        description="Greet a person, optionally formally.",
        input_schema={
            "type": "object",
            "properties": {"name": {"type": "string", "minLength": 1}, "formal": {"type": "boolean"}},
            "required": ["name"],
        },
        handler=greet_handler,
    ),
    Tool(
        name="clamp",
        description="Clamp value into the inclusive range [lo, hi].",
        input_schema={
            "type": "object",
            "properties": {
                "value": {"type": "number"},
                "lo": {"type": "number"},
                "hi": {"type": "number"},
            },
            "required": ["value", "lo", "hi"],
        },
        output_schema={
            "type": "object",
            "properties": {"clamped": {"type": "number"}},
            "required": ["clamped"],
        },
        handler=clamp_handler,
    ),
]


if __name__ == "__main__":
    run_server("example-good", TOOLS)
