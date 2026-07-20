# gauntlet — MCP tool-contract conformance fuzzer
# Pure stdlib; no install step required.

PY ?= python

.PHONY: help test run demo demo-buggy json lint

help:
	@echo "make test        - run the pytest suite (39 tests)"
	@echo "make run         - audit the conformant example server (expect 100/100)"
	@echo "make demo        - audit good then buggy server"
	@echo "make demo-buggy  - audit the buggy server with --fail-on high (exits 1)"
	@echo "make json        - JSON report for the good server"

test:
	$(PY) -m pytest -q

run:
	$(PY) -m gauntlet run --server "$(PY) examples/server_good.py"

demo: run
	-$(PY) -m gauntlet run --server "$(PY) examples/server_buggy.py" --fail-on high

demo-buggy:
	$(PY) -m gauntlet run --server "$(PY) examples/server_buggy.py" --fail-on high

json:
	$(PY) -m gauntlet run --server "$(PY) examples/server_good.py" --json
