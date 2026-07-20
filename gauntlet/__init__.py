"""gauntlet — an offline, LLM-free MCP tool-contract conformance fuzzer.

Runs every tool a Model Context Protocol server advertises through a gauntlet
of schema-derived valid and adversarial inputs, executes them over real MCP
stdio, and checks the live responses honour the tool's own advertised
``inputSchema`` / ``outputSchema`` and MCP's result-shape invariants.
"""

__version__ = "0.1.0"

from .jsonschema_mini import Validator, ValidationResult, is_valid, validate

__all__ = ["Validator", "ValidationResult", "is_valid", "validate", "__version__"]
