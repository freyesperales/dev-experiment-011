"""A small, dependency-free JSON Schema validator.

This is *not* a full JSON Schema 2020-12 implementation. It supports the
subset that shows up in real MCP ``inputSchema`` / ``outputSchema`` documents,
which is enough to (a) validate tool arguments we generate and (b) validate a
server's ``structuredContent`` against its advertised ``outputSchema``.

Design goals, in order:

1. **Correctness on the supported subset.** A value we call valid really is
   valid under the standard; a value we call invalid really does violate a
   supported keyword. Unknown keywords are ignored (treated as "pass"), never
   guessed at, so we never emit a false conformance failure.
2. **No dependencies.** MCP servers are audited in untrusted, offline CI; the
   validator must run on a bare Python 3.11+ with only the stdlib.
3. **Bounded work.** The MCP spec explicitly warns implementations to bound
   schema depth and validation time and to never auto-dereference external
   ``$ref`` URIs. We enforce a recursion-depth cap and only resolve *local*
   refs (``#/$defs/...`` / ``#/definitions/...``).

Supported keywords: ``type`` (incl. list form), ``enum``, ``const``,
``properties``, ``required``, ``additionalProperties`` (bool or schema),
``items`` (single schema), ``prefixItems``, ``minItems``, ``maxItems``,
``uniqueItems``, ``minimum``, ``maximum``, ``exclusiveMinimum``,
``exclusiveMaximum``, ``multipleOf``, ``minLength``, ``maxLength``,
``pattern``, ``oneOf``, ``anyOf``, ``allOf``, ``not``, and local ``$ref`` /
``$defs`` / ``definitions``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

MAX_DEPTH = 64
"""Hard cap on schema recursion depth. Deeper schemas raise SchemaTooDeep."""


class SchemaTooDeep(Exception):
    """Raised when a schema nests past :data:`MAX_DEPTH` levels.

    Surfacing this as an explicit error (rather than silently truncating) keeps
    the auditor honest: a pathological / adversarial schema is reported, never
    quietly declared conformant.
    """


@dataclass
class ValidationError:
    """A single reason a value failed validation, with a JSON-path pointer."""

    path: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        loc = self.path or "<root>"
        return f"{loc}: {self.message}"


@dataclass
class ValidationResult:
    """Outcome of validating one value against one schema."""

    errors: list[ValidationError] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def __bool__(self) -> bool:  # pragma: no cover - convenience
        return self.ok


def _type_name(value: Any) -> str:
    """Return the JSON Schema type name for a Python value.

    ``bool`` is checked before ``int`` because ``isinstance(True, int)`` is
    ``True`` in Python and JSON Schema treats booleans and integers as
    distinct types.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        # An integral float (e.g. 2.0) also satisfies "integer" in JSON Schema.
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _matches_type(value: Any, expected: str) -> bool:
    actual = _type_name(value)
    if actual == expected:
        return True
    # "number" accepts integers.
    if expected == "number" and actual in ("integer", "number"):
        return True
    # "integer" accepts integral floats (e.g. 5.0), per JSON Schema.
    if expected == "integer" and isinstance(value, float) and not isinstance(value, bool):
        return value.is_integer()
    return False


def _equal(a: Any, b: Any) -> bool:
    """JSON equality for ``enum`` / ``const`` / ``uniqueItems``.

    Distinguishes booleans from numbers (``True != 1``) which plain ``==``
    would conflate, and compares containers structurally.
    """
    ta, tb = _type_name(a), _type_name(b)
    # Treat integer/number as comparable numerically but keep bool distinct.
    numeric = {"integer", "number"}
    if ta in numeric and tb in numeric:
        return float(a) == float(b)
    if ta != tb:
        return False
    if ta == "array":
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    if ta == "object":
        if set(a.keys()) != set(b.keys()):
            return False
        return all(_equal(a[k], b[k]) for k in a)
    return a == b


class Validator:
    """Validates values against a root schema, resolving local ``$ref``s."""

    def __init__(self, root_schema: dict[str, Any]):
        if not isinstance(root_schema, dict):
            raise TypeError("root schema must be a JSON object (dict)")
        self.root = root_schema

    # -- public API -----------------------------------------------------
    def validate(self, value: Any) -> ValidationResult:
        result = ValidationResult()
        self._validate(value, self.root, "", result, depth=0)
        return result

    def is_valid(self, value: Any) -> bool:
        return self.validate(value).ok

    # -- ref resolution -------------------------------------------------
    def _resolve_ref(self, ref: str) -> dict[str, Any]:
        if not ref.startswith("#"):
            # External refs are intentionally unsupported (spec: never
            # auto-dereference external URIs). Treat as an always-pass schema.
            return {}
        pointer = ref[1:].lstrip("/")
        if pointer == "":
            return self.root
        node: Any = self.root
        for raw in pointer.split("/"):
            token = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and token in node:
                node = node[token]
            elif isinstance(node, list):
                try:
                    node = node[int(token)]
                except (ValueError, IndexError):
                    return {}
            else:
                return {}
        return node if isinstance(node, dict) else {}

    # -- core -----------------------------------------------------------
    def _validate(
        self,
        value: Any,
        schema: Any,
        path: str,
        result: ValidationResult,
        depth: int,
    ) -> None:
        if depth > MAX_DEPTH:
            raise SchemaTooDeep(f"schema nesting exceeded {MAX_DEPTH} at {path or '<root>'}")

        # Boolean schemas: true accepts everything, false rejects everything.
        if schema is True or schema == {}:
            return
        if schema is False:
            result.errors.append(ValidationError(path, "schema is false; no value is valid"))
            return
        if not isinstance(schema, dict):
            # Not a schema we understand -> accept (never emit false failures).
            return

        if "$ref" in schema:
            resolved = self._resolve_ref(schema["$ref"])
            self._validate(value, resolved, path, result, depth + 1)
            # A $ref may sit alongside other keywords (2020-12 allows this);
            # fall through to also apply the sibling keywords.

        self._check_type(value, schema, path, result)
        self._check_enum_const(value, schema, path, result)
        self._check_combinators(value, schema, path, result, depth)

        tname = _type_name(value)
        if tname in ("integer", "number"):
            self._check_number(value, schema, path, result)
        if tname == "string":
            self._check_string(value, schema, path, result)
        if tname == "array":
            self._check_array(value, schema, path, result, depth)
        if tname == "object":
            self._check_object(value, schema, path, result, depth)

    # -- keyword groups -------------------------------------------------
    def _check_type(self, value, schema, path, result):
        if "type" not in schema:
            return
        expected = schema["type"]
        types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(value, t) for t in types):
            result.errors.append(
                ValidationError(path, f"expected type {types}, got {_type_name(value)!r}")
            )

    def _check_enum_const(self, value, schema, path, result):
        if "const" in schema and not _equal(value, schema["const"]):
            result.errors.append(ValidationError(path, f"must equal const {schema['const']!r}"))
        if "enum" in schema:
            options = schema["enum"]
            if not any(_equal(value, opt) for opt in options):
                result.errors.append(ValidationError(path, f"{value!r} is not one of enum {options!r}"))

    def _check_combinators(self, value, schema, path, result, depth):
        if "allOf" in schema:
            for i, sub in enumerate(schema["allOf"]):
                self._validate(value, sub, f"{path}/allOf/{i}", result, depth + 1)
        if "anyOf" in schema:
            if not self._any_valid(value, schema["anyOf"], depth):
                result.errors.append(ValidationError(path, "value does not match any of anyOf"))
        if "oneOf" in schema:
            matches = sum(1 for sub in schema["oneOf"] if self._sub_valid(value, sub, depth))
            if matches != 1:
                result.errors.append(
                    ValidationError(path, f"value matched {matches} oneOf branches (need exactly 1)")
                )
        if "not" in schema:
            if self._sub_valid(value, schema["not"], depth):
                result.errors.append(ValidationError(path, "value must NOT match the 'not' schema"))

    def _sub_valid(self, value, subschema, depth) -> bool:
        probe = ValidationResult()
        self._validate(value, subschema, "", probe, depth + 1)
        return probe.ok

    def _any_valid(self, value, subschemas, depth) -> bool:
        return any(self._sub_valid(value, s, depth) for s in subschemas)

    def _check_number(self, value, schema, path, result):
        if "minimum" in schema and value < schema["minimum"]:
            result.errors.append(ValidationError(path, f"{value} < minimum {schema['minimum']}"))
        if "maximum" in schema and value > schema["maximum"]:
            result.errors.append(ValidationError(path, f"{value} > maximum {schema['maximum']}"))
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            result.errors.append(
                ValidationError(path, f"{value} <= exclusiveMinimum {schema['exclusiveMinimum']}")
            )
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            result.errors.append(
                ValidationError(path, f"{value} >= exclusiveMaximum {schema['exclusiveMaximum']}")
            )
        if "multipleOf" in schema:
            div = schema["multipleOf"]
            if div != 0:
                q = value / div
                if not math.isclose(q, round(q), rel_tol=1e-9, abs_tol=1e-9):
                    result.errors.append(ValidationError(path, f"{value} is not a multiple of {div}"))

    def _check_string(self, value, schema, path, result):
        if "minLength" in schema and len(value) < schema["minLength"]:
            result.errors.append(ValidationError(path, f"length {len(value)} < minLength {schema['minLength']}"))
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            result.errors.append(ValidationError(path, f"length {len(value)} > maxLength {schema['maxLength']}"))
        if "pattern" in schema:
            try:
                if re.search(schema["pattern"], value) is None:
                    result.errors.append(
                        ValidationError(path, f"{value!r} does not match pattern {schema['pattern']!r}")
                    )
            except re.error:
                # An invalid regex in the *schema* is the schema author's bug,
                # not the value's. Do not penalise the value.
                return

    def _check_array(self, value, schema, path, result, depth):
        if "minItems" in schema and len(value) < schema["minItems"]:
            result.errors.append(ValidationError(path, f"{len(value)} items < minItems {schema['minItems']}"))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            result.errors.append(ValidationError(path, f"{len(value)} items > maxItems {schema['maxItems']}"))
        if schema.get("uniqueItems") is True:
            seen: list[Any] = []
            for item in value:
                if any(_equal(item, s) for s in seen):
                    result.errors.append(ValidationError(path, "array items must be unique"))
                    break
                seen.append(item)
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            for i, sub in enumerate(prefix):
                if i < len(value):
                    self._validate(value[i], sub, f"{path}/{i}", result, depth + 1)
        if "items" in schema and isinstance(schema["items"], (dict, bool)):
            start = len(prefix) if isinstance(prefix, list) else 0
            for i in range(start, len(value)):
                self._validate(value[i], schema["items"], f"{path}/{i}", result, depth + 1)

    def _check_object(self, value, schema, path, result, depth):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                result.errors.append(ValidationError(path, f"missing required property {key!r}"))
        for key, sub in props.items():
            if key in value:
                self._validate(value[key], sub, f"{path}/{key}", result, depth + 1)
        addl = schema.get("additionalProperties", True)
        if addl is not True:
            extra = [k for k in value if k not in props]
            if addl is False:
                for k in extra:
                    result.errors.append(ValidationError(path, f"additional property {k!r} not allowed"))
            elif isinstance(addl, dict):
                for k in extra:
                    self._validate(value[k], addl, f"{path}/{k}", result, depth + 1)


def validate(value: Any, schema: dict[str, Any]) -> ValidationResult:
    """Convenience wrapper: validate ``value`` against ``schema``."""
    return Validator(schema).validate(value)


def is_valid(value: Any, schema: dict[str, Any]) -> bool:
    return Validator(schema).is_valid(value)
