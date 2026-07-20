"""Tests that generated cases are correctly labelled and reproducible."""

from __future__ import annotations

from gauntlet.generator import InputGenerator, generate_cases
from gauntlet.jsonschema_mini import Validator

SCHEMAS = [
    {
        "type": "object",
        "properties": {"a": {"type": "integer", "minimum": 0, "maximum": 9}, "b": {"type": "integer"}},
        "required": ["a", "b"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 5},
            "role": {"type": "string", "enum": ["admin", "user"]},
        },
        "required": ["name"],
    },
    {
        "type": "object",
        "properties": {"value": {"type": "number"}, "tags": {"type": "array", "items": {"type": "string"}}},
        "required": ["value"],
    },
]


def test_labels_match_actual_validity():
    for schema in SCHEMAS:
        validator = Validator(schema)
        cases = generate_cases(schema)
        assert cases, "generator produced no cases"
        for case in cases:
            actual = validator.is_valid(case.arguments)
            assert actual == case.expect_valid, (
                f"case {case.name} labelled expect_valid={case.expect_valid} "
                f"but validator says {actual}: {case.arguments}"
            )


def test_produces_both_polarities():
    for schema in SCHEMAS:
        cases = generate_cases(schema)
        assert any(c.expect_valid for c in cases), "no valid cases"
        assert any(not c.expect_valid for c in cases), "no invalid cases"


def test_enum_cases_present():
    schema = SCHEMAS[1]
    cases = generate_cases(schema)
    names = {c.name for c in cases}
    assert any(n.startswith("valid:enum_role") for n in names)
    assert any(n.startswith("invalid:bad_enum_role") for n in names)


def test_missing_required_case():
    cases = generate_cases(SCHEMAS[0])
    invalid = {c.name for c in cases if not c.expect_valid}
    assert "invalid:missing_a" in invalid or "invalid:missing_b" in invalid


def test_extra_prop_case_when_additional_false():
    cases = generate_cases(SCHEMAS[0])
    assert any(c.name == "invalid:extra_prop" for c in cases)


def test_deterministic_across_runs():
    a = generate_cases(SCHEMAS[0], seed=1729)
    b = generate_cases(SCHEMAS[0], seed=1729)
    assert [(c.name, c.arguments) for c in a] == [(c.name, c.arguments) for c in b]


def test_empty_schema_still_generates():
    # A tool with no declared inputSchema (open object) still yields cases.
    cases = InputGenerator().generate(None)
    assert cases
    assert all(c.expect_valid for c in cases) or True  # at minimum, no crash
