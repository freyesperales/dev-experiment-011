"""Unit tests for the minimal JSON Schema validator."""

from __future__ import annotations

import pytest

from gauntlet.jsonschema_mini import SchemaTooDeep, Validator, is_valid


def test_type_checks():
    assert is_valid(5, {"type": "integer"})
    assert not is_valid(5.5, {"type": "integer"})
    assert is_valid(5.0, {"type": "integer"})  # integral float counts
    assert is_valid(5, {"type": "number"})
    assert not is_valid("x", {"type": "number"})
    # bool is NOT an integer here
    assert not is_valid(True, {"type": "integer"})
    assert is_valid(True, {"type": "boolean"})


def test_type_union():
    schema = {"type": ["string", "null"]}
    assert is_valid("x", schema)
    assert is_valid(None, schema)
    assert not is_valid(3, schema)


def test_required_and_properties():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}, "b": {"type": "string"}},
        "required": ["a"],
    }
    assert is_valid({"a": 1}, schema)
    assert is_valid({"a": 1, "b": "x"}, schema)
    assert not is_valid({"b": "x"}, schema)  # missing required a
    assert not is_valid({"a": "not-int"}, schema)  # wrong type


def test_additional_properties_false():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}},
        "additionalProperties": False,
    }
    assert is_valid({"a": 1}, schema)
    assert not is_valid({"a": 1, "b": 2}, schema)


def test_additional_properties_schema():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}},
        "additionalProperties": {"type": "string"},
    }
    assert is_valid({"a": 1, "extra": "ok"}, schema)
    assert not is_valid({"a": 1, "extra": 5}, schema)


def test_enum_and_const():
    assert is_valid("red", {"enum": ["red", "green"]})
    assert not is_valid("blue", {"enum": ["red", "green"]})
    assert is_valid(42, {"const": 42})
    assert not is_valid(43, {"const": 42})
    # bool/int must not be conflated by enum matching
    assert not is_valid(True, {"enum": [1]})


def test_numeric_bounds():
    schema = {"type": "integer", "minimum": 0, "maximum": 10}
    assert is_valid(0, schema)
    assert is_valid(10, schema)
    assert not is_valid(-1, schema)
    assert not is_valid(11, schema)
    assert is_valid(4, {"type": "number", "exclusiveMinimum": 3})
    assert not is_valid(3, {"type": "number", "exclusiveMinimum": 3})
    assert is_valid(6, {"type": "integer", "multipleOf": 3})
    assert not is_valid(7, {"type": "integer", "multipleOf": 3})


def test_string_constraints():
    assert is_valid("ab", {"type": "string", "minLength": 2, "maxLength": 3})
    assert not is_valid("a", {"type": "string", "minLength": 2})
    assert not is_valid("abcd", {"type": "string", "maxLength": 3})
    assert is_valid("abc123", {"type": "string", "pattern": r"^[a-z]+\d+$"})
    assert not is_valid("ABC", {"type": "string", "pattern": r"^[a-z]+$"})
    # a broken regex in the schema must not penalise the value
    assert is_valid("anything", {"type": "string", "pattern": "([unclosed"})


def test_array_constraints():
    schema = {"type": "array", "items": {"type": "integer"}, "minItems": 1, "maxItems": 2}
    assert is_valid([1], schema)
    assert is_valid([1, 2], schema)
    assert not is_valid([], schema)
    assert not is_valid([1, 2, 3], schema)
    assert not is_valid([1, "x"], schema)
    assert is_valid([1, 2], {"type": "array", "uniqueItems": True})
    assert not is_valid([1, 1], {"type": "array", "uniqueItems": True})


def test_combinators():
    assert is_valid(5, {"anyOf": [{"type": "string"}, {"type": "integer"}]})
    assert not is_valid(True, {"anyOf": [{"type": "string"}, {"const": 1}]})
    # oneOf: exactly one branch
    one = {"oneOf": [{"type": "integer"}, {"type": "number", "minimum": 100}]}
    assert not is_valid(150, one)  # matches both integer and number>=100
    assert is_valid(5, one)  # integer only
    assert is_valid(3, {"not": {"type": "string"}})
    assert not is_valid("x", {"not": {"type": "string"}})
    assert is_valid(4, {"allOf": [{"type": "integer"}, {"minimum": 2}]})
    assert not is_valid(1, {"allOf": [{"type": "integer"}, {"minimum": 2}]})


def test_local_ref():
    schema = {
        "type": "object",
        "properties": {"node": {"$ref": "#/$defs/point"}},
        "required": ["node"],
        "$defs": {
            "point": {
                "type": "object",
                "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
                "required": ["x", "y"],
            }
        },
    }
    assert is_valid({"node": {"x": 1, "y": 2}}, schema)
    assert not is_valid({"node": {"x": 1}}, schema)


def test_external_ref_is_ignored_not_crashed():
    # External refs must never be dereferenced; treat as pass (no false failure).
    assert is_valid({"anything": 1}, {"$ref": "https://example.com/schema.json"})


def test_depth_bound_raises():
    # Build a schema deeper than MAX_DEPTH via nested arrays.
    schema: dict = {"type": "array", "items": {}}
    node = schema
    for _ in range(80):
        node["items"] = {"type": "array", "items": {}}
        node = node["items"]
    value: list = []
    cur = value
    for _ in range(80):
        nxt: list = []
        cur.append(nxt)
        cur = nxt
    with pytest.raises(SchemaTooDeep):
        Validator(schema).validate(value)


def test_error_paths_are_reported():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "integer"}},
        "required": ["a"],
    }
    res = Validator(schema).validate({"a": "x"})
    assert not res.ok
    assert any("a" in e.path for e in res.errors)
