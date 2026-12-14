# SameStop evidence: batch b2, case SS-0001

**SYNTHETIC RECORDING – not customer data.** Modelled on publicly reported failure mechanisms. Electrical figures are an illustrative model.

Case SS-0001: Pallet robot stopped mid-aisle at 19% battery

**ramp_sag v1 (as shipped): STOP at #2010 in [19/20](#class-rs-v1-k1500) ([1 INVALID](#class-rs-v1-k1500)) · ramp_sag v1, killed after the stop: still stopped at #2010 in [18/20](#class-rs-v1-k2500) ([2 INVALID](#class-rs-v1-k2500)) · ramp_sag v2 (fix): no stop in [17/20](#class-rs-v2-k1500) ([3 INVALID](#class-rs-v2-k1500)) · sustained_low v2 (truly low battery): STOP at #2103 in [20/20](#class-sl-v2-k1500) · samestop-stoplogic killed mid-replay in [80/80](#all-runs) runs**

Every run of the batch is listed below, FAIL and INVALID included; none is left out. INVALID = the run does not count; its verdict.json says why.

| Class | Recording | Rule | Kill at sample | Expected | Runs | PASS | FAIL | INVALID | Stop samples (PASS and FAIL runs) |
|---|---|---|---|---|---|---|---|---|---|
| [ramp_sag v1 (as shipped)](#class-rs-v1-k1500) | ramp_sag | v1 | 1500 | #2010 | [20 of 20](#class-rs-v1-k1500) | [19](#class-rs-v1-k1500) | [0](#class-rs-v1-k1500) | [1](#class-rs-v1-k1500) | [#2010 × 19](#class-rs-v1-k1500) |
| [ramp_sag v1, killed after the stop](#class-rs-v1-k2500) | ramp_sag | v1 | 2500 | #2010 | [20 of 20](#class-rs-v1-k2500) | [18](#class-rs-v1-k2500) | [0](#class-rs-v1-k2500) | [2](#class-rs-v1-k2500) | [#2010 × 18](#class-rs-v1-k2500) |
| [ramp_sag v2 (fix)](#class-rs-v2-k1500) | ramp_sag | v2 | 1500 | no stop | [20 of 20](#class-rs-v2-k1500) | [17](#class-rs-v2-k1500) | [0](#class-rs-v2-k1500) | [3](#class-rs-v2-k1500) | [no stop × 17](#class-rs-v2-k1500) |
| [sustained_low v2 (truly low battery)](#class-sl-v2-k1500) | sustained_low | v2 | 1500 | #2103 | [20 of 20](#class-sl-v2-k1500) | [20](#class-sl-v2-k1500) | [0](#class-sl-v2-k1500) | [0](#class-sl-v2-k1500) | [#2103 × 20](#class-sl-v2-k1500) |
| **All** | | | | | [80 of 80](#all-runs) | [74](#all-runs) | [0](#all-runs) | [6](#all-runs) | |

Plan and provenance: [batch.json](batch.json) · machine-readable: [summary.json](summary.json)

| Provenance | |
|---|---|
| Commit | `afa507e5fe3ad632d2c12dced0e59b2a1b74240c` |
| Mapping approval digest | `6d7c8dbe60861e3fa7ff219de4bb73461f95460c61b6021ec66dbea414776e62` |
| Session ramp_sag | `ramp_sag.mcap#7da3153d` · sha256 `a0a6e77c7081d5fe5a5a7417cee12b0d3f9c9188bd5eeabe9b63457b7e4ac439` |
| Session sustained_low | `sustained_low.mcap#2ca21fad` · sha256 `9d429e0d5fae0d4af029a51591cebceaf378754f5ed909d47cb2da481241cc43` |
| Catalog sha256 | `333dcca3a9496f525555cde1c4074ac78546132427f09552e602c85fca5ae6f6` |
| VMs | t1, t2 |
| Tool | samestop 0.1 |

## All runs

### Class rs-v1-k1500

v1 as shipped – ramp_sag – stop logic killed at input sample 1500. Expected: STOP at #2010.

| # | Run | VM | Result | Stop sample | Reason |
|---|---|---|---|---|---|
| [1](runs/b2-001-rs-v1-k1500-t1/) | [b2-001-rs-v1-k1500-t1](runs/b2-001-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-001-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-001-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [5](runs/b2-005-rs-v1-k1500-t2/) | [b2-005-rs-v1-k1500-t2](runs/b2-005-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-005-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-005-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [9](runs/b2-009-rs-v1-k1500-t1/) | [b2-009-rs-v1-k1500-t1](runs/b2-009-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-009-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-009-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [13](runs/b2-013-rs-v1-k1500-t2/) | [b2-013-rs-v1-k1500-t2](runs/b2-013-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-013-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-013-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [17](runs/b2-017-rs-v1-k1500-t1/) | [b2-017-rs-v1-k1500-t1](runs/b2-017-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-017-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-017-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [21](runs/b2-021-rs-v1-k1500-t2/) | [b2-021-rs-v1-k1500-t2](runs/b2-021-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-021-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-021-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [25](runs/b2-025-rs-v1-k1500-t1/) | [b2-025-rs-v1-k1500-t1](runs/b2-025-rs-v1-k1500-t1/) | t1 | [INVALID](runs/b2-025-rs-v1-k1500-t1/verdict.json) | [– (INVALID, does not count)](runs/b2-025-rs-v1-k1500-t1/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |
| [29](runs/b2-029-rs-v1-k1500-t2/) | [b2-029-rs-v1-k1500-t2](runs/b2-029-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-029-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-029-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [33](runs/b2-033-rs-v1-k1500-t1/) | [b2-033-rs-v1-k1500-t1](runs/b2-033-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-033-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-033-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [37](runs/b2-037-rs-v1-k1500-t2/) | [b2-037-rs-v1-k1500-t2](runs/b2-037-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-037-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-037-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [41](runs/b2-041-rs-v1-k1500-t1/) | [b2-041-rs-v1-k1500-t1](runs/b2-041-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-041-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-041-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [45](runs/b2-045-rs-v1-k1500-t2/) | [b2-045-rs-v1-k1500-t2](runs/b2-045-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-045-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-045-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [49](runs/b2-049-rs-v1-k1500-t1/) | [b2-049-rs-v1-k1500-t1](runs/b2-049-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-049-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-049-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [53](runs/b2-053-rs-v1-k1500-t2/) | [b2-053-rs-v1-k1500-t2](runs/b2-053-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-053-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-053-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [57](runs/b2-057-rs-v1-k1500-t1/) | [b2-057-rs-v1-k1500-t1](runs/b2-057-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-057-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-057-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [61](runs/b2-061-rs-v1-k1500-t2/) | [b2-061-rs-v1-k1500-t2](runs/b2-061-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-061-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-061-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [65](runs/b2-065-rs-v1-k1500-t1/) | [b2-065-rs-v1-k1500-t1](runs/b2-065-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-065-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-065-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [69](runs/b2-069-rs-v1-k1500-t2/) | [b2-069-rs-v1-k1500-t2](runs/b2-069-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-069-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-069-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |
| [73](runs/b2-073-rs-v1-k1500-t1/) | [b2-073-rs-v1-k1500-t1](runs/b2-073-rs-v1-k1500-t1/) | t1 | [PASS](runs/b2-073-rs-v1-k1500-t1/verdict.json) | [#2010](runs/b2-073-rs-v1-k1500-t1/stoplogic.log) | stopped at #2010, as expected |
| [77](runs/b2-077-rs-v1-k1500-t2/) | [b2-077-rs-v1-k1500-t2](runs/b2-077-rs-v1-k1500-t2/) | t2 | [PASS](runs/b2-077-rs-v1-k1500-t2/verdict.json) | [#2010](runs/b2-077-rs-v1-k1500-t2/stoplogic.log) | stopped at #2010, as expected |

### Class rs-v1-k2500

v1 as shipped – ramp_sag – stop logic killed at input sample 2500, after the stop. Expected: still stopped at #2010.

| # | Run | VM | Result | Stop sample | Reason |
|---|---|---|---|---|---|
| [2](runs/b2-002-rs-v1-k2500-t2/) | [b2-002-rs-v1-k2500-t2](runs/b2-002-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-002-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-002-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [6](runs/b2-006-rs-v1-k2500-t1/) | [b2-006-rs-v1-k2500-t1](runs/b2-006-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-006-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-006-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [10](runs/b2-010-rs-v1-k2500-t2/) | [b2-010-rs-v1-k2500-t2](runs/b2-010-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-010-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-010-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [14](runs/b2-014-rs-v1-k2500-t1/) | [b2-014-rs-v1-k2500-t1](runs/b2-014-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-014-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-014-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [18](runs/b2-018-rs-v1-k2500-t2/) | [b2-018-rs-v1-k2500-t2](runs/b2-018-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-018-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-018-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [22](runs/b2-022-rs-v1-k2500-t1/) | [b2-022-rs-v1-k2500-t1](runs/b2-022-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-022-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-022-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [26](runs/b2-026-rs-v1-k2500-t2/) | [b2-026-rs-v1-k2500-t2](runs/b2-026-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-026-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-026-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [30](runs/b2-030-rs-v1-k2500-t1/) | [b2-030-rs-v1-k2500-t1](runs/b2-030-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-030-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-030-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [34](runs/b2-034-rs-v1-k2500-t2/) | [b2-034-rs-v1-k2500-t2](runs/b2-034-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-034-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-034-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [38](runs/b2-038-rs-v1-k2500-t1/) | [b2-038-rs-v1-k2500-t1](runs/b2-038-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-038-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-038-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [42](runs/b2-042-rs-v1-k2500-t2/) | [b2-042-rs-v1-k2500-t2](runs/b2-042-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-042-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-042-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [46](runs/b2-046-rs-v1-k2500-t1/) | [b2-046-rs-v1-k2500-t1](runs/b2-046-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-046-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-046-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [50](runs/b2-050-rs-v1-k2500-t2/) | [b2-050-rs-v1-k2500-t2](runs/b2-050-rs-v1-k2500-t2/) | t2 | [INVALID](runs/b2-050-rs-v1-k2500-t2/verdict.json) | [– (INVALID, does not count)](runs/b2-050-rs-v1-k2500-t2/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |
| [54](runs/b2-054-rs-v1-k2500-t1/) | [b2-054-rs-v1-k2500-t1](runs/b2-054-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-054-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-054-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [58](runs/b2-058-rs-v1-k2500-t2/) | [b2-058-rs-v1-k2500-t2](runs/b2-058-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-058-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-058-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [62](runs/b2-062-rs-v1-k2500-t1/) | [b2-062-rs-v1-k2500-t1](runs/b2-062-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-062-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-062-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [66](runs/b2-066-rs-v1-k2500-t2/) | [b2-066-rs-v1-k2500-t2](runs/b2-066-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-066-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-066-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [70](runs/b2-070-rs-v1-k2500-t1/) | [b2-070-rs-v1-k2500-t1](runs/b2-070-rs-v1-k2500-t1/) | t1 | [PASS](runs/b2-070-rs-v1-k2500-t1/verdict.json) | [#2010](runs/b2-070-rs-v1-k2500-t1/stoplogic.log) | stopped at #2010, as expected |
| [74](runs/b2-074-rs-v1-k2500-t2/) | [b2-074-rs-v1-k2500-t2](runs/b2-074-rs-v1-k2500-t2/) | t2 | [PASS](runs/b2-074-rs-v1-k2500-t2/verdict.json) | [#2010](runs/b2-074-rs-v1-k2500-t2/stoplogic.log) | stopped at #2010, as expected |
| [78](runs/b2-078-rs-v1-k2500-t1/) | [b2-078-rs-v1-k2500-t1](runs/b2-078-rs-v1-k2500-t1/) | t1 | [INVALID](runs/b2-078-rs-v1-k2500-t1/verdict.json) | [– (INVALID, does not count)](runs/b2-078-rs-v1-k2500-t1/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |

### Class rs-v2-k1500

v2 fix – ramp_sag – stop logic killed at input sample 1500. Expected: no stop.

| # | Run | VM | Result | Stop sample | Reason |
|---|---|---|---|---|---|
| [3](runs/b2-003-rs-v2-k1500-t1/) | [b2-003-rs-v2-k1500-t1](runs/b2-003-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-003-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-003-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [7](runs/b2-007-rs-v2-k1500-t2/) | [b2-007-rs-v2-k1500-t2](runs/b2-007-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-007-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-007-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [11](runs/b2-011-rs-v2-k1500-t1/) | [b2-011-rs-v2-k1500-t1](runs/b2-011-rs-v2-k1500-t1/) | t1 | [INVALID](runs/b2-011-rs-v2-k1500-t1/verdict.json) | [– (INVALID, does not count)](runs/b2-011-rs-v2-k1500-t1/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |
| [15](runs/b2-015-rs-v2-k1500-t2/) | [b2-015-rs-v2-k1500-t2](runs/b2-015-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-015-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-015-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [19](runs/b2-019-rs-v2-k1500-t1/) | [b2-019-rs-v2-k1500-t1](runs/b2-019-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-019-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-019-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [23](runs/b2-023-rs-v2-k1500-t2/) | [b2-023-rs-v2-k1500-t2](runs/b2-023-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-023-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-023-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [27](runs/b2-027-rs-v2-k1500-t1/) | [b2-027-rs-v2-k1500-t1](runs/b2-027-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-027-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-027-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [31](runs/b2-031-rs-v2-k1500-t2/) | [b2-031-rs-v2-k1500-t2](runs/b2-031-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-031-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-031-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [35](runs/b2-035-rs-v2-k1500-t1/) | [b2-035-rs-v2-k1500-t1](runs/b2-035-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-035-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-035-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [39](runs/b2-039-rs-v2-k1500-t2/) | [b2-039-rs-v2-k1500-t2](runs/b2-039-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-039-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-039-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [43](runs/b2-043-rs-v2-k1500-t1/) | [b2-043-rs-v2-k1500-t1](runs/b2-043-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-043-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-043-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [47](runs/b2-047-rs-v2-k1500-t2/) | [b2-047-rs-v2-k1500-t2](runs/b2-047-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-047-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-047-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [51](runs/b2-051-rs-v2-k1500-t1/) | [b2-051-rs-v2-k1500-t1](runs/b2-051-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-051-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-051-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [55](runs/b2-055-rs-v2-k1500-t2/) | [b2-055-rs-v2-k1500-t2](runs/b2-055-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-055-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-055-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [59](runs/b2-059-rs-v2-k1500-t1/) | [b2-059-rs-v2-k1500-t1](runs/b2-059-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-059-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-059-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [63](runs/b2-063-rs-v2-k1500-t2/) | [b2-063-rs-v2-k1500-t2](runs/b2-063-rs-v2-k1500-t2/) | t2 | [INVALID](runs/b2-063-rs-v2-k1500-t2/verdict.json) | [– (INVALID, does not count)](runs/b2-063-rs-v2-k1500-t2/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |
| [67](runs/b2-067-rs-v2-k1500-t1/) | [b2-067-rs-v2-k1500-t1](runs/b2-067-rs-v2-k1500-t1/) | t1 | [PASS](runs/b2-067-rs-v2-k1500-t1/verdict.json) | [no stop](runs/b2-067-rs-v2-k1500-t1/stoplogic.log) | no stop, as expected |
| [71](runs/b2-071-rs-v2-k1500-t2/) | [b2-071-rs-v2-k1500-t2](runs/b2-071-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-071-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-071-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |
| [75](runs/b2-075-rs-v2-k1500-t1/) | [b2-075-rs-v2-k1500-t1](runs/b2-075-rs-v2-k1500-t1/) | t1 | [INVALID](runs/b2-075-rs-v2-k1500-t1/verdict.json) | [– (INVALID, does not count)](runs/b2-075-rs-v2-k1500-t1/stoplogic.log) | a validity check of the stop logic's input failed (details kept in the internal archive) |
| [79](runs/b2-079-rs-v2-k1500-t2/) | [b2-079-rs-v2-k1500-t2](runs/b2-079-rs-v2-k1500-t2/) | t2 | [PASS](runs/b2-079-rs-v2-k1500-t2/verdict.json) | [no stop](runs/b2-079-rs-v2-k1500-t2/stoplogic.log) | no stop, as expected |

### Class sl-v2-k1500

v2 fix – sustained_low, a truly low battery – stop logic killed at input sample 1500. Expected: STOP at #2103.

| # | Run | VM | Result | Stop sample | Reason |
|---|---|---|---|---|---|
| [4](runs/b2-004-sl-v2-k1500-t2/) | [b2-004-sl-v2-k1500-t2](runs/b2-004-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-004-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-004-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [8](runs/b2-008-sl-v2-k1500-t1/) | [b2-008-sl-v2-k1500-t1](runs/b2-008-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-008-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-008-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [12](runs/b2-012-sl-v2-k1500-t2/) | [b2-012-sl-v2-k1500-t2](runs/b2-012-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-012-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-012-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [16](runs/b2-016-sl-v2-k1500-t1/) | [b2-016-sl-v2-k1500-t1](runs/b2-016-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-016-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-016-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [20](runs/b2-020-sl-v2-k1500-t2/) | [b2-020-sl-v2-k1500-t2](runs/b2-020-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-020-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-020-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [24](runs/b2-024-sl-v2-k1500-t1/) | [b2-024-sl-v2-k1500-t1](runs/b2-024-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-024-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-024-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [28](runs/b2-028-sl-v2-k1500-t2/) | [b2-028-sl-v2-k1500-t2](runs/b2-028-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-028-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-028-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [32](runs/b2-032-sl-v2-k1500-t1/) | [b2-032-sl-v2-k1500-t1](runs/b2-032-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-032-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-032-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [36](runs/b2-036-sl-v2-k1500-t2/) | [b2-036-sl-v2-k1500-t2](runs/b2-036-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-036-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-036-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [40](runs/b2-040-sl-v2-k1500-t1/) | [b2-040-sl-v2-k1500-t1](runs/b2-040-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-040-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-040-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [44](runs/b2-044-sl-v2-k1500-t2/) | [b2-044-sl-v2-k1500-t2](runs/b2-044-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-044-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-044-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [48](runs/b2-048-sl-v2-k1500-t1/) | [b2-048-sl-v2-k1500-t1](runs/b2-048-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-048-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-048-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [52](runs/b2-052-sl-v2-k1500-t2/) | [b2-052-sl-v2-k1500-t2](runs/b2-052-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-052-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-052-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [56](runs/b2-056-sl-v2-k1500-t1/) | [b2-056-sl-v2-k1500-t1](runs/b2-056-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-056-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-056-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [60](runs/b2-060-sl-v2-k1500-t2/) | [b2-060-sl-v2-k1500-t2](runs/b2-060-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-060-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-060-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [64](runs/b2-064-sl-v2-k1500-t1/) | [b2-064-sl-v2-k1500-t1](runs/b2-064-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-064-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-064-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [68](runs/b2-068-sl-v2-k1500-t2/) | [b2-068-sl-v2-k1500-t2](runs/b2-068-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-068-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-068-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [72](runs/b2-072-sl-v2-k1500-t1/) | [b2-072-sl-v2-k1500-t1](runs/b2-072-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-072-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-072-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
| [76](runs/b2-076-sl-v2-k1500-t2/) | [b2-076-sl-v2-k1500-t2](runs/b2-076-sl-v2-k1500-t2/) | t2 | [PASS](runs/b2-076-sl-v2-k1500-t2/verdict.json) | [#2103](runs/b2-076-sl-v2-k1500-t2/stoplogic.log) | stopped at #2103, as expected |
| [80](runs/b2-080-sl-v2-k1500-t1/) | [b2-080-sl-v2-k1500-t1](runs/b2-080-sl-v2-k1500-t1/) | t1 | [PASS](runs/b2-080-sl-v2-k1500-t1/verdict.json) | [#2103](runs/b2-080-sl-v2-k1500-t1/stoplogic.log) | stopped at #2103, as expected |
