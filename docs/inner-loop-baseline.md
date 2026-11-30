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
  `inputs_sha256` `6dc0672941062b50c4bf2c6595bf32de2d29443ac0af634799f86e47dc566b6a`.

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
zero.

A REVIEW or FIX round is a result the controller applied, read from what it
wrote after the parse and never from how the launch ended: a parsed `success`
is still checked by the step (the operator's checkout, the PR's owner, the
phase's verification), and any of those can refuse it. The records are the
step's own `<PHASE>-delivered-result` settlement of a reply a failed launch
delivered (#479); the PR's review round moving past a REVIEW's, in a later
launch on the PR or in the run's final state; and, for a FIX, the final
state's `review_history` entry of the round holding that FIX's resolutions
(#453). A `blocked` or `failure` result (a partial FIX included), a reply
refused or not accepted, a result its step was launched again after, and a
round the state never recorded are counted apart as not completed. A result
no record settles is counted apart as uncertain: the state holds the history
of its current PR only, so a FIX of an earlier PR of the run is uncertain, and
so is every result of a run whose log lost a line. The fixture has none of
either: each of its 7 rounds is established from what the engine recorded.

The gap between 4 verified and 5 stops by design is the point of keeping
both measures: a stop by design is what a scorecard can read from any run,
and only a task with hidden tests can say the candidate was right.

### The recorded latency

Every seconds figure is established for every run. The figures are the
host's speed, so they differ from one play to the next and are kept out of
the byte-reproducible file. They are recorded beside it, in
`tests/fixtures/scorecard/inner_loop_latency.json`
(`autoforge.inner-loop-latency/1`, named by the baseline's `latency_record`).
That file holds each run's agent, feedback and wall-clock seconds over
several plays: every sample, and their median, min and max. It also holds
the launch counts, the `inputs_sha256` and `baseline_sha256` of the baseline
it was taken with, and the environment it ran in (Python version and
implementation, system, machine, CPU count; no host name, user or path).
Every figure is `synthetic`. The agents are scripted, so `agent_seconds` is
the engine's own handling of a launch, not a model's time. `feedback_seconds`
is the controller's real validation commands: this is the deterministic
feedback latency. `wall_clock_seconds` is the whole run.

Recorded over 5 plays on CPython 3.14.10, Linux x86_64, 8 CPUs (medians, in seconds):

| run | validation commands | feedback | agent | wall clock |
|---|---|---|---|---|
| fx-retry seed 1 | 2 | 0.1065 | 0.0147 | 0.4928 |
| fx-retry seed 2 | 2 | 0.1066 | 0.0219 | 0.5754 |
| fx-reviewer-misses seed 1 | 1 | 0.0584 | 0.0075 | 0.3162 |
| fx-reviewer-misses seed 2 | 0 | 0.0000 | 0.0001 | 0.0836 |
| fx-slugify seed 1 | 1 | 0.0581 | 0.0075 | 0.3193 |
| fx-slugify seed 2 | 2 | 0.1172 | 0.0148 | 0.6441 |
| all six | | 0.4475 | 0.0666 | 2.4331 |

Seconds compare well only on a like host. `--compare-latency` prints both
environments when they differ, and the ratio of each median.

## Reproducing and comparing

```text
uv run python -m tests.run_scorecard baseline                       # the summary
uv run python -m tests.run_scorecard baseline --json                # the document
uv run python -m tests.run_scorecard baseline \
    --compare tests/fixtures/scorecard/inner_loop_baseline.json     # what moved
uv run python -m tests.run_scorecard baseline \
    --compare-latency tests/fixtures/scorecard/inner_loop_latency.json  # the seconds
uv run python -m tests.run_scorecard baseline \
    --out tests/fixtures/scorecard/inner_loop_baseline.json \
    --latency-out tests/fixtures/scorecard/inner_loop_latency.json  # record both
```

With `--json`, stdout is the baseline document and nothing else. Each
comparison goes to stderr, so a JSON tool reading stdout gets one valid
document. A latency record is taken over `--latency-samples` plays
(default 5). Each play must yield the same baseline document, or nothing is
recorded.

The baseline is byte-reproducible. While its inputs are unchanged a fresh
run equals the recorded file, and `tests/test_run_scorecard.py` holds that.
Once #575 to #579 change the controller, the inputs digest moves, a fresh
run is compared with the recorded one, and `--compare` lists each figure
that moved. The comparison is a report, never a gate. Do not re-record the
file to make a comparison clean: it is the reference from before the
changes. The test then checks only that two fresh runs still agree.
Re-record the two files together, and only while `src/autoforge` is still
the pin's tree (`dd589c269104a0bcc151ff0bb1bf81ffe58a656b`): that is, when the
scorecard's own output changed, never the controller. The tests hold the
latency file to the baseline it was taken with.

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
- **round churn**: the REVIEW results the controller applied and those that
  asked for a fix, the FIX results it applied, the most REVIEW rounds one PR
  took, relaunches, correction launches, failed launches and timeouts. An
  applied result is one a record the controller writes on applying it
  establishes (the delivered-result settlement, the PR's round moving on, the
  round's recorded FIX resolutions), never a clean exit. REVIEW and FIX
  results that are not completed rounds (`blocked`, `failure`, a reply refused
  or not accepted, a result its step relaunched after, a round never recorded)
  and those no record settles are counted apart, never as rounds.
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
