"""Render an :class:`~gauntlet.engine.AuditReport` as human text or JSON."""

from __future__ import annotations

import json

from .engine import AuditReport, Severity

_SEV_ICON = {
    Severity.CRITICAL: "✖ CRIT",
    Severity.HIGH: "✖ HIGH",
    Severity.MEDIUM: "▲ MED ",
    Severity.LOW: "· LOW ",
    Severity.INFO: "· INFO",
}


def render_text(report: AuditReport, *, color: bool = False) -> str:
    lines: list[str] = []
    name = report.server_info.get("name", "?")
    version = report.server_info.get("version", "?")
    lines.append("gauntlet — MCP tool-contract conformance report")
    lines.append("=" * 52)
    lines.append(f"server   : {' '.join(report.server_command)}")
    lines.append(f"identity : {name} v{version}  (protocol {report.protocol_version or '?'})")

    if report.error:
        lines.append("")
        lines.append(f"FATAL: {report.error}")
        lines.append("")
        lines.append("overall score: 0/100")
        return "\n".join(lines)

    total_findings = len(report.all_findings)
    lines.append(f"tools    : {len(report.tools)}   findings: {total_findings}")
    lines.append("")

    for tr in report.tools:
        badge = f"[{tr.score:>3}/100]"
        out = " (outputSchema)" if tr.has_output_schema else ""
        lines.append(f"{badge} {tr.name}{out}  — {tr.cases_run} cases")
        if tr.skipped_reason:
            lines.append(f"        skipped: {tr.skipped_reason}")
        if not tr.findings:
            lines.append("        ✓ conformant")
        for f in sorted(tr.findings, key=lambda x: -int(x.severity)):
            lines.append(f"        {_SEV_ICON[f.severity]}  {f.code}: {f.message}")
            lines.append(f"                case={f.case}")
            if f.detail:
                lines.append(f"                {f.detail}")
        lines.append("")

    # Summary by severity.
    by_sev: dict[Severity, int] = {}
    for f in report.all_findings:
        by_sev[f.severity] = by_sev.get(f.severity, 0) + 1
    if by_sev:
        summary = "  ".join(f"{s.label}:{by_sev[s]}" for s in sorted(by_sev, reverse=True))
        lines.append(f"findings by severity: {summary}")
    lines.append(f"overall score: {report.score}/100")
    return "\n".join(lines)


def render_json(report: AuditReport) -> str:
    return json.dumps(report.to_dict(), indent=2)
