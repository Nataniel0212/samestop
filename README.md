# SameStop

**SameStop reproduces an intermittent robot stop from a field recording on QNX 8.0 – the same stop, on the same input sample, in every run that counts – and then proves the fix.**

> **SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model. See [Data provenance](#data-provenance).

Video: https://www.youtube.com/watch?v=qd2810cCNfM · Repository: https://github.com/Nataniel0212/samestop · Evidence: [`cases/SS-0001-ramp-sag/evidence/b2/summary.md`](cases/SS-0001-ramp-sag/evidence/b2/summary.md) · Licence: [Apache-2.0](LICENSE)

**What it is.** The input is a ROS 2 recording (MCAP) of a robot stop that the lab cannot reproduce; in this project, a synthetic one. SameStop replays it on QNX 8.0 through QNX's own signal service, QPP, at `/dev/signal`. The robot's stop logic is a C service supervised by QNX's System Launch and Monitor (SLM). It reads those signal files as it would on the robot, and it decides only on the input sample number and recorded time. Every run kills the stop logic mid-replay; SLM restarts it, and it restores its state from shared memory. A host tool judges each run PASS, FAIL or INVALID, and every run is published.

An input sample is one step of the recording (one `Replay.Seq` value), 0.02 s of recorded time: input sample #2010 lies at 40.2 s of recorded time.

## Results: batch b2

Case SS-0001, "Pallet robot stopped mid-aisle at 19% battery". Batch `b2` runs four classes (recording × rule × kill point), 20 runs each, on QNX 8.0 virtual machines. Every run is set to kill the stop logic mid-replay: at input sample 1500, which lies outside every low-voltage stretch of both recordings, or at 2500, after the stop.

1. **The field bug, reproduced:** rule v1 (as shipped: stop on the first input sample below 42.0 V) stops the robot at input sample #2010 in 19/20 replays of the ramp recording (1 INVALID), each set to kill the stop logic at input sample 1500.
2. **A restart never lifts a stop:** killed at input sample 2500, after the stop, the stop logic comes back still stopped at #2010 (`restored_latched=1`) in 18/20 (2 INVALID).
3. **The fix:** rule v2 (stop only after 2.0 s of recorded time below 42.0 V) gives no stop on the same recording in 17/20 (3 INVALID).
4. **The fix did not delete the check:** on a control recording with a truly low battery, v2 still stops at #2103 in 20/20.
5. **Nothing filtered:** all 80 runs are in the repo with their verdicts and published logs (PASS 74, FAIL 0, INVALID 6); the stop logic was killed mid-replay in 80 of them. An INVALID run counts neither as PASS nor as FAIL; [`NOTE.md`](cases/SS-0001-ramp-sag/evidence/b2/NOTE.md) lists the six and says what is and is not known about them.

The same in one line, verbatim from b2's `summary.json`: ramp_sag v1 (as shipped): STOP at #2010 in 19/20 (1 INVALID) · ramp_sag v1, killed after the stop: still stopped at #2010 in 18/20 (2 INVALID) · ramp_sag v2 (fix): no stop in 17/20 (3 INVALID) · sustained_low v2 (truly low battery): STOP at #2103 in 20/20 · samestop-stoplogic killed mid-replay in 80/80 runs

## The problem

A robot stops in the field but never in the lab. The pattern is public: in [ros-navigation/navigation2 issue #5941](https://github.com/ros-navigation/navigation2/issues/5941) a team added a recorder to their stack to catch an intermittent failure, and the issue was closed after they could not reproduce it. That is a different fault from ours; we cite it only as the pattern, and its recording is not used anywhere in this project. QNX's 2026 survey of 1,000 software developers and engineers working on commercial robotics programs reports: "Debugging and testing is the second most common challenge, cited by 41%" ([Inside the Robot: Architecture Benchmark Report](https://qnx.software/content/dam/qnx-xwalk/pdf/reports/qnx-inside-the-robot-report.pdf), page 8 of the PDF; [report page](https://qnx.software/en/reports/inside-the-robot)).

SameStop is for the engineer who receives a ROS 2 recording and a ticket like that. With it they:

1. map the recording to the robot's QNX signals: Claude drafts, a lint checks, the engineer approves every line;
2. replay it on QNX until the stop happens on the same input sample in every run that counts;
3. prove the fix, with a control recording that must still stop;
4. keep the case as a regression test (`samestop test`).

## How it works

```
HOST (Linux or WSL2, Python 3.12)                       QNX 8.0 VM (QEMU x86_64, 2 vCPU)
ramp_sag.mcap ─┐ samestop draft (one claude -p call)    CPU0: playback-tool ─► playback-connector ─► qpp (/dev/signal)
sustained_low ─┘  → lint → engineer approves                          │ poll + read             │ poll + read
               → samestop convert → sessions/*.jsonl ─scp─►           ▼                         ▼
               → samestop oracle  → expected.json         samestop-stoplogic 40f      samestop-limiter 35f
samestop run / batch ──ssh──► samestop.ksh reset             │ latch in /dev/shmem      │
       ▲                       kill-at · replay · collect    │ SAFETY (MsgSend)         │ CMD (MsgSend)
       │ verdict.json per run                                ▼                          ▼
samestop report → summary.md                              samestop-drive 30f  (name_attach, tick pulse, HOLD on disconnect)
                                                     CPU1: samestopctl kill-at (SIGKILL to the stop logic at sample N)
                                                     All services supervised by: slm -n /dev/slm-samestop -R 20/min
```

- **Rules** (`target/stoplogic/rules.c`): v1, as shipped, latches `BATTERY_CRITICAL` on the first input sample below 42.0 V. v2, the fix, stops once the voltage has been below 42.0 V for 2.0 s of recorded time; only an evaluated sample at or above 42.0 V resets that window. ESTOP and the protective field stop at once in both. Each input sample is 0.02 s of recorded time; the rules use `Replay.Seq` and recorded time only, never the clock.
- **Recordings** (`recordings/`): `ramp_sag.mcap` is the fault: on a ramp with 850 kg on the forks the pack voltage is below 42.0 V for 7 input samples, #2010 to #2016, and the recorded field firmware stops the robot. `sustained_low.mcap` is the control: a truly low battery.
- **Replay on QNX:** the converter writes each input sample as `Replay.SeqBegin = k`, the changed signals, `Replay.Seq = k` last. QNX's own playback tools write it into QPP (QNX POSIX Publish Subscribe Service) at `/dev/signal`. Three C services read the same signal files the robot would: the stop logic (the function under test), a speed limiter and a drive model. QPP carries inputs and observation mirrors only; the stop reaches the drive by native message passing on its own connection, and the limiter's speed commands on another.
- **Fault injection:** `samestopctl kill-at` kills the stop logic with SIGKILL once it has evaluated input sample 1500 (or 2500, after the stop). The drive sees the disconnect and holds (unless it has already stopped). SLM starts the stop logic again; the new process restores the latch and the v2 window from shared memory and goes on with the next new input sample.
- **Verdict per run** (`host/samestop/verdict.py`):
  - **PASS:** the stop sample in `stoplogic.log`, the stop sample in QPP and the oracle's expected sample agree (or none of the three has a stop), and the killed stop logic came back as a new generation at FIFO 40 on CPU0 (still stopped, if it was killed after the stop).
  - **FAIL:** a valid run with the wrong stop: another sample, a stop where none was expected, none where one was, or a stop not restored after the restart.
  - **INVALID:** the run does not count. Examples: the stack did not start fresh, a process ran off its priority or CPU, the kill came late, a check of the stop logic's input failed, a log is incomplete. The reason is in `verdict.json` in words; a failed input check, a late kill and an unread final signal state each publish one generic sentence, and the detail stays in the internal archive. INVALID runs are published like the others, never re-run or filtered. All rules: [evidence.md §7](docs/evidence.md#7-pass-fail-and-invalid-in-plain-words).

## Where the QNX connection is

Line numbers are for the commit this README ships with.

| File | Function / lines | What it shows | Video |
|---|---|---|---|
| [`target/etc/samestop.xml`](target/etc/samestop.xml) | `stoplogic` component, lines 54–64 (and the four components above it) | One SLM instance supervises qpp, the connector and the three services: `<SLM:priority>` 40f / 35f / 30f, `<SLM:runmask>0x1` (CPU0), `<SLM:repair>restart`, start order through `depend`. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/common/ss_frame.c`](target/common/ss_frame.c) | `ss_fr_next()` line 137, `fr_deliver()` line 114 | The services read the replayed signals from QPP value files under `/dev/signal` with `poll()` and `read()`, the same calls they would make on the robot. An input sample is evaluated only if `Replay.SeqBegin` still equals `Replay.Seq` after its inputs were read. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/common/ss_drive_client.c`](target/common/ss_drive_client.c) | `ss_dc_connect()` line 27, `ss_dc_send()` line 44 | `name_open("samestop-drive")` and `MsgSend`: the stop logic sends SAFETY to the drive for every evaluated input sample, and the drive's reply is the acknowledgement. The limiter sends CMD on its own connection. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/drive/main.c`](target/drive/main.c) | `main()` lines 321–366, `on_disconnect()` line 200 | `name_attach`, a `timer_create(SIGEV_PULSE)` tick on a side channel, one `MsgReceive` loop. `_PULSE_CODE_DISCONNECT` from the stop logic's connection puts the drive in HOLD at once, so it never keeps driving on a stale command. While it serves a message it runs at the sender's priority. | [1:24](https://www.youtube.com/watch?v=qd2810cCNfM&t=84) |
| [`target/common/ss_state.c`](target/common/ss_state.c), [`target/stoplogic/main.c`](target/stoplogic/main.c) | `ss_state_open()` line 18; `restore()` line 141, `persist()` line 168 | The latch and the v2 window live in POSIX shared memory `/dev/shmem/samestop-state` (mode 0600, C11 atomics), written before the SAFETY send. A restarted stop logic restores them: `restored_latched=1 stop_seq=2010` in its START line. | [1:44](https://www.youtube.com/watch?v=qd2810cCNfM&t=104) |
| [`target/samestopctl/samestopctl.c`](target/samestopctl/samestopctl.c) | `cmd_kill_at()` line 245 | Fault injection from CPU1 at RR 20: SIGKILL to `samestop-stoplogic` once its state block shows input sample N evaluated. It watches the stop logic's shared memory read-only and never opens QPP. | [1:24](https://www.youtube.com/watch?v=qd2810cCNfM&t=84) |
| [`target/etc/samestop.ksh`](target/etc/samestop.ksh) | `ss_reset()` line 174 | The operator's reset before each run: stop the services, remove the shared-memory block (the only thing that clears a latched stop), `slmctl "restart qpp"`, start the services, `samestopctl wait-ready`. | – |
| [`host/samestop/runner.py`](host/samestop/runner.py) | `run()` line 641, playback command line 325 | Starts QNX's playback tool with `on -C 0 -p 10r`, records `pidin` scheduling (`sched.txt`) and `slmctl listall -v` before and after each run. | – |
| [`target/stoplogic/rules.c`](target/stoplogic/rules.c) | `rule_v1_first_sample()` line 45, `rule_v2_sustained_2s()` line 56 | The function under test: the bug (v1) and the fix (v2), in plain C with no QNX headers. Everything above exists to run this code on recorded input and to prove what it decided. | [1:52](https://www.youtube.com/watch?v=qd2810cCNfM&t=112) |

On a running VM, a QNX engineer can check the placement directly: `pidin -p samestop-stoplogic -F "%a %b %N %p %i"` (40f, runmask 0x1; the format `sched.txt` uses) and `/tmp/samestop/bin/slmctl -n /dev/slm-samestop "listall -v"` (five components ACTIVE; a new pid for `stoplogic` after a kill).

## Read the evidence without a VM

1. Open [`cases/SS-0001-ramp-sag/evidence/b2/summary.md`](cases/SS-0001-ramp-sag/evidence/b2/summary.md). It has the headline, one row per class, and every run of the batch with its result, stop sample and reason, FAIL and INVALID included. `summary.json` holds the same, machine-readable; `batch.json` holds the plan and its provenance (commit `afa507e5fe3ad632d2c12dced0e59b2a1b74240c`, catalog, mapping approval digest, session hashes). That commit is in the unpublished development history; this repository is published as one commit, with the same inputs and the same code, except a stricter QPP pin check (`third_party/fetch-qpp.sh`) and a host-compiler hint (`tools/hostcc.sh`); the programs are the same ([evidence.md](docs/evidence.md)).
2. Open one run folder, for example [`cases/SS-0001-ramp-sag/evidence/b2/runs/b2-002-rs-v1-k2500-t2/`](cases/SS-0001-ramp-sag/evidence/b2/runs/b2-002-rs-v1-k2500-t2/). Run ids are `<batch>-<slot>-<class>-<vm>`, for example `b2-001-rs-v1-k1500-t1`. Each folder holds:

| File | What to look for |
|---|---|
| `verdict.json` | `result`, `reason`, `stop_seq_log`, `stop_seq_qpp`, `expected`, `kill_requested`, `kill_actual`, both generations with pid, policy, priority and runmask; commit, catalog, mapping and session hashes |
| `stoplogic.log` | `START … gen=1`, `STOP … seq=2010 t_rec_ms=40200 reason=BATTERY_CRITICAL`, and after the kill `START … gen=2` (with `restored_latched=1 stop_seq=2010` in a kill-after-stop run) |
| `killat.log` | `ARM requested=N policy=RR prio=20 runmask=0x2` and `KILL requested=N actual=M` |
| `drive.log` | absent when withheld (see [Limits](#limits)); the drive's states: `STATE from=DRIVE to=HOLD cause=disconnect` at the kill, `STATE from=HOLD to=DRIVE cause=safety_run gen=2`, `STATE from=DRIVE to=STOPPED seq=2010 cause=safety_stop` |
| `slm_before.txt`, `slm_after.txt` | `slmctl listall -v`: the same five components, a new pid for `stoplogic` after the kill |
| `sched.txt` | `pidin` before and after the replay: 40f / 35f / 30f, runmask 0x1 |
| `limiter.log`, `status.json`, `uname.txt` | the limiter's START line; the shared-memory block and QPP stop signals after the run; `QNX … 8.0.0 … x86_64` |

The stop logic's start line, as the code prints it (`target/stoplogic/main.c`):

```
START run=<run_id> gen=2 pid=<pid> rule=v1 policy=FIFO prio=40 runmask=0x1 restored_latched=1 stop_seq=2010 low_since=2010
```

3. With only the Python venv (no QNX; define `samestop` as in [The host CLI](#the-host-cli)), the oracle shows what every run is judged against, and the lint demo runs offline:

```bash
samestop oracle cases/SS-0001-ramp-sag/sessions/ramp_sag.jsonl        # v1 stops at 2010, v2 none
samestop oracle cases/SS-0001-ramp-sag/sessions/sustained_low.jsonl   # v1 35, v2 2103
samestop lint cases/SS-0001-ramp-sag/demo/mapping.planted-mistakes.yaml recordings/ramp_sag.mcap catalog/samestop-amr_v1.json
```

## Build and run

Clone the repository and run every command from its root: `git clone https://github.com/Nataniel0212/samestop && cd samestop`. claims-lint and two host tests read git's file list, so a ZIP download without `.git` fails them.

### Prerequisites

- Linux or WSL2 with Ubuntu 24.04. We ran everything as root in WSL2; the defaults below assume that.
- QNX SDP 8.0 with a QNX Everywhere licence. `tools/env.sh` loads it from `$QNX_SDP` (default `/root/qnx800`) and unsets `NAME`, which WSL exports and which breaks the QPP build. If the SDP is not in `/root/qnx800`, export `QNX_SDP` with its folder first: `tools/env.sh`, `make qpp` and `tools/deploy.sh` read it.
- QEMU with KVM, and one or more QNX 8.0 x86_64 VMs (below). A batch on two VMs needs two.
- Python 3.12 with venv (`apt install python3.12-venv`; venv below), `git`, host `make` and `gcc` for the C unit tests (`apt install make gcc libc6-dev`; the SDP's environment also puts a `make` on PATH), `ssh` and `scp`.
- Optional, only for a new AI draft: the Claude Code CLI (`claude`) on your own login.
- Environment (all optional): `SSH_KEY` (default `/root/.ssh/id_ed25519`), `VMROOT` (`/root/qnxvm`), `QNX_SDP` (`/root/qnx800`), `SAMESTOP_ARCHIVE` (`/root/samestop-archive`: internal files that are never published, see [Limits](#limits)). Export them to override these `/root` defaults, for example when you do not run as root. The live-view bridge uses the defaults and reads none of these.

**QNX 8.0 VM image.** Build it with the SDP's `mkqnximage`, in an empty folder per VM. The one option that matters beyond the defaults is `--ssh-ident` (root login by key: the host tools use ssh and scp as root). Keep the defaults `--cpu=2 --ram=1G`: the services run on CPU0, kill-at and the live-view tap on CPU1.

```bash
source "${QNX_SDP:-/root/qnx800}/qnxsdp-env.sh"
mkqnximage --type=qemu --arch=x86_64 --cpu=2 --ram=1G --ssh-ident=$HOME/.ssh/id_ed25519.pub
```

Boot it under QEMU with KVM on a network the host reaches by ssh (`mkqnximage --run` is the SDP's way; we used a bridged network). `/tmp` on the VM is a RAM file system: after a VM reboot, deploy and start again.

**VM names.** `samestop batch` and `samestop test` address VMs as `t1`, `t2`, … and ask a helper for each address: `VMDIR=$VMROOT/<tN> bash $VMROOT/tools/vm.sh ip` must print the VM's IPv4 address. Our helper is not part of this repo; a minimal stand-in that reads the address from a file:

```bash
export VMROOT=${VMROOT:-/root/qnxvm}
mkdir -p "$VMROOT/tools" "$VMROOT/t1"
printf '#!/bin/bash\n[ "$1" = ip ] && cat "$VMDIR/ip"\n' > "$VMROOT/tools/vm.sh"
echo 192.0.2.11 > "$VMROOT/t1/ip"      # your VM's address
```

`samestop run --vm`, `tools/deploy.sh` and the live-view bridge also take an IPv4 address directly.

**Python venv** at `host/.venv` (the Makefile and the commands below expect it there):

```bash
python3 -m venv host/.venv
host/.venv/bin/pip install -r host/requirements.lock.txt -r host/requirements-dev.txt
```

### The host CLI

`host/pyproject.toml` declares a `samestop` console script, but the venv above does not install the package. From the repo root, define `samestop` as a shell function instead:

```bash
export SAMESTOP_ROOT=$(pwd)
samestop() { PYTHONPATH="$SAMESTOP_ROOT/host" "$SAMESTOP_ROOT/host/.venv/bin/python" -c 'import sys; from samestop.cli import main; main(sys.argv[1:])' "$@"; }
samestop --help
```

### Build

```bash
source tools/env.sh          # QNX SDP: qcc and make on PATH
make qpp                     # clone QPP v1.1.0 from upstream, check commit b5ca892, build it; installs qpp,
                             # playback-connector, playback-tool, playback-recorder into build/qnx/bin
make target                  # qcc -Vgcc_ntox86_64: samestop-stoplogic, -drive, -limiter, samestopctl, samestop-sigtap
                             # (and the G1 gate checks, which deploy skips)
make -C target host-test     # host gcc unit tests: rules, helpers, drive model, speed limits, sigtap filter
(cd host && .venv/bin/python -m pytest -q)    # host Python tests, no VM
```

The last two lines need no QNX SDP: with host `make` and `gcc` (Prerequisites) they also run in a shell that has not sourced `tools/env.sh`.

`make catalog` and `make sessions` regenerate `catalog/samestop-amr_v1.json`, the sessions and `expected.json`; their outputs are committed, so a fresh clone does not need them.

### Deploy and start

```bash
make deploy VM=t1                                          # tools/deploy.sh: programs, slm and slmctl from the SDP,
                                                           # catalog, samestop.xml, samestop.ksh, sessions -> /tmp/samestop
ssh root@<vm-address> 'ksh /tmp/samestop/samestop.ksh start'     # SLM instance /dev/slm-samestop
ssh root@<vm-address> 'ksh /tmp/samestop/samestop.ksh status'    # exit 0 when every component is ACTIVE
```

### One run, a batch, a report, a regression test

```bash
samestop run --rec ramp_sag --rule v1 --kill-at 1500 --vm t1     # -> cases/SS-0001-ramp-sag/evidence/dev/runs/<run_id>/
samestop batch det-1 --count 1 --vms t1,t2                       # every class once (internal batch, gitignored), then its report
samestop report cases/SS-0001-ramp-sag/evidence/det-1            # summary.json + summary.md; same folder, same files
samestop test cases/SS-0001-ramp-sag --vm t1                     # one run per class: the field bug as a regression test
make claims-lint                                                 # tools/claims-lint.sh over README, NOTICE, docs, cases, host/live
```

- Each run deploys what changed, resets the stack (`samestop.ksh reset`), arms kill-at, replays at speed 1, collects the logs and judges them.
- An evidence batch is `samestop batch b<n>`: every class × 20 on a clean tree, refused otherwise. `batch` and `test` also refuse when the approval digest in `mapping.approved.yaml` no longer matches the mapping, or the catalog changed since the approval. `make batch BATCH=<id> VMS=t1,t2`, `make report BATCH=<id>` and `make test VM=t1` wrap the same commands.
- Exit status of `run`, `batch` and `test`: 0 all PASS, 1 a FAIL (`test` exits 1 whenever one of its runs FAILs, even if a later class could not run), 2 refused before anything ran, 3 an INVALID and no FAIL, 4 runner error or batch not complete (`samestop batch <id> --resume` goes on).

### Live view

```bash
python3 host/live/bridge.py --vm t1        # then open http://localhost:8765
```

The bridge listens on 127.0.0.1 only, port 8765; `--host` and `--port` change that. If another program on the machine with the browser already holds 8765 (Docker Desktop did on our Windows laptop), use another port, for example `--port 8766`, and open that one.

The bridge runs `samestop-sigtap` (a read-only observer of the signal files) on CPU1 over one ssh connection and serves the page: timeline, robot, stop banner, lamp, restart toast. During a replay it also reads kill-at's `KILL` line from the target, through a second session on that same connection. The page never shows a time.

The page shows a restart of the stop logic from its kill point: the start of HOLD if the page saw the drive enter HOLD first, otherwise kill-at's `KILL` line. The toast, the timeline mark at the kill point's input sample, and the new pid and `start #` on the "On QNX" tile appear together, a fixed display delay after the kill point, never earlier, and only once the page has seen the new generation. If the page knows no kill point by the replay's last input sample, it shows the restart there, without a mark. When the stop logic is killed after a latched stop, the drive stays STOPPED (no HOLD), and the page shows that restart, as "still stopped", only when the replay reaches its last input sample. The display is decoupled from the restart, so it says nothing about how long a restart takes.

Batch runs refuse to start while `samestop-sigtap` runs: stop the bridge before a batch.

## The AI mapping step

A recording's fields have to be mapped onto the robot's QNX signals (`catalog/samestop-amr_v1.json`, generated from `host/catalog_spec.yaml`). Claude drafts that mapping, a deterministic lint checks it against the data and the catalog, an engineer approves every line, and the converter refuses anything that is not approved.

```bash
samestop draft recordings/ramp_sag.mcap catalog/samestop-amr_v1.json my.draft.yaml --provider claude-code-cli
    # writes the request to my.draft.yaml.cli/ (system.txt, user.txt, schema.json, command.txt); makes no call
samestop draft recordings/ramp_sag.mcap catalog/samestop-amr_v1.json my.draft.yaml --provider claude-code-cli --yes-call-api
    # one `claude -p` call on your own Claude Code login (command from $SAMESTOP_CLAUDE_CMD, default claude)
samestop lint my.draft.yaml recordings/ramp_sag.mcap catalog/samestop-amr_v1.json
samestop approve my.draft.yaml recordings/ramp_sag.mcap catalog/samestop-amr_v1.json --by <name> --out my.approved.yaml
samestop convert recordings/ramp_sag.mcap my.approved.yaml catalog/samestop-amr_v1.json my.jsonl --report my.report.json
```

What happened for this case:

1. **One real call.** `claude -p` with structured output (a JSON schema), model `claude-opus-5-5`, effort high, no tools. The request: the catalog signals the replay may write, and every recording topic with its message definition (comments included) and the observed range of each field. The result is [`mapping.draft.yaml`](cases/SS-0001-ramp-sag/mapping.draft.yaml); its `drafted_by` block records the provenance (`claude-code-cli`, model, CLI version `Claude Code 2.1.346`, `prompt_sha256` of the exact request). The call's saved output was parsed with `--envelope FILE --cli-version TEXT`. Every entry starts as `approved: false`.
2. **The real result.** Claude drafted all 25 entries and 25 ignore rules. Lint: 0 errors, 1 warning: 4 NaN battery-temperature samples (entry e16), which the converter drops and reports ([`mapping.draft.lint.txt`](cases/SS-0001-ramp-sag/mapping.draft.lint.txt)). The draft maps the battery current with scale −1: ROS `sensor_msgs/BatteryState` current is negative when discharging, the catalog's `Battery.Current` is positive. The system prompt (`SYSTEM` in `host/samestop/mapping.py`) states that ROS sign convention, so the model followed its instructions here; it did not find the trap on its own.
3. **Human approval.** The engineer (Nataniel) reviewed and approved all 25 entries and 25 ignore rules, acknowledging the warning: [`mapping.approved.yaml`](cases/SS-0001-ramp-sag/mapping.approved.yaml), approval digest `6d7c8dbe60861e3f…`. The approval binds that digest to the catalog hash and to the hash of every topic's message definition.
4. **What lint catches, on a labelled copy.** [`demo/mapping.planted-mistakes.yaml`](cases/SS-0001-ramp-sag/demo/) is the real draft with two mistakes planted by hand: the current's sign flip removed (e14) and the `/fork_state.pallet_detected` entry deleted. Lint rejects it and `samestop approve` refuses it (`REFUSED: fix the errors above before approving`). It is never approved, converted or replayed.

```
  ERROR /fork_state.pallet_detected  UNMAPPED field (bool): map it or ignore it with a reason
  ERROR e14                          146/4500 samples (3.24 %) would be rejected: {'below min -60.0': 146}; transformed range [-172, -8] vs catalog [-60.0, 400.0]
  WARN  e16                          4/4500 samples (0.09 %) would be rejected: {'non-finite (NaN/Inf)': 4}; transformed range [31, 32.8] vs catalog [-20, 80]
  -> 2 errors, 1 warnings
```

5. **What the converter refuses:** a mapping without approval, edited after approval (digest mismatch), approved against another catalog, with an unapproved entry or ignore rule, a topic whose message definition changed, an unmapped field, or a target owned by a service (`target Robot.Safety.StopActive is owned by 'stop_logic', replay may not write it`). It drops NaN and out-of-range values and reports them; the conversion fails (exit status 4, report verdict FAIL) when more than 1 % of a signal's values are rejected.
6. **What lint cannot catch:** a wrong mapping that stays in range, for example left and right motor currents swapped. The engineer's approval is the real guard.

Every run's `verdict.json` records the catalog, mapping and session hashes it ran with; each batch's `batch.json` adds the approval digest.

## Data provenance

The "field recording" in this project is synthetic. We generated it with `recordings/gen_recording.py`; it contains no customer data, and its MCAP metadata says so (`samestop.provenance: synthetic=true, not_customer_data=true`). Its fault is modelled on two publicly reported mechanisms: robot battery logic that powers a robot off on low battery readings ([turtlebot/turtlebot4 issue #124](https://github.com/turtlebot/turtlebot4/issues/124)), and motor-controller undervoltage under high current. The electrical numbers (pack resistance 0.0225 Ω, about 170 A peak, a 42.0 V cutoff, a field stop-chain delay of 0.16 s of recorded time) are an illustrative model, not measurements. The pattern of an intermittent field failure that a team could not reproduce is real and public (for example [ros-navigation/navigation2 issue #5941](https://github.com/ros-navigation/navigation2/issues/5941), closed after the team could not reproduce it); that issue is a different fault, and its recording is not used, included or shown anywhere in this project. Replay is open-loop: after the recorded field stop, the recorded robot is parked, so a fixed-firmware replay continues with battery data from a stopped robot. SameStop is a test tool, not a certified safety function.

Generation is reproducible (fixed seeds); see [`recordings/PROVENANCE.md`](recordings/PROVENANCE.md). The converter copies the synthetic flag into the signal `Robot.Replay.Synthetic`, and the live page shows the SYNTHETIC label at all times.

## Limits

Short list; the full one, with "Deliberately not used", is in [`docs/limits.md`](docs/limits.md).

- Synthetic recording, illustrative electrical model, open-loop replay. The drive is a model; no motor moves. SameStop is a test tool, not a certified safety function.
- Claims are input sample numbers and counts only: "the same input sample", never "the same place" (the drive model integrates distance on its own tick), and never a time. We publish no timing or performance figures about QPP, the playback tools, SLM or the QNX OS (QNX licence 4.6(i)).
- One environment: QEMU/KVM VMs inside WSL2 on one laptop. The services run as root. No test under extra CPU load was run.
- The evidence kills only the stop logic. A drive restart, with the limiter reconnecting, was checked once on one VM, outside the evidence.
- `kill_actual` may be one or two input samples past `kill_requested`: kill-at reacts to the samples the stop logic has already stored in shared memory.
- HOLD is released by the next SAFETY RUN from the stop logic, without an operator step (a design choice). A latched stop is different: only the operator's reset clears it.
- A consistency tripwire in the stop logic is watched in every run, not proven quiet. Outside the kill window, or near a low reading, it makes the run INVALID; elsewhere inside the kill window it does not change the verdict.
- Some files are withheld: `stoplogic.diag` always, and the `drive.log` of a run where it is not in the expected form (that run is INVALID). `verdict.json` holds a salted commitment to each. This keeps timing information about QNX software out of the published logs ([evidence.md §8](docs/evidence.md#8-what-is-withheld-and-why)).
- The live page shows a restart a fixed display delay after the kill point, never earlier and only once the new generation is seen, and a restart after a latched stop only at the end of the replay. The display is decoupled from the restart and says nothing about how long it takes. It is a view, not a timing instrument, and no verdict reads it.

## Licence

Apache-2.0, see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). QPP is not part of this repository: `third_party/fetch-qpp.sh` fetches it from [upstream](https://github.com/qnx/qnx-posix-publish-subscribe) at v1.1.0 (commit b5ca892) at build time, and `third_party/qpp/` is gitignored. `slm` and `slmctl` come from your own SDP installation and are copied to the VM by `tools/deploy.sh`. The ROS 2 message definitions in `recordings/msgs/` are the standard ROS 2 interface definitions (Apache-2.0).

## Docs and layout

| Document | What it covers |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | services, messages, drive states, SLM configuration, reset, verdict rules |
| [`docs/why-qnx.md`](docs/why-qnx.md) | why this belongs on QNX |
| [`docs/evidence.md`](docs/evidence.md) | how to read a batch and a run folder; what is published and what is withheld |
| [`docs/limits.md`](docs/limits.md) | limits and "Deliberately not used" |
| [`docs/devpost.md`](docs/devpost.md), [`docs/video-script.md`](docs/video-script.md) | the submission text and the video script |
| [`recordings/PROVENANCE.md`](recordings/PROVENANCE.md) | how the synthetic recordings are made |
| [`cases/SS-0001-ramp-sag/demo/README.md`](cases/SS-0001-ramp-sag/demo/README.md) | the planted-mistakes lint demo |

```
target/            C for QNX 8.0 (qcc): stoplogic/ limiter/ drive/ samestopctl/ sigtap/ common/ gates/; tests/ (host gcc)
target/etc/        samestop.xml (SLM configuration), samestop.ksh (start | stop | reset | status)
host/samestop/     Python CLI: catalog, inspect, prompt, draft, lint, approve, convert, oracle, run, rejudge, rekey, batch, report, test
host/live/         bridge.py and page.html (live view)
catalog/           samestop-amr_v1.json, the signal catalog for QPP (generated, committed)
recordings/        gen_recording.py, ramp_sag.mcap, sustained_low.mcap, PROVENANCE.md, msgs/
cases/SS-0001-ramp-sag/
  case.yaml        the case and its four evidence classes
  mapping.*        AI draft, lint output, approved mapping; demo/ = planted-mistakes copy
  sessions/        converted sessions (*.jsonl) and expected.json from the oracle
  evidence/b2/     the published batch: batch.json, summary.md, summary.json, NOTE.md, runs/<run_id>/
third_party/       fetch-qpp.sh (QPP is fetched, not vendored)
tools/             env.sh, deploy.sh, claims-lint.sh, hostcc.sh
```
