# Inner-loop baseline and run scorecard

EPIC #573 changes the single-agent inner loop (#574 to #579), and #582
evaluates whether it is ready. That evaluation needs a reference point taken
before the changes land, and a cheap way to see a regression while they do.
This page records both (#617): a pre-remediation baseline at a pinned `main`
commit, and a local scorecard that reads what `.autoforge/` already holds.

Neither is a new protocol. The scorecard adds no state field, no state
protocol version, no file under `.autoforge/` and no service; the baseline
reuses the #318 evaluation fixture (`docs/evaluation-protocol.md`) and its
conventions for provenance and missing values.

## What the baseline is, and what it is not

The baseline is the #318 fixture's single-agent, no-memory group: six
scripted trajectories over two pinned tasks, played through the unchanged
engine on `FakeGitHub`, a bare origin and fixed commit dates. Each run is
scored twice: by `tests/evaluation.py` (verified success against hidden
tests, validation, the certificate, rework counts) and by the scorecard
(stop, round churn, blocks, latency and cost provenance).

It is evidence that the single-agent path and its scoring behave as
recorded at the pin. It says nothing about any model's quality: the agents
are scripted, so every figure in it is `synthetic`, and the file says so in
its `not_evidence` field. A real-model baseline needs real runs, which an
operator makes on a disposable repository after a separate approval
(`docs/evaluation-protocol.md`, the opt-in real-run procedure). No real run
has been recorded here. The section "A baseline from real runs" below says
how to record one at the same pin.

## The pin

- `main` at `17c0d549dad458a4a1c5747ceaf731eafbc2f1a5`, before any of #575
  to #579 landed.
- The controller is unchanged from the pin in the commit that recorded the
  baseline: `git rev-parse <commit>:src/autoforge` gives the pin's tree,
  `dd589c269104a0bcc151ff0bb1bf81ffe58a656b`.
- The recorded file is `tests/fixtures/scorecard/inner_loop_baseline.json`
  (`autoforge.inner-loop-baseline/1`). Its `inputs_sha256` is a digest of
  every file the baseline is computed from (`src/autoforge/`, the fixture
  harness, `tests/stop_corpus.py` and the scorecard itself; `BASELINE_INPUTS`
  in `tests/run_scorecard.py`):
  `inputs_sha256` `15fef2f5cd6544295432de4526bd6a0d8d67f0a172d50996c36be41bd2a410ec`.

## The recorded figures

| run | #318 outcome | why not verified | validation | stop | REVIEW | FIX | relaunches | repeated failed approaches | blocked stops | launches reporting cost | validation commands |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fx-retry seed 1 | verified_success | - | passed | ready_for_merge | 1 | 0 | 1 | 0 | 0 | 0/3 | 2 |
| fx-retry seed 2 | verified_success | - | passed | ready_for_merge | 1 | 0 | 2 | 1 | 0 | 0/4 | 2 |
| fx-reviewer-misses seed 1 | unverified_completion | oracle_failed | passed | ready_for_merge | 1 | 0 | 0 | 0 | 0 | 0/2 | 1 |
| fx-reviewer-misses seed 2 | blocked | - | absent | blocked | 0 | 0 | 0 | 0 | 1 | 0/1 | 0 |
| fx-slugify seed 1 | verified_success | - | passed | ready_for_merge | 1 | 0 | 0 | 0 | 0 | 2/2 | 1 |
| fx-slugify seed 2 | verified_success | - | passed | ready_for_merge | 2 | 1 | 0 | 0 | 0 | 0/4 | 2 |

Over the six runs: 4 verified successes (#318's measure), 5 stops by design
out of 6 stopped runs (the scorecard's end-to-end measure, which runs no
oracle, so `fx-reviewer-misses seed 1` counts as a stop by design although
its candidate fails the hidden tests), one `BLOCKED` stop
(`agent-blocked`) that no `unblock` ended, 6 REVIEW and 1 FIX rounds.
Cost is known for 1 run of 6 (2 of 16 launches reported one, synthetic), and
no launch reports context tokens, so both totals are `unknown` rather than
zero. Every seconds figure (agent time, the controller's validation
commands, wall clock) is established for every run, but its value is left
out of the recorded file: it is the host's speed, not the fixture's, and
would make the file unreproducible.

The gap between 4 verified and 5 stops by design is the point of keeping
both measures: a stop by design is what a scorecard can read from any run,
and only a task with hidden tests can say the candidate was right.

## Reproducing and comparing

```text
uv run python -m tests.run_scorecard baseline                       # the summary
uv run python -m tests.run_scorecard baseline --json                # the document
uv run python -m tests.run_scorecard baseline \
    --compare tests/fixtures/scorecard/inner_loop_baseline.json     # what moved
```

The baseline is byte-reproducible. While its inputs are unchanged a fresh
run equals the recorded file, and `tests/test_run_scorecard.py` holds that.
Once #575 to #579 change the controller, the inputs digest moves, a fresh
run is compared with the recorded one, and `--compare` lists each figure
that moved. The comparison is a report, never a gate. Do not re-record the
file to make a comparison clean: it is the reference from before the
changes. The test then checks only that two fresh runs still agree.

## The scorecard

```text
uv run python -m tests.run_scorecard report ~/code/AutoForge/.autoforge
uv run python -m tests.run_scorecard report --json RUN_DIR ... > card.json
uv run python -m tests.run_scorecard report --html card.html RUN_DIR ...
```

A path is a state directory or a directory above one, found and
de-duplicated as `tests/stop_corpus.py` finds them (each run id counted
once, by one state file). For each run, and over all of them, it reports:

- **outcome**: the stop classification and whether it is a success (DONE,
  READY_FOR_MERGE, a scheduler's hand-off), a stop that needs a human
  (BLOCKED, FAILED), a run still open, or undecided. The success rate's
  denominator is the runs that stopped.
- **round churn**: accepted REVIEW results and those that asked for a fix,
  accepted FIX results, the most REVIEW rounds one PR took, relaunches,
  correction launches, failed launches and timeouts.
- **blocks**: each BLOCKED stop a human ended with an applied `unblock`, and
  the BLOCKED a run still holds, with its reason code.
- **latency**: the seconds the agents ran, the seconds the controller's own
  commands ran (validation and pre-merge verification: the deterministic
  feedback), and the wall clock.
- **cost**: the USD cost and context tokens the launches reported, and how
  many reported any.

It reads only typed fields of the state file and the run log lines
`tests/evaluation.py` admits. A figure is established only when every launch
it sums is on record and reported it; otherwise it is `unknown`, with what is
known of it apart. A run log that lost a line, or holds another run's, marks
the run incomplete. The limitations are printed with every summary.

It writes nothing but the HTML page `--html` names: a single file with no
script, no fetched stylesheet or font, and every value escaped. It refuses
to write that page inside a path it reads.

## A baseline from real runs

To record a real-model baseline at the same pin, an operator runs the
controller at `17c0d549dad458a4a1c5747ceaf731eafbc2f1a5` on the #318 real
tasks, as the evaluation protocol's real-run procedure says, then scores the
state directories it left with `report --json`. Such a record comes from
the operator's own runs and holds their repository's names. Where to keep
it, and whether to publish it, is the operator's call.
