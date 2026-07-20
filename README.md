# Development Experiment 011 — gauntlet

**An offline, LLM-free MCP tool-contract conformance fuzzer.**

`gauntlet` launches a Model Context Protocol (MCP) server, discovers every tool
it advertises, and runs each one through a *gauntlet* of schema-derived **valid**
and **adversarial** inputs over real MCP stdio. It then checks that the server's
live responses honour the tool's own advertised `inputSchema` / `outputSchema`
**and** MCP's result-shape invariants — the things the spec places on servers
but that nothing currently enforces at runtime. It prints a scored conformance
report and exits non-zero as a CI gate.

```
python -m gauntlet run --server "python examples/server_good.py"
# → overall score: 100/100  (exit 0)

python -m gauntlet run --server "python examples/server_buggy.py" --fail-on high
# → overall score: 61/100   (exit 1: CRITICAL/HIGH findings)
```

---

## Thesis

The 2026 MCP spec lifts tool `inputSchema`/`outputSchema` to full JSON Schema
2020-12 and states plainly: *"If an output schema is provided, servers **MUST**
provide structured results that conform to this schema; clients **SHOULD**
validate."* Yet **nothing verifies the server side**. The official
`modelcontextprotocol/conformance` suite checks JSON-RPC framing and capability
negotiation (protocol plumbing); MCP Inspector is a manual visual tool;
Schemathesis/hypothesis-jsonschema fuzz OpenAPI, not MCP. Meanwhile 40+ MCP CVEs
landed in the first four months of 2026 (~one every four days) and the recurring
remediation is *"strict output validation on all MCP responses."* The smallest
thing that proves the idea is a harness that **executes** each tool and grades
its responses against MCP's unique runtime contract — a dimension no *static*
analyzer can reach. That runtime angle is what makes this experiment novel
relative to the rest of the series (all prior entries are static analyzers).

## What it checks (the MCP result-shape invariants)

| Check | Code | Severity | Rule |
|---|---|---|---|
| Server crashes / dies on input | `crash` | CRITICAL | valid **or** adversarial input must never kill the transport |
| No response before timeout | `timeout` | HIGH | a wedged tool is a broken tool |
| Non-JSON on stdout | `stdout-pollution` | HIGH | stdio carries JSON-RPC only; logs belong on stderr |
| `outputSchema` declared but `structuredContent` missing | `missing-structured` | HIGH | spec: servers MUST provide conforming structured results |
| `structuredContent` violates `outputSchema` | `output-schema-breach` | HIGH | the core output contract |
| Malformed `content` array / block | `bad-content` | HIGH | every result needs a well-formed `content` array |
| JSON-RPC error on valid input | `error-on-valid` | HIGH | well-formed input shouldn't error at the protocol level |
| `structuredContent` not mirrored in a TextContent block | `missing-mirror` | MEDIUM | SEP-1624 backward-compat for pre-structured clients |
| Schema-invalid input accepted silently | `silent-accept` | MEDIUM | bad input must be rejected (`isError` or JSON-RPC error) |
| `isError` is not a boolean | `iserror-type` | MEDIUM | malformed result field |

Score starts at 100 per tool and loses points per finding
(CRITICAL −40, HIGH −15, MEDIUM −6, LOW −2); the server score is the mean.

## How to run

Requires **Python 3.11+**. No third-party dependencies.

```bash
# audit the bundled conformant server (expect a perfect score)
python -m gauntlet run --server "python examples/server_good.py"

# audit the bundled buggy server and fail CI on HIGH-or-worse
python -m gauntlet run --server "python examples/server_buggy.py" --fail-on high

# machine-readable output for dashboards / gates
python -m gauntlet run --server "python examples/server_good.py" --json

# audit any MCP stdio server of your own
python -m gauntlet run --server "node my-server.js" --fail-on medium
```

`make run` runs the good server; `make demo` runs both; `make test` runs the
suite. See the `Makefile`.

### As a CI gate

```yaml
- run: python -m gauntlet run --server "python my_server.py" --fail-on high
```

Exit codes: `0` clean (or below threshold), `1` a finding at/above `--fail-on`,
`2` the audit couldn't run (handshake/discovery failed), `3` bad usage.

## Architecture

```
        ┌──────────────┐   inputSchema    ┌───────────────┐
        │  generator   │ ───────────────► │  valid + bad  │
        │ (seeded, det)│                   │  test cases   │
        └──────────────┘                   └──────┬────────┘
                                                  │ tools/call over stdio
   ┌──────────────┐   tools/list    ┌─────────────▼───────────┐
   │  mcp_client  │ ◄─────────────► │        engine           │
   │ (stdio JSON- │   initialize    │  grades each response    │
   │  RPC, 1 sess │   tools/call    │  vs MCP invariants +     │
   │  per tool)   │                 │  outputSchema (validator)│
   └──────────────┘                 └─────────────┬───────────┘
                                                  │ Finding[]
                                          ┌───────▼────────┐
                                          │ report / CLI   │
                                          │ text · json ·  │
                                          │ exit-code gate │
                                          └────────────────┘
```

Components (all pure-stdlib):

- **`jsonschema_mini.py`** — a bounded-depth JSON Schema validator covering the
  subset real MCP schemas use. Unknown keywords pass (never a false failure);
  external `$ref`s are never dereferenced (per spec security guidance).
- **`generator.py`** — deterministic, seeded synthesis of schema-*valid*
  boundary inputs and schema-*invalid* adversarial inputs. Every case is
  re-validated before labelling, so labels are provably correct.
- **`mcp_client.py`** — a minimal newline-delimited JSON-RPC stdio client
  (initialize handshake, `tools/list`, `tools/call`) with a background reader
  thread, per-request timeouts, and full capture of stderr and non-JSON stdout.
- **`engine.py`** — opens **one session per tool** (so a crashing tool can't
  poison its siblings), runs valid cases first, and grades each response into a
  `Finding`.
- **`report.py` / `cli.py`** — text and JSON rendering plus the CI exit gate.
- **`examples/`** — a fully conformant server and a deliberately non-conformant
  one (six distinct ground-truth bugs) that double as the test fixtures.

### Design trade-offs (two approaches considered)

1. **Reuse the official `@modelcontextprotocol/sdk` client + hypothesis /
   Schemathesis** for input generation. *Pro:* less code. *Con:* pulls a heavy
   dependency tree into what must run in untrusted, offline CI; Schemathesis
   speaks OpenAPI, not MCP tool schemas; and none of it encodes MCP's *result*
   invariants (structuredContent↔TextContent mirror, `isError` semantics), which
   is the whole point. It also couldn't run against a bare Python checkout.
2. **A minimal, self-contained stdlib harness** (chosen). *Pro:* zero deps,
   deterministic, cross-platform, and the invariants live in one readable
   `engine.py`. *Con:* the validator and client are subsets, not the full spec —
   acceptable because we only ever *widen* toward "pass" on unknown constructs,
   so we never emit a false conformance failure.

Per-tool sessions cost one extra `initialize` per tool (cheap on stdio) but buy
crash isolation and make the tool the unit of scoring. A single shared session
would be marginally faster but one crashing tool would abort the whole audit.

## Sample run

```
$ python -m gauntlet run --server "python examples/server_good.py"
gauntlet — MCP tool-contract conformance report
====================================================
server   : python examples/server_good.py
identity : example-good v0.1.0  (protocol 2025-06-18)
tools    : 3   findings: 0

[100/100] add (outputSchema)  — 6 cases
        ✓ conformant
[100/100] greet  — 6 cases
        ✓ conformant
[100/100] clamp (outputSchema)  — 7 cases
        ✓ conformant

overall score: 100/100

$ python -m gauntlet run --server "python examples/server_buggy.py" --fail-on high
...
[ 33/100] add_broken (outputSchema)  — 4 cases
        ✖ CRIT  crash: server process crashed on schema-invalid input
        ✖ HIGH  output-schema-breach: structuredContent does not conform to declared outputSchema
        ▲ MED   silent-accept: schema-invalid input was accepted without isError ...
[ 60/100] crasher  — 2 cases
        ✖ CRIT  crash: server process crashed on schema-invalid input
[ 28/100] noisy  — 4 cases
        ✖ HIGH  stdout-pollution: server wrote non-JSON line(s) to stdout ...
[ 82/100] bad_iserror  — 3 cases
        ▲ MED   iserror-type: 'isError' must be a boolean, got str

findings by severity: CRITICAL:2  HIGH:5  MEDIUM:13
overall score: 61/100

FAIL: found CRITICAL finding(s) at/above threshold HIGH.   # exit code 1
```

## Assumptions & limitations

- **Transport:** stdio only (the most common local-server transport). Streamable
  HTTP is out of scope for this prototype; the engine/generator are transport-
  agnostic and a client swap would extend it.
- **Protocol version:** the client advertises `2025-06-18` and performs the
  stateful `initialize` handshake used by shipping SDKs. The 2026-07-28 RC's
  stateless per-request `_meta` lifecycle is not yet implemented.
- **Validator subset:** the bundled validator covers the keywords that appear in
  real MCP schemas (see `jsonschema_mini.py` docstring). Unknown keywords and
  external `$ref`s are treated as "pass" so the auditor **never reports a false
  violation** — the cost is that it may miss a violation of an unsupported
  keyword (a false *negative*, the safe direction for a gate).
- **Semantics:** `gauntlet` checks *contract* conformance, not business
  correctness. A tool that returns `{"sum": 999}` for `2+2` passes if `999`
  satisfies the `outputSchema`. It complements, not replaces, unit tests.
- **`silent-accept` is MEDIUM by design:** the spec does not strictly require
  servers to reject schema-invalid input, but blind acceptance is the reliability
  and injection smell behind many 2026 MCP CVEs, so it is surfaced (below the
  `--fail-on high` default, so it won't break CI unless you opt in).
- Determinism is seeded (`--seed`); the same server + seed yields the same report.

## Layout

```
gauntlet/            the auditor package (python -m gauntlet)
  jsonschema_mini.py   bounded JSON Schema validator (stdlib)
  generator.py         seeded valid/invalid input synthesis
  mcp_client.py        stdio JSON-RPC MCP client
  engine.py            conformance invariants + scoring
  report.py, cli.py    rendering + CI gate
examples/
  server_good.py       conformant reference server (scores 100)
  server_buggy.py      six ground-truth bugs (test fixture)
  _mcp_server_lib.py   shared stdio server framework (SUT-side)
tests/                 39 tests: validator, generator, client, e2e
```

## License

MIT — see [LICENSE](LICENSE).
