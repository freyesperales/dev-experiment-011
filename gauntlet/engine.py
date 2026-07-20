"""The conformance engine: run each tool through the gauntlet and grade it.

For every tool advertised by a server we:

1. generate schema-valid and schema-invalid argument objects (``generator``),
2. execute each one over real MCP stdio (``mcp_client``), one fresh session
   per tool so a tool that crashes the process cannot poison its siblings,
3. check the live response against MCP's result-shape invariants and grade
   any violation as a :class:`Finding`.

The invariants encoded here are exactly the ones the spec places on servers
(and that no static analyzer can verify, because they are about *runtime
behaviour*):

* **valid input must not crash the transport** — no dead process, no timeout,
  no unparseable stdout. (CRITICAL)
* **result must be well-formed** — a ``content`` array of typed blocks;
  ``isError`` boolean if present. (HIGH / MEDIUM)
* **declared outputSchema must be honoured** — on a non-error result,
  ``structuredContent`` must be present and must validate. (HIGH)
* **structuredContent must be mirrored** into a TextContent block per
  SEP-1624. (MEDIUM)
* **schema-invalid input must be rejected**, via a JSON-RPC error or
  ``isError: true`` — not silently accepted. (MEDIUM)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

from .generator import TestCase, generate_cases
from .jsonschema_mini import Validator
from .mcp_client import CallOutcome, MCPStdioClient


class Severity(IntEnum):
    INFO = 0
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4

    @property
    def label(self) -> str:
        return self.name


# Point penalty applied to a tool's 0-100 score for one finding of each level.
_PENALTY = {
    Severity.INFO: 0,
    Severity.LOW: 2,
    Severity.MEDIUM: 6,
    Severity.HIGH: 15,
    Severity.CRITICAL: 40,
}


@dataclass
class Finding:
    tool: str
    severity: Severity
    code: str
    message: str
    case: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "severity": self.severity.label,
            "code": self.code,
            "message": self.message,
            "case": self.case,
            "detail": self.detail,
        }


@dataclass
class ToolReport:
    name: str
    cases_run: int = 0
    findings: list[Finding] = field(default_factory=list)
    has_output_schema: bool = False
    skipped_reason: str = ""

    @property
    def score(self) -> int:
        penalty = sum(_PENALTY[f.severity] for f in self.findings)
        return max(0, 100 - penalty)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "cases_run": self.cases_run,
            "score": self.score,
            "has_output_schema": self.has_output_schema,
            "skipped_reason": self.skipped_reason,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass
class AuditReport:
    server_command: list[str]
    tools: list[ToolReport] = field(default_factory=list)
    server_info: dict[str, Any] = field(default_factory=dict)
    protocol_version: str = ""
    error: str = ""

    @property
    def all_findings(self) -> list[Finding]:
        return [f for t in self.tools for f in t.findings]

    @property
    def score(self) -> int:
        if not self.tools:
            return 0 if self.error else 100
        return round(sum(t.score for t in self.tools) / len(self.tools))

    def max_severity(self) -> Severity | None:
        sev = [f.severity for f in self.all_findings]
        return max(sev) if sev else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_command": self.server_command,
            "server_info": self.server_info,
            "protocol_version": self.protocol_version,
            "score": self.score,
            "error": self.error,
            "tools": [t.to_dict() for t in self.tools],
        }


# -- content-block validation ------------------------------------------
_VALID_BLOCK_TYPES = {"text", "image", "audio", "resource", "resource_link"}


def _check_content_array(content: Any) -> str | None:
    """Return an error string if ``content`` is not a valid content array."""
    if not isinstance(content, list):
        return f"'content' must be an array, got {type(content).__name__}"
    for i, block in enumerate(content):
        if not isinstance(block, dict):
            return f"content[{i}] is not an object"
        btype = block.get("type")
        if not isinstance(btype, str):
            return f"content[{i}] missing string 'type'"
        if btype not in _VALID_BLOCK_TYPES:
            return f"content[{i}] has unknown type {btype!r}"
        if btype == "text" and not isinstance(block.get("text"), str):
            return f"content[{i}] is a text block without a string 'text'"
    return None


def _structured_mirrored(structured: Any, content: list[dict[str, Any]]) -> bool:
    """True if a text block contains the serialized JSON of ``structured``.

    We accept any text block whose parsed JSON is structurally equal to
    ``structured`` (whitespace / key-order independent), which is what
    SEP-1624 backward-compat requires.
    """
    for block in content:
        if block.get("type") != "text":
            continue
        raw = block.get("text")
        if not isinstance(raw, str):
            continue
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if parsed == structured:
            return True
    return False


class ConformanceEngine:
    """Drives a server through the gauntlet and produces an :class:`AuditReport`."""

    def __init__(self, command: list[str], timeout: float = 15.0, seed: int = 1729, cwd: str | None = None):
        self.command = command
        self.timeout = timeout
        self.seed = seed
        self.cwd = cwd

    def run(self) -> AuditReport:
        report = AuditReport(server_command=self.command)
        # Session 1: handshake + discover tools.
        try:
            with MCPStdioClient(self.command, timeout=self.timeout, cwd=self.cwd) as client:
                init = client.initialize()
                report.server_info = init.get("serverInfo", {})
                report.protocol_version = init.get("protocolVersion", "")
                tools = client.list_tools()
        except Exception as exc:  # noqa: BLE001 - report, never propagate
            report.error = f"handshake/discovery failed: {type(exc).__name__}: {exc}"
            return report

        for tool in tools:
            report.tools.append(self._audit_tool(tool))
        return report

    # -- per-tool -------------------------------------------------------
    def _audit_tool(self, tool: dict[str, Any]) -> ToolReport:
        name = tool.get("name", "<unnamed>")
        tr = ToolReport(name=name)
        input_schema = tool.get("inputSchema") or {"type": "object"}
        output_schema = tool.get("outputSchema")
        tr.has_output_schema = output_schema is not None
        out_validator = Validator(output_schema) if isinstance(output_schema, dict) else None

        cases = generate_cases(input_schema, seed=self.seed)
        # Run valid cases before adversarial ones so we confirm baseline
        # behaviour before we try to break the server.
        cases.sort(key=lambda c: (not c.expect_valid, c.name))

        # Fresh session per tool: isolates crashes.
        try:
            client = MCPStdioClient(self.command, timeout=self.timeout, cwd=self.cwd)
            client.start()
            client.initialize()
        except Exception as exc:  # noqa: BLE001
            tr.skipped_reason = f"could not open session: {exc}"
            return tr

        try:
            for case in cases:
                tr.cases_run += 1
                outcome = client.call_tool(name, case.arguments, timeout=self.timeout)
                crashed = self._grade(tr, name, case, outcome, out_validator, tool)
                if crashed:
                    # Session is dead; stop hammering this tool.
                    break
        finally:
            client.close()
        return tr

    # -- grading one call ----------------------------------------------
    def _grade(
        self,
        tr: ToolReport,
        name: str,
        case: TestCase,
        outcome: CallOutcome,
        out_validator: Validator | None,
        tool: dict[str, Any],
    ) -> bool:
        """Grade one call outcome, appending findings. Returns True if the
        server crashed (so the caller should stop testing this tool)."""

        # 1) Non-JSON stdout pollution is always a transport violation.
        if outcome.non_json_stdout:
            sample = outcome.non_json_stdout[0][:120]
            tr.findings.append(
                Finding(name, Severity.HIGH, "stdout-pollution",
                        "server wrote non-JSON line(s) to stdout (logs must go to stderr)",
                        case.name, detail=sample)
            )

        # 2) Transport-level failures.
        if outcome.crashed:
            why = "valid input" if case.expect_valid else "schema-invalid input"
            tr.findings.append(
                Finding(name, Severity.CRITICAL, "crash",
                        f"server process crashed on {why}", case.name,
                        detail=outcome.stderr_tail)
            )
            return True
        if outcome.timed_out:
            tr.findings.append(
                Finding(name, Severity.HIGH, "timeout",
                        "server did not respond within the timeout", case.name,
                        detail=outcome.stderr_tail)
            )
            return False

        # 3) JSON-RPC error response.
        if outcome.error is not None:
            if case.expect_valid:
                # A protocol error on well-formed input is a real defect.
                tr.findings.append(
                    Finding(name, Severity.HIGH, "error-on-valid",
                            f"JSON-RPC error on valid input: {outcome.error.message}",
                            case.name, detail=f"code={outcome.error.code}")
                )
            # For invalid input, a JSON-RPC error is a perfectly good rejection.
            return False

        result = outcome.result
        if not isinstance(result, dict):
            tr.findings.append(
                Finding(name, Severity.HIGH, "malformed-result",
                        "tools/call result is not an object", case.name,
                        detail=repr(result)[:160])
            )
            return False

        is_error = result.get("isError", False)
        # 4) isError must be a boolean when present.
        if "isError" in result and not isinstance(is_error, bool):
            tr.findings.append(
                Finding(name, Severity.MEDIUM, "iserror-type",
                        f"'isError' must be a boolean, got {type(is_error).__name__}",
                        case.name, detail=repr(result.get("isError")))
            )
            is_error = bool(is_error and is_error != "false")

        # 5) content array must be well-formed (spec requires 'content').
        content_err = _check_content_array(result.get("content"))
        if content_err:
            tr.findings.append(
                Finding(name, Severity.HIGH, "bad-content", content_err, case.name)
            )
        content = result.get("content") if isinstance(result.get("content"), list) else []

        # 6) Rejection expectations for schema-invalid input.
        if not case.expect_valid:
            if not is_error:
                tr.findings.append(
                    Finding(name, Severity.MEDIUM, "silent-accept",
                            "schema-invalid input was accepted without isError or a JSON-RPC error",
                            case.name, detail=f"args={_short(case.arguments)}")
                )
            # Whether or not it rejected, invalid input places no further
            # obligation on the output contract.
            return False

        # -- valid input, non-error result: output-contract checks -----
        if is_error:
            # Server chose to error on valid-shaped input. Allowed (could be a
            # semantic error), so we do not enforce the output schema here.
            return False

        if out_validator is not None:
            structured = result.get("structuredContent", _MISSING)
            if structured is _MISSING:
                tr.findings.append(
                    Finding(name, Severity.HIGH, "missing-structured",
                            "tool declares outputSchema but result has no structuredContent",
                            case.name)
                )
            else:
                vr = out_validator.validate(structured)
                if not vr.ok:
                    tr.findings.append(
                        Finding(name, Severity.HIGH, "output-schema-breach",
                                "structuredContent does not conform to declared outputSchema",
                                case.name, detail="; ".join(str(e) for e in vr.errors[:4]))
                    )
                elif not _structured_mirrored(structured, content):
                    tr.findings.append(
                        Finding(name, Severity.MEDIUM, "missing-mirror",
                                "structuredContent is not mirrored into a TextContent block (SEP-1624)",
                                case.name)
                    )
        return False


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover
        return "<MISSING>"


_MISSING = _Missing()


def _short(obj: Any, limit: int = 120) -> str:
    try:
        s = json.dumps(obj, default=str)
    except (TypeError, ValueError):
        s = repr(obj)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def audit(command: list[str], timeout: float = 15.0, seed: int = 1729, cwd: str | None = None) -> AuditReport:
    """Convenience wrapper: run the full gauntlet against ``command``."""
    return ConformanceEngine(command, timeout=timeout, seed=seed, cwd=cwd).run()
