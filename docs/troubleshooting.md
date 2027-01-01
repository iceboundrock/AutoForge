# Troubleshooting and recovery

What to do once a run exists and has stopped, failed or refused: find what
you see in the [symptom index](#symptom-index), then follow its section.
Anything before a run exists (installing, the configuration, `doctor`, the
credentials, the first dry run) is in
[Getting started: common first-run failures](getting-started.md#7-common-first-run-failures);
the commands and the phases are in [Running the remote workflow](usage.md).

Two rules hold for every section below:

- **Repeat the run's flags.** The CLI does not look for a configuration
  file, so every command of a run needs the `--config` and `--state-dir` it
  was started with, from the same directory. Every `resume:` and `unblock:`
  line AutoForge prints already carries them.
- **GitHub is the source of truth.** Look at the PR, its branch and its
  comments before you act. When the controller cannot tell what the safe
  next state is, it stops in `BLOCKED` rather than guess, and every way out
  of `BLOCKED` re-reads GitHub.

[Recovery scenarios](#recovery-scenarios) lists each scenario with the
test that holds its behaviour; [Known limitations](#known-limitations) says
what no test covers.

## Symptom index

| What you see | Section |
|---|---|
| `run <id> is BLOCKED: <reason>` (exit 1) | [BLOCKED: the controller will not decide alone](#blocked-the-controller-will-not-decide-alone) |
| `run <id> is FAILED: <reason>` (exit 1) | [BLOCKED, FAILED or "State unchanged"](#blocked-failed-or-state-unchanged) |
| `autoforge: error: agent '<profile>' ...`, then `State unchanged.` and `worktree:`, `logs:`, `resume:` lines (exit 1) | [State unchanged: an agent launch failed](#state-unchanged-an-agent-launch-failed) |
| `... made no progress for <N>s ... and was killed`, `... reached its <N>s maximum runtime and was killed`, `... was killed: the same ... repeated ...` | [An agent was killed: idle timeout, maximum runtime, loop](#an-agent-was-killed-idle-timeout-maximum-runtime-loop) |
| `failed: claude: the run ended in an error (...)`, `failed: pi: the auth preflight refused the launch: ...`, an `exited 1. stderr tail:` holding the CLI's own error, `(transient: ...)`, `not relaunched: ...` | [Provider authentication, model and API errors](#provider-authentication-model-and-api-errors) |
| `Automatic recovery (decision <n>): relaunch allowed` or `relaunch refused (<reason>)`, a step printed as `<PHASE> -> <PHASE>`, a PR or issue comment headed `AutoForge automatic recovery`, `stop: resumable_error (reason provider-usage-limit, ...)` | [Automatic recovery: one relaunch per step](#automatic-recovery-one-relaunch-per-step) |
| `the agent asked for permission (...)`, `an answer to a question` | [An agent asked for permission or input](usage.md#an-agent-asked-for-permission-or-input) |
| `stop: blocked (reason pr-owner, ...)`, a reason naming `unblock --take-over` (`... names run <id> as its owner, not this run`, `... has no record of the PR`, `... names no run as its owner`) | [Taking over a PR another run owns](usage.md#taking-over-a-pr-another-run-owns) |
| `status` shows an `Acceptance action A-…` or an `Operator actions (FIX, ...)` block | [The run waits for you: acceptance and operator actions](#the-run-waits-for-you-acceptance-and-operator-actions) |
| `stop: blocked (reason path-contract, ...)`, `... is outside its issue's path contract: the \`autoforge:...\` contract is not met: ...` | [An issue's kind and its path contract](usage.md#an-issues-kind-and-its-path-contract): change the issue's label or keep the change inside the contract, then `unblock` |
| `open PR <url> on '<branch>' cannot be adopted: the controller's verification section would be appended where GitHub may not show it: ...`, `... its description already holds the heading 'Verification by the AutoForge controller', which only the controller writes ...` | [What the controller adds to a pull request description](usage.md#what-the-controller-adds-to-a-pull-request-description): close or remove the construct the reason names in the PR's description, then `unblock` |
| a traceback ending in `KeyboardInterrupt`; a killed process, a closed terminal, a reboot | [The process was interrupted](#the-process-was-interrupted) |
| `run <id> is in terminal phase BLOCKED: ...` (from `resume`, exit 1), `cannot step from terminal phase BLOCKED` (from `step`, exit 2) | [resume, unblock or a new run](#resume-unblock-or-a-new-run) |
| `Automatic merge is disabled: MERGE requires BOTH config 'safety.allow_merge: true' AND the CLI flag '--allow-merge'.` (from `step`, exit 1) | [resume, unblock or a new run](#resume-unblock-or-a-new-run) |
| `no state file at <path> — run 'autoforge run --epic ... --issue ...' first; 'resume' never creates a new run silently` (exit 2) | [Find the run and read its state](#find-the-run-and-read-its-state) |
| `run ... was recorded under ..., and this command's configuration differs from it` (exit 2) | [The configuration a run was recorded under](usage.md#the-configuration-a-run-was-recorded-under) |
| `run ... is pinned to sandbox.mode ..., a mode removed with the outer sandbox (#682)` (exit 2) | [The outer sandbox](#the-outer-sandbox) |
| `existing run <id> in phase <P> — use 'resume' to continue or 'run --force' to discard it` (exit 2) | [Starting over](#starting-over) |
| `existing run <id> in phase BLOCKED owns PR <url> ...`, `... may own ...` or `... holds operator actions (...) ...` (from `run`, exit 2; `FAILED` too) | [Starting over](#starting-over): nothing was changed; continue the run with `unblock` and `resume`, or replace it with `run --force` |
| `another AutoForge controller holds <path> — refusing to run concurrently on the same repository (...)` (exit 2) | [Another controller holds the lock](#another-controller-holds-the-lock) |
| `'<command>' refuses issue <issue>: ... Only the parallel EPIC scheduler continues an issue its namespace owns ...` (exit 2) | [Another controller holds the lock](#another-controller-holds-the-lock) |
| `unsupported protocol_version '<n>' (controller speaks '23'): a newer AutoForge wrote it` (exit 2) | [A run a newer controller wrote](usage.md#a-run-a-newer-controller-wrote) |
| `unsupported protocol_version '<n>' (controller speaks '23'): an older AutoForge wrote it` (exit 2) | [Upgrading to protocol 23](usage.md#upgrading-to-protocol-23) |
| `refusing to start a new run over an unreadable state file`, `corrupted state file ...` (exit 2) | [The state file](#the-state-file) |
| `issue <url> has no native parent on GitHub and no --epic was given`, `... has its native parent ... in another repository`, `... is closed on GitHub; a run records only an open EPIC`, `--epic <url> is the issue itself` (from `run`, exit 2) | [Which EPIC a run records](usage.md#which-epic-a-run-records) |
| `issue <url> changed on GitHub while the run's EPIC was being bound: ...` (from `run`, exit 2) | [Which EPIC a run records](usage.md#which-epic-a-run-records): the issue's parent or state changed while `run` read its EPIC; nothing was written: run the command again |
| `repository mismatch: this checkout's 'origin' is ...`, `a run starts in a checkout of the issue's repository, and this checkout's 'origin' remote cannot be read` (from `run`, its dry run included, exit 1) | [Common first-run failures](getting-started.md#7-common-first-run-failures): run it in a checkout of the issue's repository; nothing was written and an existing state was left as it was |
| `cannot bind the run's EPIC: reading the issue <url> failed (...)`, `... reading the issue's native parent <url> failed (...)` (from `run`, exit 1) | [Which EPIC a run records](usage.md#which-epic-a-run-records): nothing was written; fix what the quoted `gh` error says, then run the command again |
| `status` prints `WARNING:    GitHub names #<n> <url> as the native parent of #<m>, not the recorded EPIC` | [Rebinding a run to its issue's parent](usage.md#rebinding-a-run-to-its-issues-parent): nothing was changed; preview the printed `rebind-epic ... --dry-run` before the run reaches `UPDATE_EPIC` |
| `rebind-epic refused for run <id> (<n> reason(s)): ...` (exit 2), `would refuse` from its dry run | [Rebinding a run to its issue's parent](usage.md#rebinding-a-run-to-its-issues-parent): each `-` line says what to do; nothing was changed. When no rebind is possible, the [manual fallback](usage.md#when-a-rebind-is-refused-the-manual-fallback) |
| `rebind-epic: reading ... failed (...)` (exit 1) | [Rebinding a run to its issue's parent](usage.md#rebinding-a-run-to-its-issues-parent): nothing was changed; fix what the quoted `gh` error says, then run the command again |
| `PR <url> is CLOSED; the workflow only operates on OPEN PRs` (exit 1), `PR <url> has merge conflicts (mergeable=CONFLICTING)` | [When someone changed something on GitHub](#when-someone-changed-something-on-github) |
| the reason names the checkout the controller runs from (`checkout:`, `unblock:`, `resume:` lines) | [When someone changed something on GitHub](#when-someone-changed-something-on-github) |
| `refusing to launch: a process AutoForge launches would be handed a GitHub or git credential`, `refusing to launch opencode: ...` | [Credentials and the agent environment](#credentials-and-the-agent-environment) |
| `'sandbox.mode: required' is no longer supported`, `'sandbox.<key>' is no longer supported` | [The outer sandbox](#the-outer-sandbox) |
| `the agent worktree ... is not bound to the repository`, `the private object directory ... has been tampered with` | [The agent worktree and its objects](#the-agent-worktree-and-its-objects) |
| merge verification keeps saying "inconclusive" | [The merge gate](#the-merge-gate) |
| `status` shows a replan transaction (`REPLAN_REEXECUTE`, or `BLOCKED` with a journal) | [A replan](#a-replan) |
| `status` prints `Unjournaled review comment(s) on PR #<n> for round <r> ...` | [When someone changed something on GitHub](#when-someone-changed-something-on-github): what GitHub and this checkout's state directories hold about the comment the round blocks on; nothing was changed |
| `no evidence bundle: the state's phase is <P>, and only a saved BLOCKED or FAILED is a stop ...` (from `advise --export-prompt`, exit 2) | the run did not stop: use `status`, or `resume` it. An agent failure that left the `State unchanged` is no saved stop either |
| `the state directory holds run <id>, not '<other>'; nothing was exported ...` (from `advise --export-prompt`, exit 2) | [Exporting a stop for an investigation](usage.md#exporting-a-stop-for-an-investigation): name the other run's directory with `--state-dir`; no other run is looked for |
| `the saved run's identity is not usable: <field> ...` (from `advise --export-prompt`, exit 2) | the state names an EPIC, issue, pull request or review comment that is not a GitHub URL of its kind or not in the run's repository, or gives one number to two of the EPIC, the issue and a pull request: it is damaged or was edited. Check `--state-dir`; nothing was exported or repaired |
| `exported to '<file>', but a crash of this machine could still lose the file: ...` (exit 2) | the file is there and complete, but the disk did not confirm its name. Check the disk the message names, then use the file or export to another name |
| `cannot export to '<file>': ... Nothing was written` (exit 2) | [Exporting a stop for an investigation](usage.md#exporting-a-stop-for-an-investigation): name a new file in an existing directory outside git's and AutoForge's own |
| `status` prints `Unjournaled review comment: not checked (...)` | the PR's comments could not be read, so nothing is known about the comment; fix what the quoted `gh` error says and run `status` again |

## Find the run and read its state

A run is the `state.json` in its state directory: `.autoforge/` in the
directory the command runs from, unless `--state-dir` or the
configuration's `state_dir` names another. `no state file at <path>` almost
always means a command without the run's `--state-dir` (or `--config`, when
that sets `state_dir`), or run from another directory.

- **`autoforge status`** prints the run as saved (it reads GitHub only for
  the issue's native parent and an unjournaled review comment): the issue,
  PR and branch, the configuration the run is on (`Config:`), the `Phase:`,
  the review round, the reviewed HEAD and base, the open findings,
  `Reason:` (the block or failure reason), the last `Unblocked:` entry, any
  acceptance, operator or PR description actions (each sends you to the
  `Recovery` block for its next commands), the `Recovery`
  block (the stop's diagnosis, what it proves, what is pending on which
  target, what is forbidden, what not to touch and the next commands, each
  claim labelled
  `snapshot`, `configuration`, `live` or `unknown`:
  [The recovery package](usage.md#the-recovery-package-and-status---live)),
  a pin to a removed `sandbox.mode`, and the validation evidence.
- **`autoforge status --json`** prints the same state as one JSON document,
  with derived fields beside the raw ones: `replan_journal`,
  `acceptance_actions`, `operator_actions`, `pr_body_updates`,
  `review_certificate_status`,
  `stop` and `recovery`. Both outputs are redacted.
- **`<state dir>/logs/<run-id>/`** holds one directory per agent launch,
  `<seq>-<phase>-<attempt>/`, and `events.jsonl`, one line per launch and
  per operator action (an `unblock`, an accepted configuration change). In
  a launch's directory: `progress.log` (the live progress lines, written
  while the agent runs, so it survives a killed run), `request.json` (the
  profile, model, limits, environment names), `prompt.md`,
  `execution.json` (exit status, timing, `timeout_limit`, `ended_by`, what
  the launch left running, `provider_summary`), `stdout.log`, `stderr.log`,
  `error.txt` (the controller's error, when the launch failed) and
  `control-result.json` (the parsed result, when it was valid). The full
  layout is in
  [State and recovery: runtime artifacts](agent-guides/state-and-recovery.md#runtime-artifacts).
- **`<state dir>/read-context/<run-id>/`** is what the controller read from
  GitHub and handed each launch.
- **The agent worktree**, `<repo>/.git/autoforge/worktrees/<issue number>`
  (or under `execution.worktree_dir`), is where every agent of the issue
  worked: `git -C <worktree> status` and `git -C <worktree> log` show what
  the last one left.
- **Three previews write nothing.** `resume --dry-run --max-steps 1`
  shows the next step's phase, profile, limits and worktree, and runs no
  `gh`; `unblock --dry-run --reason "..."` reads GitHub and says which phase
  `unblock` would re-enter, or why it would refuse; `status --live` puts
  that same decision into the recovery package, beside what the state
  recorded, with any drift between the two.

- **To let someone else look at a stop**, `advise --export-prompt` prints
  a `BLOCKED` or `FAILED` run's evidence as a Markdown prompt, offline
  ([Exporting a stop for an investigation](usage.md#exporting-a-stop-for-an-investigation)).
  It works without a login, a provider or GitHub.

Never edit `state.json`. A hand edit can make the controller misread a run
it then acts on, and nothing AutoForge suggests requires one.

## BLOCKED, FAILED or "State unchanged"

A stopped run is in one of three situations, and each allows something
different next:

| | `BLOCKED` | `FAILED` | "State unchanged" |
|---|---|---|---|
| What happened | the controller would not decide alone: a claim it could not verify, an object on GitHub it did not write, a bound reached, a check failing, an action waiting for you; or the agent reported `blocked` | the agent's own result reported `failure` | an agent launch ended without a usable result (a failed exit, a provider failure, a timeout, a loop kill, an agent that could not be started, a malformed result not corrected), or a GitHub read or a verification failed; the phase was not advanced |
| What you see | `run <id> is BLOCKED: <reason>`, exit 1; `status` shows `Phase: BLOCKED` and `Reason:` | `run <id> is FAILED: <reason>`, exit 1 | `autoforge: error: <what failed>`, exit 1; an agent failure adds `State unchanged.` and the `worktree:`, `logs:` and `resume:` lines |
| `resume` | refuses, exit 1, and runs nothing (`step` exits 2) | refuses, exit 1 | re-enters the same phase |
| The way out | fix the cause, then `unblock --reason "..."`, then `resume` | a new run ([Starting over](#starting-over)) | inspect, then `resume` |

`FAILED` has no outgoing edge, and `BLOCKED` is left only by `unblock`
([Workflow: leaving BLOCKED](agent-guides/workflow.md#leaving-blocked-the-operators-unblock)).

Each of the three also ends with a `stop:` line: the outcome (`blocked`,
`failed`, `resumable_error`, or `refused` for an exit-2 refusal of `run`,
`step` or `resume`), a reason code, where the code came from and the
routes that apply. One exit 2 is no refusal: a run log refused after a
launch's attempt was saved (`... after the agent had returned with: ...
Repair the log directory, then 'resume'`) is `resumable_error`, reason
`run-log-refused`, since the phase was kept for that `resume`. For example

```text
stop: blocked (reason review-round-cap, from controller: the controller entered BLOCKED from REVIEW); next: fix the cause, then 'unblock --reason "..."' (it re-reads GitHub and may refuse), then 'resume' ('epic resume' for a scheduler's issue); or a new run ('run' replaces this one, and needs --force when it owns a PR, holds operator actions or is unreadable)
```

The code is advice and grants nothing: `unblock` re-reads GitHub whatever
it says. It is saved with the stop, so `resume` and `status` on a stopped
run show it too, `from state`; a stop no code was saved with shows
`reason unknown`. `Reason:` keeps the text, which is never
read for a code
([ADR 0011](adr/0011-typed-stop-classification-and-recovery-baseline.md)).
`status`'s `Recovery` block takes it from there without reading `Reason:`:
the diagnosis (what the code means and what it asks of you), the saved
plan's pending actions with their exact ids and targets, what is
forbidden, what not to touch and the next commands, and with `--live`
the decision `unblock` would take now
([The recovery package](usage.md#the-recovery-package-and-status---live)).

## BLOCKED: the controller will not decide alone

Read `Reason:` in `autoforge status`: it says what the controller found,
and usually what to do. The common causes:

| The reason names | What to do |
|---|---|
| a bound: `workflow.max_review_rounds`, a stagnation rule, `workflow.max_total_steps`, the replan limit | decide by hand whether the PR is worth continuing; to continue, raise the bound in the configuration (no `--accept-config-change` is needed for bounds) and `unblock`. `workflow.max_total_steps` counts every step of the run, failed launches included, and `resume` does not reset it |
| a PR, a branch push or a comment carrying a controller marker that the controller did not write | close the extra PR, delete the comment or its marker, or put the branch back, as the reason says, then `unblock` |
| a check that failed, is missing or ended with no success, at the merge gate | make CI report a success on the PR's head, then `unblock`, or merge by hand |
| `records the controller relies on changed` (`reason record-drift`) | [A record changed while an agent ran](#a-record-changed-while-an-agent-ran) |
| the checkout the controller runs from moved | [When someone changed something on GitHub](#when-someone-changed-something-on-github) |
| `validation.commands` failed three times for the phase | fix the cause; when it was the environment (a missing tool, a full disk), `unblock` makes the next gate run the same commit again ([Candidate validation evidence](usage.md#candidate-validation-evidence)) |
| no applicable review certificate | `unblock`: it decides a fresh `REVIEW` round, or `READY_FOR_MERGE` once the certificate applies again ([Candidate validation evidence](usage.md#candidate-validation-evidence)) |
| the fixer's own words: it cannot do what a finding asks (edit the PR description, say) | do it yourself, then `unblock --rereview` for a fresh `REVIEW` round instead of another fixer launch ([A finding the fixer cannot resolve](usage.md#a-finding-the-fixer-cannot-resolve)) |
| `reason partial-fix`: the fixer fixed some findings, and AutoForge pushed its commits | do what the fixer asked for the findings it left, then `unblock`: a fresh `REVIEW` round of the pushed commit, with every finding of the round to re-check. If `unblock` refuses because the agent worktree holds uncommitted work or a later commit, move that work out of the worktree, then unblock again. Do not push the fixer's commits by hand ([A fixer that fixed some findings and needs you for the others](usage.md#a-fixer-that-fixed-some-findings-and-needs-you-for-the-others)) |
| `reason agent-blocked`, and the reason says the fixer marks a finding `blocks_publication`: nothing was published | do what the fixer asked for (a PR description or a comment the run does not offer, say), then `unblock`: the fixer is launched again and continues from its commits, which stayed in the agent worktree ([A fixer that fixed some findings and needs you for the others](usage.md#a-fixer-that-fixed-some-findings-and-needs-you-for-the-others)) |
| `unblock` refuses `REVIEW` because the agent worktree holds uncommitted work or a commit the PR does not | move that work out of the worktree yourself (commit it elsewhere, or copy and remove it) and detach the worktree at the commit the message names, then unblock again; AutoForge never discards it |
| an acceptance action or operator actions | [The run waits for you](#the-run-waits-for-you-acceptance-and-operator-actions) |
| a replan transaction | [A replan](#a-replan) |

The full list of what each phase blocks on, and how to leave each, is in
[Running the remote workflow: BLOCKED](usage.md#blocked-fix-the-cause-then-unblock).

`autoforge unblock --reason "<what you did>"` asks the controller to decide
again from live GitHub. It either re-enters the one phase that inspection
supports and exits 0, printing `continue with: <the resume command>`, or
refuses, leaves the run `BLOCKED` with nothing written and exits 1. No agent
runs until `resume`. The reason is recorded in the state and the run log,
and is never the evidence the decision rests on: a refusal means GitHub
still does not show what the controller needs. `unblock --dry-run` reports
the decision without writing anything.

## The run waits for you: acceptance and operator actions

A fixer that resolved a finding with text on an issue cannot post it. The
run blocks before anything of the `FIX` plan is published: the follow-up
issues and the push of the fixer's commit wait for the comment. The agent
worktree holds the unpushed commit, so do not reset or remove it.

Each way out is one `unblock`, which needs `--reason`, followed by
`resume`. An `unblock` with `--approve-action`, `--decline-action` or
`--bind-evidence` that succeeds has already left `BLOCKED`: run `resume`
next. Another `unblock` would exit 2, since the run is no longer `BLOCKED`.

- **An acceptance action** (`A-…`, a comment on the run's own issue that
  the controller posts once you approve it). Read the exact bytes with
  `autoforge status --action A-…`, then do one of:
  - approve it: `unblock --approve-action A-… --reason "..."`, then
    `resume`, which posts it, reads it back and pushes;
  - post exactly those bytes on the issue yourself, then
    `unblock --reason "..."` and `resume`, which adopts your comment;
  - decline it: `unblock --decline-action A-… --reason "..."`, then
    `resume`, which runs the fixer again with your reason in its prompt.

  See [BLOCKED on an acceptance action](usage.md#blocked-on-an-acceptance-action).
- **Operator actions** (`X-…`, comments on another issue, which the
  controller never posts). Each action needs a comment on its target:
  post its exact payload with
  `autoforge status --action X-… | gh issue comment <target> --body-file -`,
  or bind a comment already there. Then do one of:
  - when you posted every one: `unblock --reason "..."`, then `resume`;
  - when you bind any:
    `unblock --bind-evidence X-… <comment URL> --reason "..."` (one pair
    per bound action, repeatable), then `resume`;
  - to withdraw them instead: `unblock --decline-action X-… --reason "..."`
    (repeatable, up to the 16 declines a review round records; `status`
    names no more than are left, and the others are withdrawn with them),
    then `resume`, which runs the fixer again.

  See [BLOCKED on operator actions](usage.md#blocked-on-operator-actions).

## State unchanged: an agent launch failed

Every agent failure that leaves the phase unchanged (a timeout or loop
kill, a failed exit or provider failure, an agent that could not be
started, a malformed result that is not corrected) ends the same way:

```text
autoforge: error: agent 'analyze_execute' made no progress for 1800s (last activity 08:31:02 UTC) and was killed. The limit is set by profiles.analyze_execute.idle_timeout_seconds
State unchanged.
  worktree:  /home/me/code/.worktree/159   (3 uncommitted paths)
  logs:      .autoforge/AutoForge-issue-159/logs/af-20261006T101500Z-3f2a9c/001-analyze_execute-1/
  resume:    autoforge --config autoforge.yaml --state-dir .autoforge/AutoForge-issue-159 resume
Inspect the real Git/GitHub state first; 'resume --dry-run --max-steps 1' with the same flags shows the profile, limits and worktree it will use.
```

- `worktree` is the issue's agent worktree, with the number of paths
  `git status` reports there as changed or untracked: what the attempt
  left behind. The count is left out when that read fails. AutoForge
  leaves those changes where they are, and the next launch of a phase
  that writes (`ANALYZE_EXECUTE`, `FIX`, `REPLAN_REEXECUTE`) is told
  about them: its prompt names the worktree's branch and `HEAD` and lists
  each change's status code and path (at most 50, never file content),
  and asks the agent to inspect them and then continue from them or
  discard them deliberately, saying which. The invocation's
  `request.json` records what was found (`metadata.worktree_state`), or
  why the read failed, in which case the prompt describes nothing.
- `logs` is the failed launch's step directory (its progress, output and
  error).
- `resume` repeats the `--config` and `--state-dir` this command was
  started with, as you typed them; run it from the same directory. A bare
  `resume` after a run started with them finds no run (no `--state-dir`)
  or would run on the built-in defaults (no `--config`): another model,
  other limits and another worktree. A run refuses that: see
  [the configuration a run was recorded under](usage.md#the-configuration-a-run-was-recorded-under).

What the controller already did before it gave up:

- **A malformed `CONTROL_RESULT`** from an agent that exited 0 is retried
  with a correction prompt (`execution.max_correction_attempts`, default
  once): the message says `did not return a valid CONTROL_RESULT after <N>
  attempt(s)` once that budget is spent. The controller reads the block
  only from the end of the agent's final reply, never from a command's
  output or a file, and the correction prompt quotes the end of the refused
  reply (its last 4,000 characters, redacted, fenced as untrusted data)
  after the controller's diagnosis, so the new session can see what the
  previous one said it had done; it still checks that against the
  worktree. The correction's `request.json` records the quote's sizes
  (`metadata.correction_reply`), its `prompt.md` the quote as sent. A
  `resume` after a crash or a spent correction budget quotes nothing.
- **No correction or relaunch** is launched when the refused launch may
  have left a process running: the error then says so
  (`Not re-invoked: a process the launch started may still be running`,
  followed by which one). Stop that process before `resume`.
- **A transient provider failure** is relaunched inside the step, at most
  twice ([Provider errors](#provider-authentication-model-and-api-errors)).
- **An idle timeout, or an exit the adapter typed as result-less**, is
  relaunched once per step by the running `run` or `resume`
  ([Automatic recovery](#automatic-recovery-one-relaunch-per-step)). If you
  see the message above, that relaunch was refused, or already spent: its
  last line says `Automatic recovery (decision <n>): relaunch refused
  (<reason>)` and why. Any other non-zero exit, a hard runtime limit, a
  loop kill, a provider's usage limit or a verification failure is not
  retried automatically.

Then look at the worktree (the agent may have committed, or left changes)
and at the PR, read the step's `stderr.log` and `error.txt`, fix what
failed, and run the printed `resume`. It starts a fresh agent session with the same prompt, and the
re-entry reads GitHub first, so work that already landed is adopted, not
repeated ([Workflow: re-entering a phase](agent-guides/workflow.md#re-entering-a-phase)).
Each `resume` that launches counts one step toward
`workflow.max_total_steps`, and so does each correction or transient
relaunch inside a step: every agent launch is charged before it starts, and
a relaunch with no step left stops in `BLOCKED` (`step-budget`) instead.

## Automatic recovery: one relaunch per step

Within a running `run` or `resume` (and a scheduler worker), the controller
relaunches a failed agent step on its own, once, when its fixed rule allows
it (ADR 0012 D11, #434). `step` never does, and nothing runs in the
background between commands. The rule reads typed facts only, never the
error's text:

- **Relaunched:** an agent killed at its idle limit, and an agent CLI that
  died inside a running session before delivering any result, as its
  adapter typed it (Claude Code's `stream-json` stream: the CLI's `init` and
  a tool call of the model's, then no result record).
- **Never relaunched:** a maximum runtime or a loop kill, a provider's usage
  or rate limit (`stop: resumable_error (reason provider-usage-limit, ...)`),
  also when a limit killed the CLI after it had reported the limit, a
  failure the provider had reported before a limit killed the CLI (an
  authentication or permission refusal, a protocol violation, an error
  result: `failed-before-limit`, the error saying `Its provider had already
  failed the run when the limit killed it (...)`), a
  request for your decision, an untyped exit (an empty stream among them:
  a CLI that failed to authenticate, to load its configuration or to write
  to a full disk prints nothing on stdout, and stderr is never read for
  this; and a Claude Code CLI that reported a model API error and exited
  without its result, the error saying `exited without a result event,
  after reporting API error <status>`), a result refused after its
  corrections, a
  GitHub failure or drift, a failed verification, and anything unknown.
- **Refused even then:** when a process the launch started may still be
  running, or the platform could not look for one it left outside its
  process group (`orphans_unchecked`, a host with no child subreaper)
  (`process-may-survive`), when the failed launch's output holds a
  complete `CONTROL_RESULT` the controller did not accept (`result-delivered`:
  a relaunch would throw it away; the error's line `its output was not
  accepted as the step's result (<reason>: ...)` and `execution.json`'s
  `delivered_result` say why: see "The agent replied, then was killed or
  exited badly"), when the step already used its one
  automatic relaunch,
  whatever failed then (`allowance-spent`), when `workflow.max_total_steps`
  (`step-budget`) or this command's `--max-steps` (`invocation-limit`) has no
  step left, or when a worker was asked to stop (`stop-requested`).

A relaunch prints the failed step as one outcome
(`ANALYZE_EXECUTE -> ANALYZE_EXECUTE: ... Automatic recovery (decision 1):
relaunch allowed: idle-timeout ...`), then the next step re-enters the phase
exactly as `resume` would, reading GitHub first. It counts one step toward
`workflow.max_total_steps`, like your own `resume`. Every decision, relaunch
or refusal, is saved in the state, written to the run log
(`<PHASE>-auto-recovery`) and posted as a comment on the PR, or on the
issue before there is a PR, headed `AutoForge automatic recovery`. If either
cannot be completed, nothing is relaunched, and your next `run`, `resume` or
`step` completes it first, once (a crash in between neither loses nor
repeats it), and executes nothing until it has:

- the run log refusing the record, or GitHub not answering, stops the
  command with the phase unchanged; fix the cause and `resume`;
- a conclusive GitHub failure (`github-read-failed`), or a comment in
  conflict (`effect-conflict`: a second comment carrying the decision's
  marker, or one whose text was edited), enters `BLOCKED`, naming the target
  and the marker. Remove the comments that are not the controller's text
  (or restore it), then `unblock`; the next command adopts the comment or
  posts it once.

`status` shows the step's allowance and its decisions under `Automatic
recovery`, with any record not yet complete.

After a refusal, recover as for any failed launch above. A step whose
automatic relaunch is spent is not refilled by `resume`, a crash or
`unblock`; a phase change starts a new step with a fresh one.

Each `resume` of yours still launches the step again, with its usual
corrections and transient retries, and no automatic relaunch after it: the
rule bounds what the controller does on its own, not how often you resume.
`workflow.max_total_steps` is the bound on every launch of the run, the
ones you resume included, since each launch is charged as one step before
it starts.

## The agent replied, then was killed or exited badly

An agent can deliver its whole final reply and still end badly: its CLI
exits with a failing status, or hangs after the reply until its idle limit
or maximum runtime kills it. The controller then takes the reply as the
step's result, without a relaunch, only when everything is proven (ADR 0012
D12, #479): the provider's protocol shows the reply ended the run, with no
tool call left open and nothing written after it, a later turn included
(Claude Code's `stream-json` and Pi's RPC can; Pi's is read through its
shutdown, and its `execution.json` summary counts `open_tool_executions` and
`records_after_settled`; OpenCode and Claude's `text` output cannot, so
theirs is never taken), every `CONTROL_RESULT` block in it says
the same thing, it was not cut at the capture bound, no limit but the idle
limit or the maximum runtime killed it, nothing the agent started may still
be running, and the reply passes every check a clean exit's reply passes.
The reply is then provisional: it is saved in the run's state before the step
goes on from it, and accepted only once the step's own checks after it (your
checkout unmoved, the PR still the run's, the phase's verification) have
applied it: the verification saved the plan it turned the reply into, even
if the step then stopped (a review posted at the last allowed round stops
at the round cap and was accepted). The step's outcome then starts with `The
agent was killed at its idle limit after delivering its complete final
reply ...` (or `exited with a failing status ...`) and says whether it `was
accepted`, or `was not accepted` because the step ended without applying it
(why follows). The run log keeps both: the launch's `execution.json` says
`provisional` under `delivered_result`, and the step's own record
(`<PHASE>-delivered-result`) says `accepted`, or `not-accepted` with the
stop's code or the phase the step moved to.

If the controller is interrupted after it kept such a reply and before the
step concluded (a crash, `Ctrl-C`, GitHub not answering), the next `resume`
checks the kept reply again and goes on from it without running the agent
again; the error you saw says `is kept in the run's state`. If the
interruption came after the step had saved the plan it made from the reply
(a PR create or a review comment GitHub did not answer, say), the reply was
already accepted: the error says `so the reply was accepted`, and `resume`
completes that plan from the journal and records the acceptance, without
checking the reply again or running the agent. Whichever step settles a kept
reply writes its `<PHASE>-delivered-result` record, once. When the kept
reply no longer passes its checks (a commit landed in the worktree after it,
or the PR moved: its HEAD, its base branch or the merge base its diff is
computed from), the run stops in `BLOCKED` (`control-result-invalid`) with
nothing launched or published: inspect the worktree and the PR, then
`unblock`, which launches the agent afresh.

Otherwise the failure stands, with a line saying why the reply was not
taken: `its output was not accepted as the step's result (<reason>: ...)`.
The reasons are `limit`, `survivor`, `orphans-unchecked`, `no-reply`,
`no-block`, `incomplete-block`, `conflicting-blocks`, `truncated` and
`checks` (the reply went to the checks and they refused it: another issue,
a malformed result, a HEAD that moved after the reply). The step's
`execution.json` holds the same under `delivered_result`. Such a reply is
never corrected and never relaunched over (`result-delivered` above): read
the step's `stdout.log` and the worktree, then `resume` to run the step
again.

## An agent was killed: idle timeout, maximum runtime, loop

The error names the limit that fired and the configuration key that set
it: `... made no progress for 900s (last activity 08:31:02 UTC) and was
killed. The limit is set by execution.default_idle_timeout_seconds`, or
`... reached its 7200s maximum runtime and was killed. The limit is set by
profiles.analyze_execute.max_runtime_seconds`. The step's `execution.json`
says the same in `timeout_limit` (`idle`, `max_runtime` or `loop`) and
`ended_by`, with both configured values and `last_activity_at`.

- **An idle timeout** says that nothing reached the controller for that
  long, not why. Read
  [Reading an idle timeout](usage.md#reading-an-idle-timeout) before
  raising the limit: a test suite run in the background past the limit,
  a silent tool call and a dropped OpenCode connection each call for
  something different, and a higher limit also lets a hung agent hang
  longer.
- **The maximum runtime** (`max_runtime_seconds`, unset by default) is the
  only wall-clock bound on an agent that keeps producing output
  ([Agent limits](usage.md#agent-limits)).
- **A loop kill** (`was killed: the same 2-step action cycle (Bash, Read)
  repeated 8 times ...`) means the agent kept repeating the same actions
  with nothing new in between. Look at the worktree and the PR as after a
  timeout; a loop that comes back on every attempt usually means the task,
  or a flaky command the agent keeps re-running, needs a person. Raising
  the thresholds is the last resort ([Loop detection](usage.md#loop-detection)).

A limit is part of the configuration the run was recorded under. After you
raise it, `resume` refuses (exit 2) and names the change; repeat it with
`--accept-config-change` to continue under the new limit
([The configuration a run was recorded under](usage.md#the-configuration-a-run-was-recorded-under)).

## Provider authentication, model and API errors

An agent CLI that cannot authenticate, or a model it cannot use, fails the
launch like any other failed exit: the message, then `State unchanged.`
The CLI's own words are in the message's `stderr tail:` and in the step's
`stderr.log`.

| CLI | How it reads | What it usually means |
|---|---|---|
| Claude Code (`output_format: stream-json`, the default) | `agent '<profile>' failed: claude: the run ended in an error (subtype ..., terminal_reason api_error, api_error_status <status>): <the CLI's message>` | 400, 401, 403 or 404: the request, the credential or the model; 429: a usage or rate limit, possibly a plan's, which resets hours later (`provider limit: claude: API error 429`, stop `provider-usage-limit`). 408 and 5xx (529 is overloaded) are transient, once the CLI's own retries are spent. A refused or dropped connection (`api_error: connection_failed`, which a wrong `ANTHROPIC_BASE_URL` gives too) has no status and is not transient |
| Claude Code (`output_format: text`) | `agent '<profile>' exited <N>. stderr tail: ...` | no stream to classify: read the stderr tail |
| OpenCode | `agent '<profile>' exited 1. stderr tail: ...`, OpenCode's `Error:` line among it | the credential, the model or the provider OpenCode was given. `Error: The usage limit has been reached` is the provider's usage limit (`provider limit: opencode: ...`, stop `provider-usage-limit`). For an `openai/*` model, exits whose errors are all `WebSocket closed with code 1000`, `WebSocket closed with code 1008` or OpenAI's generic `server_error: An error occurred while processing your request. ...` are transient |
| Pi | `agent '<profile>' failed: pi: the auth preflight refused the launch: status <status>, provider '<provider>', reason <reason>: <remedy>` | Pi holds no usable sign-in for the model's provider; the reason is one of [`doctor`'s Pi rows](pi.md#doctors-pi-rows), with its remedy |
| Pi on an API key (`require_oauth: false`) | `pi: prompt rejected before acceptance`, `pi: model error after acceptance` | a missing or invalid key, or a model the key cannot use: no preflight runs on this route ([DeepSeek on an API key](pi.md#deepseek-on-an-api-key)) |

**Transient failures are relaunched inside the step.** A launch its adapter
reports as transient (today the OpenCode `openai/*` errors and the Claude
Code statuses above) is relaunched at most twice per step, each time after
re-reading GitHub. That includes an OpenCode session that recovered from
such an error and printed a result: OpenCode exits 1 once it has printed
the error, and a result from a failed exit is not read. A transient failure's `error.txt` says `(transient:
...)`, and when the step stops relaunching, the message says why (`not
relaunched: this step already relaunched it 2 time(s), the bound of 2`,
or that a process the launch started may still be running). Any other
failure is not relaunched in the step. A usage or rate limit (a 429, or
OpenCode's usage-limit error) is never relaunched, in the step or by
automatic recovery: it stops with `provider-usage-limit` and waits for your
`resume` once the limit has reset, which the provider did not say when.

To recover: sign the CLI in, or fix the profile's model or provider in the
configuration, run `autoforge doctor` (it checks that each CLI is there,
and Pi's credential, without launching an agent), then `resume`. A changed
provider, model or effort is a change of the recorded configuration, so
that `resume` needs `--accept-config-change`.

## The process was interrupted

What happens depends on how the controller was stopped:

- **`Ctrl-C`** in the terminal running `run`, `step` or `resume`: before
  it exits, the controller tries to end the agent's process group and, on
  Linux, the processes the launch orphaned (SIGTERM, then SIGKILL, each
  with a short grace), and Python prints a traceback ending in
  `KeyboardInterrupt` (exit 130). That attempt is bounded, and it can leave
  work running
  ([ADR 0002 §4b](adr/0002-executor-nothing-outlives-the-invocation.md#4b-amendment-processes-that-leave-the-group-132)):
  a process stuck in the kernel can outlast the SIGKILL; a descendant that made
  itself a subreaper, and anything handed to a service manager or another
  session's process (`systemd-run`, `at`, a container runtime, an SSH
  host), is out of its reach; off Linux, so is a process that left the
  group (`setsid`); and a second `Ctrl-C` cuts the teardown short. The
  interrupted launch's records do not say whether anything survived.
- **`kill` (SIGTERM), a closed terminal (SIGHUP) or `kill -9`**: the
  controller ends at once and does not stop the agent. The agent runs in a
  session of its own, so it, or what it started (a test suite, a server),
  can keep running in the issue's worktree: it holds no GitHub credential,
  so it pushes nothing, but it can go on changing the worktree.
- **A reboot** ends both.
- **A closed laptop** suspends both. What follows when it wakes is not
  verified ([Known limitations](#known-limitations)); if the run stopped,
  it stopped in one of the ways this guide describes, and recovers the
  same way.

Whatever stopped the controller, look for what is still running before
you `resume` or remove the worktree: an agent CLI process (`claude`,
`opencode`, `pi`), or any process whose working directory is the issue's
worktree or lies under it (on Linux, `ls -l /proc/<pid>/cwd`), such as a
test suite or a server the agent started. Stop it, or let it finish. Work
the agent handed to a service manager or another host does not show up
this way; if its task could have started some, check there too. A
`resume` next to a survivor runs a second agent in the same worktree.

The lock is released by the kernel when the controller's process ends, so
there is no lock file to remove. Then run `autoforge status` (with the
run's flags) to see the phase, and `resume`.
The state is written atomically, a launch is recorded before the agent
starts, and every phase that launches an agent reads its journal and
GitHub first, so work already done (an open PR, a review comment the
controller posted, a pushed fix) is adopted or completed rather than
repeated
([Workflow: re-entering a phase](agent-guides/workflow.md#re-entering-a-phase)).
What the interrupted agent left uncommitted in the worktree is handed to
the next launch, as after a failure
([State unchanged](#state-unchanged-an-agent-launch-failed)).

Two cases resume in a particular way:

- **A validation command was running.** The next `step` or `resume`
  records it `INTERRUPTED` and runs it again when its phase does; the third
  interruption of one definition for the same candidate blocks the run.
- **A replan was running.** See [A replan](#a-replan).

## resume, unblock or a new run

| The run is | Run |
|---|---|
| in a working phase (`INITIALIZING`, `ANALYZE_EXECUTE`, `REVIEW`, `FIX`, `REPLAN_REEXECUTE`, `MERGE`, `UPDATE_EPIC`) | `resume` (or `step` for one step) |
| `READY_FOR_MERGE` | nothing: a human merges the PR. `resume` and `step` read the PR from GitHub first: at the reviewed revision, `resume` re-prints the banner and exits 0 and `step` exits 1 with the merge-gate message; a PR someone pushed to since the review goes back to `REVIEW` of the new head, and `resume` runs that review; a PR GitHub answers without a state, or `OPEN` without a HEAD or base, exits 1 with nothing changed. A scheduler's issue: `epic recheck <EPIC URL> <n>` makes the same read (while no scheduler runs), then `epic resume` reviews the new head ([`epic recheck`](usage.md#epic-recheck)). With `safety.allow_merge: true`, `resume --allow-merge` runs the controller's pre-merge verification ([READY_FOR_MERGE](usage.md#ready_for_merge-a-human-merges-unless-the-gate-is-open)) |
| `BLOCKED` | fix the cause, `unblock --reason "..."`, then `resume` |
| `FAILED` or `DONE` | a new run ([Starting over](#starting-over)) |

`--accept-config-change` is for `step`, `resume` and `unblock` when the
configuration differs from the one the run was recorded under: its profile
routing (provider, model, effort, limits) or its agent worktree root. It
does not apply to a run pinned to a removed `sandbox.mode`
([The outer sandbox](#the-outer-sandbox)). Without it the command
exits 2, names each change and writes nothing; with it the change is
written to the run log first and becomes the run's configuration. Bounds,
the merge gate, the environment allow-list and the rest may change without
it ([The configuration a run was recorded under](usage.md#the-configuration-a-run-was-recorded-under)).

### Starting over

`autoforge run --epic ... --issue ...` replaces a `BLOCKED`, `FAILED` or
`DONE` run without asking, except a `BLOCKED` or `FAILED` one that owns a
PR or holds operator actions, which needs `--force`. A run in any other
phase needs `run --force`. Replacing a run replaces `state.json`: its review
history, its loop-bound counts, its replan count and its validation records
go with it, so read `status` first. Its run logs and worktree stay, and so
does everything it posted on GitHub.

A run owns a PR once its state is bound to one, or its saved plan may have
opened, adopted or taken one over before binding it. The state alone
decides, so a PR closed or merged since still counts. Plain `run` refuses
such a run with exit 2 and changes nothing (#483). This is the refusal for
a run that posted its round-1 review and then stopped in `FIX`, the case
#483 recorded:

```text
autoforge: error: existing run <id> in phase BLOCKED owns PR <url> — 'unblock' and then 'resume' continue it (see 'status'), or use 'run --force' to discard the run (the PR stays on GitHub, and while it is open its marker, naming run <id>, stops a new run of the issue at it ('pr-owner') until 'unblock --take-over'; its review comments on PR <url> stay on GitHub too, and a new run inherits none of its rounds: after taking that PR over, the new run reviews it from its own round 1, and a round-1 review comment of run <id> for the revision it reviews stops it ('unjournaled-write') until that comment or its marker is removed)
```

The refusal says `owns` only for what the controller read back: the PR
the run is bound to, the replacement its replan journal verified, or a
write whose read-back matched. A write that was sent and never read back
may not have landed. The refusal then says the run `may own` the PR (`a PR
from <branch> in <repository>` when the write was to open it), and that
the PR stays, marked, only if the write landed. Check the PR on GitHub.
The same holds for a review comment that was sent and never read back.

For a `BLOCKED` run, `unblock` and `resume` continue the run that owns the
PR, with its review history and journal. A `FAILED` run, or a `BLOCKED` one
with a replan journal or pinned to a removed `sandbox.mode`
([The outer sandbox](#the-outer-sandbox)), cannot be continued, and the
refusal says so.
`run --force` replaces either and prints the same account of what it leaves
on GitHub before it saves the new run.

The new run's `ANALYZE_EXECUTE` does not adopt the open PR carrying the
issue's `ai-implementation` marker: the PR names the run that owned it, and
the new run has no record of it (#414). It blocks (`pr-owner`), without
running the implementer, and names `unblock --take-over`. Close the old PR
first if you want a fresh implementation. To continue it, stop the run
that drove it, then take it over
([Taking over a PR another run owns](usage.md#taking-over-a-pr-another-run-owns)).
Two such PRs block either way.

After the take-over, the new run reviews the PR from its own round 1, with
none of the old run's rounds or findings. If the old run's round-1 review
comment is for the revision the new run reviews, as it is when the old run
stopped after round 1 and nothing has moved the PR since, the new run
stops there too (`unjournaled-write`, ADR 0004 D9.6): its journal does not
hold that comment, and the controller never adopts or duplicates a comment
it did not journal. Once you are sure the old run is gone, delete that
comment or its marker, then `unblock`. `unblock` and `resume` on the old
run avoid both stops.

## Stopping a run safely

A standalone run has no stop command (`epic stop` is the scheduler's).
Press `Ctrl-C` once in its terminal: the controller tries to end the agent
and what it started before it exits, and the phase stays where it was for
`resume`. That attempt can leave a process running, so look for one and
stop it before you `resume` or remove the worktree
([The process was interrupted](#the-process-was-interrupted)). To stop at
a step boundary instead, run it a step at a time (`step`, or
`resume --max-steps N`).

Whatever stopped it, this is what is left, and AutoForge removes none of
it:

| What | Where | What becomes of it |
|---|---|---|
| the run | `<state dir>/state.json` | stays in its phase; `resume` continues it, a new `run` replaces it |
| logs and read context | `<state dir>/logs/`, `<state dir>/read-context/` | kept |
| the agent worktree | `<repo>/.git/autoforge/worktrees/<n>` | as the last agent left it, uncommitted work included; never deleted, moved or pruned: `git worktree remove` it once the issue is done and nothing still runs in it |
| sandbox directories | `<repo>/.git/autoforge/sandbox/<n>/`: an SDK provider's per-issue state, and what an enforced launch left there before #682 | kept; remove them with the worktree |
| the branch and the PR | GitHub: `autoforge/<n>` and its PR, review comments, follow-up issues | stay open. The controller closes a PR only when a replan replaces it, and deletes a head branch only after merging it itself with `merge.delete_branch` |
| local branches | none | the controller creates none (agents commit on a detached `HEAD`; the controller pushes to the remote branch) and deletes none |

To abandon an issue: close its PR on GitHub (and delete its branch if you
like), stop anything still running in its worktree, remove the worktree,
and start the next issue with `run --force` (a plain `run` refuses a
stopped run that owns a PR, even a closed one, and a run in a working
phase).

## Another controller holds the lock

`another AutoForge controller holds <repo>/.git/autoforge/controller.lock
— refusing to run concurrently on the same repository (an AutoForge
scheduler or its surviving workers may hold it)`, exit 2, nothing written.
One lock covers the whole checkout: every state directory, every
subdirectory and every linked worktree of it. (Two separate clones of one
repository are not coordinated.) It is held by:

- another `run`, `step`, `resume` or `unblock`, in any terminal;
- an `epic run`, `epic resume`, `epic archive` or `epic recheck`, for its
  whole life; or
- a scheduler's worker that survived its scheduler, until it exits.
  `epic status <EPIC URL>` lists the workers that hold their run lock.

Wait for it, or stop it (`Ctrl-C` in its terminal; `epic stop` for a
scheduler). Never delete the lock file: the kernel releases the lock when
the holder's process ends, `kill -9` included, and nothing ever needs
cleaning up. `controller.lock` holds the PID of the last controller that
took it, which is not cleared when it exits, so check that the PID is still
an `autoforge` process before acting on it.

An issue that belongs to a parallel EPIC scheduler (its namespace holds a
state or an open claim, or a live worker holds its run lock) is refused by
`run`, `step`, `resume` and `unblock`: `'<command>' refuses issue <issue>:
<why>. Only the parallel EPIC scheduler continues an issue its namespace
owns ('autoforge epic resume', inspected with 'autoforge epic status');
'autoforge epic archive <epic> <n>' releases it to a standalone run.
Nothing was written.` (exit 2).

Other lock messages:

- **`cannot derive the controller lock: <dir> is not inside a git
  repository`**: `run`, `step` and `resume` must run inside the checkout of
  the issues' repository.
- **A lock entry that is not a regular file with a single name**
  (`LockError`, exit 2): a link, a FIFO or a hard-linked file at
  `.git/autoforge/controller.lock`; the message says what to remove
  ([State and recovery: locking](agent-guides/state-and-recovery.md#locking)).
- **A shared git operation that waited too long** for
  `.git/autoforge/git.lock` (a fetch, the agent worktree's creation, the
  import of an agent's objects) is reported as that operation's failure;
  `resume` tries again.

## When someone changed something on GitHub

The controller verifies on GitHub before it advances, and blocks on what it
cannot account for. What happens when a person, or another tool, changed
something under a run:

| What changed | What the controller does | What to do |
|---|---|---|
| someone pushed to the PR branch | in `FIX` and `READY_FOR_MERGE`, and with the merge gate open in `MERGE`: back to `REVIEW` of the pushed head at the next `step` or `resume`, not a block (a scheduler's issue settled at `READY_FOR_MERGE`: at `epic recheck`). In `ANALYZE_EXECUTE`: `BLOCKED` on a push it did not record | nothing (in `READY_FOR_MERGE`, `resume`; for a scheduler's issue, `epic recheck <EPIC URL> <n>`, then `epic resume`); or inspect the branch, then `unblock` |
| the PR was retargeted, or its base rewritten | back to `REVIEW` | nothing |
| the PR was closed | a step that needs it refuses with `PR <url> is CLOSED; the workflow only operates on OPEN PRs` (exit 1), with the phase unchanged and nothing published; `unblock` of a `BLOCKED` run refuses: `the controller will not choose between reopening it and reimplementing the issue` | reopen it, then `resume` (or `unblock`); or [start over](#starting-over) |
| the PR was merged by hand | with the gate closed, the run stays `READY_FOR_MERGE`. With the gate open, `resume --allow-merge` counts a merge at the reviewed revision once, and blocks on one at another revision (`the controller never reviewed the merged change`) | with the gate closed, start the next issue with `run --force`; a block on an unreviewed merge is yours to inspect |
| the PR has merge conflicts | with the gate open: `BLOCKED`, `PR <url> has merge conflicts (mergeable=CONFLICTING)` | resolve them on the PR branch; `unblock` then decides `REVIEW` of the new head |
| a comment carrying a controller marker, or a second PR carrying the issue's marker, appeared | `BLOCKED`, naming it: the controller never adopts, edits or duplicates an object it did not write | delete the comment or its marker, or close the PR that is not the issue's, then `unblock`. For a review comment, first read what `status` reports under the reason (#416): a state directory of this checkout that journaled it, and the commits made after it. Another controller's review is not deleted ([`REVIEW` blocks](usage.md#blocked-fix-the-cause-then-unblock)) |
| the PR's `ai-implementation` marker names another run, names none (a PR opened before #414), or is gone or unreadable | `BLOCKED` (`pr-owner`) at the run's next step, before the agent's result is applied, before a review comment is posted, between `FIX`'s writes or at the merge gate, or, for a run waiting at `READY_FOR_MERGE` with the gate closed, at the next `resume` or `epic recheck`, with nothing more sent; a plain `unblock` refuses. A fresh run blocks the same way on any marked PR it has no record of | stop the other controller, then `unblock --take-over <PR URL> --reason "..."` and `resume`, which writes this run into the marker, reads it back and continues in `REVIEW`, or, for a run stopped partway through a `REVIEW` or `FIX` step, finishes that step's recorded writes. On `effect-conflict` (the body changed after `--take-over` read it, or the PR stopped qualifying), inspect the PR: run `--take-over` again if the marker names another run or no run, or a plain `unblock` if it already names this run or the PR was merged or closed. A push stopped by a PR another run owns on its branch, or a PR this run has no record of whose marker names this run, takes a fresh run instead, whose `--take-over` takes the PR ([Taking over a PR another run owns](usage.md#taking-over-a-pr-another-run-owns)) |
| an earlier version blocked on the controller's own PR, issue or comment whose text held a character like `\u001b` (#327) | the read-back now reads the exact text from GitHub | `unblock`; nothing is written again |
| a create read-back reports HTTP 404 for an object already seen through `gh` (#329) | the bounded retries could not establish whether the object matched; a REST access gap can look like propagation lag | `resume` for a fresh listing; check REST access if it persists |
| the replacement PR's exact read reports a credential failure (#329) | the K7 attempt stays in the replan journal; the source PR is not closed | check the `exact read (api.github.com)` row in `autoforge doctor`, restore access to the repository, then `resume`, not `unblock` |
| an earlier version would not verify an operator comment that held its payload byte for byte, because the payload held text like `\u001b` (#328) | the comment is now judged on its exact text from GitHub | `unblock` |
| the EPIC body, whose text holds a character like `\u001b`, was edited while `UPDATE_EPIC` read it, twice in a row | `BLOCKED`, ``the body of EPIC <url> changed between `gh`'s read and its exact read, 2 times in a row``: no agent launched, nothing written ([`gh`'s sanitizer and the exact read](agent-guides/github-safety.md#ghs-sanitizer-and-the-exact-read-327)) | let the edits settle, then `unblock` |
| an operator comment was edited while REVIEW's read context read it | the reviewer's `operator-evidence.md` says the comment changed while it was read, and quotes no body | nothing; the next review reads it again |
| the issue was moved under another parent, or detached from its EPIC, after its run started | nothing: the run keeps the EPIC it recorded when it was created, and `status` shows that one, with a warning when GitHub names another parent ([Which EPIC a run records](usage.md#which-epic-a-run-records)) | before the run reaches `UPDATE_EPIC`: stop it at `READY_FOR_MERGE` (gate closed) or leave it `BLOCKED`, then `rebind-epic` to the new parent ([Rebinding a run to its issue's parent](usage.md#rebinding-a-run-to-its-issues-parent)); a detached issue keeps its recorded EPIC |
| the checkout the controller runs from moved while an agent ran (a commit, a reset, a branch switch) | `BLOCKED`, with the drift in the reason, nothing rolled back, and `checkout:`, `unblock:` and `resume:` lines carrying the run's flags | inspect the checkout and the agent's GitHub work, then run the printed `unblock`, then `resume` |

A run blocked because its checkout moved ends its reason with where to
look and what to run, already carrying the run's flags:

```text
  checkout:  /home/me/code/AutoForge
  unblock:   autoforge --config autoforge.yaml --state-dir .autoforge/AutoForge-issue-159 unblock --reason '<what you found>'
  resume:    autoforge --config autoforge.yaml --state-dir .autoforge/AutoForge-issue-159 resume
Inspect the checkout and the agent's GitHub work first: 'unblock' re-inspects GitHub and re-enters a phase, and only then does 'resume' continue the run.
```

The full catalogue of what each phase blocks on is in
[Running the remote workflow: BLOCKED](usage.md#blocked-fix-the-cause-then-unblock).

## Messages

The messages below are AutoForge's own refusals, grouped by subject.

### Credentials and the agent environment

- **"refusing to launch: a process AutoForge launches would be handed a
  GitHub or git credential":** the message names the setting (for example
  a credential helper in the repository's git configuration, a remote URL
  with a token, a GitHub entry in `~/.netrc`, or the startup files of a
  login shell that change a variable such as `GH_TOKEN`). Nothing was recorded:
  remove the setting (`autoforge doctor` lists it too) and run the same
  command again. A config that fails to load because an allow-list key names
  a variable `gh` or git reads a credential from, or a `*` prefix that covers
  one: delete that entry, or name the variables you need. One that fails because
  an entry "is for repository commands alone" or "is for agents alone": a broader
  entry or a provider's own names would pass it to the other class too. Use a name
  nothing else passes, or list the same entry for both classes if both may have
  it ([Configuration: agent environment](configuration.md#agent-environment)).
- **"refusing to launch opencode: it would load the configuration of an
  organization connected to it":** OpenCode would load an organization's
  configuration, which may name an MCP server with a GitHub credential of
  its own, and nothing turns it off. Nothing was recorded: give AutoForge's
  OpenCode launches a database of their own (`OPENCODE_DB`, see
  [Configuration: agent environment](configuration.md#agent-environment))
  and run the same command again.

### The outer sandbox

The outer sandbox was removed in #682
([Security boundaries](security.md#there-is-no-outer-sandbox)).

- **"'sandbox.mode: required' is no longer supported"** (or `preferred`):
  the configuration names a removed mode. A command given that file exits
  2 having run nothing. `doctor` is the exception: it reports the file as
  a failed configuration row, still runs its checks that need no
  configuration (`git`, `gh` and its login among them), and exits 1. Set
  `sandbox.mode: disabled` or delete the key, and run the same command
  again.
- **"'sandbox.validation_network' is no longer supported"** (or
  `premerge_network`, `read_only_paths`): a key only an enforced launch
  read, refused as a removed mode is (exit 2, `doctor` exit 1). A
  configuration copied from an older `autoforge.example.yaml` sets all
  three. Delete them.
- **"run ... is pinned to sandbox.mode ..., a mode removed with the outer
  sandbox (#682)"** (exit 2, from `step`, `resume`, `unblock` and
  `rebind-epic` in every phase, their dry runs included, from
  `epic recheck` and from a scheduler's worker): the run
  was created under `required` or `preferred`. Nothing was written, and
  `--accept-config-change` does not apply. Abandon the run with the
  command the refusal and `status` print: `autoforge run --force --epic
  <EPIC_URL> --issue <ISSUE_URL>` for a standalone run, with the
  `--config` and `--state-dir` the refused command was given, or
  `autoforge epic archive <EPIC_URL> <ISSUE>` for an issue of a
  scheduler's namespace. Keep those flags: `--force` replaces the run of
  the state directory it selects, so without them it replaces another
  run and leaves this one. The run's pull
  request and branch on GitHub are left as they are: close or reuse them
  yourself.
- **"the agent was not launched: the strict import ... failed":** objects
  an earlier enforced launch left in the issue's private object directory
  that the controller cannot import. Inspect the directory
  ([below](#the-agent-worktree-and-its-objects)) before resuming.

### A record changed while an agent ran

`BLOCKED` with "records the controller relies on changed while the ...
agent ran": the state file, the configuration file, a local branch or the
worktree registry was different when the launch ended. The reason names
each one. The launch's result was not used, and nothing was rolled back.

- **You did it** (a commit on another branch, a branch deleted, a worktree
  added or removed, the configuration edited): run the printed `unblock`,
  then `resume`.
- **You did not:** the agent did, or something it started. Read the
  launch's log first. Put the configuration file back before any other
  command, because the next one reads it. A moved or deleted branch is at
  the commit the reason names (`git branch -f <name> <commit>`). For the
  registry, `git worktree list` shows what is registered and
  `git worktree repair` restores a pointer. `state.json` needs nothing:
  saving the stop replaced it with the state the controller held. A
  directory put in its place was first moved to
  `state.json.corrupt-<timestamp>` beside it; the reason names it, and you
  can delete it once you have looked. Then `unblock` and `resume`.
- **"... could be read before the launch and cannot be now"**: that part was
  not compared, and the changes named beside it are all the controller could
  see. Once you can read it again, look at its content yourself before you
  `unblock`. For a file, the message gives the sha256 it had before the
  launch.
- **"The checkout the controller is run from ... moved too"**: one stop for
  both. Put the checkout back as well before you `unblock`.
- **"The run log could not record this launch"**: repair the log directory
  too. The stop itself was saved.
- **"The stop was not saved"** (exit 2): the state directory could not be
  written, so the run is not `BLOCKED`. Repair the directory and what the
  message names, then do what it says about `state.json`: `resume` when the
  file is still the one the controller saved, [start over](#starting-over)
  when it is not, because the controller's own copy is gone. When the
  controller could not read the file it says so: compare
  `sha256sum state.json` with the value in the message to tell which it is.
- **"The stop was written, but a crash of this machine could still lose
  it"** (exit 2): the disk did not confirm the new `state.json`. Repair the
  filesystem and what the message names, then run `status`. If it shows
  `BLOCKED` with `record-drift`, `unblock` and `resume` as usual (`resume`
  alone refuses a `BLOCKED` run). If it shows anything else, the stop was
  lost: the message says whether to `resume` or to start over.

An agent's commits stay in the issue's worktree. `unblock` enters the phase
again and launches its agent, which finds them there.

### The agent worktree and its objects

- **"the agent worktree ... is not bound to the repository":** the
  worktree's `.git` file and the repository's worktree registry disagree
  (the worktree or the repository was moved, or something rewrote the
  pointer). The controller reads a worktree only through the registry entry
  that names it, so nothing was launched. Run `git worktree repair` in the
  repository (or `git worktree repair <worktree>`), then `resume`.
- **`BLOCKED`: "the private object directory ... has been tampered with":**
  an `info/alternates` file, a link or another entry no object store holds
  appeared in `<repo>/.git/autoforge/sandbox/<n>/objects`, or that
  directory, or one above it up to `<repo>/.git`, is not a real directory
  (a link, say) or cannot be checked. Nothing was read
  from it and nothing was published. Inspect it, remove what does not
  belong there, then `unblock` and `resume`. To look at an agent's commits
  while they are still only in that directory, read them through it
  without writing anything:
  `GIT_ALTERNATE_OBJECT_DIRECTORIES='"<repo>/.git/autoforge/sandbox/<n>/objects"' git -C <worktree> log`.
  The inner double quotes keep git from splitting a path that contains a
  `:`; inside them, write a `"` or a `\` of the path as `\"` or `\\`. The
  outer single quotes are the shell's, and end at a `'`: write a `'` of the
  path as `'\''` (close the quotes, an escaped `'`, reopen them), after
  git's escapes.

### The merge gate

- **Merge verification keeps saying "inconclusive":** checks still running,
  mergeability unknown or a transient GitHub failure; re-run
  `autoforge resume --allow-merge`. After `merge.max_verification_attempts`
  attempts the run is `BLOCKED`.
- **"whether GitHub merged the PR is still unknown"**, **"whether an
  earlier MERGE step of this run merged it is unknown"** or, at
  `workflow.max_total_steps`, **"is MERGED on GitHub ... and this run has
  not counted that merge"**: `gh pr merge` may have landed although the
  run counted nothing. `MERGE` says it, and so does the `READY_FOR_MERGE`
  that `unblock` sends such a merge to, which can stop the same ways.
  Check the PR on GitHub before starting a new run for the issue. To go
  on, fix what stopped the run (raise the bound that did, or give the
  credential the check access a refused checks read names), then
  `unblock`: a PR merged at the clean-reviewed HEAD goes to
  `READY_FOR_MERGE`, and `resume --allow-merge` reconciles and counts the
  merge once, without merging again.
- **A conclusive refusal** (a failing or missing check, merge conflicts, a
  PR that changes `safety.protected_merge_paths`, a review certificate that
  does not apply, check results the credential cannot read) is `BLOCKED`
  with the reason, never merged and never re-checked by itself
  ([READY_FOR_MERGE](usage.md#ready_for_merge-a-human-merges-unless-the-gate-is-open)).

### The state file

- **The state file is unreadable:** `run`, `resume`, `step` and `status`
  exit 2 and never overwrite it. `run --force` moves it aside as
  `state.json.corrupt-<timestamp>` (never deletes it) and starts a new run;
  see [State and recovery](agent-guides/state-and-recovery.md#persistent-state).
  A file refused for its protocol label alone is not this entry's: see
  the next one.
- **"unsupported protocol_version '24' (controller speaks '23'): a newer
  AutoForge wrote it"** or **"... no AutoForge protocol has that label"**
  (exit 2), followed by an `AutoForge controller/state protocol mismatch`
  block: the command imported a controller older than the one that wrote
  the run, or the label is none a controller writes. The state file and
  its run logs were not rewritten. See
  [A run a newer controller wrote](usage.md#a-run-a-newer-controller-wrote).
- **"unsupported protocol_version '22' (controller speaks '23'): an older
  AutoForge wrote it"** (exit 2), with the same block: the run was started
  before the protocol-23 baseline, and this controller converts nothing.
  The file is unchanged, and `run --force` and `epic archive` refuse it
  too. Finish the run with the version that wrote it, or retire it with
  that version only after the reconciliation
  [Upgrading to protocol 23](usage.md#upgrading-to-protocol-23) requires;
  that section also says when to stop instead.

### A replan

- **A replan was interrupted:** the phase is still `REPLAN_REEXECUTE`.
  `autoforge status` prints the transaction id, stage and both PRs, and
  `resume` continues the transaction from its persisted stage. Once the
  replacement's push and PR are journaled, `resume` completes them without
  running the agent again; before that it runs the agent again on the same
  base. A transient GitHub failure inside the transaction leaves it
  resumable the same way.
- **The replan policy refused a replan, and no transaction is on record**
  (`replan-refused`, with `replan_limit_exceeded` or `replan_evidence_truncated`
  in the reason): after a review round the policy called for a replacement
  and refused it before any transaction began. Nothing was closed or replaced,
  and the run stays on its PR. `unblock` re-enters `FIX` with the open findings
  as for any review-loop stop, and the policy decides again after the next
  round, so it refuses again while its cause holds. Inspect the findings and
  the PR, or leave the PR to a human.
- **The run is `BLOCKED` with a replan transaction on record** (a rejected
  replacement or source, or a journal the controller could not read): this
  run is over. `resume` exits 1 as for any `BLOCKED` run, `unblock` refuses
  while the journal exists, and repairing the replacement PR does not reopen
  a rejection. `autoforge status` shows the block reason and the journal's
  stage and both PRs; a rejection's reason also says what the transaction
  did to the source PR. Inspect those PRs on GitHub and decide by hand
  which one, if either, carries the issue forward. To continue, start a new
  run with `run --force`; it replaces `state.json`, journal included, so read
  `status` first.
  Its `ANALYZE_EXECUTE` blocks on two open PRs carrying the issue's
  `ai-implementation` marker, so close the PR you do not keep, and on the
  one it then finds, which names the old run: take that one over
  ([Taking over a PR another run owns](usage.md#taking-over-a-pr-another-run-owns)).
  See [Replan transaction](agent-guides/replan-transaction.md).

## Exit codes

The exit codes of the single-issue commands. Every command also exits 2 on
a usage error (an unknown option, a missing argument). The `epic` commands
have [their own table](usage.md#recovery-and-exit-codes).

| Command | 0 | 1 | 2 |
|---|---|---|---|
| `run` | stopped at `READY_FOR_MERGE` or `DONE`, or `--max-steps` spent in a working phase; a dry run | the run ended `BLOCKED` or `FAILED`; an error that left the phase unchanged (an agent failure, a GitHub or verification failure); a GitHub read of the issue or its EPIC that failed, or a checkout of another repository or whose repository cannot be read, before any state was written or replaced (the dry run's too) | a configuration error (the sandbox's capability and the config file's placement included); an EPIC that cannot be bound (no native parent and no `--epic`, a parent in another repository, a closed issue or EPIC, an issue that changed on GitHub while it was being bound; the dry run's too); an existing run it does not replace without `--force`; a state that does not load; the lock held; an issue a scheduler owns, or a `--state-dir` inside the scheduler's root |
| `step` | the step ran and the phase is not `BLOCKED` or `FAILED`; the run is `DONE`; a dry run | the step ended `BLOCKED` or `FAILED`; an error that left the phase unchanged; `READY_FOR_MERGE` with the merge gate closed and the PR at the reviewed revision | the run is `BLOCKED` or `FAILED` (`cannot step from terminal phase`); a configuration error (the sandbox's capability and the config file's placement included); a configuration that differs from the recorded one, or a weaker `sandbox.mode`, without `--accept-config-change`; no state, or one that does not load; the lock held; an issue a scheduler owns, or a `--state-dir` inside the scheduler's root |
| `resume` | stopped at `READY_FOR_MERGE` (the banner) or `DONE`, or `--max-steps` spent; a dry run | the run is or ends `BLOCKED` or `FAILED` (a run already `BLOCKED` or `FAILED` is refused with 1, never 2); an error that left the phase unchanged | a configuration error (the sandbox's capability and the config file's placement included); a configuration that differs from the recorded one, or a weaker `sandbox.mode`, without `--accept-config-change`; no state, or one that does not load; the lock held; an issue a scheduler owns, or a `--state-dir` inside the scheduler's root |
| `unblock` | a phase was re-entered (then `resume`); a dry run, whatever it would decide | refused: the run stays `BLOCKED`; an action id that names no waiting action; a GitHub failure | the run is not `BLOCKED`; a malformed action id; a configuration error; a configuration that differs, without `--accept-config-change`; no state, or one that does not load; the lock held; an issue a scheduler owns |
| `rebind-epic` | rebound (then `resume`); already bound to `--to` by that very rebind; a dry run that would rebind | a GitHub read failed, the old EPIC's comment listing included (nothing changed; the dry run's too) | refused, with every reason (the dry run's `would refuse` too): a phase other than `READY_FOR_MERGE` or `BLOCKED`, the run's own PR counted, persisted state tied to the recorded EPIC, a progress comment for the issue (or an unreadable progress marker) on the recorded EPIC, a stale `--from`, `--issue` or `--run-id`, a `--to` already recorded that repeats no journaled rebind, a journal that does not parse, `--to` not the issue's open native parent, an issue that changed while it was read; a malformed request; no state, or one that does not load; the lock held (the dry run reports it too); a `--state-dir` of another repository or of none; an issue a scheduler owns, or a `--state-dir` inside the scheduler's root |
| `status` | printed (a failed read of the issue's native parent included, and with `--live` a read that failed or a configuration `unblock` would refuse) | `--action` names no saved action | a configuration error, `--action` with `--live` included; no state, or one that does not load |
| `advise --export-prompt` | printed or written | never | the run is not saved as `BLOCKED` or `FAILED`; a `--run-id` of another run; a saved EPIC, issue or pull request that is not of the run's repository, or two of them with one number; an `--output` it refuses, or a write that failed (the file is there only if the message says `exported to`); a configuration error; no state, or one that does not load |
| `doctor` | every required check passed (a `WARN` or a skipped check does not fail) | a required check failed | a usage error only |

`Ctrl-C` ends any of them with Python's status for an interrupt, 130. The
codes are diagnostics for a person or a wrapper script; `status --json` and
`doctor --json` are the machine-readable answers. `autoforge local ...` no
longer exists: LOCAL mode was removed (ADR 0009), and the parser refuses it
(`invalid choice: 'local'`, exit 2).

## Recovery scenarios

Each row is a recovery scenario: what triggers it, what AutoForge does,
how to recover, and the automated test that holds the behaviour. A test is
named `file::function`; a parametrized one covers every case its
parameters list. Where the tests leave part of a scenario uncovered,
[Known limitations](#known-limitations) says which part.

<!-- recovery-scenarios -->
| # | Scenario | What AutoForge does | How to recover | Evidence |
|---|---|---|---|---|
| S1 | `Ctrl-C` while an agent runs | tries to end the agent's process group, and on Linux the processes the launch orphaned, before it exits; a survivor or an escaped descendant is possible and is not reported; the launch was recorded before it started, and the phase is unchanged | stop whatever still runs in the worktree, then `resume`: the re-entry reads the journal and GitHub first | `tests/test_executor_duplex.py::test_exception_inside_the_with_leaves_no_process_in_the_group`; `tests/test_executor.py::test_a_setup_failure_after_the_spawn_kills_the_child`; `tests/test_engine.py::test_launch_is_persisted_before_the_agent_runs`; `tests/test_engine.py::test_fix_crash_window_resumes_from_the_journal_and_writes_each_effect_once` |
| S2 | the controller killed mid-phase (`kill -9`, a crash, power loss) | nothing to clean up: the kernel releases the lock; state saved atomically; a write that landed before its save is adopted, not repeated | stop a surviving unsandboxed agent, then `resume` | `tests/test_engine.py::test_analyze_crash_after_the_plan_save_completes_from_the_journal`; `tests/test_engine.py::test_analyze_a_crash_after_a_landed_pr_gh_prints_otherwise_resumes_without_side_effects`; `tests/test_engine.py::test_k8_crash_after_the_write_before_the_save_is_observed_without_a_second_post`; `tests/test_epic_recovery.py::test_a_worker_killed_after_opening_its_pr_adopts_it_on_resume`; `tests/test_lock_domains.py::test_sigkill_of_the_last_holder_releases_every_lock_and_leaves_nothing_to_clean` |
| S3 | the agent exits non-zero | a failure its adapter classifies as transient is relaunched inside the step (S7); any other non-zero exit is neither corrected nor relaunched: `State unchanged.` with the worktree, logs and `resume` lines, exit 1 | inspect, then the printed `resume` | `tests/test_engine.py::test_nonzero_exit_is_not_corrected`; `tests/test_cli.py::test_an_agent_failure_prints_a_resume_command_with_the_flags_given`; `tests/test_engine.py::test_an_agent_failure_names_its_worktree_its_log_and_the_resume_command`; `tests/test_engine.py::test_fix_provider_failure_changes_nothing_and_the_relaunch_is_pushed` |
| S4 | a malformed `CONTROL_RESULT` from an agent that exited 0 | a correction launch (`execution.max_correction_attempts`, default 1); a valid corrected result advances the phase like any other. The step fails with the phase unchanged only when the corrections are spent, or when none is run because a process of the launch may still be running; the correction's re-entry reads GitHub first and can block instead | after a failure, inspect, then `resume`; nothing after a corrected result | `tests/test_engine.py::test_malformed_result_triggers_one_correction`; `tests/test_engine.py::test_correction_is_bounded`; `tests/test_engine.py::test_a_malformed_result_is_not_corrected_while_a_process_its_launch_started_may_run`; `tests/test_engine.py::test_correction_after_the_reviewer_posted_a_round_comment_blocks` |
| S5 | an idle timeout or the maximum runtime | the agent killed; the error names the limit and its key; `execution.json` records `timeout_limit`; the phase unchanged; not retried | read the records, raise the limit if that is the cause, `resume --accept-config-change` | `tests/test_engine.py::test_an_idle_timeout_names_the_limit_and_the_last_activity`; `tests/test_engine.py::test_a_pi_deadline_is_a_timeout_naming_what_it_left_behind`; `tests/test_engine.py::test_a_maximum_runtime_timeout_names_the_ceiling`; `tests/test_executor.py::test_an_idle_timeout_kills_the_whole_group`; `tests/test_cli.py::test_accept_config_change_records_the_change_in_the_run_log_and_continues` |
| S6 | a loop kill | the agent killed at the threshold; `ended_by: loop`; the phase unchanged | fix what the agent repeats, then `resume` | `tests/test_loop_detect.py::test_e2e_the_default_kills_a_looping_agent_and_leaves_the_phase_unchanged` |
| S7 | a transient provider failure | relaunched inside the step at most twice, after re-reading GitHub; a 429 or another failure is not relaunched | `resume` once the provider is back | `tests/test_engine.py::test_a_transient_openai_failure_is_relaunched_after_reconciling`; `tests/test_engine.py::test_openai_websocket_disconnect_is_relaunched_at_most_twice_per_step`; `tests/test_engine.py::test_a_claude_api_error_that_persists_or_is_not_transient_fails_the_step` |
| S8 | `BLOCKED` | `resume` exits 1 and runs nothing; `unblock` re-enters a phase (exit 0) or refuses and changes nothing (exit 1); `--dry-run` writes nothing | fix the cause, `unblock --reason "..."`, `resume` | `tests/test_cli.py::test_unblock_reenters_a_phase_and_resume_continues`; `tests/test_cli.py::test_unblock_refusal_leaves_the_run_blocked_and_exits_1`; `tests/test_cli.py::test_unblock_dry_run_previews_and_writes_nothing` |
| S9 | an acceptance action approved | `status --action` prints the exact payload; after `unblock --approve-action`, `resume` posts exactly it once and reads it back | `status --action A-…`, `unblock --approve-action A-… --reason "..."`, then `resume` | `tests/test_cli.py::test_status_action_prints_the_exact_payload_bytes`; `tests/test_cli.py::test_unblock_approve_action_publishes_on_resume` |
| S10 | an acceptance action declined | the unsent plan dropped; the fixer launched again with the decline in its prompt; an id that names no action refused | `unblock --decline-action A-… --reason "..."`, then `resume` | `tests/test_engine.py::test_fix_acceptance_action_declined_reruns_the_fixer_with_the_decline`; `tests/test_cli.py::test_unblock_acceptance_flags_exit_codes` |
| S11 | operator actions | the controller posts nothing; it verifies a comment posted with the exact payload, or one bound to the action, and drops the plan on a decline | one of: post through the `status --action` pipe, then `unblock --reason "..."`; `unblock --bind-evidence X-… <comment URL> --reason "..."`; `unblock --decline-action X-… --reason "..."`. Then `resume`, never a second `unblock` | `tests/test_operator_actions.py::test_operator_actions_complete_from_exact_payloads_without_relaunching`; `tests/test_cli.py::test_status_action_prints_an_operator_payload_and_a_bound_state`; `tests/test_operator_actions.py::test_bound_comments_are_verified_as_operator_bound_evidence`; `tests/test_cli.py::test_unblock_declines_several_operator_actions_at_once`; `tests/test_operator_comment_fidelity.py::test_the_documented_pipe_round_trips_the_payload_byte_for_byte` |
| S12 | the configuration changed between commands | `step`, `resume` and `unblock` refuse (exit 2), name each change and write nothing; `--accept-config-change` writes it to the run log first | run the printed command, or repeat with `--accept-config-change` | `tests/test_cli.py::test_resume_without_the_config_a_run_started_with_refuses_before_anything_runs`; `tests/test_cli.py::test_accept_config_change_records_the_change_in_the_run_log_and_continues`; `tests/test_cli.py::test_unblock_refuses_another_configuration_and_records_an_accepted_one`; `tests/test_cli.py::test_a_run_pinned_to_a_removed_sandbox_mode_is_refused_and_can_be_replaced` |
| S13 | a second process while the lock is held | refused with exit 2, no agent launched, nothing written; the message names the scheduler and its surviving workers | wait for the holder, or stop it | `tests/test_cli.py::test_second_controller_with_another_state_dir_is_refused_while_the_first_runs`; `tests/test_cli.py::test_a_scheduler_holding_the_controller_lock_excludes_a_standalone_command`; `tests/test_scheduler.py::test_a_scheduler_exit_with_a_live_worker_keeps_standalone_commands_out` |
| S14 | the agent asks for a permission or a question | the CLI refuses it; a run that goes on is left to its result; a refusal that alone failed the run is named and neither corrected nor relaunched | change the issue, or the permission rules, then `resume` | `tests/test_engine.py::test_a_refused_request_that_failed_the_run_is_named_and_neither_corrected_nor_relaunched`; `tests/test_providers.py::test_a_refused_request_the_agent_went_on_without_changes_nothing`; `tests/test_engine.py::test_a_claude_refusal_the_agent_went_on_without_leaves_the_outcome_to_its_result` |
| S15 | a state a newer controller wrote | every command refuses (exit 2) with the protocol mismatch block and writes nothing; `run` does not suggest `--force` | run that controller ([A run a newer controller wrote](usage.md#a-run-a-newer-controller-wrote)) | `tests/test_cli.py::test_a_newer_controllers_run_is_refused_before_anything_is_written`; `tests/test_protocol_compat.py::test_an_older_controller_imported_from_elsewhere_names_itself_and_writes_nothing` |
| S16 | an unreadable state file | `status`, `step`, `resume` and `unblock` refuse (exit 2) and change nothing; `run --force` moves it aside whole | `run --force` starts over; the old file is kept | `tests/test_cli.py::test_status_step_resume_and_unblock_refuse_a_state_that_does_not_load`; `tests/test_cli.py::test_run_refuses_a_state_that_does_not_load_and_force_moves_it_aside_whole` |
| S17 | the operator's checkout moved during an agent run | `BLOCKED`, nothing rolled back, with `checkout:`, `unblock:` and `resume:` lines; no relaunch | inspect, then the printed `unblock` and `resume` | `tests/test_engine.py::test_a_commit_to_the_operators_checkout_during_the_agent_run_blocks`; `tests/test_engine.py::test_drift_left_by_a_launch_blocks_before_any_relaunch` |
| S18 | the PR closed by a human | `FIX` refuses with the phase unchanged and nothing pushed; once reopened, `resume` completes the plan; `unblock` refuses while it is closed | reopen it, then `resume` or `unblock`; or start over | `tests/test_engine.py::test_fix_pr_closed_while_the_fixer_ran_is_refused`; `tests/test_engine.py::test_fix_pr_closed_after_a_follow_up_write_pushes_once_it_is_reopened`; `tests/test_unblock.py::test_unblock_refuses_a_closed_pr` |
| S19 | merge conflicts at the merge gate | `BLOCKED`, nothing merged or counted | resolve them on the branch; `unblock` decides `REVIEW` of the new head | `tests/test_engine.py::test_merge_blocks_on_conflicting_pr_without_calling_gh`; `tests/test_unblock.py::test_unblock_open_pr_whose_head_moved_reenters_review_and_carries_findings` |
| S20 | an interrupted replan | the phase stays `REPLAN_REEXECUTE`; a journaled push and PR are completed without the agent; before that, the agent runs again on the recorded base | `resume` | `tests/test_replan.py::test_a_crash_after_the_plan_is_saved_publishes_on_resume_without_the_agent`; `tests/test_replan.py::test_a_crash_after_the_agent_ran_relaunches_it_on_the_recorded_base` |
| S21 | an interrupted validation command | the next step records it `INTERRUPTED` and runs it again; the third interruption blocks | `resume` | `tests/test_validation_evidence.py::test_an_interrupted_validator_leaves_its_marker_and_the_next_step_records_it`; `tests/test_validation_evidence.py::test_the_third_interruption_blocks_in_the_same_write` |
| S22 | a run recording an EPIC other than its issue's native parent, and a rebind interrupted | `status` warns and changes nothing; `rebind-epic` writes its run-log record and its journal entry, then replaces `state.json` atomically, so an interruption leaves the old or the new binding, never a mix; a repeat after the save is `already bound`, a request that only names the recorded EPIC refuses; a refusal changes nothing | stop at `READY_FOR_MERGE` (gate closed) or `BLOCKED`, `rebind-epic ... --dry-run`, then the printed command; after an interruption, run the same command again; then `resume` | `tests/test_cli.py::test_status_shows_the_recorded_epic_and_warns_of_another_parent_without_changing_it`; `tests/test_epic_rebind.py::test_the_dry_run_explains_the_rebind_and_changes_no_byte`; `tests/test_epic_rebind.py::test_an_interrupted_rebind_leaves_the_old_binding_and_the_same_command_applies_it`; `tests/test_epic_rebind.py::test_an_interruption_after_the_save_leaves_the_new_binding_and_a_repeat_is_already_bound`; `tests/test_epic_rebind.py::test_a_conflicting_repeat_is_refused_with_nothing_changed`; `tests/test_epic_rebind.py::test_a_run_blocked_by_update_epic_before_any_journal_is_refused`; `tests/test_epic_rebind.py::test_a_state_directory_of_another_clone_is_refused_while_its_controller_runs`; `tests/test_epic_rebind.py::test_a_resumed_run_writes_progress_and_roadmap_on_the_new_epic_only` |
| S23 | a push to the PR branch (a new commit, a rebase, a force push) or a retarget while the run holds `READY_FOR_MERGE` with the merge gate closed | `step` and `resume` read the PR's HEAD, base and merge base (not its checks or the review comment): one that moved goes back to `REVIEW` of the new revision, nothing merged; the old review certificate stays as history and no longer applies, and the new round certifies the new head alone. An unmoved PR holds as before and nothing is written; a failed read, or an answer with no state or an `OPEN` PR with no HEAD or base, exits 1 and changes nothing | `resume`, which reviews the new head | `tests/test_cli.py::test_a_push_to_a_pr_held_at_ready_for_merge_is_reviewed_with_the_gate_closed`; `tests/test_merge_certificate.py::test_a_push_with_the_gate_closed_goes_back_to_review_and_certifies_the_new_head`; `tests/test_merge_certificate.py::test_a_moved_base_with_the_gate_closed_goes_back_to_review`; `tests/test_merge_certificate.py::test_the_closed_gate_at_the_reviewed_revision_changes_nothing`; `tests/test_engine.py::test_ready_for_merge_gate_closed_failed_read_changes_nothing`; `tests/test_engine.py::test_ready_for_merge_gate_closed_incomplete_pr_answer_is_an_error_not_a_hold`; `tests/test_cli.py::test_an_incomplete_pr_answer_at_ready_for_merge_is_an_error_not_the_banner`; `tests/test_engine.py::test_run_rechecks_a_held_ready_for_merge_only_when_asked` |
| S24 | the same push while a scheduler's issue is settled at `READY_FOR_MERGE` | the scheduler holds the settled issue and its workers never read the PR, so `epic resume` admits nothing for it; `epic recheck` (under the repository lock and the issue's run lock, no open claim) makes the same read: one that moved goes back to `REVIEW` in the same run, its history and claims kept, nothing merged, and the issue is `resumable`; an unmoved PR changes nothing; a step the spent step budget blocks leaves the run `BLOCKED` and exits 1 with its `stop:` line; anything not settled at `READY_FOR_MERGE` is refused before GitHub is read | `epic recheck <EPIC URL> <n>` while no scheduler runs, then `epic resume`, whose worker reviews the new head | `tests/test_epic_commands.py::test_a_push_to_an_issue_settled_at_ready_for_merge_is_rechecked_and_reviewed`; `tests/test_epic_commands.py::test_a_recheck_whose_step_blocks_the_run_exits_1_with_its_typed_stop`; `tests/test_epic_commands.py::test_recheck_refuses_an_issue_it_does_not_hold_at_ready_for_merge` |
| S25 | a state an older AutoForge wrote (protocol 22 or earlier) | every command that reads the state refuses (exit 2) with the protocol mismatch block and writes nothing; `run --force` and `epic archive` refuse it too | follow [Upgrading to protocol 23](usage.md#upgrading-to-protocol-23) with the version that wrote the run: finish it, or retire it only after the reconciliation that section requires; it also says when to stop instead | `tests/test_protocol_compat.py::test_every_command_refuses_an_older_run_and_writes_nothing` |
| S26 | a record the controller relies on changed during an agent run | `BLOCKED` (`record-drift`), each change named, the result unused, no relaunch | repair what is named, then the printed `unblock` and `resume` | `tests/test_record_watch.py::test_a_record_changed_during_the_launch_blocks_and_the_result_is_not_used`; `tests/test_record_watch.py::test_a_change_is_found_before_a_correction_is_launched` |
<!-- /recovery-scenarios -->

`tests/test_troubleshooting_guide.py` checks that every test this table
names exists, and that every row names one.

## Known limitations

These parts of the scenarios above are held by design and code reading,
not by a test, and no recorded manual run covers them yet:

- **A real signal to a standalone controller.** S1 and S2 interrupt the
  controller by raising `KeyboardInterrupt` or another exception at a chosen
  point and then reload the state in a new engine. No test sends SIGINT,
  SIGTERM, SIGHUP or SIGKILL to an `autoforge run`, `step` or `resume`
  process, and none interrupts the engine while an agent subprocess is
  running. Real SIGKILLs are tested for the scheduler's workers, which run
  the same engine (S2's `test_epic_recovery.py` test).
- **The exit status of `Ctrl-C`.** 130 is Python's status for an uncaught
  `KeyboardInterrupt`, which the CLI does not catch; no test checks it.
- **An agent outliving a killed or interrupted controller.** That an
  agent keeps running after the controller is killed with SIGTERM, SIGHUP
  or SIGKILL follows from the executor's design
  ([ADR 0002](adr/0002-executor-nothing-outlives-the-invocation.md));
  no test kills a standalone controller to show it. S1's tests show the
  teardown an interrupt triggers ending a group that obeys it; what it
  cannot reach or kill is ADR 0002's documented limit, not a tested
  outcome of `Ctrl-C`.
- **A suspended machine.** No test or recorded run covers a closed laptop.
- **The permission and question rows through the CLI.** S14 is tested at
  the engine and adapter level; no test drives it through
  `autoforge run`, `step` or `resume`.
- **The operator-action pipe.** S11's
  `status --action X-… | gh issue comment ... --body-file -` is checked
  against a recorded capture of a real run, not run by the suite (no test
  writes to GitHub).
- **A Claude Code 408.** It is classified as transient at the adapter
  level; the engine-level relaunch tests use 529 and 503.
