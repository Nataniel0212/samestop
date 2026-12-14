ROOT := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
QNX_BIN := $(ROOT)build/qnx/bin
QPP_BINS := qpp playback-connector playback-tool playback-recorder

# make qpp                  fetch + build QPP v1.1.0, install its programs into build/qnx/bin
# make target               build the target programs with qcc (loads the QNX SDP if needed)
# make deploy VM=t4         copy programs, slm/slmctl, catalog, SLM config, control script and
#                           sessions to /tmp/samestop on the VM (tools/deploy.sh)
# make catalog              regenerate catalog/samestop-amr_v1.json from host/catalog_spec.yaml
# make sessions             regenerate the case sessions (*.jsonl) and expected.json
# make batch BATCH=det-1    every case class 20 times on the VMs (samestop batch; VMS=t1,t2 by default)
# make report BATCH=det-1   summary.json and summary.md of the batch folder (samestop report)
# make test                 every case class once on one VM, a regression test (samestop test; VM=t4)
# make claims-lint          check published text for statements the project never makes (tools/claims-lint.sh)
VM ?= t4
VMS ?= t1,t2
CASE := $(ROOT)cases/SS-0001-ramp-sag
RECS := ramp_sag sustained_low
PY ?= $(firstword $(wildcard $(ROOT)host/.venv/bin/python) python3)
HOST_CLI = cd $(ROOT)host && $(PY) -c 'import sys; from samestop.cli import main; main(sys.argv[1:])'

.PHONY: qpp target deploy catalog sessions batch report test claims-lint
qpp:
	bash $(ROOT)third_party/fetch-qpp.sh
	mkdir -p $(QNX_BIN)
	@set -e; for b in $(QPP_BINS); do \
	  found=$$(find $(ROOT)third_party/qpp -type f -path "*/nto/x86_64/o/$$b" | head -n 1); \
	  if [ -z "$$found" ]; then echo "make qpp: $$b not found under */nto/x86_64/o/" >&2; exit 1; fi; \
	  cp "$$found" $(QNX_BIN)/$$b; echo "installed $$b"; \
	done

target:
	@if [ -n "$$QNX_TARGET" ]; then $(MAKE) -C $(ROOT)target all; \
	else bash -c 'source $(ROOT)tools/env.sh && $(MAKE) -C $(ROOT)target all'; fi

deploy:
	bash $(ROOT)tools/deploy.sh $(VM)

catalog:
	$(HOST_CLI) catalog catalog_spec.yaml $(ROOT)catalog/samestop-amr_v1.json

sessions:
	@mkdir -p $(ROOT)build/reports; set -e; for r in $(RECS); do \
	  $(HOST_CLI) convert $(ROOT)recordings/$$r.mcap $(CASE)/mapping.approved.yaml \
	    $(ROOT)catalog/samestop-amr_v1.json $(CASE)/sessions/$$r.jsonl --report $(ROOT)build/reports/$$r.report.json; \
	done
	cd $(ROOT)host && $(PY) -c 'import json, sys; from samestop.oracle import expected; \
	  d = sys.argv[1]; r = {n: expected(f"{d}/{n}.jsonl") for n in sys.argv[2:]}; \
	  f = open(f"{d}/expected.json", "w", encoding="utf-8", newline="\n"); json.dump(r, f, indent=1); f.write("\n")' \
	  $(CASE)/sessions $(RECS)
	@echo "written $(CASE)/sessions/{$(shell echo $(RECS) | tr ' ' ,)}.jsonl and expected.json"

batch:
	@test -n "$(BATCH)" || { echo "make batch: BATCH=<id> is required" >&2; exit 2; }
	$(HOST_CLI) batch $(BATCH) --vms $(VMS)

report:
	@test -n "$(BATCH)" || { echo "make report: BATCH=<id> is required" >&2; exit 2; }
	$(HOST_CLI) report $(CASE)/evidence/$(BATCH)

test:
	$(HOST_CLI) test $(CASE) --vm $(VM)

claims-lint:
	bash $(ROOT)tools/claims-lint.sh
