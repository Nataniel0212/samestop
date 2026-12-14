# Why QNX

> **SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model.

SameStop replays a labelled synthetic ROS 2 recording through QNX's own signal service on QNX 8.0 (in QEMU). The robot's stop logic, a C service supervised by SLM, stops on the same input sample in every run that counts, and it still does when it is killed mid-replay. This page gives the four reasons SameStop is built on QNX. For each one it names the code that shows it and the public QNX source behind it.

Everything here describes behaviour. SameStop does not measure the performance of QNX software and publishes no figures about it (see [limits.md](limits.md)).

Published evidence, batch b2 ([summary.md](../cases/SS-0001-ramp-sag/evidence/b2/summary.md)): ramp_sag v1 (as shipped): STOP at #2010 in 19/20 (1 INVALID) · ramp_sag v1, killed after the stop: still stopped at #2010 in 18/20 (2 INVALID) · ramp_sag v2 (fix): no stop in 17/20 (3 INVALID) · sustained_low v2 (truly low battery): STOP at #2103 in 20/20 · samestop-stoplogic killed mid-replay in 80/80 runs

| # | Reason | Where to look first | QNX source |
|---|---|---|---|
| 1 | The stop logic makes the same `open()`, `poll()` and `read()` calls on the same signal files in the lab as it would on the robot. | [`target/common/ss_frame.c`](../target/common/ss_frame.c#L137-L178) `ss_fr_next()` | [QPP and the Signal Framework](#sources) |
| 2 | The stop logic outranks the replay on its CPU, and the stop reaches the drive by native message passing at the stop logic's priority. | [`target/etc/samestop.xml`](../target/etc/samestop.xml), [`target/drive/main.c`](../target/drive/main.c#L151-L167) `on_safety()` | [FIFO scheduling, priority inheritance](#sources) |
| 3 | A killed service is restarted by SLM, the drive holds while it is gone, and a stop survives the restart. | [`target/common/ss_state.c`](../target/common/ss_state.c#L18-L50) `ss_state_open()`, [`target/drive/main.c`](../target/drive/main.c#L200-L212) `on_disconnect()` | [SLM, `name_attach()`, `shm_open()`](#sources) |
| 4 | QNX already serves this market, with a safety-certified OS 8.0 and ROS 2 ported to QNX. | [`target/Makefile`](../target/Makefile#L21), [`recordings/msgs/`](../recordings/msgs/) | [QNX robotics, QNX OS for Safety, survey](#sources) |

## 1. The same calls on the same signal files, in the lab and on the robot

On the target, QNX's POSIX Publish Subscribe service (QPP v1.1.0, fetched from upstream at build time, not vendored) runs as a Signal Service under `/dev/signal`. It is loaded with SameStop's signal catalog. The replay writes the recording into it with QNX's own tools: `playback-tool`, then `playback-connector`, then `qpp`. The stop logic has no replay code of its own: it opens the signal files and reads them with plain POSIX calls. What it takes from the replay is the frame counter it waits on and the frame period (`Robot/Replay/Seq`, `Robot/Replay/SeqBegin`, `Robot/Replay/FramePeriodMs`), which are signal files like the others.

- [`target/etc/samestop.xml`](../target/etc/samestop.xml#L10-L20), component `qpp`: `qpp -s -c /tmp/samestop/conf/samestop-amr_v1.json -m /dev/signal`. The catalog is [`catalog/samestop-amr_v1.json`](../catalog/samestop-amr_v1.json), generated from [`host/catalog_spec.yaml`](../host/catalog_spec.yaml).
- [`target/stoplogic/main.c`](../target/stoplogic/main.c#L64-L68), `inputs[]`: the four signals the stop rule reads: `Robot/Battery/Voltage`, `Robot/Safety/EStopPressed`, `Robot/Safety/ProtectiveFieldViolated` and `Robot/Replay/FramePeriodMs`.
- [`target/common/ss_qpp.c`](../target/common/ss_qpp.c#L23-L68), `ss_sig_open()` and `read_value()`: `open(O_RDONLY)`, then `lseek()` and `read()` of the binary value.
- [`target/common/ss_frame.c`](../target/common/ss_frame.c#L137-L178), `ss_fr_next()`: `poll()` for `POLLIN` on `Robot/Replay/Seq`. Then [`fr_deliver()`](../target/common/ss_frame.c#L113-L135) reads the inputs and checks that `Replay.SeqBegin` still equals `Seq`. The value present when the files were opened is never evaluated ([`ss_fr_open()`](../target/common/ss_frame.c#L47-L88)).
- [`host/samestop/convert.py`](../host/samestop/convert.py#L1-L6): the host converter writes each recorded sample as `Replay.SeqBegin = k`, then the changed signals, then `Replay.Seq = k` last. It refuses to write any signal that one of the services owns ([`cmd_convert()`](../host/samestop/convert.py#L29-L52)).
- [`host/samestop/runner.py`](../host/samestop/runner.py#L323-L326), `playback_cmd()`: the exact replay command, `on -C 0 -p 10r /tmp/samestop/bin/playback-tool /tmp/samestop/sessions/<rec>.jsonl -i 127.0.0.1 -p 31415 -s 1`. Every run records it in its `verdict.json` as `playback_cmd`.

Why it matters: QNX describes the Signal Framework as separating client code from the source of the signals: "Whether your signals originate from CAN, SOME/IP, simulation, or playback, your client code doesn't change." ([QNX blog](https://qnx.software/en/blog/2026/qnx-open-sources-the-posix-publish-subscribe-project)). The code path that stops on input sample #2010 in the replay is the code path that would read the same files on a robot. SameStop only ever feeds those files from a replay. It does not claim to have run on a robot.

In the video: [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) (`ls /dev/signal/Robot` on the QNX terminal).

## 2. The stop logic outranks the replay, and the stop travels at its priority

All five components run on CPU0 (runmask `0x1`) at fixed priorities that SLM sets: stop logic FIFO 40, limiter FIFO 35, drive FIFO 30, `qpp` and `playback-connector` round-robin 10. The runner starts `playback-tool` at round-robin 10 on CPU0 and the kill tool (`samestopctl kill-at`) at round-robin 20 on CPU1. The live view's tap (`samestop-sigtap`, started by the live view's bridge, never during an evidence batch) also runs on CPU1, at 8. Under QNX's priority-preemptive scheduling, a FIFO thread runs until it blocks or a higher-priority thread preempts it. When a new sample arrives, nothing in the replay chain on CPU0 outranks the stop logic.

The stop then travels by native message passing. For every evaluated sample, the stop logic sends a SAFETY message to `samestop-drive`; when no new sample arrives, it sends the same message as a heartbeat. QNX's message-driven priority inheritance runs the drive's receiving thread at the sender's priority (40) while it handles the message. The drive replies at once with `MsgReply()` and then sets itself back to its own priority of 30. It has to do this itself, because QNX documents that an inherited priority does not revert when the server replies. The limiter sends its speed commands over a separate connection, at 35. The stop decision never waits for the drive: it is in the shared-memory state block before the message is sent.

- [`target/etc/samestop.xml`](../target/etc/samestop.xml): `<SLM:priority>` and `<SLM:runmask>` for every component. Stop logic `40f` ([L54-L64](../target/etc/samestop.xml#L54-L64)), limiter `35f` ([L43-L53](../target/etc/samestop.xml#L43-L53)), drive `30f` ([L32-L42](../target/etc/samestop.xml#L32-L42)), `qpp` and connector `10r` ([L10-L31](../target/etc/samestop.xml#L10-L31)).
- [`host/samestop/runner.py`](../host/samestop/runner.py#L323-L326): `on -C 0 -p 10r .../playback-tool ...`. [Line 725](../host/samestop/runner.py#L725): `on -C 1 -p 20r .../samestopctl kill-at N ...`. [`host/live/bridge.py`](../host/live/bridge.py), `SIGTAP_CMD`: `on -C 1 -p 8r .../samestop-sigtap`.
- [`target/stoplogic/main.c`](../target/stoplogic/main.c#L265-L277), `print_start()`: every generation prints the policy, priority and runmask it actually has in its `START` line. [`host/samestop/verdict.py`](../host/samestop/verdict.py#L25-L60) makes a run INVALID if any generation, or any process of the replay chain in the `pidin` samples taken before and after the replay, is off its scheduling ([`SERVICE_SCHED`, `CHAIN_SCHED`, `LIMITER_SCHED`](../host/samestop/verdict.py#L75-L91)).
- [`target/stoplogic/main.c`](../target/stoplogic/main.c#L237-L263), `on_frame()`: the order for each sample is rule, persist to shared memory, SAFETY to the drive, `STOP` log line, mirrors into QPP for observers.
- [`target/common/ss_drive_client.c`](../target/common/ss_drive_client.c#L26-L62): `name_open("samestop-drive")` and `MsgSend()`, with every send bounded by `TimerTimeout()`.
- [`target/common/ss_msg.h`](../target/common/ss_msg.h#L1-L56): `SS_MSG_SAFETY` and `SS_MSG_CMD`, fixed-size messages with types above `_IO_MAX`.
- [`target/drive/main.c`](../target/drive/main.c#L151-L167), `on_safety()`: `MsgReply()` first, then [`own_priority()`](../target/drive/main.c#L130-L135) (`pthread_setschedprio()` back to the base priority). The drive's tick pulse is created at the drive's own priority ([L341-L350](../target/drive/main.c#L341-L350)), so receiving a tick never raises the loop above 30.
- [`target/limiter/main.c`](../target/limiter/main.c#L14-L17): the limiter has no stop authority. It sends only speed commands and writes no `Robot/Safety` signal.

The stop logic does not rely on the priorities alone. For each sample it checks that `Replay.SeqBegin` still equals `Seq` after reading the inputs ([`fr_deliver()`](../target/common/ss_frame.c#L113-L135)). A sample that fails the check is not evaluated. The verdict makes the run INVALID if such a sample lies outside the kill window, or near a low battery sample ([`verdict.py`](../host/samestop/verdict.py#L25-L60)).

In the video: [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) (`pidin` with 40f, 35f and 30f, and the marked lines of `samestop.xml`).

## 3. A killed service comes back, the drive holds, and a stop stays a stop

SLM (System Launch and Monitor) starts the five components in dependency order and restarts a component that terminates abnormally (`<SLM:repair>restart</SLM:repair>`). Every class of the published batch kills the stop logic mid-replay: `samestopctl kill-at` sends it SIGKILL at a fixed input sample. SLM starts a new process (generation 2). The run counts only if that generation's `START` line and the `pidin` samples show FIFO 40 on CPU0. Killing the stop logic restarts only the stop logic, because no component depends on it.

**What survives.** The latch and the v2 debounce window are kept in the POSIX shared-memory object `/samestop-state` (`/dev/shmem/samestop-state`, mode 0600), not in the process. A new generation maps the same block, restores the latch and the window, counts itself as the next generation and goes on from the next new sample. Only the operator's reset clears a latched stop, by removing the object. A restart never lifts a stop: in the class killed at sample 2500, after the stop at #2010, generation 2 starts with `restored_latched=1 stop_seq=2010`.

**What the drive does meanwhile.** The drive registers its name with `name_attach()`. QNX then sends it a `_PULSE_CODE_DISCONNECT` pulse when a client's connections go away, which includes the client being killed. When that client is the stop logic, the drive enters HOLD at once and ramps its speed down to 0, unless it has already stopped (STOPPED outranks HOLD, so after a latched stop it stays STOPPED). It also enters HOLD after ten ticks of its own timer without a SAFETY message (deadman). The next SAFETY message decides what happens: RUN leaves HOLD and STOP stops the drive. The drive never keeps moving on an old command while the stop logic is gone.

- [`target/etc/samestop.xml`](../target/etc/samestop.xml#L54-L64): the stop logic's `repair restart`, `depend state="session"` on `qpp` and `depend state="stateless"` on the drive (start order only). [`target/etc/samestop.ksh`](../target/etc/samestop.ksh#L143) starts the instance with `slm -n /dev/slm-samestop -R 20/min`.
- [`target/common/ss_state.h`](../target/common/ss_state.h#L1-L29) and [`target/common/ss_state.c`](../target/common/ss_state.c#L18-L50), `ss_state_open()`: `shm_open("/samestop-state", O_CREAT | O_RDWR, 0600)` and `mmap()`.
- [`target/stoplogic/main.c`](../target/stoplogic/main.c#L132-L178): `count_generation()`, `restore()` and `persist()`. The write order is `stop_seq`, then `reason`, then `latched` with release order, and `last_seq` last.
- [`target/etc/samestop.ksh`](../target/etc/samestop.ksh#L240), reset step 3: `rm -f $SHM` (`SHM=/dev/shmem/samestop-state`), the only thing that clears a latch.
- [`target/drive/main.c`](../target/drive/main.c#L321-L322): `name_attach(NULL, "samestop-drive", 0)`. [`on_disconnect()`](../target/drive/main.c#L200-L212) puts the drive in HOLD and calls `ConnectDetach()`. [`target/drive/drive_model.h`](../target/drive/drive_model.h#L5-L33) describes the states and their precedence and defines `SS_DEADMAN_TICKS`.
- [`target/samestopctl/samestopctl.c`](../target/samestopctl/samestopctl.c#L7-L27), `kill-at`: the fault injection. It watches the stop logic's state block read-only and sends SIGKILL once the block shows the requested sample, or a later one, as evaluated (see [limits.md](limits.md) for why the recorded kill sample can be one or two samples later).

In a run folder, `stoplogic.log` shows two `START` lines (`gen=1` and `gen=2`, both `policy=FIFO prio=40 runmask=0x1`), `killat.log` shows the `KILL` line, and `slm_before.txt` and `slm_after.txt` show the stop logic's pid before and after.

In the video: [1:24](https://www.youtube.com/watch?v=qd2810cCNfM&t=84) (the kill, the restart toast and the timeline mark at the kill point, and the new pid in `slmctl listall -v`).

## 4. QNX already serves this market

- QNX lists autonomous mobile robots and automated guided vehicles on its [robotics page](https://qnx.software/en/industries/robotics), and states that "Robot Operating System (ROS) and ROS 2 have been ported to and are available on QNX foundational software solutions." The [qnx-ports ROS 2 Jazzy build files](https://github.com/qnx-ports/build-files/tree/main/ports/ros2/ros2-jazzy) support QNX SDP 7.1 and 8.0.
- [QNX OS for Safety 8.0](https://qnx.software/en/software/products-and-solutions/qnx-os-and-os-for-safety) is certified by TÜV Rheinland to ISO 26262 ASIL D, IEC 61508 SIL 3, IEC 62304 Class C and ISO/SAE 21434.
- QNX's own robotics survey, [*Inside the Robot: Architecture Benchmark Report*](https://qnx.software/en/reports/inside-the-robot) (2026; 1,000 robotics developers and software engineers, conducted by OnePoll in February and March 2026), reports: "Debugging and testing is the second most common challenge, cited by 41%" ([PDF](https://qnx.software/content/dam/qnx-xwalk/pdf/reports/qnx-inside-the-robot-report.pdf), page 8 of the PDF, printed page 07), and "Testing and validation is the second most commonly cited cost (22%)" (page 12 of the PDF, printed page 11).

What SameStop uses of this: its input is a ROS 2 recording (MCAP, with the standard ROS 2 message definitions in [`recordings/msgs/`](../recordings/msgs/), for example `sensor_msgs/BatteryState`). The target code is C, built with `qcc -Vgcc_ntox86_64` for QNX 8.0 ([`target/Makefile`](../target/Makefile#L21)).

What it does not claim: SameStop runs on QNX SDP 8.0 in QEMU, not on QNX OS for Safety. It runs no ROS 2 on the target. It is a test tool, not a certified safety function.

In the video: [2:17](https://www.youtube.com/watch?v=qd2810cCNfM&t=137) (the "Why QNX" card).

## Check it on a running target

After `make deploy VM=<vm>` and `ksh /tmp/samestop/samestop.ksh start` on the VM:

```sh
ksh /tmp/samestop/samestop.ksh status                      # components, priorities, shm block, main signals
/tmp/samestop/bin/slmctl -n /dev/slm-samestop "listall -v" # the SLM instance and its components
pidin -p samestop-stoplogic -F "%a %b %N %p %i"            # pid, thread, name, priority (40f), runmask, inherit mask
ls /dev/signal/Robot                                       # the Signal Service the replay writes into
ls -l /dev/shmem/samestop-state                            # the stop logic's state block (mode 0600)
```

## Sources

- QPP: [qnx/qnx-posix-publish-subscribe](https://github.com/qnx/qnx-posix-publish-subscribe) (SameStop builds tag v1.1.0, commit b5ca892, see [`third_party/fetch-qpp.sh`](../third_party/fetch-qpp.sh)); [QNX Open-Sources the POSIX Publish Subscribe Project](https://qnx.software/en/blog/2026/qnx-open-sources-the-posix-publish-subscribe-project).
- SLM: [`slm`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/s/slm.html) and [`slmctl`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/s/slmctl.html), QNX SDP 8.0 Utilities Reference.
- Message passing: [Interprocess Communication (IPC)](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc.html), [Synchronous message passing](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Sync_messaging.html), [Priority inheritance and messages](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Priority_inheritance_messages.html), [`MsgSend()`](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/msgsend.html), [`name_attach()`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/n/name_attach.html) (disconnect pulse, `PROCMGR_AID_PUBLIC_CHANNEL`).
- Scheduling and placement: [FIFO scheduling](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/kernel_FIFO_scheduling.html), [Processor affinity, clusters, runmasks, and inherit masks](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.prog/topic/multicore_processor_affinity.html).
- Shared memory: [`shm_open()`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/s/shm_open.html).
- Market: [QNX robotics](https://qnx.software/en/industries/robotics), [QNX OS for Safety 8.0](https://qnx.software/en/software/products-and-solutions/qnx-os-and-os-for-safety), [qnx-ports ROS 2 Jazzy](https://github.com/qnx-ports/build-files/tree/main/ports/ros2/ros2-jazzy), [Inside the Robot: Architecture Benchmark Report](https://qnx.software/en/reports/inside-the-robot) ([PDF](https://qnx.software/content/dam/qnx-xwalk/pdf/reports/qnx-inside-the-robot-report.pdf)).
