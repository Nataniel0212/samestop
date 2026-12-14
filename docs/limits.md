# Limits

> **SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model.

This page lists everything about SameStop that limits what its evidence shows. Each item is true of the code in this repository and of the published evidence batch b2 ([summary.md](../cases/SS-0001-ramp-sag/evidence/b2/summary.md)). Short version: synthetic recording · illustrative electrical model · open-loop replay · QEMU virtual machines · not a certified safety function.

## The data

### Synthetic recording

The "field recording" in this project is synthetic and contains no customer data; its MCAP metadata says so (`samestop.provenance: synthetic=true, not_customer_data=true`). Its fault is modelled on publicly reported mechanisms, and its electrical numbers (pack resistance 0.0225 Ω, about 170 A peak, a 42.0 V cutoff, a field stop-chain delay of 0.16 s of recorded time) are an illustrative model, not measurements. navigation2 issue #5941 is cited only as the public pattern of an unreproduced field failure; its recording is not used, included or shown anywhere in this project. The full statement, with sources, is the README's [Data provenance](../README.md#data-provenance).

The generator ([`recordings/gen_recording.py`](../recordings/gen_recording.py)) uses fixed seeds and gives byte-identical files ([`recordings/PROVENANCE.md`](../recordings/PROVENANCE.md)). The converter copies the synthetic flag into `Robot.Replay.Synthetic`, and the live page and every `summary.md` carry the label.

### Open-loop replay

The replay cannot react to what the services under test decide. In `ramp_sag.mcap` the recorded robot's own firmware stops it at about 40.4 s of recorded time, and from then on the recording holds a parked robot. When rule v2 (the fix) does not stop on `ramp_sag`, that shows that v2 ignores this short dip. It cannot show what the battery would have done if the robot had kept climbing the ramp under load. The control recording `sustained_low.mcap` covers the other side: with a truly low battery, v2 still stops (at #2103).

The drive is a model in a C process (`samestop-drive`), not a motor controller. It follows the limiter's speed commands, which come from the recorded speed command, and integrates distance on its own timer ticks. The live page places the robot by that model distance, not by the recorded pose. Where the robot comes to rest can therefore differ between runs. The claim is always "the same input sample", never "the same place".

### One case, one fault class

The repository holds one case, `SS-0001` ([`case.yaml`](../cases/SS-0001-ramp-sag/case.yaml)): a battery under-voltage stop. The stop rules also stop at once on an e-stop or a violated protective field, in both versions ([`rules.c`](../target/stoplogic/rules.c#L21-L27), host test `test_estop_immediate_both` in [`target/tests/test_rules.c`](../target/tests/test_rules.c)). Neither recording ever sets those signals to true, and the host oracle that computes the expected stop models only the battery rule ([`oracle.py`](../host/samestop/oracle.py)). The published runs exercise only the battery path.

A minor difference that the published runs never reach: a NaN voltage leaves the v2 window as it is in the C rule ([`battery_low()`](../target/stoplogic/rules.c#L29-L42)), while the oracle treats it as a reading at or above 42.0 V and closes the window. The converter drops non-finite values, so neither session contains a NaN voltage.

## The claim

### Not a certified safety function

SameStop is a test tool for reproducing a field stop and checking a fix. Its stop logic was not developed to any safety standard. It runs on QNX SDP 8.0 in QEMU, not on QNX OS for Safety. Nothing in this repository is certified.

The drive's HOLD state is a supervision hold, not a stop. The drive enters HOLD when the stop logic's connection goes away or no SAFETY message arrives for ten of its ticks. The next SAFETY RUN releases HOLD, which is a deliberate design choice; a SAFETY STOP stops the drive. HOLD never counts as a stop in a verdict. The drive does not authenticate senders: any local process that sends it a SAFETY RUN message releases HOLD ([`on_safety()`](../target/drive/main.c#L151-L167)). Hostile processes on the target are outside the threat model. A latched stop is stricter. The drive's STOPPED state is cleared only by restarting the drive. The stop logic's latch is cleared only by the operator's reset, which removes `/dev/shmem/samestop-state` ([`samestop.ksh`](../target/etc/samestop.ksh#L240)). The stop values in QPP (`Robot/Safety/StopSeq`, `StopReason`, `StopActive`, `LowSinceSeq`) are mirrors for observers. The source of the latch is the shared-memory block.

### What the kills cover

- Only `samestop-stoplogic` is killed in published runs. Each run kills it once, at input sample 1500 or 2500 (`kill_points` in [`case.yaml`](../cases/SS-0001-ramp-sag/case.yaml)). `qpp`, the playback tools, the drive and the limiter are never killed in an evidence run.
- At sample 1500 nothing is latched and no v2 window is open, so that kill restores no latch and no open window, only the last evaluated sample. The claim "state restored" rests on the class killed at 2500, after the stop: it comes back with `restored_latched=1` and the stop at #2010.
- No class kills the stop logic while a v2 window is open. A planned kill at sample 2050 in `sustained_low` was cut. That case is covered by the code (`low_since_seq` in the shared-memory block) and by the host test [`test_v2_gap_does_not_reset`](../target/tests/test_rules.c#L93-L106), not by published runs.
- A restarted stop logic does not go back over the samples written while it was down. It evaluates from the next new sample; the value present when it reopens its inputs is never evaluated ([`ss_fr_open()`](../target/common/ss_frame.c#L47-L88)). The kill points therefore lie outside every sensitive range (each sample below 42.0 V, ±1) and away from the decision samples, and `samestop batch` checks this against the oracle before it starts. A run whose restart gap covers a decision sample or a low stretch is INVALID ([`verdict.py`](../host/samestop/verdict.py#L25-L60)). During that gap the drive holds (or stays STOPPED after a latched stop). A gap never resets the v2 window, so a gap errs toward stopping.

### kill_actual can be one or two samples after kill_requested

`samestopctl kill-at N` sends SIGKILL when the stop logic's own state block first shows sample N or a later one as evaluated ([`samestopctl.c`](../target/samestopctl/samestopctl.c#L7-L27)). It reads that block, never the signal files. The recorded kill sample (`KILL actual=` in `killat.log`, `kill_actual` in `verdict.json`) can therefore be one or two input samples after the requested one, and the killed process may evaluate one more sample before the signal lands. The verdict bounds this: generation 1 may not go past `kill_actual` + 1, and the kill must not reach a decision sample or a low stretch. Otherwise the run is INVALID.

### The consistency guard is watched, not proven quiet

For every sample, the stop logic checks that `Replay.SeqBegin` still equals `Seq` after reading its inputs. If it does not, the sample is not evaluated and an `INCONSISTENT` line goes to the stop logic's internal diagnostics ([`fr_deliver()`](../target/common/ss_frame.c#L113-L135)). The verdict checks it in every run. Outside the kill window, such a line makes the run INVALID; its `verdict.json` then gives the generic input-check reason, and the detail stays in the internal archive. Inside the kill window it does not, unless it is near a low battery sample. So we say the guard is watched, not that it never fires. An INVALID run is reported with the others, never re-run or filtered out.

### Drive and limiter restarts

SLM also supervises the drive and the limiter. On one check run on a development VM, outside the evidence, we killed the drive: SLM restarted it and the limiter reconnected to the new drive. That was done once. No evidence class kills the drive or the limiter, and a restart of either one during an evidence run makes that run INVALID.

## The platform

### QEMU virtual machines, not real hardware

Every run is on an x86_64 QNX 8.0 virtual machine (QEMU/KVM, 2 vCPU, 1 GB RAM) inside WSL2 on a Windows laptop, so the virtualization is nested. None of it is robot hardware. The determinism claim is about input sample numbers only. We make no timing claims.

### Services run as root

All SameStop processes run as root on the target ([`samestop.ksh`](../target/etc/samestop.ksh#L2)). The drive's public channel from `name_attach()` needs the `PROCMGR_AID_PUBLIC_CHANNEL` ability. A dedicated non-root user with only the abilities it needs was planned and cut. The state block's mode 0600 keeps out non-root processes only.

### No CPU-load test

A planned test was cut: a few runs with a low-priority CPU-load process on CPU0, to show that the stop sample does not move. The published runs show the stop sample with nothing added to CPU0 beyond SameStop's replay chain and services.

### Performance is deliberately not measured or published

We do not measure or publish any performance figure for QPP, the playback tools, SLM or the QNX OS, and we compare them with no other middleware or recorder. The QNX licence (section 4.6(i)) restricts publishing such evaluations, and the claim does not need them: it is about which input sample the stop lands on. [`tools/claims-lint.sh`](../tools/claims-lint.sh) (`make claims-lint`) checks the published text, evidence included, for statements of that kind.

The figures in the evidence are input sample numbers, stop counts, PASS/FAIL/INVALID counts and kill sample numbers. The only time quantities in it are recorded time: the v2 rule's 2.0 s of recorded time, and the recording's own sample period (0.02 s of recorded time per input sample).

## The AI mapping

### One real call, approved line by line

Claude drafted the mapping from recording fields to QNX signals in one real `claude -p` call ([`mapping.draft.yaml`](../cases/SS-0001-ramp-sag/mapping.draft.yaml): `drafted_by: claude-code-cli`, model `claude-opus-5-5`, with the prompt's SHA-256 and the CLI version). The draft has all 25 mapping lines and 25 ignore rules. The deterministic lint found 0 errors and 1 warning: 4 NaN battery-temperature samples, which the converter drops ([`mapping.draft.lint.txt`](../cases/SS-0001-ramp-sag/mapping.draft.lint.txt)). The engineer (Nataniel) approved every line as drafted and acknowledged the warning ([`mapping.approved.yaml`](../cases/SS-0001-ramp-sag/mapping.approved.yaml), approval digest `6d7c8dbe60861e3f…`). The converter refuses anything unapproved. The raw CLI response is kept outside the repository. We do not claim that another call would give the same draft.

`samestop draft --provider cached` (the default provider) reads [`host/samestop/cache/draft.example.json`](../host/samestop/cache/draft.example.json). That file is a hand-written stand-in in the model's output format, and its `_provenance` says that no model was called. The real draft is `mapping.draft.yaml` above.

### The prompt states the sign convention

The system prompt tells the model the ROS sign convention: `sensor_msgs/BatteryState` current is negative when discharging, and percentage is 0..1 ([`mapping.py`](../host/samestop/mapping.py#L20-L36), lines 31-32). The draft's current scale of -1 is therefore no evidence that the model found the sign trap by itself.

### The lint demo is hand-made

[`cases/SS-0001-ramp-sag/demo/`](../cases/SS-0001-ramp-sag/demo/README.md) holds a copy of the real draft with two mistakes planted by hand: the current sign flip removed and the `/fork_state.pallet_detected` entry deleted. Lint reports 2 ERRORs on it and `samestop approve` refuses it. The copy is never approved, converted or used for runs.

### Lint cannot catch a wrong mapping that stays in range

Lint checks structure, types, ownership, coverage of every field and the share of values outside the catalog range ([`structural_checks()`, `value_checks()`](../host/samestop/mapping.py#L209-L300)). A wrong mapping that stays inside the catalog's range and type passes it. One example is the left and right motor currents swapped. The real guard is the engineer's approval of every line.

## The evidence and the live page

### Not every collected file is published

Each run folder publishes `verdict.json`, `stoplogic.log`, `drive.log` (unless withheld), `killat.log`, `limiter.log`, `sched.txt`, `slm_before.txt`, `slm_after.txt`, `status.json` and `uname.txt`. The stop logic's internal diagnostics (`stoplogic.diag`), the limiter's diagnostics, the services' stderr files and the INVALID detail stay in an archive outside the repository, because they could indirectly describe how QNX software handled the replay (see the licence item above). A `drive.log` that is not in the one form a valid run gives it is withheld too, and its run is INVALID. For `stoplogic.diag` and a withheld `drive.log`, `verdict.json` records a salted commitment instead of the file (`diag_commitment`, `drive_log_commitment`; [evidence.md §8](evidence.md#8-what-is-withheld-and-why)). A reader can check every published verdict against the published logs, but not the diagnostics behind an INVALID reason.

Batch b2 has 6 INVALID runs in total, each with the generic input-check reason. Every check of the stop logic's input and of the end of the replay publishes that same reason, so it does not say which check failed. [summary.md](../cases/SS-0001-ramp-sag/evidence/b2/summary.md) lists each one with its reason, and [NOTE.md](../cases/SS-0001-ramp-sag/evidence/b2/NOTE.md) says what is and is not known about them.

### The live view is never connected during evidence batches

The live page reads the target through `samestop-sigtap`, an observer on CPU1. An evidence batch run refuses to start while `samestop-sigtap` runs, and a run whose scheduling samples show it is INVALID ([`refuse_observer()`](../host/samestop/runner.py#L219-L227)). The runs shown live in the video are separate single runs, not rows of batch b2. Evidence runs replay at speed 1 and refuse any other speed; another speed is possible only for a development run (`samestop run --dev --speed`). Where the video shows a clip faster than real time, the clip is labelled.

### The page shows a restart a fixed display delay after the kill

When the page sees the drive enter HOLD, it shows the yellow HOLD lamp for at least a fixed display minimum (`HOLD_SHOW_SECONDS` in `host/live/page.html`), even if the drive is already back in DRIVE. A restart of the stop logic is shown from its kill point: the start of HOLD if the page saw it first, otherwise kill-at's own `KILL` line, which the bridge reads from the target during the replay. The restart toast, the timeline's mark at the kill point's input sample and the new pid on the "On QNX" tile appear together, a fixed display delay after the kill point (the same constant), never earlier, and only once the page has seen the new generation. Until then the tile keeps its earlier values. If the page knows no kill point by the replay's last input sample, it shows the restart there, without a mark. The display is decoupled from the restart, so neither the lamp nor the moment the toast appears says anything about how long a restart takes. The mark sits at the kill point, not at the new generation's first sample.

When the stop logic is killed after a latched stop (the class killed at 2500), the drive stays STOPPED, so the page shows no HOLD lamp and no mark, and it does not use kill-at's `KILL` line. It shows that restart only when the replay reaches its last input sample: then the "On QNX" tile shows the new generation and pid, and a toast says the stop logic was restarted while stopped and is still stopped. In the run folder that restart shows in `stoplogic.log` and `slm_after.txt`.

The page shows no message rates.

## Deliberately not used

| Not used | Note |
|---|---|
| Adaptive partitioning | SameStop relies only on fixed priorities and CPU placement (runmask). |
| `mlockall()` | Not called. QNX SDP 8.0 documents that all memory is locked for the life of the process, so the call has no effect ([`mlockall()`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/m/mlockall.html)). |
| High Availability Manager (HAM) | SLM supervises and restarts the services. |
| Hardware watchdog (`wdtkick`) | QNX documents watchdog timer modules as board-specific, shipped in board support packages ([`wdtkick`](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/w/wdtkick.html)), and the targets are QEMU virtual machines. |
| Priorities above 63 | Every SameStop priority is 63 or lower: 40, 35, 30, 20, 10, 9 and 8. |
| `ClockPeriod()` | The system clock period is left as it is. |
| `launch="critical"` in the SLM configuration | Not used. |
| `SCHED_SPORADIC` | Only FIFO and round-robin are used. |
| Security policy (secpol), a boot image that starts SameStop, a resource manager for drive statistics, a non-root service user | Planned, then cut. |
