# RESEARCH — signals behind Experiment 011 (gauntlet)

Dated 2026-07-21. A multi-angle sweep of the MCP / agent-tooling frontier, the
security-CVE stream, and the fuzzing/property-testing literature. Each signal is
a link plus why it mattered for choosing this build.

## MCP spec & structured output

1. **The 2026-07-28 MCP Specification Release Candidate** —
   https://blog.modelcontextprotocol.io/posts/2026-07-28-release-candidate/
   Input/output schemas move to full JSON Schema 2020-12 (composition,
   conditionals, `$ref`/`$defs`); `structuredContent` may now be any JSON value.
   *Why it matters:* the surface a conformance checker must cover just widened,
   and the RC's stateless per-request `_meta` lifecycle is a moving target — a
   runtime checker is timely.

2. **Tools — MCP specification (2025-11-25)** —
   https://modelcontextprotocol.io/specification/2025-11-25/server/tools
   *"If an output schema is provided: servers MUST provide structured results
   that conform to this schema. Clients SHOULD validate."* Also: never
   auto-dereference external `$ref` URIs; bound schema depth and validation time.
   *Why it matters:* this is the exact MUST that nothing verifies server-side —
   the core invariant `gauntlet` enforces, plus the security guidance the
   bundled validator follows (bounded depth, no external refs).

3. **SEP-1624: Clarify `structuredContent` vs `content` usage** —
   https://github.com/modelcontextprotocol/modelcontextprotocol/issues/1624
   A tool returning `structuredContent` SHOULD also mirror the serialized JSON
   in a TextContent block for pre-structured clients.
   *Why it matters:* directly became the `missing-mirror` check.

4. **What's New in MCP: Elicitation, Structured Content, OAuth (Cisco)** —
   https://blogs.cisco.com/developer/whats-new-in-mcp-elicitation-structured-content-and-oauth-enhancements
   Confirms structured content + validation as headline 2025–2026 features.

## MCP testing / conformance ecosystem (the gap)

5. **modelcontextprotocol/conformance** —
   https://github.com/modelcontextprotocol/conformance
   Official conformance tests cover capability negotiation, JSON-RPC framing,
   and error responses. *Why it matters:* it validates *protocol plumbing*, not
   per-tool `outputSchema` conformance or result-shape semantics — the gap
   `gauntlet` fills.

6. **modelcontextprotocol/inspector** —
   https://github.com/modelcontextprotocol/inspector
   The visual/CLI debugging tool for MCP servers. *Why it matters:* interactive
   and manual; not an automated, schema-driven, scored CI gate.

7. **MCP Server Testing: The Complete Guide (2026)** —
   https://qaskills.sh/blog/mcp-server-testing-guide-2026
   Recommends layering schema-validation gates in CI to *"catch contract drift
   before it breaks LLM tool routing."* *Why it matters:* validates the CI-gate
   framing and the exit-code design.

8. **Testing MCP Servers: The Five Gates Between Demo and Production** —
   https://dev.to/aws-heroes/testing-mcp-servers-the-five-gates-between-demo-and-production-2inf
   Positions conformance + contract testing as a distinct production gate above
   unit tests. *Why it matters:* confirms conformance testing is an unmet,
   named need — not just unit tests rebranded.

## Security / reliability pressure

9. **MCP Security Vulnerabilities in 2026: 40+ CVEs and Counting** —
   https://dev.to/piiiico/mcp-security-vulnerabilities-in-2026-40-cves-and-counting-4pco
   ~1 CVE every four days across Python/TS/Java/Rust SDKs; recurring fix is
   *"strict output validation on all MCP responses."* *Why it matters:* the core
   motivation — servers routinely break their own contracts and crash on input.

10. **MCP Security Vulnerabilities (Practical DevSecOps)** —
    https://www.practical-devsecops.com/mcp-security-vulnerabilities/
    43% of tested MCP servers vulnerable to command injection; 82% use file ops
    prone to path traversal. *Why it matters:* servers frequently mishandle
    adversarial input — exactly what the invalid-input half of the gauntlet
    probes (crash vs clean rejection).

11. **The state of MCP security in 2026 (Microsoft)** —
    https://techcommunity.microsoft.com/blog/microsoft-security-blog/the-state-of-mcp-security-in-2026/4531327
    Tool-poisoning and blind trust of MCP-returned content as a systemic risk.
    *Why it matters:* reinforces `silent-accept` (blind acceptance of bad input)
    as a reliability/injection smell worth surfacing.

## Fuzzing / property-based testing prior art (adapted, not reused)

12. **Schemathesis: property-based testing for API schemas** —
    https://dygalo.dev/blog/schemathesis-property-based-testing-for-api-schemas/
    Generates schema-conforming data, calls a running app, checks the response
    conforms. *Why it matters:* the template for schema-in/response-out fuzzing —
    but it targets OpenAPI/GraphQL, not MCP tools or MCP's result invariants.

13. **hypothesis-jsonschema** — https://pypi.org/project/hypothesis-jsonschema/
    Generates values from JSON Schema. *Why it matters:* proves schema-driven
    generation is sound; we reimplement a deterministic subset to stay
    dependency-free for offline/untrusted CI.

14. **Deriving Semantics-Aware Fuzzers from Web API Schemas (Hatfield-Dodds)** —
    https://arxiv.org/pdf/2112.10328
    Formalizes turning API schemas into fuzzers. *Why it matters:* academic
    grounding for the valid/invalid boundary-case generation strategy.

## Synthesis → the pick

Every prior experiment in this series (001–010) is an **LLM-free *static*
analyzer** of MCP/Skill manifests. The convergent gap across signals 2, 3, 5, 6,
9 and 12 is *runtime*: the spec's server-side `MUST`s (outputSchema conformance,
structuredContent mirroring, `isError` semantics, not crashing on input) can only
be checked by **executing** a server — which the official conformance suite,
Inspector, and OpenAPI fuzzers all leave uncovered. `gauntlet` is the smallest
prototype that closes it: schema-driven input synthesis + a real stdio client +
an engine encoding MCP's result-shape invariants, shipped as a scored CI gate.
It is materially different from every prior entry (all static) and biased to the
priority MCP/agents domain.
