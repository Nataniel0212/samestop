# Lint demo: planted mistakes

`mapping.planted-mistakes.yaml` is a hand-edited copy of the real `claude -p` draft (`../mapping.draft.yaml`) with two deliberate errors: the battery-current sign flip removed (e14) and the `/fork_state.pallet_detected` entry deleted.
`mapping.planted-mistakes.lint.txt` is the lint output on it: both mistakes show as ERRORs, and `samestop approve` refuses the file.
It exists only to show what lint catches. It is never approved, never converted and never used for runs; runs use `../mapping.approved.yaml`.
