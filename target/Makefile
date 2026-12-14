# Target programs for QNX 8.0 x86_64, built with qcc from the QNX SDP.
#   source tools/env.sh          # loads the SDP (qcc on PATH, QNX_TARGET set)
#   make -C target gates         # -> build/qnx/bin/<program>
#   make -C target stoplogic     # -> build/qnx/bin/samestop-stoplogic
#   make -C target drive         # -> build/qnx/bin/samestop-drive
#   make -C target limiter       # -> build/qnx/bin/samestop-limiter
#   make -C target ctl           # -> build/qnx/bin/samestopctl
#   make -C target sigtap        # -> build/qnx/bin/samestop-sigtap (read-only signal observer, live view)
#   make -C target services      # all five of the above
#   make -C target host-test     # host gcc unit tests of the pure-C rules, helpers, drive model,
#                                # speed limits and sigtap line filter (tools/hostcc.sh, no qcc)
#
# Gate programs are one C file each. Services link their own sources with the
# common object set (target/common/*.c -> build/qnx/obj/common/*.o).

ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))..)
TGT  := $(ROOT)/target
BIN  := $(ROOT)/build/qnx/bin
OBJ  := $(ROOT)/build/qnx/obj

CC     := qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2
CFLAGS ?=
LDLIBS ?=
LINK    = $(CC) $(CFLAGS) -o $@ $(filter %.c %.o,$^) $(LDLIBS)

# G1 gate programs (throwaway checks of the QNX mechanisms the services rely on)
GATES := g1a_prio g1b_disconnect g1c_shm g1d_timer

# Common target library: QPP value files, shm state block, helpers, frame reader, drive client
# (headers: ss_msg.h, ss_log.h)
COMMON      := ss_qpp ss_state ss_util ss_frame ss_drive_client
COMMON_OBJS := $(addprefix $(OBJ)/common/,$(addsuffix .o,$(COMMON)))
COMMON_HDRS := $(wildcard $(TGT)/common/*.h)

STOPLOGIC := $(TGT)/stoplogic/main.c $(TGT)/stoplogic/rules.c $(TGT)/stoplogic/rules.h
DRIVE     := $(TGT)/drive/main.c $(TGT)/drive/drive_model.c $(TGT)/drive/drive_model.h
LIMITER   := $(TGT)/limiter/main.c $(TGT)/limiter/limits.c $(TGT)/limiter/limits.h
CTL       := $(TGT)/samestopctl/samestopctl.c
SIGTAP    := $(TGT)/sigtap/main.c $(TGT)/sigtap/tap.c $(TGT)/sigtap/tap.h

# the limiter links no ss_state.o: it cannot reach the stop logic's shm block
LIMITER_OBJS := $(addprefix $(OBJ)/common/,ss_qpp.o ss_util.o ss_frame.o ss_drive_client.o)

.PHONY: all gates common stoplogic drive limiter ctl sigtap services host-test clean sdp
all: gates services

services: stoplogic drive limiter ctl sigtap

gates: $(addprefix $(BIN)/,$(GATES))

common: $(COMMON_OBJS)

stoplogic: $(BIN)/samestop-stoplogic

drive: $(BIN)/samestop-drive

limiter: $(BIN)/samestop-limiter

ctl: $(BIN)/samestopctl

sigtap: $(BIN)/samestop-sigtap

$(BIN)/%: $(TGT)/gates/%.c | sdp $(BIN)
	$(LINK)

$(OBJ)/common/%.o: $(TGT)/common/%.c $(COMMON_HDRS) | sdp $(OBJ)/common
	$(CC) $(CFLAGS) -c -o $@ $<

$(BIN)/samestop-stoplogic: $(STOPLOGIC) $(COMMON_OBJS) $(COMMON_HDRS) | sdp $(BIN)
	$(LINK)

$(BIN)/samestop-drive: $(DRIVE) $(COMMON_OBJS) $(COMMON_HDRS) | sdp $(BIN)
	$(LINK)

$(BIN)/samestop-limiter: LDLIBS += -lm
$(BIN)/samestop-limiter: $(LIMITER) $(LIMITER_OBJS) $(COMMON_HDRS) | sdp $(BIN)
	$(LINK)

$(BIN)/samestopctl: $(CTL) $(COMMON_OBJS) $(COMMON_HDRS) | sdp $(BIN)
	$(LINK)

$(BIN)/samestop-sigtap: $(SIGTAP) $(COMMON_HDRS) | sdp $(BIN)
	$(LINK)

host-test:
	cd $(ROOT) && tools/hostcc.sh target/tests/test_rules.c target/stoplogic/rules.c -o build/host/test_rules
	cd $(ROOT) && build/host/test_rules
	cd $(ROOT) && tools/hostcc.sh target/tests/test_util.c target/common/ss_util.c target/common/ss_qpp.c -o build/host/test_util
	cd $(ROOT) && build/host/test_util
	cd $(ROOT) && tools/hostcc.sh -pthread target/tests/test_drive.c target/drive/drive_model.c -o build/host/test_drive
	cd $(ROOT) && build/host/test_drive
	cd $(ROOT) && tools/hostcc.sh target/tests/test_limits.c target/limiter/limits.c -o build/host/test_limits -lm
	cd $(ROOT) && build/host/test_limits
	cd $(ROOT) && tools/hostcc.sh target/tests/test_tap.c target/sigtap/tap.c -o build/host/test_tap
	cd $(ROOT) && build/host/test_tap

$(BIN) $(OBJ)/common:
	mkdir -p $@

sdp:
	@test -n "$$QNX_TARGET" || { echo "QNX SDP not loaded: source tools/env.sh first" >&2; exit 1; }

clean:
	rm -f $(addprefix $(BIN)/,$(GATES)) $(BIN)/samestop-stoplogic $(BIN)/samestop-drive $(BIN)/samestop-limiter \
		$(BIN)/samestopctl $(BIN)/samestop-sigtap $(COMMON_OBJS)
