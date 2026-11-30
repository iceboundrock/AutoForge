# Inner-loop baseline and run scorecard

**Status:** recorded on 2026-11-30 with #617, at `main`
`17c0d549dad458a4a1c5747ceaf731eafbc2f1a5`, before #575 to #579. **Fixture evidence only: no real
run has been made,** so nothing on this page says anything about a model's quality, cost or speed.

EPIC #573 changes the single-agent inner loop (#574 to #579), and #582 judges whether the result is
ready. That judgment needs a reference taken before the changes land, and a cheap way to see what a
run did while they do. This page holds both: a baseline recorded at a pinned commit, and a local
scorecard that reads the state directories AutoForge already leaves behind. Neither adds a state
field, a protocol version or a service, and neither is a gate.

## 1. What was recorded

The subject is the controller at the pin, `src/autoforge` as that commit holds it (content digest
`1f4707b8936e4a1340a5037e61310760fd45483768b846fe735b22de9c621f50`). The tool refuses `--pin` for a
checkout whose `src/autoforge` differs from the named commit's, and the change that added the
record touches nothing under `src/`.

The runs are the single-agent, no-memory group of the #318 fixture
([evaluation protocol](evaluation-protocol.md), section 8): six runs of three toy tasks through the
unchanged engine, with scripted agents, the in-memory GitHub and a local origin. Each run is read
twice. #318's harness scores it with the hidden-test oracle, which is what says whether a candidate
was right. The scorecard of section 4 reads only its state file and run log, which is all it would
have for a real run.

The record is `tests/fixtures/inner_loop_baseline/baseline.json`
(`autoforge.inner-loop-baseline/1`). Its `reproducible` part is what any pass of the fixture gives
on the pinned controller: the tool runs the fixture several times and refuses to state a baseline
if two passes disagree. Its `latency` part holds seconds, which belong to the host that measured
them, with that host and date. `subject` holds the digests of the controller and of the instrument
(the scorecard, #318's harness and fixture, and the test fakes they run on).

## 2. The figures at the pin

### Quality and verification

4 of 6 runs are verified successes by #318's measure: validation passed, a review certificate
applies and the hidden tests pass on the final candidate. By the scorecard's measure, 5 of 6 runs
that ended did so in success. The difference is `fx-reviewer-misses seed 1`, which reaches
`READY_FOR_MERGE` with a candidate the hidden tests fail. That gap is the scorecard's main limit: it
sees how a run stopped, not whether the candidate was right.

| Run | #318 outcome | Validation | Hidden tests | Stopped at | REVIEW rounds | FIX rounds | Agent launches |
|---|---|---|---|---|---|---|---|
| `fx-slugify seed 1` | verified_success | passed | pass | READY_FOR_MERGE | 1 | 0 | 2 |
| `fx-slugify seed 2` | verified_success | passed | pass | READY_FOR_MERGE | 2 | 1 | 4 |
| `fx-retry seed 1` | verified_success | passed | pass | READY_FOR_MERGE | 1 | 0 | 3 |
| `fx-retry seed 2` | verified_success | passed | pass | READY_FOR_MERGE | 1 | 0 | 4 |
| `fx-reviewer-misses seed 1` | unverified_completion (oracle_failed) | passed | fail | READY_FOR_MERGE | 1 | 0 | 2 |
| `fx-reviewer-misses seed 2` | blocked | absent | not run | BLOCKED (`agent-blocked`) | 0 | 0 | 1 |

### Rework and blocks

| Measure | At the pin, over the six runs |
|---|---|
| REVIEW rounds recorded | 6 |
| Rounds that asked for a fix | 1 |
| FIX rounds recorded | 1 |
| Agent launches | 16 |
| Agent launches by phase | ANALYZE_EXECUTE 9, REVIEW 6, FIX 1 |
| Relaunches | 3 |
| Correction launches, failed launches, timeouts | 0 each |
| Controller commands | 8 |
| Controller commands that failed | 2 |
| Manual `BLOCKED` stops | 1 |

The three relaunches are `fx-retry`'s. Two follow a candidate that failed validation, which are the
two failed controller commands. The third follows a candidate whose tree had already failed, which
the controller does not validate again; #318's harness counts it as 1 repeated failed approach. Its
other counts agree where they overlap: 6 review rounds, 1 review/fix cycle, 1 human intervention.

### Cost and missing data

2 of 16 launches reported a cost, so the total is `unknown`, with a known part of $0.0015; both
values are the fixture's own script. No launch reported context tokens, so that total is `unknown`
with no part: no provider's run log reports them today (#154). This is the missingness a later
evaluation starts from. A real run on Claude Code reports a cost per launch; on any other provider
it reports none.

### Deterministic feedback latency

Measured in 5 passes on one host (Linux x86_64, 8 CPUs, Python 3.14.10) on 2026-11-30. Each pass
ran the six runs in a fresh workspace; each row sums the six runs, and the columns are over the
passes. Every sample, per run and summed, is in the record's `latency` part.

| Measure, seconds | Median | Min | Max |
|---|---|---|---|
| `wall_clock_seconds` | 2.347 | 2.331 | 2.353 |
| `agent_seconds` | 0.063 | 0.062 | 0.068 |
| `feedback_seconds` | 0.430 | 0.429 | 0.433 |
| `feedback_seconds_per_command` | 0.054 | 0.054 | 0.054 |

`feedback_seconds` is the time inside the controller's own validation commands, the deterministic
feedback a candidate waits for; the fixture's command is `python3 -m unittest discover` on a toy
repository, run 8 times. `agent_seconds` is near zero because the agents are scripted, and
`wall_clock_seconds` is everything from a state's creation to its last record, so it is mostly the
controller's own work around the launches.

These seconds are synthetic. They can show the controller getting slower at running and recording a
validation command on a comparable host. They say nothing about how long this repository's own
checks take: [development.md](development.md) ("Test durations in CI") and the
[test suite performance audit](test-suite-performance-audit.md) hold that.

## 3. Reproduce and compare

```bash
uv run python -m tests.run_scorecard baseline --against tests/fixtures/inner_loop_baseline/baseline.json
```

This plays the fixture again on the checkout it runs in and lists, leaf by leaf, where its
`reproducible` part differs from the record's. It also says whether the controller or the
instrument changed since the record, and puts the recorded and fresh seconds side by side with
their ratio. Add `--json` for the document with the comparison inside it, or `--html FILE` for one
page.

The comparison is a report and never a gate. While `src/autoforge` is still the pinned one, a test
requires a fresh baseline to equal the record (`tests/test_run_scorecard.py`), so a change to the
tool or the fixture that moves a figure is caught while the record can still be made again at the
pin. Once #575 to #579 change the controller, that test skips: a difference is then what this
command is for, and no test decides whether it is acceptable. Seconds never decide anything: they
are one host's. A changed instrument is reported because a difference may then be the instrument's
and not the controller's.

The record was made at the pin with:

```bash
uv run python -m tests.run_scorecard baseline --pin 17c0d549dad458a4a1c5747ceaf731eafbc2f1a5 --json
```

It is not re-recorded once `src/autoforge` has moved: a later record would be a later baseline, and
the pre-remediation one is the point. The file's history in git keeps it either way.

## 4. The run scorecard

```bash
uv run python -m tests.run_scorecard report ~/code/AutoForge/.autoforge
uv run python -m tests.run_scorecard report STATE_DIR... --json > before.json
uv run python -m tests.run_scorecard report STATE_DIR... --against before.json --html card.html
```

A path is a state directory or a parent of several, found as `tests/stop_corpus.py` finds them but
at any depth and inside another state directory too (a scheduler's states lie under
`.git/autoforge/scheduler/issues/<number>/state`), links unfollowed: each run id counts once.
Every directory found that holds a state file or a run log is read, whatever its name: nothing
tells a damaged state under a configured name (a torn `state.json`, its log gone) from a test
fixture or another tool's file, so none is taken for unrelated by what it lacks. A `state.json`
that names no run leaves the input incomplete and every total a part, and "Input" lists its path.
The one way to leave a directory out is to name it: `--exclude DIR` (repeatable) leaves out that
directory and everything below it however it is reached: a path given at or below it is not
read either (`report ROOT ROOT/excluded/nested --exclude ROOT/excluded` reads `ROOT` without
`excluded`), nor is a run log directory inside it below a state directory that is read. The
document lists it under `excluded`, so every figure's scope is the paths given without those. Reading a repository root for its scheduler's states, say:

```bash
uv run python -m tests.run_scorecard report . --exclude tests/fixtures
```

An exclusion that names no directory (a typo, a file, a link) is refused. A run with a copy that loads beside a copy the loader refuses (a newer
protocol, a torn save) has no established final state, as copies that disagree have none. It
reads state files and run logs and nothing else, launches nothing, and writes only the page `--html`
names, which it refuses to put onto or inside a path it reads, by name or by another name for the
same file or directory (a hard link, a bind mount). The page is written as a new file renamed onto
that name, never into a file already there, so a hard link to a state file or a run log is replaced
and the artifact keeps its bytes. With `--json`,
stdout is one `autoforge.run-scorecard/1` document, the comparison included. `--against` lists what
moved in the summary since an earlier `--json` document.

What it reports, per run and summed over the runs:

- **Outcomes.** A success is a stop by design: `DONE`, `READY_FOR_MERGE` or a scheduler's hand-off.
  The rate is over the runs that ended, in success or needing a human (`BLOCKED`, `FAILED`, awaiting
  input). A run `resume` would re-enter is counted apart.
- **Round churn.** REVIEW rounds are the rounds the run's final state records as completed for the
  PR it holds (`review_round`). The rounds that asked for a fix are that PR's `needs_fix` entries of
  `review_history`, and FIX rounds are the entries holding a FIX's recorded resolutions (#453; a
  partial fix the controller published is recorded the same way, #433).
  This is the definition #617 settled: no state entry names the launch it came from, so no launch
  is ever attributed to a round.
- **Launches,** as launches: agent launches by phase, relaunches, correction launches, failed
  launches, timeouts, and the controller's own commands and how many failed.
- **Manual `BLOCKED` stops:** the applied `unblock`s in the state's own history, plus a run still
  `BLOCKED`, with its reason code.
- **Latency:** wall clock, the seconds inside agent launches, and the seconds inside controller
  commands.
- **Cost and tokens:** what the launches reported, and how many reported any.

**Unknown is never zero.** Every number is a figure: a value the artifacts establish, or `unknown`
with the part they do show, as in `unknown (at least 5)`. The cases:

- A run log that does not show every launch (a step with no line, a torn line, a line of another
  run or with a malformed field, a log that is absent) leaves every launch count, every sum of
  seconds, every usage total and every "of N launches" denominator read from it `unknown`. A total
  over runs is `unknown` as soon as one of its parts is.
- A PR the run held earlier (one a replan superseded, one merged before the next issue) leaves the
  run's round counts `unknown`. A superseded PR's recorded round count enters the known part.
- A `review_history` that does not cover the rounds `review_round` counts, or a round an older
  controller marked as having kept no FIX record, leaves the needs-fix and FIX counts `unknown`.
- A launch that reported no cost leaves the cost total `unknown`. A complete run log with no
  launch at all is a known zero.
- A run whose state does not load has no outcome, so the counts of successes, of stops and of runs
  that ended, and the rate, are `unknown` too. Its `BLOCKED` stops are `unknown`, with the run
  log's applied unblocks as a part.
- A run id found in several directories is one run. State files that load and differ leave it
  without a final state, since nothing typed says which copy is the last, and run logs that differ
  leave its log incomplete. Copies that agree are read as one.
- A path that cannot be read, or a state file that names no run, may hold a run that is in no
  card. Every total over the runs is then a part, and the summary says its input is incomplete.

A breakdown follows its total: "agent launches by phase" and "still BLOCKED, by reason code" say
`none` only beside a known zero. Rounds and manual `BLOCKED` stops come from the state file, so a
damaged run log does not move them.

## 5. What this does not show

- **No model.** The baseline's agents are scripted, so its outcomes show the controller and the
  harness on known trajectories. A real-model baseline needs real runs on a disposable repository,
  which is a separately approved, paid act ([evaluation protocol](evaluation-protocol.md), section
  9) that #617 does not authorize. `report` over such runs' state directories would give their
  churn, blocks, latency and cost the same way.
- **Not correctness.** A scorecard success is a stop by design. Only an oracle, as in #318's
  harness, says whether the candidate was right.
- **One host, six runs.** The seconds are from one machine, and three toy tasks do not cover the
  controller's paths: no replan, no merge, no timeout and no correction launch occurs in them.
- **Launch-to-round attribution.** The artifacts cannot say which launch produced which round, so
  the scorecard does not claim it.
- **Only the directories given.** Whatever selected them is the reader's to account for, and a path
  that cannot be read is reported and is in no figure.
