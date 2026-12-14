# Batch b2: a note on the six INVALID runs

b2 is the published evidence: 80 runs, judged and committed as they came. PASS 74, FAIL 0,
INVALID 6. No run was re-run, removed or judged again to change its result.

## The six runs

    runs/b2-011-rs-v2-k1500-t1
    runs/b2-025-rs-v1-k1500-t1
    runs/b2-050-rs-v1-k2500-t2
    runs/b2-063-rs-v2-k1500-t2
    runs/b2-075-rs-v2-k1500-t1
    runs/b2-078-rs-v1-k2500-t1

Each has the same published reason: "a validity check of the stop logic's input failed (details
kept in the internal archive)". Every check of the stop logic's input and of the end of the replay
publishes that one sentence ([evidence.md, section 7](../../../../docs/evidence.md#7-pass-fail-and-invalid-in-plain-words)),
so it does not say which check failed. An INVALID run does not count, whatever it stopped on.

## What we know about the cause

We have not established the cause, and we make no claim about it. What we can say:

- The six are spread over both VMs (four on t1, two on t2) and over three of the four classes.
  No run of the batch is FAIL.
- The rehearsal batch b1, which is not published, also had INVALID rows (4 of 80). An internal
  investigation of them did not find the cause. In each of them the verdict did what it is written
  to do: it refused to count a run in which the stop logic's input could not be fully checked.
- All runs ran in QEMU VMs on one Windows laptop, under WSL2.

## Why the runs were not re-run

The rule for b2 was set before it started: publish every run as it comes. Running the batch again
until the INVALID rows go away would be choosing the evidence.
