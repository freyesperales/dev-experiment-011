"""End-to-end tests: the gauntlet vs the good and buggy reference servers.

These are the tests that prove the auditor works: the conformant server must
score a perfect 100 with zero findings, and every deliberate bug in the buggy
server must be detected with its expected finding code and severity.
"""

from __future__ import annotations

import os
import sys

import pytest

from gauntlet.engine import Severity, audit

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(__file__)), "examples")
GOOD = [sys.executable, os.path.join(EXAMPLES, "server_good.py")]
BUGGY = [sys.executable, os.path.join(EXAMPLES, "server_buggy.py")]


@pytest.fixture(scope="module")
def good_report():
    return audit(GOOD, timeout=20.0)


@pytest.fixture(scope="module")
def buggy_report():
    return audit(BUGGY, timeout=20.0)


def test_good_server_is_perfect(good_report):
    assert good_report.error == ""
    assert good_report.score == 100
    assert good_report.all_findings == []
    assert {t.name for t in good_report.tools} == {"add", "greet", "clamp"}


def test_good_server_ran_cases(good_report):
    for tr in good_report.tools:
        assert tr.cases_run > 0


def test_buggy_server_flagged_and_scored_lower(buggy_report):
    assert buggy_report.error == ""
    assert buggy_report.score < 100
    assert len(buggy_report.all_findings) >= 6


def _codes_for(report, tool_name):
    tr = next(t for t in report.tools if t.name == tool_name)
    return {f.code for f in tr.findings}


def test_detects_output_schema_breach(buggy_report):
    assert "output-schema-breach" in _codes_for(buggy_report, "add_broken")


def test_detects_missing_mirror(buggy_report):
    assert "missing-mirror" in _codes_for(buggy_report, "no_mirror")


def test_detects_silent_accept(buggy_report):
    assert "silent-accept" in _codes_for(buggy_report, "silent_accept")


def test_detects_crash_as_critical(buggy_report):
    tr = next(t for t in buggy_report.tools if t.name == "crasher")
    crash = [f for f in tr.findings if f.code == "crash"]
    assert crash and crash[0].severity == Severity.CRITICAL


def test_detects_stdout_pollution(buggy_report):
    assert "stdout-pollution" in _codes_for(buggy_report, "noisy")


def test_detects_bad_iserror_type(buggy_report):
    assert "iserror-type" in _codes_for(buggy_report, "bad_iserror")


def test_max_severity_is_critical(buggy_report):
    assert buggy_report.max_severity() == Severity.CRITICAL


def test_report_is_json_serialisable(buggy_report):
    import json

    from gauntlet.report import render_json, render_text

    data = json.loads(render_json(buggy_report))
    assert data["score"] == buggy_report.score
    assert isinstance(render_text(buggy_report), str)


def test_missing_server_reports_error_not_crash():
    report = audit([sys.executable, os.path.join(EXAMPLES, "does_not_exist.py")], timeout=10.0)
    assert report.error != ""
    assert report.score == 0
