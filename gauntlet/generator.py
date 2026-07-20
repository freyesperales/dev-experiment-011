"""Schema-driven generation of tool-call test cases.

Given a tool's ``inputSchema`` we derive two families of arguments:

* **valid** cases — objects that satisfy the schema. These probe whether the
  server can actually *do its job* on well-formed, boundary-y input without
  crashing or breaking its own output contract.
* **invalid** cases — objects that violate exactly one supported keyword
  (missing a required prop, wrong type, out-of-range number, extra property
  under ``additionalProperties: false``, bad enum). These probe whether the
  server *rejects* garbage cleanly instead of crashing or silently accepting
  it.

Every value produced is checked against the mini-validator before it is
labelled, so a "valid" case is provably valid and an "invalid" case provably
invalid on our supported subset. If we cannot construct a case that the
validator agrees with, we drop it rather than mislabel it — the auditor never
fabricates a violation.

Generation is fully deterministic for a given ``seed`` so runs are
reproducible and CI diffs are stable.
"""

from __future__ import annotations

import random
import string
from dataclasses import dataclass
from typing import Any

from .jsonschema_mini import Validator, is_valid

# How many array items / string chars to synthesise when a bound is open.
_DEFAULT_LEN = 2
_FILLER_STR = "gauntlet"


@dataclass(frozen=True)
class TestCase:
    """One tool-call argument object plus what we expect of it.

    Attributes:
        name: Human-readable label, e.g. ``"valid:boundary_min"``.
        arguments: The ``arguments`` object to send in ``tools/call``.
        expect_valid: Whether ``arguments`` satisfies the tool's inputSchema.
        rationale: Why this case exists / what it probes.
    """

    name: str
    arguments: dict[str, Any]
    expect_valid: bool
    rationale: str


class InputGenerator:
    """Produces :class:`TestCase`s for a single tool ``inputSchema``."""

    def __init__(self, seed: int = 1729):
        self._rng = random.Random(seed)

    # -- public API -----------------------------------------------------
    def generate(self, input_schema: dict[str, Any] | None) -> list[TestCase]:
        """Return the full test-case list for one tool's input schema."""
        schema = input_schema or {"type": "object"}
        validator = Validator(schema)
        cases: list[TestCase] = []
        cases.extend(self._valid_cases(schema, validator))
        cases.extend(self._invalid_cases(schema, validator))
        # De-dup identical argument objects while preserving order & first label.
        seen: set[str] = set()
        unique: list[TestCase] = []
        for case in cases:
            key = _stable_key(case.arguments)
            if key not in seen:
                seen.add(key)
                unique.append(case)
        return unique

    # -- valid cases ----------------------------------------------------
    def _valid_cases(self, schema: dict[str, Any], validator: Validator) -> list[TestCase]:
        props: dict[str, Any] = schema.get("properties", {})
        required: list[str] = list(schema.get("required", []))
        out: list[TestCase] = []

        def emit(name: str, args: dict[str, Any], why: str) -> None:
            if validator.is_valid(args):
                out.append(TestCase(name, args, True, why))

        # required-only, typical values
        emit(
            "valid:required_only",
            {k: self._typical(props.get(k, {})) for k in required},
            "only required properties, typical values",
        )
        # all declared properties present
        emit(
            "valid:all_props",
            {k: self._typical(sub) for k, sub in props.items()},
            "every declared property present",
        )
        # minimum-boundary values
        emit(
            "valid:boundary_min",
            {k: self._boundary(props.get(k, {}), low=True) for k in (required or list(props))},
            "numeric/length lower bounds",
        )
        # maximum-boundary values
        emit(
            "valid:boundary_max",
            {k: self._boundary(props.get(k, {}), low=False) for k in (required or list(props))},
            "numeric/length upper bounds",
        )
        # one case per enum choice on the first enum-typed property
        for key, sub in props.items():
            if isinstance(sub, dict) and isinstance(sub.get("enum"), list):
                for i, choice in enumerate(sub["enum"]):
                    base = {k: self._typical(props.get(k, {})) for k in required}
                    base[key] = choice
                    emit(f"valid:enum_{key}_{i}", base, f"enum choice {choice!r} for {key!r}")
                break
        return out

    # -- invalid cases --------------------------------------------------
    def _invalid_cases(self, schema: dict[str, Any], validator: Validator) -> list[TestCase]:
        props: dict[str, Any] = schema.get("properties", {})
        required: list[str] = list(schema.get("required", []))
        out: list[TestCase] = []

        def emit(name: str, args: dict[str, Any], why: str) -> None:
            # Only keep it if it genuinely violates the schema.
            if not validator.is_valid(args):
                out.append(TestCase(name, args, False, why))

        base = {k: self._typical(props.get(k, {})) for k in (required or list(props))}

        # drop each required property in turn
        for key in required:
            args = dict(base)
            args.pop(key, None)
            emit(f"invalid:missing_{key}", args, f"required property {key!r} omitted")

        # wrong type for each typed property
        for key, sub in props.items():
            if not isinstance(sub, dict):
                continue
            wrong = self._wrong_type_value(sub)
            if wrong is _NO_VALUE:
                continue
            args = dict(base)
            args[key] = wrong
            emit(f"invalid:type_{key}", args, f"{key!r} set to wrong type")

        # numeric out-of-range
        for key, sub in props.items():
            if not isinstance(sub, dict):
                continue
            if "minimum" in sub:
                args = dict(base)
                args[key] = sub["minimum"] - 1
                emit(f"invalid:below_min_{key}", args, f"{key!r} below minimum")
            if "maximum" in sub:
                args = dict(base)
                args[key] = sub["maximum"] + 1
                emit(f"invalid:above_max_{key}", args, f"{key!r} above maximum")
            if "enum" in sub and isinstance(sub["enum"], list):
                args = dict(base)
                args[key] = _absent_enum_value(sub["enum"])
                emit(f"invalid:bad_enum_{key}", args, f"{key!r} not in enum")

        # extra property when additionalProperties is false
        if schema.get("additionalProperties") is False:
            args = dict(base)
            args["__gauntlet_unexpected__"] = 1
            emit("invalid:extra_prop", args, "unexpected property under additionalProperties:false")

        return out

    # -- value synthesis ------------------------------------------------
    def _typical(self, schema: Any) -> Any:
        """Produce a representative value satisfying ``schema``."""
        if not isinstance(schema, dict):
            return _FILLER_STR
        if "const" in schema:
            return schema["const"]
        if isinstance(schema.get("enum"), list) and schema["enum"]:
            return schema["enum"][0]
        t = _pick_type(schema, self._rng)
        if t == "string":
            return self._string_value(schema, low=None)
        if t == "integer":
            return self._number_value(schema, integer=True)
        if t == "number":
            return self._number_value(schema, integer=False)
        if t == "boolean":
            return True
        if t == "null":
            return None
        if t == "array":
            item_schema = schema.get("items", {"type": "string"})
            n = max(schema.get("minItems", 1), 1)
            return [self._typical(item_schema) for _ in range(n)]
        if t == "object":
            sub_props = schema.get("properties", {})
            req = schema.get("required", list(sub_props))
            return {k: self._typical(sub_props.get(k, {})) for k in req}
        return _FILLER_STR

    def _boundary(self, schema: Any, low: bool) -> Any:
        if not isinstance(schema, dict):
            return _FILLER_STR
        if "const" in schema or isinstance(schema.get("enum"), list):
            return self._typical(schema)
        t = _pick_type(schema, self._rng)
        if t in ("integer", "number"):
            return self._number_value(schema, integer=(t == "integer"), low=low)
        if t == "string":
            return self._string_value(schema, low=low)
        if t == "array":
            item_schema = schema.get("items", {"type": "string"})
            if low:
                n = schema.get("minItems", 0)
            else:
                n = schema.get("maxItems", schema.get("minItems", 0) + _DEFAULT_LEN)
            return [self._typical(item_schema) for _ in range(n)]
        return self._typical(schema)

    def _number_value(self, schema: dict[str, Any], integer: bool, low: bool | None = None) -> Any:
        lo = schema.get("minimum")
        hi = schema.get("maximum")
        if "exclusiveMinimum" in schema:
            lo = schema["exclusiveMinimum"] + (1 if integer else 0.5)
        if "exclusiveMaximum" in schema:
            hi = schema["exclusiveMaximum"] - (1 if integer else 0.5)
        if low is True and lo is not None:
            val = lo
        elif low is False and hi is not None:
            val = hi
        elif lo is not None and hi is not None:
            val = (lo + hi) / 2
        elif lo is not None:
            val = lo + 1
        elif hi is not None:
            val = hi - 1
        else:
            val = 1 if integer else 1.5
        if integer:
            return int(round(val))
        return float(val)

    def _string_value(self, schema: dict[str, Any], low: bool | None) -> str:
        min_len = schema.get("minLength", 0)
        max_len = schema.get("maxLength")
        if low is True:
            length = min_len
        elif low is False and max_len is not None:
            length = max_len
        else:
            length = max(min_len, min(len(_FILLER_STR), max_len if max_len is not None else len(_FILLER_STR)))
        # Respect a simple pattern if present by falling back to filler that
        # is unlikely to satisfy it — but only when no length constraints bite.
        if length <= len(_FILLER_STR):
            base = _FILLER_STR[:length]
        else:
            base = (_FILLER_STR * (length // len(_FILLER_STR) + 1))[:length]
        return base

    def _wrong_type_value(self, schema: dict[str, Any]) -> Any:
        """Return a value of a type the schema forbids, or _NO_VALUE."""
        t = schema.get("type")
        types = set(t if isinstance(t, list) else [t]) if t else set()
        # Candidate wrong-typed values; skip any whose type the schema allows.
        candidates = [
            ("string", "not-a-valid-number"),
            ("integer", 424242),
            ("boolean", True),
            ("array", ["x"]),
            ("object", {"x": 1}),
        ]
        for tname, val in candidates:
            if tname not in types and not (tname == "integer" and "number" in types):
                # Guard enum/const which would still constrain even wrong types.
                if "enum" in schema or "const" in schema:
                    continue
                return val
        return _NO_VALUE


# -- helpers ------------------------------------------------------------
class _NoValue:
    _instance = None

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return "<NO_VALUE>"


_NO_VALUE = _NoValue()


def _pick_type(schema: dict[str, Any], rng: random.Random) -> str:
    t = schema.get("type")
    if isinstance(t, list) and t:
        # Prefer a concrete, easy-to-synthesise type deterministically.
        for pref in ("string", "integer", "number", "boolean", "array", "object", "null"):
            if pref in t:
                return pref
        return t[0]
    if isinstance(t, str):
        return t
    # No type declared: infer from other keywords, else default to string.
    if "properties" in schema or "required" in schema:
        return "object"
    if "items" in schema or "minItems" in schema:
        return "array"
    if any(k in schema for k in ("minimum", "maximum", "multipleOf")):
        return "number"
    return "string"


def _absent_enum_value(options: list[Any]) -> Any:
    """A value guaranteed not to be in ``options``."""
    candidate: Any = "__gauntlet_not_in_enum__"
    guard = 0
    while any(_json_equalish(candidate, o) for o in options):
        candidate = f"__gauntlet_{guard}__"
        guard += 1
    return candidate


def _json_equalish(a: Any, b: Any) -> bool:
    return a == b and type(a) is type(b)


def _stable_key(obj: Any) -> str:
    import json

    return json.dumps(obj, sort_keys=True, default=str)


def generate_cases(input_schema: dict[str, Any] | None, seed: int = 1729) -> list[TestCase]:
    """Module-level convenience wrapper around :class:`InputGenerator`."""
    return InputGenerator(seed=seed).generate(input_schema)
