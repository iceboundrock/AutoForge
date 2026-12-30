# Test scope: tests/

Applies to everything under `tests/`. The root `AGENTS.md` contract applies
here too; this file adds only what is specific to writing tests. The
coverage contract (which behaviours must be tested, and the scripted
end-to-end loop that must keep working) is `docs/agent-guides/testing.md`;
read it before adding tests for a listed area.

## What a test may never do

- Never call real Claude Code, OpenCode, or Pi, and never call GitHub write
  APIs. Agents are replaced by scripted providers (Pi by the fake `pi` of
  `tests/pi_fake.py`, Claude's stream by the fake `claude` of
  `tests/claude_fake.py`) and GitHub by an in-memory fake; the executor tests
  use real local Python subprocesses only. One exception is an opt-in
  probe, skipped unless its variable names an installed runtime
  (`AUTOFORGE_PI_E2E_BIN`, `AUTOFORGE_CLAUDE_SDK_PROBE_CLI`,
  `AUTOFORGE_CLAUDE_SDK_PROBE_PYTHON`, `AUTOFORGE_OPENCODE_SDK_PROBE_SERVER`). Such a probe uses a temporary home
  and synthetic credentials, and calls no model: the Claude probe answers
  from a loopback stand-in. The other is the live Pi smoke test
  (`tests/test_live_pi.py`, #135), whose one test (a REMOTE REVIEW, one
  model call) is the only one that makes a model call: marked `live`, deselected by default (`pyproject.toml` adds
  `-m 'not live'`), and skipped unless `AUTOFORGE_LIVE_PI=1`. It uses the
  credential the operator gave Pi (a DeepSeek API key, or the ChatGPT
  sign-in: `AUTOFORGE_LIVE_PI_AUTH` names the route), which it never
  reads, and writes nothing to GitHub. A new live test takes the marker
  and its own variable, and never runs in `make check` or CI.
- Never merge a real PR, push to a real remote, or touch a checkout outside
  `tmp_path`.
- Never weaken an assertion, a safety gate, or a verification step to make an
  implementation pass. A test that documents a deliberately unfixed edge case
  says so in its docstring, as `tests/test_replan.py` does.
- Never depend on running alone. `make test-parallel` runs the suite on
  pytest-xdist workers (#340): processes that share the host and its load,
  with every `tmp_path` under a `popen-gw<N>/` of its own. Each of these
  passed serially and failed there: a wall-clock budget for what is a
  cost (measure the process's CPU time, `time.process_time()`); a scan of
  `/proc` for a child that had not yet said it runs; a snapshot of a
  repository that `git commit`'s detached automatic maintenance could
  still write to (conftest's commits pass `NO_AUTO_MAINTENANCE`); an
  AF_UNIX path past `sun_path`'s 107 bytes, 103 on macOS (bind it with
  `conftest.bind_unix`).
- Never assume Linux. CI also runs the suite on macOS, Apple Silicon
  (`test-macos` in `.github/workflows/macos.yml`, #501), which has no `/proc`, no child subreaper, no
  `O_TMPFILE`, `O_PATH`, `memfd_create`, `pidfd_open`, `listxattr`,
  `sched_getaffinity`, `F_SETPIPE_SZ` or abstract sockets, no outer-sandbox
  backend, a temporary directory under the `/var` link (and `/tmp` a link
  too), a default limit of 256 descriptors, a `PATH_MAX` of 1024
  (conftest's `needs_long_paths`), APFS, which refuses a file name that is
  not UTF-8, BSD `find`, a `PENDIN` bit the kernel sets in a terminal's
  local modes, and a Python that is not an ELF executable. A test of behaviour only Linux has skips elsewhere
  with a reason that names what is missing (`_linux_only` in
  `tests/test_executor.py`; conftest's `needs_child_subreaper` for a
  test whose subject only a contained launch shows, while one about
  something else expects `NOTHING_LEFT` as its launch's leftovers, and
  `CHILD_SUBREAPER` says which this host is). A test of Linux's branch of
  code that reads `sys.platform`, with everything else it depends on faked,
  simulates Linux instead of skipping, so that macOS keeps the coverage
  (`linux_host` in `tests/test_sandbox_host.py`), and the other branch has
  a test of its own. A test of behaviour both have reads it in a way that
  works on both, as `_process_state` there reads a process's state through
  `ps` where there is no procfs, and `_processes_naming` in
  `tests/test_scheduler.py` lists the processes through `ps`: a missing
  `/proc` is never an answer. A stand-in for a system call answers as the
  host's call does, not as Linux's (conftest's `fsync_without_the_disk`
  hands the real `fsync` every descriptor it has no disk to skip for).

## Fixtures and fakes (`tests/conftest.py`)

- `ScriptedProvider` (`src/autoforge/providers.py`) handlers stand in for
  every agent call and do what the real agent would (commit, push a fix,
  answer with a result).
- `engine`, `fake_github`, `tmp_state_dir`, `repo` and `make_engine`
  build a controller against those fakes; `block(...)`
  builds a well-formed `CONTROL_RESULT` block. A `make_engine` engine never
  sleeps: a read-back waiting for GitHub to move a PR head after the
  controller's push (#403) records each pause in `eng.sleeps`, and
  `FakeGitHub.pr_heads_lag` keeps the PR heads where they are. The
  controller posts the review comment (#162): a reviewer returns
  `review_result(...)` (the full REMOTE `REVIEW` payload, prose included)
  and posts nothing, and
  `controller_review_comment(eng, round)` returns the one comment carrying
  that round's marker. `review_comment_body(...)` builds a comment someone
  else posted: an earlier round's evidence for a test that starts past
  `REVIEW`, or an unjournaled comment that blocks the round
  (`add_comment(..., author=, created_at=)` gives it GitHub's login and
  time). `FakeGitHub.pr_commits` holds the commits GitHub lists for a PR,
  which `status`'s report of such a comment reads (#416), and
  `pr_commits_error` makes that read raise. Reuse these rather than
  hand-rolling fakes.
- `REVIEW` and `FIX` fetch the bound HEAD (and `REVIEW` the merge base)
  before launching the agent. An engine without an origin records that
  fetch in the `offline_fetches` fixture and fetches nothing; with
  `origin=True` it fetches from the origin. Offline, a fetched head the
  store does not hold reads as a stand-in commit whose tree is
  `offline_tree(sha)`, so the REVIEW entry's `review_evidence` binding
  (#173) can name it; a test that runs `validation.commands` at REVIEW
  needs a real commit (`origin=True`).
- The controller publishes `FIX` itself (#163): the fixer commits on its
  worktree's detached `HEAD` and the controller creates the follow-up
  issues, appends the markers and pushes the commit. A test that reaches
  `FIX`'s publication builds its engine with `origin=True` and starts the
  PR at a real commit (`publish_pr_head`; a human's push to the PR branch
  is the same helper). `fixer(...)` is the fixer (one commit on the
  reviewed HEAD, or none with `commit=False`, then the result), answering
  with resolutions built by `fixed`, `new_follow_up`, `deferred_to` and
  `no_change`; `fix_commit` and `fix_payload` build a handler by hand.
- The controller pushes the implementation commit itself (#161), so a
  REMOTE test that reaches `ANALYZE_EXECUTE`'s publication builds its engine
  with `make_engine(..., origin=True)`: an `Origin` is a seeded bare
  repository under `tmp_path` that the controller's git transport fetches
  from and pushes to over `file://`, and that backs `FakeGitHub`'s branch
  heads, PR heads and ancestry reads. Its own git (`isolated_git`) reads
  none of the operator's git configuration or `GIT_*` variables and seeds
  and publishes over no transport (#386 R1-F1), so no URL rewrite can send
  a test's push anywhere else. `github_origin` and the live smoke test's
  own writes use the same git (#386 R2-F1), so a `GIT_DIR` of the
  operator's shell cannot make them write to another checkout, and no hook
  of the operator's runs. `implement` is the implementation
  agent (one commit on the worktree's detached `HEAD`, reported by
  `analyze_payload`), and `scripted(...)` answers successive calls of one
  agent. An autouse fixture fails any test whose engine would reach the
  network git remote.
- `gh` prints every title and body through its JSON sanitizer (#327).
  `FakeGitHub.gh_sanitizes = True` makes the fake's `gh` reads do the same
  (`gh_sanitized`, pinned to go-gh's own vectors in `tests/test_github.py`)
  while `get_pr_exact`, `get_issue_exact`, `get_comment_exact`,
  `get_pr_review_exact` and `get_review_comment_exact` return what the
  fake holds; `exact_read_error` makes every exact read raise. A
  real `GitHubClient` takes its HTTPS transport as `https=`; the autouse
  `_no_network_exact_read` fixture fails a test whose client would reach
  `api.github.com`, so give it `https=...` or use the fake.
- `FakeGitHub.issue_labels` maps an issue URL to the labels
  `get_issue_labels` returns (#624; none by default, so no path contract
  applies), `issue_labels_error` makes that read raise, and `label_reads`
  lists the reads. Every producer gate writes a `<PHASE>-slice-facts` step
  to the run log and puts the controller's verification section into the
  PR body it composes. A test about something else reads the launches with
  `launch_steps(eng)` and `launch_events(eng)`, and compares a body with
  `without_verification(body)` or `plain_writes(gh.effect_writes)`;
  `tests/test_change_brief.py` covers the section, the brief and the gate.
- `FakeGitHub` answers the native graph reads `UPDATE_EPIC` makes (#287):
  `get_issue_node`, `list_sub_issues` and `list_titled_sub_issues`, from
  `parents`, each issue's parent. An issue a test adds is a sub-issue of
  `EPIC` unless `add_issue(..., parent=...)` names another parent or
  `None`; the EPIC and an issue the controller creates have none.
  `graph_error` makes all three reads raise, `sub_issues_error` the two
  listings alone, and `hidden_sub_issues` counts sub-issues an issue's
  summary reports but its listing leaves out, as GitHub does for one the
  token may not read. A `null` selection is held to the listing, so a test
  that ends a run with `null` leaves no other open sub-issue of `EPIC`.
  The scheduler's tests serve the graph from their own fake `gh` instead
  (`tests/test_epic_graph.py`).
- The controller publishes `REPLAN_REEXECUTE` too (#164): the replan agent
  commits on the base its prompt names and the controller pushes it to the
  derived replacement branch and creates the replacement PR. In
  `tests/test_replan.py`, `_park_at_hard_threshold` builds the engine with
  `origin=True` and the source PR at a real commit (`eng.source`, built on
  `eng.merge_base`), and `_replan_agent(...)` is the reviewer that triggers
  the replan followed by that agent (`commit=False` for none, `during` for
  a write while it runs, `payload_over` to change its result).
  `_published_marker` and `_controller_body` give the marker and body the
  controller renders.
- `tests/claude_fake.py` holds a fake `claude` that prints a scripted
  stream-json transcript (and logs its argv, cwd and stdin; `$HEAD` in the
  transcript is replaced by the `HEAD` of its cwd, such as a commit made
  before the run), and can leave
  a helper holding its stdout after it exits, silent or writing lines on an
  interval, or close its stdout and run on (`close_stdout`); given `later`
  scripts, each launch after the first plays the next one
  (`launches(home)` counts them), and `api_failure` is a run claude 2.1.314
  ended on a model API error (#395), whose typed `assistant` message
  `api_error_message` gives alone, without the result that follows it; the real
  `ClaudeCodeProvider` launches it, so the stream path is tested end to end
  without a real agent. `fake_claude_bash_tool` there is a fake `claude`
  whose Bash tool runs one command the way 2.1.296 does: settings `env` by
  `--setting-sources`, its choice of shell, the shell snapshot of
  `~/.bashrc` or `~/.zshrc` (or a login shell without one),
  `CLAUDE_ENV_FILE` and `CLAUDE_CODE_SHELL_PREFIX`, with the real bash and
  zsh.
- `tests/claude_sdk_fake.py` holds a fake `claude_agent_sdk` (#151),
  installed into a throwaway virtual environment by `make_environment`, in
  which the real Claude SDK helper runs unchanged: a session's prompt is
  its script (messages, tool calls through the helper's `PreToolUse` hook
  and permission host, sleeps, a detached process, an exception, a flood),
  and what it was given and what its callbacks answered is logged in the
  working directory (`log`).
- `tests/scheduler_worker.py` is the worker process of the scheduler tests
  (#182): `python -P tests/scheduler_worker.py FIXTURES epic _worker ...`,
  the `worker_command` a test gives the scheduler, runs the production
  `run_worker` after doing in its own process what the autouse fixtures do
  in the test's, with a FakeGitHub seeded from `FIXTURES/<issue>.json` over
  the test's bare origin and a `ScriptedProvider` playing that fixture's
  steps (`implement`, `review`, `blocked`, `garbage`, `hold`; a step's
  `started` and `gate` files are the synchronization). In-process patches
  of a test never reach a worker: what a worker must see goes in its
  fixture or the configuration file. A fixture's `world` file keeps its
  FakeGitHub across worker processes (saved after every call, so a killed
  worker leaves what GitHub would hold), and its `gh_crash` kills the worker
  right after one GitHub call (#183).
- `tests/epic_cli.py` runs `autoforge.cli.main` in a process of its own for
  `tests/test_epic_recovery.py` (#183): the graph is the test's pickled
  `Graph`, the workers are `tests/scheduler_worker.py`, and each `crashes`
  entry SIGKILLs that process once, before or after a named call
  (`module:attribute`, or `spawn`), so a scheduler or `epic archive` dies at
  an exact ADR 0008 D14.5 window while its workers live on.
- `tests/pi_fake.py` holds the engine-level Pi harness: `PiFake` (a fake
  `pi` executable outside the repository that logs every start, argv, cwd,
  environment name and RPC record) and `ScriptedPi` (the real
  `PiProvider`, preceded by a `ScriptedProvider`-style handler that may
  return a `PiTurn` to script a failure); `make_pi_engine` / `route_to_pi`
  route profiles to it.
- Every launch gets no GitHub credential (#165). Autouse fixtures point
  the preflight's home (its `~/.netrc` and the `HOME` its login-shell probe
  runs with), OpenCode's data directory (where the organization check
  looks) and Claude Code's settings and global configuration (where its
  configuration check looks) at empty directories, so a test never reads
  the operator's, and take out any credential-looking name the shell holds
  under a provider's prefix (a test of a broader prefix calls
  `no_credential_looking_names`), so no warning (#286) reads it either. The
  probe runs the real `sh`, `bash` and `zsh`: a fake runner hands a request
  `is_shell_probe(req)` recognises to the real `execute`, as a fake runner
  does for nothing else, and a launch without a fake runner reuses the
  answer of an earlier one with the same home contents and environment
  (`_one_shell_probe_per_answer`); `tests/test_child_env.py` calls the
  probe itself. `pollute_operator_environment` fills the controller's
  environment with every credential route; `assert_isolated_launch(eng,
  req)` / `launch_environment` check what a launch would get,
  `env_probe_command` is a validation or pre-merge command that records its
  environment (`env_probe_records`), and `read_context_of(prompt)` returns
  the read-context directory a rendered prompt names. `tests/pi_fake.py`
  logs an `isolation` record for every Pi start. `tests/test_child_env.py`
  has PATH-injected fake `gh`, `ssh`, `curl`, `wget` and credential helper
  (`Probes`) that succeed only when a credential route reaches them, and
  runs the real `curl` and `wget`, where installed, against a loopback
  server that records the header they send (`--resolve` maps `github.com`
  to it for a netrc entry). `tests/test_providers.py` has a fake
  `opencode` that resolves its configuration, organizations cached in a
  2.0.26-shaped database included, as 2.0.26 does.
- `tests/operator_comment_fidelity.py` is no test: it is the tool a
  maintainer runs by hand, with their own `gh` login, to capture the
  byte-fidelity fixture of an operator comment (#243;
  `docs/development.md`). It renders payloads and reads a scratch issue,
  and never writes to GitHub. `tests/test_operator_comment_fidelity.py`
  replays the committed fixture (the maintainer's capture on scratch issue
  #264) offline and tests the tool against a fake runner; never write or
  edit the fixture by hand.
- `tests/parallel_bench.py` is no test either: the benchmark a maintainer
  runs by hand to time the suite serially and on pytest-xdist workers, and
  to reconcile every run, test by test, with the first serial one that
  passed (#340; `docs/development.md`, "The suite on several workers").
  `tests/test_parallel_bench.py` tests its parsing, reconciliation,
  statistics and resume on synthetic reports and stand-in runs, and runs a
  three-test suite serially and on two workers, and with worker options
  that override the configuration's.
- `tests/ci_durations.py` is no test either: the duration report of CI's
  `test` job (#344; `docs/development.md`, "Test durations in CI"), which
  summarizes the job's JUnit report, compares it with main's recent runs and
  keeps main's history, and which a maintainer runs by hand on downloaded
  artifacts. Standard library only. `tests/test_ci_durations.py` tests it
  on synthetic reports and one real pytest run; `tests/test_ci_workflow.py`
  pins the steps that keep it report only.
- `tests/fast_targets.py` is no test either: the tool behind
  `make test-fast` (#342, ADR 0010), which selects the test modules a
  change's paths map to, for feedback while working. Its `COVERAGE` needs
  an entry for every file under `src/autoforge/` and every helper module
  here, so a new module or helper gets one: the test modules that check it
  beyond those importing it, which the tool adds itself, or `FULL` when
  almost every test runs through it. A test module whose tests are all
  `live` needs a `LIVE_ONLY` entry naming its offline tests, so a change
  to it alone still runs something. `tests/test_fast_targets.py` fails
  without either. A FAST run is never evidence and never a gate.
- `tests/module_boundaries.py` is no test either: the rules and tables of
  the module boundaries (#575), which `tests/test_module_boundaries.py`
  runs on `src/autoforge` and on small packages planted under `tmp_path`
  (parsed, never imported), and whose `GUARDS` `tests/test_offline_guards.py`
  shares. `GUARDS` names what the two autouse offline fixtures replace
  (`_no_network_git_remote`, `_no_network_exact_read`) and the one function
  of each patched module that may read it. A new production path that
  builds a transport, or a third guarded name, needs its entry there and a
  tripwire in `tests/test_offline_guards.py`; a test that needs the real
  transport takes it from the owning module, against a local origin or a
  loopback server. `docs/agent-guides/architecture.md` ("What the tests
  hold") lists the rules and their limits.
- `tests/stop_corpus.py` is no test either: ADR 0011's read-only corpus
  protocol (#369), which a maintainer runs by hand
  (`uv run python -m tests.stop_corpus [--json] PATH...`) over the state
  directories of past runs: each run id counted once, whether its evidence
  is the current state, one moved aside or only its run log, classified by
  one state file; each launch, each operator action and each bookkeeping
  line (one the controller writes of itself, recording no invocation)
  counted once, in its own denominator, from the run log's typed fields;
  the limitations printed
  with every summary. `tests/test_stop_corpus.py` runs it on synthetic runs
  and proves it writes nothing and opens no FIFO or link.
- `tests/run_scorecard.py` is no test either: the first slice of the run
  scorecard (#617, Q13 on #184), which a maintainer runs by hand
  (`uv run python -m tests.run_scorecard [--json] STATE_DIR...`) over the
  state directories named, nothing searched for: a protocol-25 state only,
  read by the controller's loader, and its run log by the stop corpus's
  readers. It reports the controller outcome apart from the verified one,
  round churn by #617's 2026-11-30 definition, launches never attributed to
  a round, stops, duration and cost, and the producer gates' slice facts
  (#624: the shadow changed-lines measure and the path contract's outcome);
  what the artifacts cannot show is
  `unknown`, `incomplete`, `inconsistent`, `invalid` or `unsupported` with
  its reasons, never zero. `tests/test_run_scorecard.py` runs it on
  synthetic runs and proves it writes nothing.
- `tests/recovery_benchmark.py` is no test either: the offline half of
  #668's preregistration (`docs/recovery-benchmark-preregistration.md`),
  which a maintainer runs by hand
  (`uv run python -m tests.recovery_benchmark verify | describe CORPUS |
  score CORPUS TRIAL | input CORPUS CASE | digest CORPUS`). A corpus of
  saved stops and a trial's records hold tokens only (identifiers, SHA-256
  digests, instants, closed vocabularies), never prose, and the manifest,
  whose file names `verify` prints, is screened the same way. It catches
  honest mistakes and #668's negative cases, not a forged packet: a step of
  the procedure it does not check is the trial owner's to vouch for. It derives
  labels, splits, reader assignments and launch counts (from one record per
  launch), refuses a packet that contradicts itself or a launch of another
  treatment, input or lock than the locked one, keeps what it checked
  as a read-only copy, and reads a trial against the preregistered floor; a
  verdict authorizes nothing. Its `PROTOCOL` is the protocol: changing an entry changes the
  digest that the document, the manifest and every fixture pin, so all of
  them change in the same commit. `tests/test_recovery_benchmark.py` builds
  its historical-shaped packets in memory; the committed fixtures are
  synthetic, and the historical inventory registers no stop.
- `watched_fifo(path)` makes a FIFO and yields the list of times
  something opened it to read (a watchdog releases the reader, so a read
  that follows a planted link records itself instead of hanging the
  test); read it after the `with` block (#223).
- The state pins of LOCAL's removal (ADR 0009 D8, D12 S1b; #385) are
  written against the code before it. The `local_fields` fixture runs a
  state-file test twice: its callable gives the dict a test is about to
  write LOCAL's twelve fields (`LOCAL_STATE_FIELDS`) at their empty
  values, or none of them. Every refusal D8 keeps takes it.
  `state_tree(root)` snapshots a directory (each entry's kind, inode,
  modification time and bytes), so two equal snapshots mean nothing there
  was written, replaced or created and removed again.
  `unloadable_state(kind, saved)` makes a state file that loads into one of
  `UNLOADABLE_STATES`: an unknown mode, an unknown label, invalid JSON and,
  since LOCAL was removed (#387), a LOCAL state. Its unknown label is `'99'`,
  which #265 classifies as a newer protocol's: a test of what a refused
  label does differently (no `--force` advice, a standalone state that
  admits nothing) says so where it takes that kind.
  They kept passing unchanged after the removal, with only the expected
  protocol label moved to 13 (#388). Since #637 the label is 23, a
  baseline: the per-label rules D8 kept are one refusal of every older
  label, and the twelve fields are unknown fields under protocol 23.
- The shared coverage LOCAL's removal must not lose (ADR 0009 A.2.3, A.2.4,
  D12 S1a; #386) is REMOTE or mode-neutral tests. Each docstring carries
  `ADR 0009 A.2.3 <row> (#386)` (or A.2.4) and the node id of the LOCAL
  test it replaced. The LOCAL tests, their helpers and LOCAL's fixtures
  went with LOCAL's code (#387, #388).
- Recovery tests reload state from disk after each step; a crash-recovery
  test performs the external side effect first and only then interrupts,
  because that is the window the controller must survive.
- A test that ends the process, watches or races inside a step does it at a
  named point (`src/autoforge/crash_points.py`, #576), through conftest's
  `at_crash_point`, `die_at`, `power_loss_at` or `effect_moves`, never by
  replacing a private method of the engine: a replaced method says nothing
  once its caller moves. A window with no point yet gets a member of
  `CrashPoint`, announced where the step passes it, or is held at the state
  file as `tests/test_public_seam_recovery.py` does. A collaborator goes in
  by constructor argument (`git_remote`, `lifecycle_journal`,
  `candidate_source`; for a fixture, `ENGINE_COLLABORATORS`).
  `tests/test_engine_seams.py` pins the private patches that are left, which
  may only become fewer, and lists the `autoforge.engine` names tests
  replace: a new one needs its entry in `LOOKUPS` and a run that reaches it.
- `monkeypatch.undo()` also removes what the autouse fixtures installed (the
  offline guards, the sandbox probe), since they share the test's
  `monkeypatch`. Undo one patch by a `with monkeypatch.context()` or by
  setting the name back.
- `os.fsync` waits for no disk outside the modules of
  `REAL_FSYNC_MODULES`, the tests of the durable writes themselves (#341):
  the autouse `_fsync_without_the_disk` puts `fsync_without_the_disk` in
  its place, which refuses what `fsync(2)` refuses (`tests/test_safefs.py`
  pins each answer to the real call's) and flushes nothing. No test can
  tell a flushed file from one that was not, a crash-recovery test
  included: what a killed process wrote is there either way, and only a
  power loss would differ. A test of what a write survives belongs in one
  of those modules; a test that patches `os.fsync` patches over the
  stand-in. Child processes (git, a scheduler worker) flush as always.
- A passed test's `tmp_path` is deleted when the test ends, and one that
  failed or errored in setup, call or teardown keeps it
  (`tmp_path_retention_policy = "failed"` in `pyproject.toml`, decided by
  `tests/tmp_path_retention.py` once the teardown report is made). That
  module also numbers each `tmp_path` without listing the basetemp, and
  never hands out a name twice in a session (#341). A directory a test
  needs outside its `tmp_path` (outside the repository `git_repo(tmp_path)`
  makes, for instance) comes from `tmp_path_factory.mktemp(...)`, whose
  names are never reused in a session either, never from `tmp_path.parent`:
  a sibling named after `tmp_path.name` outlives its test, since only
  `tmp_path` itself is removed.

## Where a behaviour is tested

```text
transitions, routing, loop bounds     test_transitions.py, test_routing.py, test_loop_guard.py
engine verification, gate, recovery   test_engine.py, test_engine_locking.py, test_integration.py
replan policy and transaction         test_replan.py
GitHub client, pre-merge evidence     test_github.py, test_premerge.py
byte-exact export and its proof       test_materialize.py (the merge gate's: test_premerge.py,
                                      test_engine.py)
effect operations, git transport      test_effects.py, test_git_transport.py
state, filesystem boundary            test_state.py, test_state_root.py, test_safefs.py
the controller's git reader           test_git_workspace.py (hardened reads)
the shared coverage of LOCAL's        test_git_workspace.py (A), test_state_fuzz.py (B),
removal (ADR 0009 S1a, #386)          test_state_root.py (C), test_findings_fence.py (D),
                                      test_doctor_sandbox.py, test_sandbox_routing.py,
                                      test_sandbox_policy.py (E, F), test_live_pi_support.py (G),
                                      test_validation_evidence.py, test_engine.py (H),
                                      test_runlog.py, test_engine.py (the recovery matrix's
                                      journal cases)
the state pins of LOCAL's removal     test_state.py, test_replan.py (the refusals D8 keeps, with and
(ADR 0009 S1b, #385)                  without LOCAL's fields), test_cli.py (a state that does not
                                      load: every command, run --force), test_scheduler_state.py,
                                      test_epic_commands.py (the scheduler's passes)
LOCAL's ways in, closed (ADR 0009     test_cli.py (autoforge local, --help, a local: key,
S2, #387)                             a LOCAL state under every label and in the lock's
                                      directory, no read of <git dir>/autoforge/state),
                                      test_config.py (the key),
                                      test_state.py (the loader),
                                      test_ownership.py, test_epic_commands.py (the scheduler,
                                      the epic commands' refusal of the key)
protocol 13: LOCAL's state fields     test_state.py (each of the twelve is an unknown field
and evidence kinds removed (ADR 0009  under protocol 23, empty or holding a value, and no
S3, #388)                             save writes one; the drop step went with #637),
                                      test_cli.py (status --json carries none of them),
                                      test_evidence.py, test_certificate.py,
                                      test_review_certificate.py (LOCAL kinds refused as
                                      unknown), test_local_removal.py (structural: no LOCAL
                                      topology, launch class, mode or deleted module),
                                      test_packaging.py (no local_*.md packaged)
LOCAL's removal closed and measured   test_removal_attestation.py (ADR 0009 Appendix C.6
(ADR 0009 S4, #389) and audited       names a test for every A.2.4 invariant, Appendix D a
(EPIC #383)                           verdict for each of the EPIC's twelve exit criteria
                                      and a test for each it calls met, and every test
                                      either names exists; the legacy guide stays gone,
                                      ADR 0001 stays marked superseded, the changelog keeps
                                      the removal's clean-up), test_packaging.py (the
                                      dist check's LOCAL files and the installed
                                      command's refusals of LOCAL's ways in)
scheduler namespaces (#178)           test_run_namespace.py (RunKey, layout, binding, lookup,
                                      listing, archive, engine binding); the standalone
                                      state-dir refusal: test_cli.py
lock domains (#180)                   test_lock_domains.py (L0 sharing and adoption, L2, L1,
                                      the order, the filesystem refusal, descriptor hygiene;
                                      real processes), test_shared_git.py (ADR 0008 D12.5,
                                      real git); ownership guards: test_ownership.py,
                                      test_cli.py, test_engine.py (next_issue_url)
scheduler claims, scheduler.json and  test_scheduler_state.py (strict files, the closing rule,
restart reconciliation (#181)         compare-and-write, classification, every crash window
                                      with real L0/L2 holders, finalization, archive);
                                      issue_settlement: test_transitions.py; the open-claim
                                      guard: test_ownership.py, test_cli.py
EPIC dependency graph (#179)          test_epic_graph.py (snapshots, refusals, cycles, verdicts,
                                      order, digests, the re-read, no write; a fake `gh` serving
                                      graphs to the real client, and tests/fixtures/github_graph);
                                      the typed reads: test_github.py; API URLs: test_validation.py
parallel EPIC scheduler and its       test_scheduler.py (bounded admission in ready order, slow,
workers (#182)                        BLOCKED, failing and READY_FOR_MERGE workers, drain, Ctrl-C,
                                      the grace, SIGHUP, exits with a live worker, the graph race,
                                      spawn failures, resume, a run lock a status probe held at
                                      startup or at a close_unready reconciled and retried at the
                                      next snapshot, once per issue, isolation, no write /
                                      effect / provider name; real worker subprocesses through
                                      tests/scheduler_worker.py), test_worker.py (in process:
                                      startup refusals, the step boundary, signals, the recorded
                                      configuration, provider and #158 gate parity),
                                      test_executor_supervised.py, test_scheduler_stop.py; the
                                      engine's hooks: test_engine_locking.py; scheduler keys:
                                      test_config.py
`epic` commands and end-to-end        test_epic_commands.py (run, resume, status categories and
recovery (#183)                       JSON keys, stop, archive, dry run, --force, exit codes, GitHub
                                      changes between ticks, standalone guards, no merge;
                                      the scheduler in process), test_epic_recovery.py (every
                                      D14.5 crash window by SIGKILL of a real scheduler, worker or
                                      archive; tests/epic_cli.py); doctor --epic: test_doctor.py
an existing run's EPIC rebound         test_epic_rebind.py (pure: request, phases, EPIC-tied
(rebind-epic, #435)                   state, the counted merge, the reads, the old EPIC's
                                      comments, the journal and repeats; CLI: dry run, apply,
                                      conflicting repeats, each persistence boundary, the lock
                                      and its probe, scheduler namespaces, another clone's
                                      state and namespace; engine: real BLOCKED and UPDATE_EPIC
                                      runs; a resumed run's UPDATE_EPIC); status's parent
                                      warning: test_cli.py
REMOTE run's recorded configuration   test_config_fingerprint.py (CLI: test_cli.py; load and
                                      protocol: test_state.py)
sandbox pin and config placement      test_sandbox_pin.py (strength, the record, the engine's
(#280)                                refusal, opt-in log, strengthen and upgrade; CLI:
                                      test_cli.py; load and protocol: test_state.py);
                                      the placement rule (the providers' writable
                                      directories included): test_sandbox_policy.py, doctor:
                                      test_doctor.py, worker: test_worker.py, real backend:
                                      test_sandbox_routing.py; the `..` spellings CLI and
                                      doctor share: conftest.dotdot_config_paths
candidate validation evidence         test_evidence.py (pure), test_validation_evidence.py
                                      (engine; load and protocol: test_state.py)
candidate validation gates (#173)     test_validation_gates.py (producers, REVIEW entry,
                                      override, provider parity; REPLAN rejection:
                                      test_replan.py)
review certificates (#174)            test_certificate.py (pure: issuance, applicability,
                                      wording), test_review_certificate.py (engine: the
                                      READY_FOR_MERGE write, the #162 journal,
                                      drift, unblock, status, provider parity); hand-built
                                      clean reviews hold one through conftest.certify_review
merge gate certificate check (#175)   test_merge_certificate.py (each requirement, set and
                                      policy drift, the invalidation matrix, MERGE crash
                                      windows, legacy states, the resume banner, provider
                                      parity); the existing merge gate: test_engine.py
merge.delete_branch, gh's working     test_merge_branch.py (the remote-only deletion, each
directory (#283)                      refusal, no deletion before a verified merge, read-back,
                                      the crash windows, no git in the checkout through MERGE
                                      with a `gh` that runs git: conftest.local_git_gh); every
                                      `gh` in an empty directory, the scoped ref read and
                                      DELETE: test_github.py; the INITIALIZING origin read:
                                      test_engine.py
a round's inline review and thread    test_inline_review.py (the anchor's shape, the diff's lines,
resolutions (#651)                    the plan, the thread rule, K14 after K4, advisory failures,
                                      the lost-reply window, a tampered plan, K15 next round;
                                      a read-back refused after the write, a stale round,
                                      an edited first comment, bodies `gh` prints otherwise,
                                      the plan's notes reported after an interruption;
                                      FakeGitHub's reviews, threads and compare patches)
CONTROL_RESULT, prompts, providers    test_result_parser.py, test_prompts.py, test_providers.py
Pi RPC reducer and adapter (fake pi)  test_pi_rpc.py
live Pi smoke test (#135)             test_live_pi.py (opt-in: -m live, AUTOFORGE_LIVE_PI=1; a
                                      REMOTE flow, its checks in tests/live_pi.py),
                                      test_live_pi_support.py (offline: deselection, the
                                      credential scan, the checks, the flow rehearsed on the
                                      fake pi)
Claude stream-json reducer            test_claude_stream.py (adapter on the fake: test_providers.py)
Claude SDK transport (#151): the      test_claude_sdk.py (the real helper on the fake SDK of
envelope, helper and adapter          claude_sdk_fake.py); test_claude_sdk_probe.py (opt-in
                                      gate probes of an installed pinned pair)
SDK policy (#149): options, tools,    test_sdk_policy.py (opt-in probes of an installed Claude
roots, credentials, environment,      Code CLI or OpenCode runtime against sentinel
interaction data, the adapters        configuration, each with a control run)
SDK profiles (#150): the helper       test_sdk_profiles.py (the probe run on a synthetic helper
manifest, the argv and dry-run plan,  environment with a live .pth hook, whose SDK fails on
switching, the example, doctor rows   import; a copied environment whose base has a live
                                      ._pth file; synthetic ELF files and loader cache for
                                      the libpython ._pth; a forwarded PYTHONEXECUTABLE or
                                      __PYVENV_LAUNCHER__ naming a live ._pth file; long
                                      malformed versions); the doctor rows, and the OpenCode
                                      runtime stand-in that writes when started:
                                      test_doctor.py; the wheel: test_packaging.py
live progress, its redaction          test_progress.py
loop detector (unit and end to end)   test_loop_detect.py (adapters: test_providers.py,
                                      test_pi_rpc.py, test_claude_stream.py)
executor, lock, redaction, run logs   test_executor.py, test_executor_duplex.py, test_lock.py,
                                      test_redaction.py, test_runlog.py
outer sandbox: compiler, wiring on a  test_sandbox.py (real bwrap, skipped with the probe's
fake bwrap, the typed probe; the real reason where the host cannot enforce:
backend; routing; every provider's    test_sandbox_bwrap.py, test_sandbox_routing.py,
boundary alike; the gate and modes;   test_sandbox_parity.py; `make test-sandbox` fails
doctor's rows; the backend seam and  instead), test_engine_sandbox.py,
the engine's sequence of it (#268);   test_sandbox_gate.py, test_doctor_sandbox.py,
the candidate source, the launch's    test_sandbox_host.py (the host measurement),
git input and the artifact import     test_sandbox_backend.py, test_sandbox_lifecycle.py,
(#269)                                test_candidate_artifact.py, test_candidate_source.py,
                                      test_git_input.py
config, CLI, doctor, CI drift guards  test_config.py, test_cli.py, test_doctor.py, test_ci_workflow.py, test_gitignore.py
every workflow's actions pinned to a  test_workflow_pins.py (a tag, branch, short SHA, Docker
commit with its release (#288)        image, local action or missing release fails, a tag in
                                      place of any real pin included; YAML locates each `uses`
                                      key and its line must hold what YAML reads; a `run: |`
                                      script's `uses:` line is none; one commit per action
                                      repository; `run` steps alone pass)
CI duration report and its regression test_ci_durations.py (counts, the window, the verdicts, the
policy (#344)                         history, nothing of a failure written, exit 0),
                                      test_ci_workflow.py (report only: after pytest, never
                                      deciding the job; the paths, key and retention)
fast feedback targets and what keeps  test_fast_targets.py (the mapping, the selection, never a
them from evidence (#342, ADR 0010)   gate, the default suite's options); test_evidence.py,
                                      test_certificate.py, test_validation_gates.py (a narrower
                                      run or an agent's claim is no FULL evidence)
the test suite's performance EPIC     test_suite_performance_audit.py (the exit audit,
audited (EPIC #338)                   docs/test-suite-performance-audit.md, takes the EPIC's six
                                      exit criteria and seven invariants once each, each with a
                                      verdict and a test for each met or held, and every test it
                                      names exists; its section 1 is what suite_comparison.py
                                      computes from the runs' records in
                                      fixtures/suite_performance_audit/; workers stay opt-in and
                                      every gate serial, whatever PYTEST_WORKERS make inherits;
                                      the published regression policy is the report's)
module boundaries and dependency      test_module_boundaries.py (one import binding per name;
directions (#575), the offline        no process module, launch interface or unreviewed
guards                                import outside the executor, the scheduler's one
                                      permitted binding; the dependency directions, the
                                      engine's and the CLI's importers, no module-level
                                      cycle, the listed function-local imports; provider
                                      flags and names; the ControllerEngine ratchet; guarded
                                      transports read only in the pinned functions; each on
                                      the package and on planted violations with a permitted
                                      neighbour), test_offline_guards.py (the installed
                                      guards at run time: git and the exact read refused, a
                                      local origin and an injected transport kept, each
                                      tripwire shown to trip without the guard, no pinned
                                      lookup run at import)
the engine's test seams (#576)        test_engine_seams.py (every crash point reached with what
                                      it promises on disk, a death at each completion finished
                                      by the next process, a recording double of every patched
                                      engine name called from each listed function, the pinned
                                      private patches)
persisted records' field checks       test_record_fields.py
(#576)
the architecture audit (#574)         test_architecture_audit.py (every test
                                      docs/architecture-audit.md names exists, so its map of
                                      invariants and crash windows to tests cannot cite a test
                                      the suite lost; each finding numbered in order, labelled
                                      Confirmed or Hypothesis, with a severity; Appendix A's
                                      coupling script runs and its totals match its rows, a
                                      decoupled tree's zeros included)
tmp_path retention (#396)             test_tmp_path_retention.py (a synthetic suite in a pytest
                                      process of its own, wired as conftest.py wires this one)
packaging, built artifacts (#256)     test_packaging.py (metadata, license, version, declared package
                                      data, resource reads, classifiers; the artifact checks on
                                      synthetic files, the REMOTE dry-run check, the release
                                      tag check, the digests handed on and the hashed build
                                      constraints), tests/dist_check.py (no test: what
                                      `make dist-check`, CI's `dist` job and the release build
                                      run); the PyPI workflow (#295): test_publish_workflow.py
launch environment, no credential     test_child_env.py (engine and doctor: test_engine.py,
                                      test_integration.py, test_validation_evidence.py,
                                      test_doctor.py); per-class allow-lists and credential-
                                      looking entries (#286): test_config.py, test_cli.py,
                                      test_engine_sandbox.py and the modules above
agent read context                    test_read_context.py (collection: test_engine.py,
                                      test_integration.py)
typed stop classification (#369,      test_stop_classification.py (every table total, every error
ADR 0011)                             class mapped, routes from the outcome alone, a loaded state
                                      and #126's pause, the scheduler's settlement, no deciding
                                      importer and nothing persisted; the fixtures: real stops with
                                      their outcome, code, source and routes), test_cli.py (the
                                      stop lines), test_stop_corpus.py (the corpus tool)
path contracts, the shadow change     test_change_brief.py (the diff's count: lockfiles, generated
size and the controller's account     files, moves and binary files apart; each contract and the
of a change (#624)                    plugin names that are also test names; the stop before any
                                      validation; the brief's labels; the section's forms, bound
                                      and claim comparison; adoption refused over Markdown that
                                      hides it; K12 rendering it again), test_replan.py (a
                                      replacement held to the contract), test_run_scorecard.py
the run scorecard's first slice       test_run_scorecard.py (protocol 23 only, an older one
(#617)                                unsupported; outcomes apart; round churn and the run's
                                      total; launches, stops, duration and cost; a missing,
                                      torn, linked or foreign run log; a corrupt state; no
                                      write, the same output twice)
recovery and escalation (#370,        test_stop_classification.py (ADR 0012's stop matrix takes
ADR 0012)                             every outcome that needs recovery, its gate A table every
                                      reason family and code, and every test it names exists;
                                      D13's permission chain in its four stages, its negative
                                      cases granting nothing, only a saved BLOCKED or FAILED
                                      as its stop, every reserved launch counted, a saved
                                      reason never an excerpt, its launch requirements amended
                                      in ADR 0005 §12, nothing of it implemented yet but the
                                      bundle and its export, no protocol claimed and the links
                                      resolving), test_evidence_bundle.py (#662),
                                      test_stop_export.py (#663: the offline Markdown export and
                                      the file it writes), and
                                      test_sandbox_policy.py (ADR 0005 §12's advisor column
                                      takes every row of D5.1's table, one env credential, and
                                      an environment of exact names that no prefix and no
                                      execution allow-list widens)
container sandbox backend (#267,      test_container_backend_record.py (the invariant map takes
ADR 0013)                             every decision of ADRs 0002, 0004, 0005, 0006 and 0008
                                      once, each amended one carries a dated #267 amendment and
                                      no other does, ADR 0013's list of its amendments names
                                      what the map marks amended, no protocol number is
                                      claimed, the links resolve, every ADR has an index row)
the recovery action package and       test_recovery_package.py (the scenario table on real stops
status --live (#374)                  read back by a fresh CLI engine: K10, K9 approve and
                                      decline, PR #314's false conflict beside an authentic one,
                                      two marked PRs, #291, a timeout, the review-round cap,
                                      LOCAL, FAILED; the live preview equal to unblock
                                      --dry-run's in every BLOCKED scenario; no write, no lock,
                                      no launch; drift, a failed read redacted, a refused
                                      configuration; exact ids and payloads; stable JSON keys;
                                      a namespace's and an unknown view; the module's imports
                                      and guide anchors; the diagnosis of a saved code from a
                                      cached status, a code for every engine sink; the K10
                                      sequence run as displayed, posting and binding; a FIX
                                      candidate no record names; a credential across each
                                      cut; a verified PR description edited since; the whole
                                      human status naming only the package's commands, in
                                      every scenario and with the saved reason, PR #470 R4-F1)
the recovery MVP evaluation (#375)    test_recovery_evaluation.py (the matrix of
                                      docs/recovery-mvp-evaluation.md: each case a real stop
                                      read in both arms, the package's displayed steps run as
                                      typed with each exit status checked, a step without a
                                      command performed as its text reads, its gold resolution
                                      and the next step performed and read back, a saved plan
                                      held against the journal, GitHub and the origin; no
                                      status writes, sends or launches, and no displayed step
                                      ADR 0012 denies or that closes a PR the gold keeps; the
                                      summary counted from the matrix, the strata covered,
                                      every test the record names exists; the measures held
                                      against a closed PR, an omitted or failed next step, a
                                      lost or doubled effect, a moved PR head, PR #511 R1; a
                                      fork's marked PR and two unjournaled round comments
                                      followed through the next step, another run's comment
                                      never deleted, PR #511 R2)
the paired recovery benchmark's       test_recovery_benchmark.py (the synthetic pairs scored to
preregistration (#668)                numbers worked by hand; the manifest's pins, the document's
                                      protocol table and digests; one bounded reader, no write;
                                      tokens only, the manifest's file names too, any wrong
                                      type a refusal; duplicates across
                                      splits, leaked resolutions, invented labels, mutable
                                      evidence and mixed denominators refused; one order of
                                      events, one role per identity, every candidate accounted
                                      for; labels locked before a trial; nothing checked can
                                      change before it is scored; launches, duplicates and cost
                                      derived from launch records, a retry a duplicate; every
                                      launch of the locked treatment, input and lock; an advice
                                      without a check record never graded, a package with none;
                                      a loss another stop offsets listed by stop and cause; time
                                      measured on deferrals too; repeats compared only
                                      after coding, by the trial's two graders, who coded
                                      both displays of a complete pair, each in the order of
                                      the displays' digests; safety on every
                                      response, an advice answering for its package and one
                                      display having one reading; missing records read against
                                      the advice; unknown cost unknown; a repeat of the package
                                      no gain; the computed reader assignment; each gate and
                                      verdict)
troubleshooting guide (#260)          test_troubleshooting_guide.py (every scenario row names
                                      a test that exists; the guide's links and the links
                                      into it resolve)
review corpus and benchmark (#356)    test_review_corpus.py (closed schema v1, reviewer-input
                                      allow-list projection, O(N) SHA/cutoff leakage checks,
                                      batched read-only git verification across pr_branch /
                                      squash / merge_pr, cross-case identity invariants,
                                      independent adjudication + 2-adjudicator critical
                                      rules, Option 3A recall bounds, cluster bootstrap,
                                      work limits, seed verification, doc SHA-256 pins)
```

Add a new test next to the behaviour's existing file; create a new file only
for a new subsystem. Run `make test` (or `uv run pytest tests/<file>`) and
`make lint`; `make test-fast` runs the modules your changed paths map to,
for feedback while working, and replaces neither. `make check` runs the
same commands as CI (including the lockfile check) on one local
interpreter, and `make check-matrix` runs `pytest` on every CI Python. `test_ci_workflow.py` keeps the Makefile and
`.github/workflows/ci.yml` matching in both directions, and pins the
`sandbox` job to `make test-sandbox-measured` and the `dist` job to
`make dist-check` on every CI Python. `make test-sandbox` runs the
real-backend sandbox modules on a host that must be able to enforce;
`make test-sandbox-measured`, which CI runs, first measures the host
(`tests/sandbox_host.py`) and requires them exactly where it can. The autouse `sandbox_probe` fixture stands in for the outer
sandbox's capability probe everywhere else ("supported", no launch); a test
of the gate calls `sandbox_probe.unsupported(...)`.
