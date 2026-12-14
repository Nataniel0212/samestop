<!-- The text of the SameStop Devpost submission. "About the project" = everything from the identity line to
     "What's next"; "Built with" = the list at the end. The b2 numbers are from the published evidence batch b2 (its
     summary.json). -->

# SameStop

**SameStop reproduces an intermittent robot stop from a field recording on QNX 8.0 – the same stop, on the same input sample, in every run that counts – and then proves the fix.**

Results of batch b2, on QNX 8.0 virtual machines: four classes, 20 runs each, every run set to kill the stop logic mid-replay.

1. **The field bug, reproduced:** rule v1 (as shipped: stop on the first input sample below 42.0 V) stops the robot at input sample #2010 in 19/20 replays of the ramp recording (1 INVALID), each set to kill the stop logic at input sample 1500.
2. **A restart never lifts a stop:** killed at input sample 2500, after the stop, the stop logic comes back still stopped at #2010 (`restored_latched=1`) in 18/20 (2 INVALID).
3. **The fix:** rule v2 (stop only after 2.0 s of recorded time below 42.0 V) gives no stop on the same recording in 17/20 (3 INVALID).
4. **The fix did not delete the check:** on a control recording with a truly low battery, v2 still stops at #2103 in 20/20.
5. **Nothing filtered:** all 80 runs are in the repo with their verdicts and published logs (PASS 74, FAIL 0, INVALID 6); the stop logic was killed mid-replay in 80 of them. An INVALID run counts neither as PASS nor as FAIL; [`NOTE.md`](https://github.com/Nataniel0212/samestop/blob/main/cases/SS-0001-ramp-sag/evidence/b2/NOTE.md) lists the six and says what is and is not known about them.

> **SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model.

Video: https://www.youtube.com/watch?v=qd2810cCNfM · Code (Apache-2.0): https://github.com/Nataniel0212/samestop · Evidence: [`cases/SS-0001-ramp-sag/evidence/b2/summary.md`](https://github.com/Nataniel0212/samestop/blob/main/cases/SS-0001-ramp-sag/evidence/b2/summary.md)

## Inspiration

A robot that stops in the field and never in the lab is a familiar story. One public example is navigation2 issue #5941: an intermittent field stop, where the reporter built a recorder to capture it, and the issue was still closed without the failure being reproduced ([ros-navigation/navigation2#5941](https://github.com/ros-navigation/navigation2/issues/5941)). That is a different fault from ours; we cite it only as the pattern. The mechanisms we model are public too: robot battery logic that powers a robot off on low battery readings ([turtlebot/turtlebot4#124](https://github.com/turtlebot/turtlebot4/issues/124)), and motor controllers that switch off their power stage on undervoltage when high current pulls the battery down ([a motor-controller vendor's fault-flag troubleshooting note](https://roboteq.freshdesk.com/support/solutions/articles/70000655921-troubleshooting-based-on-the-fault-flags)). QNX's 2026 survey of 1,000 software developers and engineers working on commercial robotics programs reports: "Debugging and testing is the second most common challenge, cited by 41%", and "Testing and validation is the second most commonly cited cost (22%)" ([Inside the Robot: Architecture Benchmark Report, PDF pages 8 and 12](https://qnx.software/content/dam/qnx-xwalk/pdf/reports/qnx-inside-the-robot-report.pdf)). We wanted a tool that turns such a recording into a stop you can watch happen on the same input sample in every run that counts, on the OS the stop logic runs on.

## What it does

A robot stops in the field, and nobody can make it stop in the lab. SameStop takes the robot's recording and turns it into a test that stops on the same input sample in every run that counts, on QNX 8.0. Then SameStop shows that a fix removes the stop without removing the check.

An input sample is one step of the recording (one `Replay.Seq` value), 0.02 s of recorded time: input sample #2010 lies at 40.2 s of recorded time.

1. **Map with AI, approve by hand.** Claude drafts which field of the ROS 2 recording (MCAP) feeds which signal of the robot's QNX signal catalog: 25 lines, every one `approved: false`. A deterministic lint checks the draft against the recorded data and the catalog. An engineer approves every line; the approval is a digest over the mapping, the catalog hash and the message-schema hashes. The converter refuses a mapping that is unapproved or edited after approval, a changed catalog or message schema, and any target owned by the robot's own services. It leaves out values outside the catalog range, and fails if more than 1 % of one signal's values are rejected.
2. **Replay through QNX's own signal path.** The converter writes a playback session in which every input sample is `Replay.SeqBegin` first, then the changed signals, `Replay.Seq` last. On QNX 8.0, QNX's `playback-tool` and `playback-connector` write it into the QPP Signal Service under `/dev/signal`, at 1x.
3. **Run the stop logic as it runs on the robot.** Three C services run under their own SLM instance, all on CPU0 with fixed priorities: `samestop-stoplogic` (FIFO 40, the function under test), `samestop-limiter` (FIFO 35) and `samestop-drive` (FIFO 30, the motor model). The stop logic reads the same `/dev/signal` files it would read on the robot and sends its decision to the drive by native message passing, on its own connection.
4. **Kill it mid-replay, every run.** `samestopctl kill-at` sends SIGKILL to the stop logic at input sample 1500, or at 2500, after the stop. The drive goes to HOLD instead of coasting on a stale command (unless it has already stopped). SLM restarts the stop logic, which restores its latch and its v2 window from POSIX shared memory and carries on. A restart never lifts a stop: only the operator's reset clears the latch.
5. **Judge every run, publish every run.** The host runner collects the logs into one folder per run and writes `verdict.json`: PASS, FAIL or INVALID, with the reason in words. `samestop batch` runs the evidence matrix, `samestop report` writes `summary.md` and `summary.json`, and `samestop test` replays every expectation of the case once and exits 1 if any of them fails, for example when the field bug is back.

The two rules:

- **v1, as shipped:** `BATTERY_CRITICAL` on the first input sample below 42.0 V. On the ramp recording the pack dips below 42.0 V for 7 input samples while the loaded robot climbs a ramp: stop at #2010.
- **v2, the fix:** stop only when the voltage has stayed below 42.0 V for 2.0 s of recorded time, counted in input samples. On the ramp recording: no stop. On the control recording, where the battery really is low: stop at #2103. ESTOP and the protective field stop at once in both versions; the fix changes only the battery rule.

The evidence headline of batch b2, as `samestop report` wrote it into `summary.json`:

> ramp_sag v1 (as shipped): STOP at #2010 in 19/20 (1 INVALID) · ramp_sag v1, killed after the stop: still stopped at #2010 in 18/20 (2 INVALID) · ramp_sag v2 (fix): no stop in 17/20 (3 INVALID) · sustained_low v2 (truly low battery): STOP at #2103 in 20/20 · samestop-stoplogic killed mid-replay in 80/80 runs

A live page (the left pane of the video) shows the replay as it happens on QNX: the voltage over the whole recording with the 42.0 V line, where the field robot stopped, the stop needle, the v2 debounce bar in recorded time, the drive state lamp, the restart note and the b2 scoreboard. It is a view only; no verdict reads it.

## Where the QNX connection is

Line numbers refer to the submitted commit.

| File | Function / lines | What it shows | Video |
|---|---|---|---|
| [`target/etc/samestop.xml`](https://github.com/Nataniel0212/samestop/blob/main/target/etc/samestop.xml) | `stoplogic` component, lines 54–64 (and the four components above it) | One SLM instance supervises qpp, the connector and the three services: `<SLM:priority>` 40f / 35f / 30f, `<SLM:runmask>0x1` (CPU0), `<SLM:repair>restart`, start order through `depend`. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/common/ss_frame.c`](https://github.com/Nataniel0212/samestop/blob/main/target/common/ss_frame.c) | `ss_fr_next()` line 137, `fr_deliver()` line 114 | The services read the replayed signals from QPP value files under `/dev/signal` with `poll()` and `read()`, the same calls they would make on the robot. An input sample is evaluated only if `Replay.SeqBegin` still equals `Replay.Seq` after its inputs were read. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/common/ss_drive_client.c`](https://github.com/Nataniel0212/samestop/blob/main/target/common/ss_drive_client.c) | `ss_dc_connect()` line 27, `ss_dc_send()` line 44 | `name_open("samestop-drive")` and `MsgSend`: the stop logic sends SAFETY to the drive for every evaluated input sample, and the drive's reply is the acknowledgement. The limiter sends CMD on its own connection. | [1:04](https://www.youtube.com/watch?v=qd2810cCNfM&t=64) |
| [`target/drive/main.c`](https://github.com/Nataniel0212/samestop/blob/main/target/drive/main.c) | `main()` lines 321–366, `on_disconnect()` line 200 | `name_attach`, a `timer_create(SIGEV_PULSE)` tick on a side channel, one `MsgReceive` loop. `_PULSE_CODE_DISCONNECT` from the stop logic's connection puts the drive in HOLD at once, so it never keeps driving on a stale command. While it serves a message it runs at the sender's priority. | [1:24](https://www.youtube.com/watch?v=qd2810cCNfM&t=84) |
| [`target/common/ss_state.c`](https://github.com/Nataniel0212/samestop/blob/main/target/common/ss_state.c), [`target/stoplogic/main.c`](https://github.com/Nataniel0212/samestop/blob/main/target/stoplogic/main.c) | `ss_state_open()` line 18; `restore()` line 141, `persist()` line 168 | The latch and the v2 window live in POSIX shared memory `/dev/shmem/samestop-state` (mode 0600, C11 atomics), written before the SAFETY send. A restarted stop logic restores them: `restored_latched=1 stop_seq=2010` in its START line. | [1:44](https://www.youtube.com/watch?v=qd2810cCNfM&t=104) |
| [`target/samestopctl/samestopctl.c`](https://github.com/Nataniel0212/samestop/blob/main/target/samestopctl/samestopctl.c) | `cmd_kill_at()` line 245 | Fault injection from CPU1 at RR 20: SIGKILL to `samestop-stoplogic` once its state block shows input sample N evaluated. It watches the stop logic's shared memory read-only and never opens QPP. | [1:24](https://www.youtube.com/watch?v=qd2810cCNfM&t=84) |
| [`target/etc/samestop.ksh`](https://github.com/Nataniel0212/samestop/blob/main/target/etc/samestop.ksh) | `ss_reset()` line 174 | The operator's reset before each run: stop the services, remove the shared-memory block (the only thing that clears a latched stop), `slmctl "restart qpp"`, start the services, `samestopctl wait-ready`. | – |
| [`host/samestop/runner.py`](https://github.com/Nataniel0212/samestop/blob/main/host/samestop/runner.py) | `run()` line 641, playback command line 325 | Starts QNX's playback tool with `on -C 0 -p 10r`, records `pidin` scheduling (`sched.txt`) and `slmctl listall -v` before and after each run. | – |
| [`target/stoplogic/rules.c`](https://github.com/Nataniel0212/samestop/blob/main/target/stoplogic/rules.c) | `rule_v1_first_sample()` line 45, `rule_v2_sustained_2s()` line 56 | The function under test: the bug (v1) and the fix (v2), in plain C with no QNX headers. Everything above exists to run this code on recorded input and to prove what it decided. | [1:52](https://www.youtube.com/watch?v=qd2810cCNfM&t=112) |

## Why QNX

- **The same calls on the same files, in the lab and in the field.** The stop logic opens, polls and reads files under `/dev/signal/Robot/`. Whether a replay or a live connector writes them, its code does not change. QNX says this of QPP: "Whether your signals originate from CAN, SOME/IP, simulation, or playback, your client code doesn't change." ([QNX blog: QNX open-sources the POSIX Publish Subscribe project](https://qnx.software/en/blog/2026/qnx-open-sources-the-posix-publish-subscribe-project))
- **Priorities that decide who goes first.** The whole replay chain and the three services are pinned to CPU0. The stop logic runs at FIFO 40, above the limiter (35), the drive (30) and the replay chain (10), so the priorities set the order on that core. QNX picks the highest-priority READY thread to run ([Scheduling priority](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/kernel_Scheduling_priority.html)).
- **The stop travels at the sender's priority.** The drive receives SAFETY by native message passing, and "The threads that receive messages within the server inherit the priorities of the sending threads and pulses." ([Priority inheritance and messages](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.sys_arch/topic/ipc_Priority_inheritance_messages.html)) When the stop logic dies, the drive gets a disconnect pulse for its connection and holds.
- **A failed service restarts without taking the robot down.** The services run under their own SLM instance with `repair` restart: "All other process terminations are considered abnormal and cause SLM to restart the component's process." ([slm](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/s/slm.html))
- **QNX already serves this market.** QNX OS for Safety 8.0 is certified by TÜV Rheinland to IEC 61508 SIL 3, ISO 26262 ASIL D and IEC 62304 Class C ([product page](https://qnx.software/en/software/products-and-solutions/qnx-os-and-os-for-safety)), and the ROS 2 Jazzy port in qnx-ports supports QNX SDP 8.0 ([qnx-ports/build-files](https://github.com/qnx-ports/build-files/blob/main/ports/ros2/ros2-jazzy/README.md)). QNX's own robotics survey names the problem SameStop works on (see Inspiration).

## How we built it

- **Target, QNX 8.0 x86_64.** Five C programs built with `qcc -Vgcc_ntox86_64` (`-std=gnu11 -Wall -Wextra`): the stop logic, the limiter, the drive, `samestopctl` (kill-at, wait-ready, status, get) and `samestop-sigtap`. QPP v1.1.0 is fetched from upstream and built with the SDP. `tools/deploy.sh` copies everything to `/tmp/samestop` on the VM, and `samestop.ksh` starts the SLM instance and resets it between runs.
- **Host, Python 3.12 on WSL2 Ubuntu 24.04.** One CLI, `samestop`: `catalog`, `inspect`, `prompt`, `draft`, `lint`, `approve`, `convert`, `oracle`, `run`, `rejudge`, `rekey`, `batch`, `report`, `test`. The oracle computes each rule's expected stop from the session, and the sensitive ranges a kill must avoid; a batch refuses a kill point inside one.
- **The AI step.** One real call: `claude -p` with structured output (model claude-opus-5-5) on the engineer's own Claude Code login. The draft records its provenance: CLI version, model and the SHA-256 of the exact prompt. A cached path lets anyone run the pipeline without a key.
- **Four QNX 8.0 virtual machines** (QEMU/KVM, 2 vCPU and 1 GB each). Evidence batches run on two of them, the video on another. Every evidence run deploys first and checks by hash that the target holds exactly the host's build, configuration and session.
- **Evidence.** Batch b2: 4 classes × 20 runs planned, replay at 1x, on the frozen code (commit `afa507e5fe3ad632d2c12dced0e59b2a1b74240c` of the development history; the repository is published as one commit, with that code unchanged except a stricter QPP pin check and a host-compiler hint; same programs). Every run folder is in the repo.
- **Live view.** `samestop-sigtap` (read-only, on CPU1) streams changed signal values over one ssh connection to `host/live/bridge.py`, which also reads kill-at's `KILL` line through that connection and serves both as Server-Sent Events to `host/live/page.html`.
- **Tests.** pytest for the host tools, host-compiled C tests for the rules, the drive model and the limiter, and `tools/claims-lint.sh` for all published text.
- **Demo video.** Headless captures of the live page and of browser terminals (ttyd) during real runs on one VM, edited in Remotion; the narration is an AI voice (Kokoro-82M, Apache-2.0, generated locally), and pauses and speed-ups are labelled on screen.
- Built by one person, Nataniel, with Claude Code as the coding assistant.

## Challenges we ran into

- **Determinism with a kill in every run.** A test that stops "around" the right moment proves nothing. Every decision uses input sample numbers and recorded time, never the wall clock. Each input sample is framed (`SeqBegin` first, `Seq` last) and evaluated only when both still match after the inputs were read. Priorities and CPU placement are part of the design, and every restarted generation reports its own policy, priority and runmask, which the verdict checks.
- **A restart must never lift a stop.** The latch lives in POSIX shared memory (mode 0600) and is written before the drive is told. A kill at 1500 alone would only show a cold start, because nothing is latched yet. So a second evidence class kills the stop logic at 2500, after the stop: it must come back with `restored_latched=1` and the same stop sample.
- **Evidence that says what it cannot judge.** A verdict with only PASS and FAIL would hide runs in which the stop logic did not evaluate input samples near a decision. Ours says INVALID, with the reason in words, and the batch still publishes the run.
- **Logs without performance figures.** The QNX licence does not allow publishing performance evaluations of QNX software, and some raw logs could imply how long something took. Published logs hold input sample numbers, recorded time and process facts such as pid, priority and runmask, nothing measured with a clock. Internal diagnostics stay out of the repo, and where a drive log could imply a duration, the runner keeps it internal and publishes a salted commitment instead.
- **The AI draft had nothing for lint to catch.** We expected the model to get the ROS battery-current sign wrong. Our prompt states the convention, and the real draft applied it: 0 lint errors. Rather than re-run the call until it failed, we show the real result, and run lint on a clearly labelled copy with two planted mistakes.

## Accomplishments that we're proud of

- A field bug becomes a regression test: `samestop test cases/SS-0001-ramp-sag` replays every expectation of the case and exits 1 if any of them fails, for example when the field rule is back.
- Every run of the evidence batch is in the repo, FAIL and INVALID included, each with its verdict and published logs. Nothing is filtered, and nothing is re-run.
- A QNX engineer can check the setup with two commands: `pidin` shows 40f / 35f / 30f, `slmctl listall -v` shows the stop logic's new pid after the kill, and the stop logic's own START line repeats its policy, priority and runmask.
- AI where it helps, behind a deterministic lint, a human approval bound to a digest, and a converter that refuses everything else.
- A fix proven in both directions: no stop on the ramp dip, and still a stop on a truly low battery.

## What we learned

- Determinism is designed in: input sample numbers, recorded time, fixed priorities on one core, and begin and end markers that let a reader tell a whole input sample from a mixed one.
- Say only what you can prove: "the same input sample", never "the same place".
- A third verdict, INVALID, made the evidence more honest and easier to trust.
- Language models map schemas well when you give them the conventions. The lint is there for drafts that are wrong; the human is there for mistakes a lint cannot see, such as two in-range signals swapped.

## Data provenance

The "field recording" in this project is synthetic. We generated it with `recordings/gen_recording.py`; it contains no customer data, and its MCAP metadata says so (`samestop.provenance: synthetic=true, not_customer_data=true`). Its fault is modelled on two publicly reported mechanisms: robot battery logic that powers a robot off on low battery readings ([turtlebot/turtlebot4 issue #124](https://github.com/turtlebot/turtlebot4/issues/124)), and motor-controller undervoltage under high current. The electrical numbers (pack resistance 0.0225 Ω, about 170 A peak, a 42.0 V cutoff, a field stop-chain delay of 0.16 s of recorded time) are an illustrative model, not measurements. The pattern of an intermittent field failure that a team could not reproduce is real and public (for example [ros-navigation/navigation2 issue #5941](https://github.com/ros-navigation/navigation2/issues/5941), closed after the team could not reproduce it); that issue is a different fault, and its recording is not used, included or shown anywhere in this project. Replay is open-loop: after the recorded field stop, the recorded robot is parked, so a fixed-firmware replay continues with battery data from a stopped robot. SameStop is a test tool, not a certified safety function.

Both recordings are reproducible byte for byte from fixed seeds; see [`recordings/PROVENANCE.md`](https://github.com/Nataniel0212/samestop/blob/main/recordings/PROVENANCE.md).

## Limits

The full list is in [`docs/limits.md`](https://github.com/Nataniel0212/samestop/blob/main/docs/limits.md).

- **Synthetic data, illustrative model, open-loop replay.** See Data provenance. The pallet robot, its 48 V pack and every electrical number are a model. The drive model never feeds back into the recording.
- **A test tool, not a safety function.** The stop logic models field firmware; it is not certified and not production code.
- **Virtual machines, no robot.** Everything runs on QNX 8.0 x86_64 in QEMU/KVM virtual machines on one laptop. All services run as root; a non-root setup was planned and cut. No run adds CPU load on the services' core.
- **Sample numbers and counts only.** Every result is an input sample number or a count; the only time we name is recorded time. "The same input sample", never "the same place": the drive model integrates distance on its own tick, so where the model robot comes to rest can vary.
- **Only the stop logic is killed in the evidence,** at input sample 1500 (outside every sensitive range of both recordings) or 2500 (after the stop). kill-at reacts to the stop logic's last saved input sample, so `kill_actual` can be one or two samples after `kill_requested`. A drive restart was checked once, outside the evidence: the limiter reconnected to the new drive.
- **Samples replayed while the stop logic is down are not evaluated.** A run whose gap touches a decision sample or a low stretch is INVALID. The v2 window lives in shared memory; a gap never resets it.
- **A consistency tripwire is watched, not ruled out.** An input sample whose `SeqBegin` no longer matches `Replay.Seq` after its inputs are read is not evaluated. Outside the kill window, or near a low reading, that makes the run INVALID; elsewhere inside the kill window it does not change the verdict. We do not claim it cannot happen.
- **HOLD is supervision, not a stop.** The next SAFETY RUN releases it (a design choice), and HOLD never counts in a verdict. The drive does not authenticate senders; hostile local processes are outside our threat model.
- **The AI step.** The mapping prompt states the ROS `BatteryState` convention (current negative when discharging, percentage 0..1), and the real draft applied it; we do not claim the model found it on its own. Lint cannot see a wrong mapping that stays in range (left and right motor currents swapped); the engineer's approval is the guard. The planted-mistakes copy in `cases/SS-0001-ramp-sag/demo/` is hand-made and labelled.
- **The page is a view.** It shows a restart (the toast, a timeline mark at the kill point and the new pid) a fixed display delay after the kill, never earlier and only once the new generation is seen. The display is decoupled from the restart, so it does not measure it. A restart while already stopped shows only when the replay reaches its last input sample.
- **Some files are withheld.** `stoplogic.diag` is never published, and a `drive.log` not in the expected form is withheld (its run is INVALID). `verdict.json` records a salted SHA-256 commitment to each, so the file can be checked later without being revealed.

## Deliberately not used

- **No performance numbers about QNX-supplied software.** By design and by section 4.6(i) of the QNX licence, we publish nothing that evaluates QPP, the playback tools, SLM or the OS: no timing figures, no rates, no counts of what the replay chain moved, and no figure for how long anything took. `tools/claims-lint.sh` checks the published text (README, docs, the live page and the case folder), the evidence included.
- **No comparisons** with other middleware or recording tools.
- **No customer data and no third-party recording.** The navigation2 #5941 recording is not used, included or shown; we cite the issue only as the public pattern.
- **No ROS, Python or graphics on the target.** The target runs C services and QNX's own tools.
- **No change to QPP, and no QPP code in the repo.** `third_party/fetch-qpp.sh` fetches v1.1.0 at commit b5ca892 and builds it with the SDP.
- **Not used and not claimed:** adaptive partitioning, `mlockall`, HAM, a hardware watchdog, priorities above 63, `ClockPeriod()`, `launch="critical"`, `SCHED_SPORADIC`, secpol, a boot image.
- **No message rates** on the live page, its debug overlay included, and the debug overlay is never shown in the video.
- **No AI at run time.** The model drafts a mapping once, offline; it never takes part in a replay or a verdict.

## What's next

- More cases on the same pipeline: ESTOP, the protective field, a contaminated scanner, and a firmware update that changes a message schema (the converter already refuses a changed schema).
- Real fleet recordings, under the customer's terms, through the same draft, lint and approval flow.
- The services on real QNX hardware, as a non-root user with abilities, started from a boot image with SLM.
- `samestop test` in CI on a QNX virtual machine, so a change to the stop logic cannot bring a field bug back unnoticed.

## Built with

`qnx` · `qnx-sdp-8.0` · `qnx-os-8.0` · `qpp` (QNX POSIX Publish Subscribe, Signal Service) · `slm` (System Launch and Monitor) · `c` · `qcc` · `python` · `mcap` · `ros2` (message definitions) · `claude` (Claude Code, `claude -p`) · `qemu` · `kvm` · `wsl2` · `html5-canvas` · `server-sent-events` · `pytest`
