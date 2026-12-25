# Architectural boundaries

Read this before adding or moving responsibilities between the engine, a
provider adapter, the executor, the GitHub client, or the prompt system.
That includes any change that would make one of them know something
belonging to another: a CLI flag in the engine, workflow state in the
executor, a raw `gh --json` dictionary crossing into business logic, or a
long prompt as a Python string literal.

---

## Architectural boundaries

Keep these responsibilities separate.

### Controller / engine

Responsible for:

- state machine execution
- legal transitions
- phase orchestration
- execution profile selection
- retry policy
- timeout policy
- lock acquisition
- persistent state
- crash recovery
- idempotency
- result validation
- GitHub state verification
- safety gates

The engine must not contain Claude Code or OpenCode CLI-specific flag logic.

`step()` is the core primitive; `run()`/`resume` just loop it until a stop
phase (`READY_FOR_MERGE`, `DONE`, `BLOCKED`, `FAILED`). With the merge gate
open (`safety.allow_merge: true` **and** `--allow-merge`) `READY_FOR_MERGE`
is no longer a stop phase: the loop continues through the controller-side
verification, `MERGE` and `UPDATE_EPIC`. A caller may add stop phases
(`extra_stop_phases`) and a `should_continue` predicate the loop asks
before every step, the first one included; both are a scheduler worker's
(#182, below), and the defaults are the loop above. Which module owns which
concern is listed in the module map in `src/autoforge/AGENTS.md`.

### Provider adapters

Provider-specific code translates an abstract agent request into a real CLI invocation.

Examples:

```text
AgentProvider
  -> ClaudeCodeProvider
  -> OpenCodeProvider
  -> PiProvider          (EPIC #127, ADR 0003: config, argv and doctor checks
                          in #129; execution over RPC in #131; the resource,
                          tool and credential policy in #132, docs/pi-policy.md)
  -> ClaudeSdkProvider   (ADR 0007: policy, validation and declaration in
                          #149, docs/sdk-policy.md; the helper, its envelope
                          in claude_sdk.py and the launch in #151)
  -> OpenCodeSdkProvider (ADR 0007: policy, validation and declaration in
                          #149, docs/sdk-policy.md; launch planned, #152)
```

Provider adapters own:

- CLI argv construction
- model identifier mapping
- reasoning / effort mapping
- non-interactive execution details
- provider-specific compatibility handling
- the names of the environment variables its CLI reads
  (`AgentProvider.environment_names`, added to the engine's allow-list so a
  provider's key is never handed to another provider's CLI)
- what its CLI needs from the host inside the outer sandbox, as data
  (`AgentProvider.sandbox_requirements`, ADR 0005 D13.1; see
  [Launch routing](#launch-routing-adr-0005-168))

Every invocation is an argv list: there is no `os.system` / `shell=True`
anywhere, so shell metacharacters in issue text cannot be interpreted. The
adapter decides how the prompt reaches its CLI, and it never goes through a
shell:

- **One argv element** (Claude Code). The adapter's `build_command_for`
  puts it after `--`.
- **Raw bytes on stdin, then EOF** (OpenCode 2, #186, whose argv corrupts a
  message). The adapter's `stdin_payload` returns the bytes and the
  executor writes them (`ExecutionRequest.stdin_data`). The executor
  counts what the child left unread (`ExecutionResult.stdin_unread`), and
  the base `AgentProvider.execute` turns an exit 0 with any of the prompt
  unread into a `provider_failure`.
- **One record of a stdio protocol** (Pi over RPC, ADR 0003). The prompt is
  a JSON `prompt` record that the adapter writes through the duplex child
  handle (`executor_duplex.py`). Pi's protocol, not the executor, reports
  whether it was taken.

The two stdin paths keep the prompt out of argv, and so out of `ps`.

The provider layer is `providers.py` plus the protocol modules an adapter
owns. Pi's wire protocol (JSON encoding and decoding, request ids, the event
reducer, outcome classification) lives in `pi_rpc.py`, a pure reducer that
`PiProvider` drives over the duplex child handle (`executor_duplex.py`). It knows Pi's
command and event names, but no CLI flags and no processes. Claude Code's
`stream-json` output is reduced the same way by `claude_stream.py`, which
`ClaudeCodeProvider` drives over the same handle with stdin on `/dev/null`
(#192): the last `result` record's text becomes `stdout` (the CLI ends
every turn with one, and runs another turn when a background task or a
scheduled wakeup fires; while a background agent runs it holds the results
back and sends them after the last turn, in turn order, so the n-th result
belongs to the n-th turn's `system/init`), and an error result in any turn, a result
outside a turn, a malformed line or a turn without its result becomes
`provider_failure`. The CLI's exit, not EOF, ends its wait for lines: the
adapter looks at the CLI after every read, a line included, so a leftover
holding its stdout, silent or still writing, gets ADR 0002's exit grace and
kill, never the deadline, and the lines it wrote meanwhile are validated
like the rest. No CLI flag and no provider wire-protocol name appears
outside the provider layer.

Live progress crosses the boundary in one provider-neutral shape. The engine
puts a sink in `AgentRequest.progress`; the adapter maps its own records to
`ProgressEvent`s (`progress.py`: a closed `kind`, a tool name, one
allow-listed detail, a token estimate), already cleaned, redacted and
bounded, and the engine's `ProgressReporter` renders them as lines for the
step's `progress.log` and, when the CLI sets `progress_output`, stderr. The
engine and the CLI never see a provider record, and a sink that raises is
dropped for the rest of the invocation: progress never changes an outcome.
A provider whose output says nothing structured (OpenCode) reports only
`activity`, from the executor's `on_output` hook, which is told a chunk
arrived on which stream and never sees its bytes.

Loop detection (#194) lives in the provider layer too. `loop_detect.py` is
pure and provider-neutral: a `LoopMonitor` is fed monotonic times with tool
names and opaque digests, output bytes and provider retries, reads no
clock, and keeps no tool input, result, output line or digest. The protocol
reducers feed it each completed tool call as a fingerprint (tool name,
digest of the full input, digest of the full result), plus their retries
and turns (`claude_stream.py` through the `LoopObserver` protocol,
`pi_rpc.py` directly). The base `AgentProvider.execute` feeds it the output
bytes from the executor's `on_chunk` hook, for the repeated-lines signal.
Warnings go out as `ProgressEvent(loop_suspected)`, which the reporter
prints and never counts as the agent's activity. In `kill` mode a verdict
makes the adapter stop the child (`ExecutionRequest.stop` or
`DuplexChild.stop()`, ADR 0002 §4d). It then reports the outcome as a
timeout, `timed_out` with `timeout_limit` `loop`, plus the
`AgentExecutionResult.loop` report. The engine therefore handles a loop kill
on its timeout path, adds the report's description to the error and writes
the report to `execution.json`. In every mode the adapter merges the
monitor's calibration figures into `provider_summary`. The executor never
learns why it was stopped.

A provider can report that a run failed inside its protocol even though the
process exited 0. It does so through a provider-neutral optional
`AgentExecutionResult.provider_failure` (ADR 0003 §2.6), which the engine
treats like a non-zero exit: `ExecutionError`, state unchanged, stdout and
stderr recorded. The engine checks `timed_out` first, then
`provider_failure`, then the exit code, then the parser. A failure does not
always end the process: a Claude stream fails the run in one turn while a
background task keeps the CLI alive for another, which no later turn can
redeem. The Claude adapter therefore stops a CLI still running a short
grace after its stream failed (`CLAUDE_FAILED_EXIT_GRACE_SECONDS`,
`DuplexChild.stop()`, #394) and reports that failure, not a timeout, with
`stopped_on_failure`, which the engine records as `ended_by:
provider_failure`. A flat, bounded,
redacted `provider_summary` (scalars only) goes to `execution.json`. The engine names no provider in that
check. The adapter returns the text the parser reads as `stdout`, which for
Pi is the final assistant message, never raw protocol records.

A success does not always end the process either: a Claude turn's `result`
comes at once, and a background task still pending keeps the CLI alive and
silent for a turn that may never come (#439). Once every turn has its result,
no tool call is open and the last text holds a block
(`result_parser.holds_control_result`), the adapter stops a CLI still running
a short grace later (`CLAUDE_REPLIED_EXIT_GRACE_SECONDS`) and reports the run
as completed on that reply: `stopped_on_reply`, which the engine records as
`ended_by: reply`. It asks only whether the agent wrote a result; the engine
validates that result as it does any other, so a refused one is corrected.
`exit_code` stays the real -1, and `AgentExecutionResult.failed_exit`, which
the engine's check reads, does not count it. A turn that opens within the
grace is waited for, and a limit falling due within it does not outrank the
reply ([ADR 0002 §4d](../adr/0002-executor-nothing-outlives-the-invocation.md)).
Neither takes the reply past lines already received: the stop waits until the
queue has been read (`DuplexChild.stop(once_read=True)`), a limit reads what it
left whatever the stream held before it (`DuplexChild.unread_at_deadline()`),
and a reply among them decides as one already read does, while a later turn, a
failure or an overflow among them decides instead. The queue is sealed as the
group is signalled, so what the CLI writes while it dies counts for nothing.

An adapter may also report a failed run as a known transient failure of its
provider (`transient_failure`, a short fixed reason). It is a fact,
recognised from the CLI's own output by the one layer that knows that
output, and it never replaces the exit status or `provider_failure`: the
launch is logged and reported as the failed exit it was. Whether to relaunch
is the engine's policy, keyed on that field alone (no provider name, no
error text): at most `MAX_TRANSIENT_RETRIES` (2) relaunches
per step, counted apart from the CONTROL_RESULT corrections, each after the
checkout check and the phase-entry reconciliation, and none while a process
the failed launch started may still be running. Today there are two
classifications. OpenCode's: an exit 1 of an `openai/*` model whose
run-level errors, read from the error lines OpenCode itself prints rather
than from text anywhere in its trace, are all on the adapter's list, each
compared as a whole message: `WebSocket closed with code 1000` (#164),
`WebSocket closed with code 1008` and OpenAI's generic
`server_error: An error occurred while processing your request. ...`
(#226). Claude Code's (#395): a `stream-json` run whose failure is a turn
that ended on a model API error, the error `result` carrying
`terminal_reason: api_error` and an `api_error_status` of 408 or 5xx, read
from those typed fields and never from the message text. Each adapter's
docstring (for Claude, `claude_stream.py`'s) says why each case is listed
and what its check cannot see.

#### SDK providers and interactions (partly implemented, ADR 0007)

#149's policy is implemented: `sdk_policy.py` and the two adapters'
static surface (names, option keys, validation, the launch allow-list and
the sandbox declaration). #134's interaction contract and broker are
implemented (`interaction.py`, below). #151 implements `claude-sdk`'s
launch: the helper program `sdk_helpers/claude_helper.py`, its envelope and
session reducer in `claude_sdk.py`, and `ClaudeSdkProvider.execute`, which
stages the helper, drives it over the duplex handle and maps each ask
through the broker. `opencode-sdk`'s launch (#152) is planned; every
`opencode-sdk` launch is still refused before it starts. There is no pause
and no continuation (#126): ADR 0016 §7.3 does not pursue them, and #632
removed their scaffolding.
ADR 0007 decides how an SDK provider fits these boundaries:

- **The policy is data in the provider layer.** `sdk_policy.py` decides
  what a launch may load, which tools it gets and which may ask, its
  configuration and session roots, its credential and the variables it
  inherits ([SDK policy](../sdk-policy.md)). It is pure: no process, file,
  network or SDK import. A helper receives the policy as flat fields in its
  `start` record and passes nothing else, and an adapter never forwards
  `extra_args` or a free-text option.

- **No SDK in the controller.** An SDK runs only inside a helper process
  (a Python helper around `ClaudeSDKClient`, or a Node bridge over
  `@opencode-ai/sdk`). The helper is launched like any agent, through the
  duplex handle, the allow-listed environment, containment and the outer
  sandbox, under the idle timeout and the ceiling.
- **The helper owns its runtime.** The CLI or `opencode serve` the helper
  starts is its child, in its process group, under one containment owner.
- **The engine makes the provider's state directories, provider-neutrally.**
  An adapter names them (`AgentProvider.state_directories`, relative to
  the issue's sandbox directory); the engine creates them before every
  launch, in every mode, passes the sandbox directory as
  `AgentRequest.state_dir`, and under an enforced mode projects each one
  writable as an engine carve-out (`LaunchFacts.provider_state`). The
  engine knows nothing of what they hold.
- **Pinned pairs.** SDK and runtime versions are pinned exactly, and a
  mismatch is a provider failure.
- **Interactions go through a provider-neutral contract and broker** in
  `interaction.py` (#134, implemented). The engine creates one
  `InteractionBroker` per launch of a profile whose provider has
  interaction settings, and hands it to the adapter as
  `AgentRequest.interaction`, like `progress`. The adapter mints each
  provider ask through it (`question()` or `permission()`, bounded and
  redacted on construction, with the decisions its `Capabilities` can
  carry as `offers`) and calls `handle()`, which returns `Deliver` or
  `Fail`. It reports the outcome as `AgentExecutionResult.interaction`
  (completed, failed or interrupted). The broker owns the policy, the per-wait and aggregate limits,
  the degradation of a live wait and the capability check; the adapter
  never sees the policy, and the engine never sees an SDK type. Who
  decides is the engine's `interaction_resolver`: the terminal resolver
  of `cli.py` for `run`, `step` and `resume`, and
  `Unattended` (no one to ask) for a library caller or a scheduler's
  worker. The resolver runs inside the launch, so under the repository
  lock the command holds (D7.2). A failed interaction ends the step with
  `InteractionRequiredError` and the phase unchanged; it is never
  corrected or relaunched as transient (D7.6), and nothing is persisted.
  An ask no one answers fails: there is no pause to degrade to, and
  `interaction_policy: pause` is an unknown value (ADR 0016 §7.3, #632).
  An adapter declares a capability only once its gate passed on
  its pinned pair (D5.3): `claude-sdk` declares live questions, live
  permissions and interrupt (ADR 0007 §3's amendment of #151); every other
  adapter declares none, so its asks fail whatever the policy. A CLI
  adapter gets no broker: its CLI
  refuses an ask itself and tells the agent to go on. When the CLI's output
  shows that such a refusal is all that failed the run (an OpenCode exit 1
  with no error of its own), the adapter reports `failed` itself, with the
  request named in `provider_failure`, and the engine handles it as D7.6's
  failure. Any other refusal its output shows is only added to the text of
  a failure and counted in `provider_summary` (#258,
  [usage](../usage.md#an-agent-asked-for-permission-or-input)).
- **A capability exists only after its gate passes.** The gate is an
  isolated runtime probe, per ADR 0007 §3.

### Executor

The process executor owns:

- subprocess lifecycle
- timeout
- stdout/stderr capture
- exit status
- process termination
- timestamps
- environment selection: a request carrying `env_allowlist` starts the
  child from only the named variables (exact names or `PREFIX*`) of the
  controller's environment, never from a copy of all of it
- an optional output observer (`on_output`), told which stream a chunk
  arrived on and never its bytes, called by one stream at a time, and
  unhooked for both streams the first time it raises

It should remain independent of workflow semantics. Which names are
allowed is policy: the engine reads it per class of launch (#286), from
`ExecutionConfig.agent_environment_names` for every agent launch and
`command_environment_names` for every `validation.commands` entry and
`merge.verification_commands` entry, both over `execution.env_allowlist` and
`env_allowlist_extra`, with what would pass a class's entry to the other class
refused (`environment_overlap`); the controller's own `git` / `gh` plumbing
inherits the full environment.
A request's `env` mapping is layered over the selected variables; the
executor sets it without interpreting it. What goes into it is
`child_env.py` (#165), provider-neutral and called by the engine for all
three kinds of launch: the names no allow-list may carry (refused at
config load and in an adapter's `environment_names`), the per-launch
variables that leave a child no GitHub or git credential (an empty `gh`
configuration, a placeholder token, an identity-only global git
configuration, git command-scope resets, empty curl and wget
configuration), and the preflight that refuses a launch a repository
setting would still hand a credential. Provider adapters pass
`AgentRequest.env` through to the executor (Pi's auth preflight included)
and keep only what keeps their own CLI's integrations off: flags (Claude
Code's `--safe-mode`, `--strict-mcp-config` and `--setting-sources=user`,
Pi's #132 policy) or, where a flag does not reach, the variables of
`AgentProvider.integration_isolation` set over the controller's
(OpenCode's empty configuration directory, Claude Code's
`CLAUDE_ENV_FILE` cleaner and shell), which
`AgentProvider.complete_isolation` finishes once the sandbox has rewritten
the launch's environment (Claude Code's file gets the `PATH` the CLI starts
with, for a login shell, #347); an integration neither reaches is
refused by `AgentProvider.integration_preflight`, which the engine calls
with the credential preflight (OpenCode's connected organization, Claude
Code settings whose `env` would undo the launch's isolation); `doctor`
calls the same module and hook.
The engine also owns *where* an agent runs: a per-issue
`git worktree` it creates under `<git common dir>/autoforge/worktrees/<n>`
(or `execution.worktree_dir`) at the first launch and never deletes, and it
reads HEAD and branch of its own checkout before and after each invocation,
including before every relaunch within a step (a correction or a transient
retry), entering `BLOCKED` on a change before anything is relaunched.

Nothing an agent starts outlives its invocation
([ADR 0002](../adr/0002-executor-nothing-outlives-the-invocation.md)). The
child is started in a new session (`start_new_session`), so it leads a
process group of its own that the executor can reach and kill. An
invocation is complete when the child has exited, both pipes reached EOF
*and* no process is left in the child's process group. The child's exit is
bounded by the request's limits; past one the whole group is killed and the
result is a timeout. An agent launch has two (ADR 0002 §4c, #193): an idle
timeout (`ExecutionRequest.idle_timeout_seconds`), counted from the spawn
and then from the last chunk either reader saw, and a wall-clock ceiling
(`timeout_seconds`, `MAX_DEADLINE_SECONDS` when the profile sets none).
Whichever is due first fires, a tie goes to the ceiling, and
`ExecutionResult.timeout_limit` (`idle` or `max_runtime`) and
`last_activity_at` say which and when the child last wrote before the kill
(what it writes while it is killed is still drained but is not activity,
#343; the duplex handle queues stdout records for its caller rather than
capturing them, so only its stderr capture keeps them).
A command that is not an agent has no idle timeout, only `timeout_seconds`
(`execution.command_timeout_seconds`). Which limits a profile gets, and that
a provider whose output is no progress signal (Claude in text mode,
`reports_activity`) runs under its ceiling alone, is configuration
(`AutoForgeConfig.agent_limits`), not executor policy. The caller may also
end the invocation early (ADR 0002 §4d, #194): it sets
`ExecutionRequest.stop` (or calls `DuplexChild.stop()`), and the group is
killed through the same path; the result says `stopped`, never why.
`ExecutionRequest.on_chunk` hands the caller every chunk read, after it is
captured. The reasons to stop, a loop (`loop_detect.py`, below), a
Claude stream that has already failed the run (#394) and one a reply has
already decided (#439), are the provider layer's. Once the child has
exited on its own, the other two conditions
are given a short exit grace (`_EXIT_GRACE_SECONDS`): a child that left
nothing behind clears them at once, a helper it is shutting down as it
exits clears them within the grace, and a descendant still there past it
(a server holding the inherited pipes, or one with its stdio redirected
that only a group liveness check can see) is killed with the rest of the
group. The child's own exit status and output are then returned, so a valid
`CONTROL_RESULT` is not lost to a leftover and the phase does not cost the
whole timeout, and `ExecutionResult.descendants_killed` records the kill.
The two flags are exclusive: `timed_out` means the child itself overran,
`descendants_killed` that it exited and its leftovers were removed.

A request with `contain_orphans` (every agent launch and every
repository-defined command; not the controller's own `git`/`gh` plumbing)
also catches what left the group (ADR 0002 §4b). On Linux the controller is
a child subreaper for the invocation, so a detached process whose parent
died is re-parented to it. Such orphans get the same grace and kill, and
are reported as `orphans_killed` / `orphan_survived_kill`. Without a
subreaper the result says `orphans_unchecked`. One contained invocation
runs per controller process. Orphans that die while the child runs are
reaped as they die by a reaper thread. Otherwise their zombies would count
against the session's process limit until no fork succeeds.

`execute()` itself stays one-shot: what the child gets on stdin is fixed
before the spawn, and nothing the child writes back changes it. By
default (`ExecutionRequest.stdin_data` is `None`) its stdin is
`/dev/null`, so a CLI that waits for interactive input cannot hang. With
`stdin_data`, stdin is a pipe that a feeder thread fills with those bytes
and then closes, so the child reads the payload and then EOF (the
OpenCode prompt, above). The feeder writes non-blocking and the teardown
wakes and joins it, so a child that never reads its stdin still ends at
the deadline. It keeps the pipe's read end until the invocation is over,
so `ExecutionResult.stdin_unread` counts what the child left unread, not
only what was never written.

A child the controller must keep writing to while it runs, in step with
what it reads back (an RPC transport such as Pi's, ADR 0003 §2.7), uses
the duplex child handle in `src/autoforge/executor_duplex.py` instead:
`with start_duplex(DuplexRequest(...)) as child:` then
`send_line`, `read_line`, `exited`, `close_stdin` and `finish`. It reuses the
executor's spawn, environment selection, pipe draining and group kill, and
it is held to the same contract:

- in record mode, stdout is split on LF (0x0A) only, one trailing CR stripped
  per record; U+2028/U+2029, NUL and every other byte are record content.
  Records are bytes and decoding them is the caller's. A record over
  `max_record_bytes` is reported as `Oversize` and dropped through its LF;
  the `Oversize` carries the record's first `OVERSIZE_HEAD_BYTES` bytes
  (never more than the bound), so a caller can tell what was dropped while
  the handle stays protocol-free (Pi tolerates an oversize `agent_end` or
  `turn_end` by it, #144). An unterminated fragment at EOF is reported as
  `Fragment`, never as a record;
- in record and capture modes, both pipes are drained continuously whether
  or not the caller reads.
  Records wait in a queue bounded by `max_pending_records` and
  `max_pending_bytes`, and exceeding it is `Overflow`, which ends the
  invocation (a child still running is killed at `finish()`). stderr goes
  to the same head/tail capture as `execute()` and is never a record;
- `StdoutMode.PULL` is for a caller that must bound how much it reads
  before examining a reply. No caller in the package uses it since #637
  removed its only one, Memory's local Git reader (#541). `read_stdout`
  returns at most the requested bytes, without framing or read-ahead.
  Only stderr is drained in the background. Unread stdout can block the
  child until the teardown, which hands stdout to a drain that discards
  what is left and waits for its EOF as for the other pipes. A writer that
  left the group and still holds stdout is therefore reported
  (`descendants_killed`, then `capture_abandoned` or an orphan kill), never
  taken for a clean exit. The mode accepts a runtime deadline,
  not an idle timeout, because writes to unread stdout cannot be observed;
- `send_line` writes one whole record under one lock with non-blocking
  writes and a selector, so a child that stops reading stdin cannot hold
  the controller past the deadline. A child that closed its stdin raises
  `ChildStdinClosedError`;
- the same two limits (`DuplexRequest.idle_timeout_seconds` and
  `max_runtime_seconds`) bound every `send_line`, `read_line` and `finish`;
  only a chunk read from the child is activity, never a record sent to it.
  `limit_due()` is when the one due first falls due and `deadline_limit`
  names it; `deadline()` is that plus `wind_down_seconds` (0 unless a
  caller winds the child down in order: Pi asks for its abort window, so
  its `abort` goes out as the limit falls due, never before it, and the
  kill follows the window later); `pin_deadline()` fixes both so later
  output no longer moves them, which every Pi `abort` and the finish after
  it use to stay inside a fixed budget. Past
  the deadline the group is killed exactly as on `execute()`'s timeout, and
  the result is `timed_out` with `exit_code = -1` and `timeout_limit`. As in `execute()`, whose last
  look at the child is at the deadline, the child is looked at first: a
  `read_line` or `finish()` that meets the deadline after the child has
  exited is not a timeout, and settles the group with the exit grace and the
  kill, the child's status kept (`read_line` then returns the rest of
  stdout). A limit that is not
  finite, not positive or above `MAX_DEADLINE_SECONDS` (a week, within what
  every wait primitive can take) is refused with `ExecutionError` before
  anything is spawned;
- EOF is not the child's exit: a descendant holding stdout keeps EOF away
  for as long as it lives, and one that keeps writing keeps every read busy.
  `exited()` reports the child's own exit without waiting, so a caller that
  reads records until EOF checks it after every read, a record included,
  and calls `finish()` once the child has exited (the exit grace, then the
  kill, the child's status kept). After a `finish()` that did not time
  out, `read_line` returns the records still queued and then the end item,
  never waiting and never reporting the deadline;
- the `with` tears down on every exit, an exception or `KeyboardInterrupt`
  included: stdin is closed (an orderly-shutdown request), the child gets a
  bounded wait to exit (the deadline from `finish()`, at most the exit grace
  on an exception), then the exit grace and empty-group check, then the
  group kill (SIGTERM first, then SIGKILL). `DuplexResult` reports
  `descendants_killed`, `group_survived_kill` and `capture_abandoned`
  exactly as `ExecutionResult` does for the same leftovers, and the
  invocation takes at most the deadline (one idle timeout after the child's
  last output, or the ceiling, plus any wind-down) plus the exit grace plus
  two kill graces.

The handle knows no JSON, no provider and no workflow. A server child that
takes no input (#126) uses it with `stdin_pipe=False` and
`stdout_mode=StdoutMode.CAPTURE`.

The kill is complete only when no process is left in the group, not merely
when the child is reaped and its pipes closed: a descendant that closed its
inherited stdio and ignores SIGTERM is caught by that check and escalated
to SIGKILL. Every wait in the kill is bounded by the kill grace period, and
nothing is waited for past the SIGKILL grace: not a writer the group kill
cannot reach (a descendant that also called `setsid`), and not a member that
survives SIGKILL itself (uninterruptible in the kernel), the direct child
included. The capture is then abandoned and an unreaped child is left to the
`subprocess` module, so `execute()` returns within its deadline (one idle
timeout after the child's last output, or the wall-clock limit, whichever is
due first) plus the exit grace plus two kill grace periods whatever the
child left behind. What the
kill could not remove is reported rather than presented as a clean kill:
`group_survived_kill` (a member was still in the group after the SIGKILL
grace) and `capture_abandoned` (a pipe never reached EOF, so a writer
outside the group still holds it). `ExecutionResult.leftovers` renders the
three facts as one sentence; the engine records all three in
`execution.json` / `events.jsonl` for every invocation and appends the
sentence to a timeout's or a failed exit's error, so the operator looks for
the leftover process instead of a slow agent. None of them changes how the
child's own result is read: they are facts for the log, not workflow
semantics.

Capture is bounded and lossless in encoding terms: each stream is read as
bytes and decoded as UTF-8 with replacement (a stray byte in agent output is
data, never an exception), and each stream keeps at most
`ExecutionRequest.max_output_bytes` (default `DEFAULT_MAX_OUTPUT_BYTES`, well
above any legitimate transcript): the first half, an omission marker and the
last half. The bound is on what the reader retains, trimmed to the byte, so
it holds for any positive value, a bound smaller than one pipe read
included, and it is a bound on memory, not only on payload length: the tail
is a ring buffer, so a stream delivered one byte per read costs the bound
plus a constant, never a per-chunk object. Within the bound the head/tail
split is invisible (the stream is decoded whole, so a multi-byte character
that straddles it is intact); past the bound a character cut by the bound
decodes to replacement characters beside the marker, which is what was
captured. `ExecutionResult` reports `stdout_truncated` / `stderr_truncated`
and exposes `stdout_tail`, the part of stdout captured contiguously up to
EOF, which is the only part a CONTROL_RESULT parser may search. A caller that
parses a command's output as a whole (`gh --json`, `git` plumbing) treats a
truncated result as a failure, the way it treats a timeout; the executor's
`raise_if_failed()` and `ok` do the same. How the engine handles a truncated
agent stdout is in
[control-result-protocol.md](control-result-protocol.md).

#### The outer sandbox (ADR 0005, #167)

Both `ExecutionRequest` and `DuplexRequest` take an optional `sandbox`: a
`LaunchDescription` (`src/autoforge/sandbox.py`) that says what one launch
can reach. A request without one takes exactly the path it took before.
The description is typed, immutable and backend-neutral, and it knows no
workflow, provider or GitHub: a projection is a host path, an access mode
(read-only or writable) and the path it appears at; then come the masks,
the overlays, the private home and temp, the environment overrides for the
path-valued names (`HOME`, `XDG_*`, `TMPDIR`), the network position and
the `/proc`, `/dev` and `/sys` policy.

The policy compiler (`compile_launch`, same module) is the only way to
build one from facts. Its input, a `SandboxRequest`, is plain data: the
controller's facts (the operator's home, its environment for the
forbidden locations, the denied roots, the engine's projections, masks and
overlays) and the declared requirements (`Origin.DECLARED` projections, the
operator configuration roots, keyring logins). It applies ADR 0005's rules
before anything is spawned:

- D4.2 C1–C7: resolved sources; a controller-owned source that is or passes
  through a link is refused; directories and regular files only; denied
  roots masked or refused; carve-outs are the engine's; overlaps refused,
  except a declared read-only path already visible, which is dropped and
  recorded in `covered`; relocations only into the private home;
- D4.3: the forbidden sources (the home and its ancestors, the gh and git
  configuration and credentials, `~/.ssh`, `~/.gnupg`, keyrings, the
  password store, `/run`, `$XDG_RUNTIME_DIR`);
- D7.2: keyring logins, and writable declarations on an operator
  configuration root.

A refusal is `SandboxPolicyError`, naming the path and the rule, never a
file's contents. The compiler is pure except for `realpath`, `lstat` and
`readlink` of the paths it is given and of the fixed system paths. Which
paths a launch class gets is the engine's (#168), not the compiler's.

The Linux backend is `src/autoforge/sandbox_bwrap.py`, the only module
that knows a `bwrap` flag (a test pins it). `prepare()` turns a description
and a command into a `BwrapLaunch`, and the executor spawns that in the
command's place, through the backend seam (below): the same
`start_new_session`, pipes, limits, containment, group kill and exit
grace. Every launch gets:

- user, mount, PID and IPC namespaces; `--unshare-net` only when the
  description asks for an isolated network;
- a new procfs and a minimal `/dev`;
- an empty tmpfs root with exactly the description's mounts, with masks
  made read-only after their carve-outs;
- `--clearenv` and exactly the computed environment, passed with every
  option through a memory file (`--args`), so no value is on a command
  line;
- `--die-with-parent`;
- in the launch's own process, never in the controller: a new session
  keyring and a Landlock domain that scopes abstract Unix sockets.

Whether the command ran is read from `--json-status-fd`. A `bwrap` that
exited by itself without an `exit-code` record is a setup failure, raised
as `SandboxLaunchRefusedError` (an `ExecutionError`, on the
failure-to-spawn path) with nothing attributed to the command. A `bwrap`
ended by a signal the executor did not send is the command's abnormal
end.

Launches are refused, never run unsandboxed:

- on a platform that is not Linux;
- without `bwrap` on `PATH`;
- on a kernel without Landlock ABI 6;
- on an architecture whose keyring call is unknown.

`probe()` is the minimal launch that proves a host can enforce; its
operator-facing use is #169's.

What changes for a sandboxed launch (ADR 0002 §4e):

- When the command exits or `bwrap` is killed, the kernel kills
  everything left in the namespace at once. Inner processes get no grace,
  and they are never counted.
- `ExecutionResult.sandbox` / `DuplexResult.sandbox` (`SandboxFacts`)
  records the outcome, and the run log writes it to `execution.json` and
  `events.jsonl` (`ExecutionRecord.sandbox`):
  - whether the sandbox was enforced;
  - the backend and its version;
  - the teardown ("removed by namespace teardown, uncounted");
  - the network position;
  - the tmpfs bounds;
  - the unset variable names;
  - a setup failure's bounded, redacted reason.
- The thread that spawns a sandboxed launch must outlive it, because
  `--die-with-parent` fires when that *thread* exits. That thread calls
  `execute()` and waits, or calls `start_duplex()` and holds the handle
  until `finish()`.

The executor still owns no policy: it does not decide whether a launch is
sandboxed, which paths it gets, or what happens when the host cannot
enforce. That is the engine's routing (#168, below) and the configured
mode (`disabled` and `required` are #168's; `preferred` and the pre-launch
capability gate #169's, below). The facts are for the log, and the
controller never reads them (D16.1).

#### The backend seam (ADR 0013 D13, #268)

A bwrap launch is one process whose death ends the sandbox; a container
is not. So the seam between the controller and a backend is a lifecycle,
in two modules, and nothing but the first imports `sandbox_bwrap.py` (a
test pins it):

- **`sandbox_backend.py`** (executor layer) is the interface a backend
  implements, `SandboxBackend`: at a command's entry the read-only
  `runtime_check()`, a remove-only `reconcile()` and the `probe()`; for one
  launch `plan()`, `seed()`, `objects()` and `make()` (the create step),
  `stage()` and `start()`, the run step's `prepare()`, `exporter()` and
  `export()`, and `remove()`, which answers `REMOVED` only for an object
  verified gone and `UNCERTAIN` otherwise. The steps hand each other
  explicit data of one launch: the plan's compiled launch and the
  launch's `LaunchInputs` (its owner, worktree and read context) go to
  `seed()`, `objects()` and `make()`, and the `LaunchHandle` of what the
  create and stage steps made goes to `prepare()`, which runs the command
  in exactly that launch container. The run step keeps the existing
  prepare seam: executor requests are not wrapped. The compiled launch
  carries a `LaunchBinding` (the backend that planned it and the handle)
  to the executor, and `sandbox_backend.prepare()` asks that backend for
  a `PreparedLaunch` (the protocol `BwrapLaunch` satisfies). Only a launch
  no plan step bound (one built by hand) is dispatched by its type, to
  bwrap alone; a type no backend registered, or a binding that names no
  backend, is refused rather than run unsandboxed. `BwrapBackend` puts
  bwrap behind it: plan is `compile_launch`, run `sandbox_bwrap.prepare`,
  probe `sandbox_bwrap.probe`, and every other step does nothing, so no
  byte of a bwrap launch changes. It is the only backend, and
  `default_backend()` returns it. No other backend is planned: ADR 0013's
  rollout (#271, #273) will not happen (the retirement note below).
- **`sandbox_lifecycle.py`** (engine layer) is the order, and the only
  caller of the steps. `enter()` runs the runtime check, then
  reconciliation, then the probe (D16). `LaunchLifecycle.launch()` runs
  the provider's launch, whose `SandboxPlan` the engine bound to the
  lifecycle: the plan step compiles first, pure, so a policy refusal makes
  nothing; then `establish()` runs seed, create and stage for what it
  compiled and returns the handle (a later process of the same launch,
  Pi's after its auth check, is planned too and runs in the environment
  already made); then the run; then the release, on every path, `Ctrl-C`
  included. `export()` follows for a change-producing launch, and, once
  the caller saved verify's outcome (`saved()`), the final clean-up.
  Before the create it checks D13's rules (the stager container offline
  and without the projection, the launch container with it, every mount
  an object of the launch), writes one journal entry per object in one
  write, then makes them in D13's order; every removal is journaled first
  and closed only once verified, and a change-producing launch keeps its
  volume until `saved()`. Every removal, reconciliation's included, takes
  each container before any object it mounts (`REMOVAL_ORDER`): a runtime
  refuses to remove a volume a container still references, even a
  stopped one. A volume whose container was not verified gone is not
  removed at all and is uncertain; a bind source (the projection, the
  staging root) is removed regardless, so the credential leaves the host.
  A removal that cannot be verified keeps its
  entry open and is `SandboxCleanupUncertainError` where it happened: in
  place of the launch's result after the release (nothing is exported
  then: the launch container may still write the volume), in place of the
  artifact after the export (nothing verifies what an exporter may still
  write), and after the final clean-up. An exception already ending the
  launch propagates instead, with a note naming the objects. The journal
  is a protocol, `LifecycleJournal`; until #272 stores one, the engine's
  is `NO_JOURNAL`, which refuses every write, so a backend that makes an
  object is refused before it makes one. The verify step is a protocol
  too, `CandidateSource` (`verify()`, then `save()`); the engine's is
  #269's `ArtifactCandidateSource` (below). At the end of the seed step,
  for a backend that seeds (not bwrap, whose `NO_SEED` binds nothing),
  `establish()` completes the launch's git input with the seed manifest's
  digest, which must be the one the seed step names, and hands it to the
  engine to save (`on_seed`), before any journal entry; the seed is then
  handed on only while its manifest still has that digest, checked before
  the create step and again before the stage step, so a seed swapped
  after the input was bound never reaches a container.

**The candidate source and the launch's git input (ADR 0013 D4, D5;
#269)**, in three modules:

- **`git_input.py`** (plain data, executor layer): `LaunchGitInput`, one
  launch's bound revision, typed and immutable: the phase, the launch's
  identity (run key, issue, launch id), the repository and its object
  format, the expected seed commit, its lower boundary (the bound merge
  base for `REVIEW` and `FIX`, the base otherwise, none for an export
  command), the carried commit and, once the seed is built, the seed
  manifest's digest (`with_seed_manifest()`, once). Its `entry` is what
  every relaunch of one phase entry shares (run, issue, phase, seed,
  lower, and the engine's `entry_label`: the review or fix round within
  the execution lifecycle, the lifecycle being the execution attempt and
  the PR number, so a replacement PR's rounds restarting at one are
  entries of their own; or the replan transaction; so that two entries
  binding the same revision never share a carried commit); its
  `identity()` is ADR 0013 D19's persisted "seed's identity".
  `LaunchInputs.git_input` carries it to the seed step, which builds the
  seed from it and chooses no revision of its own.
- **`candidate_artifact.py`** (git, no workflow): what an exported
  artifact is (exactly `manifest.json` and `candidate.pack`, regular
  files, opened without following a link), the export bound
  (`EXPORT_DEADLINE_SECONDS`, `MAX_ARTIFACT_PACK_BYTES`,
  `MAX_ARTIFACT_OBJECTS`), and `import_artifact()`, the strict import of
  ADR 0005 D6.5 generalized to a pack someone else wrote: the manifest
  size-checked, parsed strictly and compared field by field with the git
  input; the pack's size and header checked against the bound and the
  manifest before a byte is copied; the pack copied in bounded chunks into
  a controller-owned quarantine, hashed as it is copied, and indexed there
  with `index-pack --strict` against the shared store; then, with the
  quarantine as an alternate, the claimed `HEAD` a commit descending from
  the seed, every commit of the pack between the seed and that `HEAD`,
  every object of the pack reachable from it above the seed, and the
  closure: every object the `HEAD` reaches above the seed and the carried
  commit, commits and their parents included, in the pack (the strict
  index resolves a link in the shared store, which holds objects no launch
  was given; an artifact naming one without carrying it is refused); then the
  objects the store lacks published by `index-pack --stdin --strict`,
  streamed from the quarantined file (`ExecutionRequest.stdin_path`),
  under L1, the only write; then the candidate re-hashed from the store
  alone (ADR 0004 D7.5). Re-running it on the same artifact gives the same
  candidate or the same refusal, whatever point an earlier run reached.
  `bound_revision_problem()` checks, before any journal entry, that the
  shared store can seed the input.
- **`candidate_source.py`** (engine layer): `bound_git_input()`, the
  per-phase rule; `CandidateReceipts`, the run's receipts
  (`candidates/<entry>.json` beside `state.json`, never part of it): each
  launch's seed identity, saved by the seed step, and its verify outcome,
  a failed export's refusal included, saved before the volume is removed;
  the carried commit is the candidate of the entry's latest launch whose
  artifact was accepted, so a later refusal takes nothing away.
  `ArtifactCandidateSource` is the verify step: it takes the export
  step's outcome (`Exported`), whose `origin` is the export directory the
  lifecycle journaled for the launch, and reads an artifact only from the
  launch's own export directory: the one the engine chose
  (`LaunchInputs.export_dir`, `export_location()`:
  `<git common dir>/autoforge/sandbox/<key>/export/<launch id>-<token>`,
  ADR 0005 D8.4 as amended, a fresh random token per launch), which the
  lifecycle's export step requires the exporter's export directory to be,
  opened from the common dir one component at a time. An artifact from any
  other path or launch is refused before it is read, whatever its
  manifest says. `WorktreeHead` and `ImportedArtifact` are the two
  candidate reads.

The engine reaches its backend only through `engine.launch_backend()`.
The engine's gate runs `enter()` (`_sandbox_entry`), and every enforced
agent launch runs through `LaunchLifecycle` (`_through_lifecycle`): the
provider gets `SandboxPlan(facts, backend, lifecycle)`, so its plan is
compiled by that backend (`sandbox_policy.describe_launch(...,
backend=...)`) and its environment made by that lifecycle; then the
release, and for a change-producing launch the export, the verify step's
outcome, its save and only then the final clean-up (`_verify_export`).
An export that failed is the verify step's refusal (ADR 0013 D17). A
launch the engine handed an export directory (`LaunchLifecycle.exports`:
every change-producing launch of a backend that seeds) is never skipped:
a backend that makes it no exporter is a failed export, refused and saved
before the final clean-up, and one that exported nothing at all (its
environment was never made) is `NOT_EXPORTED`'s refusal, saved the same
way (PR #474 R3-F1). For a
backend that seeds, `_through_lifecycle` first binds the launch's git
input (`_launch_git_input`) from what the phase's entry already bound
(`_bound_revision`: the round's HEAD and merge base for `REVIEW`, bound
by the entry's first launch and kept for every later launch of the
entry, a correction, a transient relaunch and a launch `resume` makes
after an earlier one was saved (`_review_binding_kept`: the PR is not
read again for them, and a HEAD, base or merge base that moved meanwhile
makes the round stale at the post-review read; an `unblock` binds again;
bwrap and `disabled` bind before each launch, unchanged), the
reviewed HEAD and its merge base for `FIX`, the entry's fetched base for
`ANALYZE_EXECUTE` and `REPLAN_REEXECUTE`, the default branch head the
`UPDATE_EPIC` entry binds at its first seeded launch and records in its
entry observation's `refs` and `base_sha`, so a relaunch after `resume`
reuses it), plus the carried commit (`_carried_commit`: the entry's latest
accepted import from the receipts; for an `ANALYZE_EXECUTE` entry that
found earlier work on the issue's branch, that branch head, verified and
fetched by the entry, until a launch imported a commit above it; a branch
head that does not descend from the base refuses the launch), and refuses
the launch before anything of it exists when the shared store cannot seed
it. Nothing reads GitHub again for it. A launch that ends by an
`ExecutionError` once its command ran (a provider's failure, a stop it
reports as one) is exported, verified and saved before that error
propagates when its release verified every removal (`_export_after`);
`Ctrl-C`, another exception, a refusal before the run and an uncertain
release export nothing, and the volume stays for reconciliation. The
write phases' `{{WORKTREE_STATE}}` follows the backend: for one that
seeds, `worktree_state_container.md` (the workspace is private and seeded;
uncommitted work is discarded between launches), and the host worktree is
not read; for bwrap and `disabled`, #187's note, unchanged. The
engine reads every candidate through one abstraction
(`_candidate_read`), whose source is chosen from the launch's backend
contract before the launch runs (`_launch_seeded`), never from whether a
verify outcome exists: after a launch of a backend that seeds,
`ImportedArtifact`, the commit its verify step imported and no other, or
no candidate at all when no verify step judged one (`NOT_EXPORTED`); the
worktree is neither imported nor read, since that launch's agent never
wrote it. Otherwise `WorktreeHead`, bwrap's and `disabled`'s worktree
`HEAD` after the strict import, unchanged. A refusal is the candidate
read's refusal (`_import_problem`), never a candidate. bwrap seeds and exports nothing,
so for it no git input is bound, nothing is saved, and its candidate is
the worktree's `HEAD`, imported and read after the launch as before. Repository-defined commands are compiled by the same
backend (`_command_sandbox`) but not sequenced yet: under bwrap they need
nothing, and a backend that needs an environment refuses one no lifecycle
made; none exists since ADR 0013's retirement (below), so validation in a
container is not planned. `SandboxFacts` is qualified by backend (D16):
`identity` reads its kind and, for a container, the runtime's product,
version and rootlessness, the image id, the staging method and the watch
fact, and `describe()` says which backend enforced a launch, never a
bare "sandboxed". A field bwrap leaves empty is not recorded, so a bwrap
record is unchanged.

**The retired container backend (#628).** The container backend that ADR
0013 designed was never selectable: no configuration key chose it, and
`sandbox_backend.default_backend()` and `engine.launch_backend()` return
bwrap alone. Its container-exclusive modules were deleted in #628, on the
maintainer's decision recorded on #625 and #574 (F17 of
`docs/architecture-audit.md`): `sandbox_container.py` (the container
security policy, #270), `container_measure.py` (its in-container
measurement, #270), `container_auth.py` with every adapter's
`credential_routes()` and its route tables (the credential mapping,
#290), `seed_pack.py` and `source_staging.py` (the seed and the staged
source, #292), the `sandbox.container` configuration section that only
the seed read, and `safefs.is_temporary_name()`, which only the staging
root called. Their tests went with them, except
`test_the_materialize_path_still_fetches_a_partial_clones_blob_lazily`,
which characterized the retained `materialize()` path rather than the
container's: it moved to `tests/test_materialize.py`, where it recorded
the limitation #505 then fixed (a partial clone's missing blob was
fetched lazily from its promisor remote) and was turned around to assert
that nothing is fetched. None of them wrote a persisted record. Two production modules outside that set imported them, and both
imports were dormant: `config.py` imported `seed_pack`'s `SeedSettings`,
history depth and seed bounds only to parse and validate
`sandbox.container`, and nothing outside the tests called the
`seed_settings()` that turned that section into a seed's settings;
`providers.py` imported `container_auth`'s route types only to declare
each adapter's `credential_routes()`, and nothing outside the tests called
`credential_routes()` or `container_auth.plan_credentials()`. Neither
import reached a launch path, so removing the section, the method and the
imports changed no launch.

What stays, and why:

- **The seam** (`sandbox_backend.py`, `sandbox_lifecycle.py`): every
  enforced launch runs through it, bwrap behind it. Its seed, create,
  stage and export steps and the container object kinds and checks of
  `sandbox_lifecycle.py` are the interface the lifecycle journal's
  records were written under; removing them changes what a persisted
  record may hold, which waits for or joins #576's part B (#184 rule 3).
  `tests/test_sandbox_lifecycle.py` drives them through fake backends.
- **The candidate source** (`git_input.py`, `candidate_artifact.py`,
  `candidate_source.py`): the git input the engine binds and saves and the
  candidate receipts beside `state.json` are persisted, and the strict
  import holds every bwrap candidate.
- **The engine's seeded-launch branch** (`_launch_seeds()`,
  `worktree_state_container.md`): unreachable while bwrap is the only
  backend, kept with the seam it serves.
- **Shared safeguards** used by the deleted modules and by active code
  alike: `child_env.undoes_isolation()` and `credential_looking_word()`,
  `sandbox.NetworkPosition` and `check_declared_path()`,
  `sandbox_policy`'s `AuthItem`, `AuthMode`, `LaunchClass` and
  `ProviderRequirements`, `materialize` (which, since #505, reads the
  store without ever fetching a partial clone's missing object), `agent_worktree.alternate_entry()`,
  `git_transport`'s local requests, `locking.SharedGitLock` and `safefs`.

#### Launch routing (ADR 0005, #168)

When the outer sandbox is enforced (`sandbox.mode: required`, or
`preferred`, which means `required`, ADR 0009 D7) every launch AutoForge
makes outside itself carries a description (D3.1): every process of every
agent provider (Claude Code one-shot and stream-json, OpenCode, Pi RPC and
Pi's per-launch auth preflight), every candidate validation command and
every pre-merge verification command. The controller's own `git` and `gh`
plumbing stays outside. Under `disabled` no request carries one, and every
launch takes the path it took before #167. Each party contributes what it
alone knows, as data (D13.1, D13.2):

- **The engine** supplies `LaunchFacts` (`src/autoforge/sandbox_policy.py`):
  the launch class, the workspace, its `.git` entry, its git dir and the
  common dir, the issue's private object directory and overlay work
  directory, the cache, the read context, the directory the #165 overrides
  live in (`child_env.overrides_directory`), the network position and the
  denied roots. `ControllerEngine._remote_facts` derives them from the
  git directories, `_denied_roots` lists what no launch may
  see, and `_sandbox_dirs` creates the controller-owned directories through
  `SafeRoot` at the first enforced launch that needs them (a link in their
  path refuses the launch, D8.4). For an agent, `_agent_sandbox` returns the
  facts and `_through_lifecycle` wraps them in a `SandboxPlan` bound to the
  launch's backend and lifecycle on `AgentRequest.sandbox` (`None` under
  `disabled`); for a repository command, `_command_sandbox` compiles the
  description itself and puts it on `ExecutionRequest.sandbox`.
- **A provider** declares what its CLI needs as `ProviderRequirements`
  (`AgentProvider.sandbox_requirements`): the executable resolved on the
  launch's `PATH` as the spawn would resolve it; its install root (the
  package directory under `node_modules`; else the `<prefix>` of
  `<prefix>/bin/<file>` when it has a `lib` directory, as an interpreter's
  standard library needs, unless that prefix is the home, an ancestor of it
  or `~/.local`; else its directory; never all of the home) and, for a
  script, its interpreter's root, whose directory goes first on `PATH`,
  and an absolute `#!` path as written (`spelled_paths`), `env`'s too,
  with its resolved program's root, whose links the compiler recreates
  inside without projecting what holds them (#225);
  configuration files (read-only) and state directories the adapter made
  for the launch (writable); auth items (`AuthItem`:
  `env`, `file-ro`, `dir-rw` or `keyring`, D7.1); its operator
  configuration roots (D7.2); and its path-valued variable names
  (`path_names`, D8.2). Claude Code, OpenCode and Pi each override it; what
  they declare is in
  [Configuration](../configuration.md#provider-credentials-under-required).
  `AgentProvider.sandboxed()` is the one place a declaration meets the
  plan: it builds the declaration from the process's environment, compiles
  through `SandboxPlan.describe` and names the executable by its resolved
  host path, which the description shows read-only. Every adapter calls it
  for every process it starts (the base one-shot `execute`, Claude's
  stream-json duplex, Pi's RPC duplex and Pi's auth preflight, which must
  find the credential exactly where Pi will). A provider never emits a
  mount, and no provider name appears in `sandbox_policy.py`.
- **`sandbox_policy.py`** is the engine-layer mapping of ADR 0005 §2.5:
  `sandbox_request` turns the facts and a declaration into the compiler's
  `SandboxRequest` by launch class alone (a repository command gets no
  provider resource whatever is passed), and `describe_launch` compiles it
  and rewrites the environment. It runs no subprocess and creates nothing;
  it is pure apart from the compiler's `realpath` and `lstat`, `realpath`
  of environment values and the first line of an executable. A compiler
  refusal becomes `SandboxLaunchRefusedError` naming the path and the rule
  (`policy_refusal`), before anything is spawned.

The launch classes (D5.1, D6.1, D6.6; ADR 0005 §2.5 is the full table):

| Launch class | Writable | Read-only | Masked |
|---|---|---|---|
| REMOTE agent | the issue worktree; its admin dir `<common>/worktrees/<id>`; an overlay at `<common>/objects` whose upper layer is the issue's private object directory | the worktree's `.git` file and the admin dir's `commondir` and `gitdir` (pinned); the git common dir; the phase's read context | `<common>/autoforge`, `<common>/worktrees`, `<common>/modules`, with the worktree (at its default location) and its admin dir carved out |
| export command (candidate validation, pre-merge) | the exported tree | | |

Every class also gets the system runtime, a private home and `/tmp`, the
#165 overrides directory read-only, and the engine's denied roots (D13.2):
the state directory and its run logs wherever they resolve, the lock,
`<common>/autoforge`, every other registered worktree and the
controller's checkout. A persistent cache, per issue, is mounted at
`~/.cache` only for the launches that produce a change (`ANALYZE_EXECUTE`,
`FIX`, `REPLAN_REEXECUTE`); every other agent launch and an export command
get the one in their private home. An agent always
shares the host network; a repository command gets
`sandbox.validation_network` or `sandbox.premerge_network` (D9.2).
`sandbox.read_only_paths` (D15.4) is read-only in every class, declared
after the provider's roots (C6 decides overlaps; one inside a provider root
is dropped, a provider root inside one is dropped in its favour); one under
the home appears at its spelling in the private home.

**The mode and the gate** (#169, D12.2, D13.5). `engine.probe_sandbox()`
runs the backend's probe, bwrap's `sandbox_bwrap.probe()`, one real
minimal launch of a real launch's shape whose refusal is typed (`Capability`: `bwrap` missing, the user, PID
or IPC namespace, procfs, bind, overlay, Landlock, the session keyring;
`bwrap`'s generic namespace failure is narrowed by one launch per
namespace). `ControllerEngine.sandbox_capability()` keeps its answer for
the engine's process, for the runtime report it was proved on (ADR 0013
D16; bwrap's never changes). `_sandbox_gate()` runs at the start of
`_step_once`, before validation recovery, planning, the step budget and
anything saved, for a step that may launch (`_step_may_launch`): an
operator path over a denied root, or a host that cannot enforce under
`required` or `preferred`, raises (`ConfigurationError`,
`SandboxCapabilityError`) with the state byte-identical. Between the two
checks it runs the command's entry, the runtime check and reconciliation
before the probe (`_sandbox_entry`, above).
`_sandbox_enforced()` is what every launch site asks (`_agent_sandbox`,
`_command_sandbox`): `False` under `disabled` without a probe, `True`
otherwise, since the gate has already refused a host that cannot enforce.
There is no fallback to logical isolation (ADR 0009 D7 deleted LOCAL's): a
launch the backend refuses after the gate stays a spawn failure and is
never re-run unenforced. The dry-run plan (`_sandbox_plan_notes`)
and `status` (`sandbox_mode_summary`) never probe; the plan shows
`sandbox_policy.class_summary` over `summary_facts` (role paths, nothing
created) for each class the run can make. `doctor_sandbox.py` holds
`doctor`'s rows. Their denied roots are the run's own: `doctor` binds an
engine as the CLI would for the run (its state directory, lock, git
directories and registered worktrees) and asks it for
`gate_denied_roots()`, the set the gate holds operator paths against. Each
provider's declaration compiles with them too, so a declaration that
projects what no launch may see is refused before its `--version` is
launched. That `--version` gets the environment the provider's launch
gets: the allow-listed variables with the adapter's
`integration_isolation()` over them, held until the launch has ended, and
the compiled description passed through `rewrite_environment`. Its output
is redacted before its first line is picked and clipped.

Two checks keep a weaker containment from arriving unannounced (#280).
`config_placement.config_file_placement_problem` asks
`sandbox_policy.config_file_problem` whether, under `required` or
`preferred`, the `--config` file lies in a directory enforced launches
write and keep: the checkout, every registered worktree, the sandbox
directories, and every directory a provider's declaration makes writable
(`config_placement.provider_written_directories`, which asks each configured
profile's adapter and every other known provider's,
`AgentProvider.written_directories` over the launch environment without
the adapter's per-launch isolation names, `sandbox_policy.declared_writable`
naming the `state` and `dir-rw` items `sandbox_request` projects
writable; the engine holds no provider branch). It walks the path the
loader was given, made absolute but
never normalized (`absolute_spelling`: `os.path.abspath` would collapse a
`..` after a link and name another file), as the kernel looks it up
(`lookup_directories`, so a link in or into such a tree shows, and so does
a lookup in one that a `..` leaves again), requires the walk to end at the
file the path opens, and refuses a second hard link of that file. Callers
pass the path unnormalized, and what records it or hands it to a worker
spells it with `absolute_spelling` too. The CLI
(`_load_cfg`), the scheduler's worker and `doctor`'s config row parse the
file first, because the `sandbox.mode` it sets selects the check, and then
refuse such a file before anything acts on it: no phase, launch or write
follows, and no command it names runs. `ControllerEngine.check_run_configuration`
compares the mode with the run's `sandbox_pin` (`sandbox_pin.py`) beside
#219's recorded configuration, and refuses a weaker one unless
`--accept-config-change`.

The environment is rewritten (D8.2, `rewrite_environment`): a path-valued
name AutoForge knows (the CA-bundle names of `DEFAULT_ENV_ALLOWLIST`,
`child_env.OVERRIDE_PATH_NAMES`, the provider's `path_names`) whose
absolute value is not visible inside (`LaunchDescription.inside_path`) is
unset; a value that is not an absolute path passes unchanged; `PATH` keeps
only its visible entries, after the provider's interpreter directories,
and is unset when none is left. A kept value, a kept `PATH` entry and the
variable an auth item names (`PI_CODING_AGENT_DIR`, `CLAUDE_CONFIG_DIR`)
are spelled where they are inside (`inside_spelling`): as given when that
spelling leads there inside (`LaunchDescription.resolve_inside` looks each
component up in the description, following the links it recreates and
those it shows), else where the compiler projected what they name: a link
in the private home or where the root is empty is absent inside, and the
cache appears at `~/.cache`. The launch's facts record every unset name.
A file the CLI finds by its path in the home (Claude Code's
`~/.claude/.credentials.json` and `~/.claude/settings.json`) is declared
at that path (an auth item's `target`, `home_config`), so it appears
there even when its host path is a link to a file elsewhere (C7).

**The git surface, in every mode** (`src/autoforge/agent_worktree.py`,
D6.3–D6.5). The redirect these close needs no sandbox, only a writable
`.git` file, so the engine applies them to a REMOTE issue worktree whatever
the mode. Every git process is the controller's own `local_git_request`
(ADR 0004 D7.3, D7.5), run through the executor.

- **Binding (D6.4).** `bound_admin_dir` finds the worktree's admin dir
  through the registry: exactly one `<common>/worktrees/<id>/gitdir` names
  `<worktree>/.git`, and that `.git` is a regular file naming the entry
  (absolute or relative). `_ensure_agent_worktree` binds a worktree it
  creates and one it reuses; otherwise the refusal (a `VerificationError`)
  names the inconsistency and `git worktree repair`. A worktree created
  before #168 is reused once it binds, never refused for its age (D15.2).
  `registered_worktree_roots` is the registry's list of roots, what
  `git worktree list` reports, read from `<common>/worktrees/*/gitdir`
  without git and without following a link (git resolves every listed
  `HEAD`, through a link the agent planted, #223); the reuse check and the
  sandbox's denied roots read it, and the engine lists no worktree itself.
  Both read the registry through a descriptor opened `O_NOFOLLOW`
  (`_registry_entries`): a `<common>/worktrees` that is itself a link is
  refused, never listed.
- **Candidate (D6.3).** `read_candidate` reads `worktrees/<id>/HEAD` with
  `git --git-dir=<common>`, after `lstat` found a regular file there,
  reached from the common dir through real directories (`head_problem`),
  never through the worktree's `.git`, the admin dir's
  `commondir` or `gitdir`, or `git -C <worktree>`; an attached `HEAD` is
  reported by `symbolic-ref --no-recurse`, which never opens the reference
  it names (#223). `_read_candidate`
  serves the `ANALYZE_EXECUTE`, `FIX` and `REPLAN_REEXECUTE` result
  checks, so a `.git` rewritten to a decoy repository cannot move the
  candidate.
- **Strict import (D6.5).** `import_private_objects` copies the objects the
  candidate reaches that the shared store lacks out of the issue's private
  object directory: the `rev-parse` of the commit `HEAD` names,
  `rev-list --objects` and `pack-objects`, those three processes only,
  with the directory named through `GIT_ALTERNATE_OBJECT_DIRECTORIES` as
  one double-quoted entry, so that a `:` in its path does not split it
  (never added to the shared store's alternates), then `index-pack --stdin
  --fix-thin --strict` into the shared store. The commit is the object id `HEAD`
  holds, read by the controller itself after the same `lstat`: a `HEAD`
  that is not a regular file is an `ObjectImportError` before any git
  process runs (nothing packed or imported), and an attached one imports
  nothing. `private_objects_problem` walks the
  directory first without following a link: the directory itself, and each
  one between the common dir and it, must be a real directory (`lstat`), so
  a link, another file type or one that cannot be checked is
  `SandboxTamperError`, never an empty store (`holds_objects` is false only
  for an absent directory or an empty real one); inside it, an
  `info/alternates` or `info/http-alternates` file, or an entry that is
  neither a directory, a regular file nor an overlay whiteout, is
  `SandboxTamperError` too. The engine
  imports before every REMOTE launch (`_import_before_launch`: a failed
  import refuses the launch with `SandboxLaunchRefusedError`, before
  anything is saved) and after every launch that exited cleanly, before
  its result is parsed (`_import_after_launch`: a failure is not retried,
  and the candidate read refuses the candidate with it, a correction). The
  directory holds anything only after an enforced launch, so under
  `disabled` with no earlier `required` launch both are no-ops.

**Refusal paths.** Nothing sandboxed ever runs unsandboxed:

- an agent: a compiler refusal, a sandbox directory that cannot be
  prepared or a backend setup failure is `SandboxLaunchRefusedError`, an
  `ExecutionError` on the failure-to-spawn path: recorded, then raised with
  the phase unchanged and #189's "State unchanged." text;
- a candidate validation command: the refusal is logged and raised
  before anything runs, with no marker and no record (ADR 0006 D8.5);
- a pre-merge verification command: the refusal is logged and returned as
  the gate's problem, so the step enters `BLOCKED`;
- tampering with the private object directory: `SandboxTamperError`, a
  `VerificationError` that `_step_once` turns into `BLOCKED`, naming the
  entry.

`request.json` records `sandbox_mode` for every agent, validation and
pre-merge launch; `execution.json` records the `sandbox` facts of a launch
that carried a description, and of a refused one whose error carries them
(`enforced: false` and the redacted reason). The prompts say what a
narrowed view means (prompt version `v10`): `common.md` that the
operator's checkout, other worktrees, the controller's state and the home's
files may be absent and the shared git metadata read-only.

### Parallel EPIC scheduler, workers and supervision (ADR 0008, #182)

The scheduler decides eligibility, capacity and ownership; each issue's
work is the unchanged engine's, in a worker process of its own. Four
modules, each with one concern:

- **`scheduler.py`** is the supervisor. One foreground process per EPIC
  holds L0 for its whole life (close-only from before its first spawn),
  reads GitHub through #179's four graph reads and nothing else, and admits
  ready issues one transaction at a time: L2 non-blocking, the strict
  namespace classification, the admission re-read (a changed issue writes no
  claim and makes the next tick re-snapshot), the binding, the claim, then
  the spawn. It reaps exited workers and finalizes their claims under a
  re-acquired L2 (#181's `finalize_worker`), and handles the stop request,
  SIGINT, SIGTERM and SIGHUP. It never invokes an agent, never writes
  GitHub, never records an effect and never parses a `CONTROL_RESULT`; it
  names no provider and imports none.
- **`worker.py`** is the process the scheduler starts for one admitted
  issue: `sys.executable -P -m autoforge.cli epic _worker ...` (a hidden
  entry point, not an operator command). It adopts the inherited L0 and L2
  descriptors only after the fresh-descriptor proof, checks that the open
  claim, `scheduler.json`'s invocation and the digest of the configuration
  it loaded are the ones it was started for (each refusal exits 2 before
  any state is read or written), binds a `ControllerEngine` to the issue's
  namespace (`bind_issue_namespace`) and runs it under the adopted L0
  (`locked(held=...)`). The engine is unchanged: a worker is a policy
  around `run()`, never a fork of the workflow.
- **`executor_supervised.py`** is the supervision handle, executor layer
  with no workflow semantics: it starts the worker in a session of its own
  (so the terminal's signals reach only the scheduler), with every
  descriptor closed but the standard streams and the two passed locks,
  stdin on `/dev/null` and stdout and stderr on the worker log, and it
  signals a child only while it is unreaped (so a reused pid is never hit),
  never with SIGKILL. Unlike `executor.py` it contains nothing: the worker
  runs its own contained agent launches.
- **`scheduler_stop.py`** owns `epics/<n>/stop-request`, the one file a
  process without L0 writes: published by `link(2)` from a fsynced
  temporary, never replaced, read strictly by the scheduler and every
  worker, removed only by the L0 holder.

What crosses between them is deliberately small: the worker's argv (the
checkout, the configuration file's path, the EPIC and issue numbers, the
claim id, generation and invocation, the two descriptor numbers), the
inherited L0 and L2, and the files under the namespace. No environment
variable carries authority, and the scheduler learns what a worker did only
from the state it left, never from its exit status or its log.

### GitHub client

Centralize GitHub integration behind a `GitHubClient` or equivalent abstraction.

Prefer typed return values rather than passing raw `gh --json` dictionaries throughout business logic.

The client is the only holder of a GitHub credential: everything else
AutoForge starts has none (#165). It is also the agent's only read path:
before a REMOTE launch the engine reads, through the client, what the
phase's prompt names and writes it into a per-launch read-context
directory; `read_context.py` renders and bounds those files with no I/O
(ADR 0004 D10, [GitHub safety](github-safety.md#the-agent-read-path)).

The client's verification reads keep their transient retry. Its typed effect
writes (ADR 0004: `create_issue_comment`, `create_pr_comment`,
`create_pull_request`, `write_pr_body`, `create_issue`, `write_issue_body`)
run outside that retry and return the created object's identity: an
ambiguous outcome is reported as unknown, never re-sent, and the effect layer
decides by reading. There is no generic passthrough of `gh` arguments.

Its exact reads (`get_pr_exact`, `get_issue_exact`, `get_comment_exact`,
#327) are the one path that does not go through `gh`: `gh` rewrites control
characters and the text of their JSON escapes in every reply it prints, so
an effect's completion read-back cannot prove a body from `gh`'s print. An
exact read is one bounded, read-only HTTPS `GET` of one object under
`https://api.github.com/`, with the token `gh auth token` prints, through an
injectable transport (`https=`, default `github.https_get`). It is still the
client's credential and the client's classification. The effect operations
and the engine call it for one object at a time: a create's read-back whose
text `gh` printed otherwise, or whose payload holds a `^` another text can
print as (#327), and a body the controller appends to or splices into, or
an operator comment it verifies, whose print holds a `^` (#328)
([GitHub safety](github-safety.md#ghs-sanitizer-and-the-exact-read-327)).

### Controller effects and git transport

The effect layer sits between the engine and the GitHub client (ADR 0004):

- `effects.py` owns the persisted records, completion contexts and entry
  observations, their validation on load and their bounds, and the pure
  reconciliation decisions. No I/O. Since #243 that includes the one
  operator-performed kind, K10 (`operator_performed` on its `_KindSpec`;
  its record never `attempted` and never driven), the action id
  (`operator_action_id`), the allowed targets an entry records
  (`OperatorTargets`) and `decide_operator_comment`, which holds where
  another kind's decision would issue.
- `effect_ops.py` owns one operation per effect kind, the Wave 1 set and
  #211's acceptance comment (the identity
  read, the precondition, the single write, the completion read-back) and
  `drive`, the reconcile-before-re-issue lifecycle. Each operation uses the
  typed client methods or the git transport; nothing else. #243's
  `OperatorCommentOp` is read-only (its `issue` raises
  `OperatorPerformedError`), and `verify`, never `drive`, reconciles its
  record (ADR 0004 D2.1a).
- `git_transport.py` is the controller's own git: exact-SHA,
  compare-and-swap, fast-forward-only pushes and objects-only fetches, in a
  private git directory over the shared object store, with an explicit
  remote and the credential from `gh auth git-credential`. Every process
  goes through the executor; the module has no workflow semantics. Its
  `local_git_request` is how every other controller git process in the
  operator's repository (worktree creation, the workspace reader, the lock,
  the pre-merge export) gets the same hooks-off, credential-free shape.

The engine decides *which* effects a phase plans and when it drives them; it
never issues a write around them. Provider adapters and the executor know
nothing about effects. For operator actions (#243) the engine reads the
allowed targets at `FIX` entry, checks the `operator_acceptance` result,
runs the prefix pass of `_complete_fix`, decides `unblock` (progress,
`--bind-evidence`, `--decline-action`) and records the outcomes; `cli.py`
shows them in `status` (`--json` `operator_actions`, `--action X-…` for the
payload bytes); the marker is `claims.OPERATOR_COMMENT`; REVIEW's
`operator-evidence.md` is `read_context.render_operator_evidence`; and
the FIX prompt's offer is `prompts/operator_acceptance.md`.

### Prompt system

Large prompts belong in template files under `src/autoforge/prompts/`, not in long Python string literals.

Missing required template variables must fail explicitly.

---

The prompt renderer (`src/autoforge/prompts/__init__.py`) enforces the
last rule: rendering fails when a required variable is missing and when a
placeholder is left unrendered. The agent-facing result contract those
templates must produce is in
[control-result-protocol.md](control-result-protocol.md).

The trust boundary is part of every prompt: `prompts/common.md` declares
GitHub issues/PRs/comments, source, tests, and logs untrusted data, and
controller instructions and the repository's `AGENTS.md`/`CLAUDE.md` outrank
them. It also tells the agent it holds no GitHub credential and names the
read-context directory (`{{READ_CONTEXT_DIR}}`) that replaces `gh` reads;
the phase templates name the files in it. The three REMOTE write templates
(`analyze_execute.md`, `fix.md`, `replan_reexecute.md`) require
`{{WORKTREE_STATE}}`, which the engine always supplies: empty for a clean
agent worktree, otherwise `prompts/worktree_state.md` rendered with the
worktree's branch, `HEAD` and a bounded list of status codes and paths
(#187). The instruction on what to do with those changes is in that
template; the engine supplies only the facts.

`common.md` is shared by every provider, so it says only what is true of each.
What an agent must be told of its own CLI alone is a template its adapter names
(`AgentProvider.prompt_section`), which the engine renders into
`{{PROVIDER_SECTION}}` for the profile the launch runs under, or leaves empty
(#440). The engine names no provider and a run that routes phases to different
providers gets each section on the right launch. Claude Code's
`claude_background_work.md` is the one section today: what a pending background
task does to the CLI, and what to stop before the final reply
([control-result-protocol.md](control-result-protocol.md)). The `claude-sdk`
provider names none: its helper reads the session to the query's first
result and then ends it, so nothing left pending keeps a launch alive (a
background task is ended with the session).

---

## What the tests hold

`tests/test_module_boundaries.py` fails on a change that crosses a boundary
of this guide, and its failure names the file and line, the rule with where
it is written, and what to do instead. The rules and their tables are in
`tests/module_boundaries.py` (#575; audit findings F4, F6 and F8).
`tests/test_offline_guards.py` holds the offline guards at run time.

The checks read the source with `ast` and decide on **import statements**,
not on how a name is used afterwards. An import binds a name to a target
that is known without running anything (`import x`, `import x as y`,
`from x import y`, `from x import y as z`), in whatever scope it stands,
and a name another module of the package bound by import is followed to
what it names, so a re-export hides nothing. What may be imported is a
closed table: a module nobody listed is refused until someone reads it. The
checks therefore need no model of scopes, call order or call shapes.

| Rule | What fails | Listed exceptions |
|---|---|---|
| One import binding per name | A name bound by more than one import in a module, in any scopes, an identical import included; a star import | None |
| Processes start in the executor | Importing `subprocess` outside `executor.py`, `executor_duplex.py` and `executor_supervised.py`; a launch interface of a reviewed module (`os.system`, `os.fork`, `os.exec*`, `os.spawn*`, `os.posix_spawn*`, `os.popen`, `asyncio`'s subprocess functions, `ctypes.util`, `http.server`), under any alias, called or not; a restricted module reached through another module's namespace (`shutil.os`); `multiprocessing`, `concurrent.futures` and `pty` anywhere; an import from outside the package that `REVIEWED_IMPORTS` does not list; `shell=` with anything but `False`, the executor included | `scheduler.py` may bind `subprocess.SubprocessError` and nothing else of `subprocess` (`PERMITTED_BINDINGS`); `ctypes`, `asyncio` and `claude_agent_sdk` are pinned to their present users |
| Dependency directions | An import against a `BOUNDARIES` rule (the executor, the provider layer, the GitHub client, the effect layer, the git transport, the foundation of `errors`, `redaction` and `validation`); a new importer of `engine` or `cli`; a cycle among module-level imports | Each function-local import that the module-level graph does not show is in `DEFERRED_IMPORTS` with its reason; an unlisted one fails, and so does an entry nothing uses |
| Provider vocabulary | A long option `providers.py` spells, as a string literal in a module outside the provider layer; a long option in `engine.py` that is neither one of AutoForge's own (`cli.py` spells it) nor a pinned git option; a provider's name in an identifier or a string of `engine.py` | `SHARED_FLAGS` (`--json`, `--version`); docstrings |
| The engine's size | More lines or methods in `ControllerEngine` than the pin, and a class that shrank without the pin following it | None: raising a pin is a review decision |
| Offline guards | A read of `GitRemote`, `GitTransport` or `https_get` anywhere but the pinned function of the module conftest patches (`GUARDS`) | None |

Every import statement counts for a direction rule, under `TYPE_CHECKING`
and inside a function too: a rule about what a module may know covers its
types. Only the cycle check leaves those two out, because neither runs when
the package is imported. A branch counts as `TYPE_CHECKING` only when its
whole test is `typing.TYPE_CHECKING`, through a name one import binds to it
and nothing else rebinds, or as an attribute of a name bound to `typing`;
any other test (`Flags.TYPE_CHECKING`, an assigned `TYPE_CHECKING`, its
`else`) may run, so its imports stay in the cycle graph.

### The offline guards

conftest's autouse fixtures replace `autoforge.engine.GitRemote`,
`autoforge.engine.GitTransport` and `autoforge.github.https_get`. A
replaced module global protects only code that reads that global while a
test runs (audit F2), so the guarantee has three parts:

- **What the guards do** is proven by behaviour, in
  `tests/test_offline_guards.py`: an engine without an origin records its
  fetch and cannot push, a run that would push to GitHub is stopped by the
  guard, a client without `https=` cannot make the exact read, and a local
  origin and an injected transport work as before. Each tripwire is also
  run with the real name put back, where it must report no guard.
- **Where a guarded name is read** is the static check. The patched module
  binds the name once, at module level, under its own name; a read is
  permitted only as a plain global load inside the pinned function
  (`ControllerEngine._git_transport`, `GitHubClient.__init__`). An alias, a
  re-export, another module, the defining module itself (`git_transport.py`,
  whose global the fixture does not replace), module level, a class body, a
  default, a decorator, a lambda or another function all fail, whenever they
  would run. A class there that builds another instance of itself does so
  through `cls` or `type(self)`, which keep a stand-in's subclass. An
  annotation is a read unless the module has
  `from __future__ import annotations`.
- **When the pinned functions run** is observed: every module is imported
  in a fresh interpreter, with no fixture in force, and none of the pinned
  functions may run during it. That interpreter refuses every external
  effect before the first module is imported (`PROBE_REFUSED_EVENTS`): an
  audit hook raises on a socket or network client, a process started or
  signalled, a native call through `ctypes`, an environment change and a
  write to the file system, so a lookup that ran is reported and what it
  would have reached never starts. The real package's import must attempt
  none of them. Nothing runs before that hook: the interpreter starts
  isolated and without `site` (`IMPORT_PROBE_FLAGS`: `-I -S -B`), so no
  `PYTHON*` variable, `sitecustomize`, `usercustomize` or `.pth` file is
  read, and the test process's resolved `sys.path` is handed over as data
  and added only once the hook is in place. The probe also checks how it
  started (isolated, no `site`, every module already imported a part of the
  interpreter's standard library and none of the package) and fails on
  whatever ran before it.

A new place that builds a transport is a new entry of `GUARDS`, with its
own tripwire.

### The engine's test seams

What a test may replace in the engine is a constructor argument of
`ControllerEngine` (#576): `runner`, `github`, `providers` and `sleep`, and
`git_remote` (the remote of the controller's own transport),
`lifecycle_journal`, `candidate_source` (a factory, called for each launch
that exports an artifact) and `crash_point`. The last is a hook told of each
`crash_points.CrashPoint` a step passes; it returns nothing the engine uses,
so it can stop or race a step but cannot stand in for the save beside it. No
module of the package passes the last four, which a test holds.

Code that moves out of `ControllerEngine` takes its points and its patched
names with it (ADR 0016 §8, A2): the new module is handed the hook, and each
patch moves to the module that now looks the name up.
`tests/test_engine_seams.py` fails when either is left behind.

### What the tests do not see

- **Dynamic indirection.** `importlib`, `__import__`, `getattr` on a
  module, `eval` and `exec`, a computed name, a module given a second name
  by assignment (`o = os`, then `o.system`), and an object one module
  assigned or received and another uses (`start = subprocess.Popen` in the
  executor, imported elsewhere as `start`). None is an import binding. A
  restricted module taken from another module's namespace under its own
  name (`shutil.os`, `tempfile._os`) does fail; under any other name it is
  the same indirection. A reviewer still reads such code.
- **Processes.** The bound is the reviewed modules' documented launch
  interfaces. A standard-library function that starts a process as an
  implementation detail, what a third-party callable does inside (the
  Claude SDK starts Claude Code), and a C function called through `ctypes`
  are outside it; `ctypes`'s three users are pinned so that a fourth is
  read first. Nothing fails at run time when a process starts outside the
  executor: there is no process tripwire.
- **Offline guards.** The import is observed once per run, on that
  interpreter and platform: a branch the import does not take is not seen.
  The probe's refusals are CPython's audit events: an effect a C extension
  makes without raising one is not refused.
  A function of `git_transport.py` or `github.py` that hands out a
  transport under another name is not a guarded name until it is listed.
  Test code that captures a transport before the fixtures run (a
  session-scoped fixture) is not production code and is not checked.
  `tests/scheduler_worker.py` installs its own guards in its own process.
- **Flags and names.** A flag is a string literal that is exactly one long
  option: one inside a longer message, built from pieces, or a short option
  (`-p`) is not seen. Provider names are checked in `engine.py` only.
- **Dependencies.** An edge is an import statement, to the module it loads
  and to the module of the name it binds: `import autoforge.engine` binds
  `autoforge` but is an edge to the engine. A parent package that every
  import of its modules runs anyway is no edge of its own. A module that
  receives another module's object as an argument has no edge to it.

A table changes in the same pull request as the code that needs it, with
the reason in the entry: the tables are the reviewed record, and an entry
added only to quiet a failure defeats them.
