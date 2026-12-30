# Changelog

Notable changes for operators. A default changes only where an entry says
so.

## Unreleased

### A run stops when its records change while an agent runs (#682)

Around each agent launch AutoForge now compares the run's `state.json`, the
`--config` file, the local branches and the worktree registry. A difference
stops the run at `BLOCKED` with the new stop code `record-drift`, names what
changed and does not use the launch's result. It detects and does not
prevent
([what it covers and misses](docs/security.md#agents-run-as-you)).

**This can stop a run over your own work.** While an agent runs, committing
on another local branch, deleting one, adding or removing a worktree, or
editing the configuration file counts as a change, in every worktree of the
repository. Use another clone, or `unblock` and `resume` afterwards. No
configuration key or state field changes, and the state protocol stays 25.

### The outer sandbox is removed: `sandbox.mode: required` and `preferred` are refused (#682)

AutoForge no longer has an outer sandbox. `sandbox.mode: disabled`,
logical isolation only, is the only mode, and isolation of your machine is
left to the agent CLIs
([Security boundaries](docs/security.md#there-is-no-outer-sandbox)). No
state protocol changes.

What changes for an existing setup:

- A configuration that sets `sandbox.mode: required` or `preferred` is
  refused at load, by every command and by `doctor`, and so is one that
  sets `sandbox.validation_network`, `sandbox.premerge_network` or
  `sandbox.read_only_paths`, whatever the value. A file copied from an
  older `autoforge.example.yaml` sets all three: delete them.
  `sandbox: {mode: disabled}` stays valid.
- A run created under `required` or `preferred` is refused by `step`,
  `resume`, `unblock`, `rebind-epic` and `epic recheck`,
  `--accept-config-change` or not, with nothing written, in every phase. Start a new run (`run --issue ... --force`
  with the `--config` and `--state-dir` the old run used, since `--force`
  replaces the run of the state directory it selects; or `epic archive`
  for an issue of a scheduler's namespace); the old run's pull request
  and branch are left on GitHub. The refusal and `status` spell that
  command with the flags they were given, and `status`, `epic status`
  and a plain `run`'s refusal to replace it name no other way on.
- `doctor` has no outer-sandbox rows, `status` shows an outer-sandbox
  section only for a run pinned to a removed mode, and `status --json`
  has no `outer_sandbox` key.
- The stop codes `sandbox-launch-refused` and `sandbox-capability` are
  gone. A launch whose issue directories or object import the controller
  could not prepare now stops with `execution-failed`; `resume` tries it
  again, as before.
- `execution.json` and `events.jsonl` have no `sandbox` key.

### Export a stopped run as a Markdown prompt, offline (#663)

`autoforge advise --export-prompt` prints the evidence of a run saved as
`BLOCKED` or `FAILED` as one Markdown document, for a person or an agent
you choose. `--output FILE` writes the same bytes to a new file only you can
read. No model runs, GitHub is not read, nothing is sent, and the state is not
written. The document and any answer to it authorize nothing.

It holds no saved text, credential or local path; `--local-references` adds
the paths of the state file, the run logs and the agent worktree. It does name
the repository, its issues and branches, so read it before you share it
([Exporting a stop for an investigation](docs/usage.md#exporting-a-stop-for-an-investigation)).
No default, configuration key or state field changes, and the state protocol
stays 25.

### Path contracts per issue kind, a controller-rendered verification section, and a shadow change size (#624)

Three things the controller now does at the point where a producing phase
hands over its commit, before anything is validated, pushed or published.

**An issue's kind label restricts the paths its change may touch.** One of
`autoforge:tests-only`, `autoforge:refactor`, `autoforge:dependency-upgrade`
or `autoforge:docs-only` on the issue gives the candidate a path contract;
a candidate outside it stops the run with the new stop code `path-contract`,
and a replacement from `REPLAN_REEXECUTE` outside it is rejected. An issue
with none of the labels behaves as before. The rules, their bound (path
names only; a runner plugin loaded by a route no path shows is not
detected) and the way out are in
[An issue's kind and its path contract](docs/usage.md#an-issues-kind-and-its-path-contract).

**Every PR description the controller composes carries a verification
section** headed `## Verification by the AutoForge controller`: the commit,
the `validation.commands` that ran on it with their outcomes, and how the
agent's `tests` entries compare with those records. It is not signed and
describes only the commit it names
([What the controller adds to a pull request description](docs/usage.md#what-the-controller-adds-to-a-pull-request-description)).
`REVIEW` and `FIX` prompts gain a change brief in which each line is
labelled as observed by the controller or as an agent's claim.

**The size of each change is measured and never enforced.** Authored
lines, with lockfiles, generated files, moves and binary files counted
apart, are written to the run log and reported by `tests/run_scorecard.py`
(schema `autoforge.run-scorecard/2`). No run stops on the measure.

What changes for an existing setup:

- Each producer gate makes one more GitHub read (the issue's labels) and
  one local `git diff-tree`. Labels GitHub refuses to show stop the run
  (`github-read-failed`); a transient failure leaves the state for `resume`.
- The run log gains a `<PHASE>-slice-facts` step per producer gate, a line
  of the controller's own with no agent and no command. A tool that treats
  every step directory as an agent launch needs to skip it.
- A PR that the controller would adopt is refused, with nothing pushed or
  written, when its description ends in Markdown that may hide an appended
  block (an unclosed code fence, raw HTML outside code, `$$`) or already
  holds the section's heading. The check refuses in doubt, so a description
  with correctly closed raw HTML is refused too; edit it, then `unblock`.
- An agent's PR description that contains the section's heading is refused
  and the agent is asked again.

The state protocol stays 25: nothing new is persisted, and a run in
progress continues. An effect planned before the upgrade completes as it
was planned, without the section, even when the agent's text in it holds
the section's heading: the heading rule applies to results accepted after
the upgrade, not to records already journaled. The prompt version is `v25`. The label
read and the description writes have not been run against the real GitHub
API.

### A fix may replace the PR's title with its description; protocol 25 (#643)

A FIX that resolves a finding by replacing the run's own PR description
(`pr_body_update`, #423) may now give a new title with it, or a new title
alone. Before, a finding that asked for both left the fixer only able to
block, and an operator retitled the PR and pasted the fixer's draft by
hand. The title is checked as the PR's first title is, names no target and
goes to the run's own PR only; the controller adds nothing to it.

One action covers both and `safety.pr_body_updates` authorizes it, with no
setting of its own: under the default `auto` a retitle is applied without
approval, as a description replacement is. Under `approve`, `status` shows
the proposed title next to the body, and `status --action B-...` prints the
body, or the title when the update leaves the body alone. A title edited
while the fixer ran, or after the controller verified its own, is never
written over. An update that leaves the title alone never looks at it, and
sends the same write as before; a title the controller cannot read exactly
withholds only the title from the offer, never the description. A new title is offered only when the fixer
was shown exactly the title the controller recorded, and every recovery step
of a title-only update sets the title, never the description; a decline
refused because a title-only payload is already on the PR asks for the title
to be changed, not the description.

**Breaking change for a run in progress:** the state protocol is 25, and a
protocol-24 state is refused as written by an older AutoForge. Finish or
retire such a run with the version that wrote it
([upgrading](docs/usage.md#upgrading-to-protocol-25)). The prompt version was
`v24` with this change. The title write has not been run against the real GitHub API.

### REVIEW findings are shown as inline review comments, and their threads resolved once fixed; protocol 24 (#651)

A reviewer may now anchor a finding to a line of the diff. After posting
the round's review comment, the controller submits one pull-request review
(as a comment, never an approval or a change request) with an inline
comment for each finding anchored on a line of the diff GitHub computes
for the reviewed revision. A finding without an anchor, or with one
outside that diff, stays in the round's comment only, and the step's
message says why, also when a later `resume` is what completes the round.
At the next round the controller resolves the thread of
a finding the last FIX claimed fixed with a commit it verified, unless
the new round links that finding as the same root cause or someone
replied in the thread.

The round's comment is still the record: the merge gate, FIX and the
review certificate read nothing of the inline review, and a failure to
submit it or to resolve a thread never stops a round. It is reported in
the step's message instead. The token needs no new permission beyond
Pull requests read and write ([security](docs/security.md#github-token-permissions)).

**Breaking change for a run in progress:** the state protocol is 24, and a
protocol-23 state is refused as written by an older AutoForge. Finish or
retire such a run with the version that wrote it
([upgrading](docs/usage.md#upgrading-to-protocol-24)). The REVIEW prompt
version is `v23`.

### The candidate export no longer fetches a partial clone's missing objects (#505)

When the checkout AutoForge runs in is a partial clone (`git clone
--filter=blob:none`, say), the pre-merge export of
`merge.verification_commands`, candidate validation and the agent
worktree's byte comparison used to fetch any blob the store lacked from
the clone's promisor remote, through the operator's own configuration,
and write it into the shared object store. They now read the store
through a git directory of the controller's own that names no promisor
remote, on every git version, so a missing commit, tree (the root or
one below it) or blob is refused as not materializable: no connection is made and the store is
not written. The same holds for the pre-merge gate's check of whether
the reviewed HEAD is already local, which then fetches it through the
controller's own transport as before. A partial clone whose objects are
all present behaves as before; one that lacks a candidate's blobs now
stops that step with a refusal instead of fetching them: run AutoForge
from a full clone. No configuration key, state field, protocol number or
default changes.

### `interaction_policy: pause` is an unknown value, and the pause scaffolding is removed (#632)

**Breaking change for a configuration that names `interaction_policy:
pause`:** it was always refused, with a message saying it waited for
#126. ADR 0016 §7.3 does not pursue the pause and the continuation, so
`pause` is now an unknown value, refused by the same validation and with
the same message as any other (`option interaction_policy must be one of
fail, prompt, got 'pause'`). It is never read as `fail` or `prompt`. Use
`fail` (the default) or `prompt`. Nothing else changes for operators: no
launch could pause before, an agent that asks for a decision it does not
get still fails the step (or ends it as interrupted) exactly as before,
and no state field, protocol number or default changes. A failed live
wait's message no longer ends with "and no pause is available for it",
`doctor`'s interactions row no longer mentions a pause, and OpenCode's
refused-question message no longer says a question waits for #126. The
interaction contract loses its `paused` lifecycle, its `Pause`
directive, the `durable_replay` and `continuation_recovery`
capabilities and the session identity a continuation would have bound;
[ADR 0007](docs/adr/0007-sdk-providers-isolated-helpers-and-interaction-contract.md)
carries a dated note.

### The unreachable container backend is retired, and `sandbox.container` is an unknown key (#628)

**Breaking change for a configuration that sets `sandbox.container`:**
that section held the seed settings of the container backend, which no
configuration ever selected, and is now refused at load as an unknown key
under `sandbox`. Delete it; nothing read it. Nothing else changes for
operators: bwrap was, and stays, the only sandbox backend, and no launch,
state field, protocol number or default changes. The backend's
container-only code is removed (its security policy and measurement, the
provider credential mapping, the seed and the staged source), and
[ADR 0013](docs/adr/0013-container-sandbox-backend-lifecycle-trust-boundaries-and-rollout.md)
is marked retired. The entries below that describe container work
(#270, #290, #292) describe code that no longer exists.

### The state file is protocol 23, a baseline: an older run is refused, and Issue Working Memory is removed (#637)

**Breaking change:** this controller reads a `state.json` of protocol 23
and no other, and converts nothing. A file an older AutoForge wrote
(protocol 1 to 22) is refused, exit 2, as `unsupported protocol_version
'22' (controller speaks '23'): an older AutoForge wrote it`, and is left
unchanged. **Before you upgrade**, finish every run with the version you
have, or retire it with that version only after the reconciliation
[Upgrading to protocol 23](docs/usage.md#upgrading-to-protocol-23)
requires. That section says how to list the runs, what must hold before a
run is retired, and when to stop instead. If you already upgraded, the
upgraded controller changed no file of an older run: go back to the older
version for those runs, as that section says. This supersedes what the
entries below say about loading, relabelling or migrating a state file of
an earlier protocol: none is loaded any more.

- No command of this controller deletes, moves, archives or replaces an
  older run. `run --force` is refused over one, and `epic archive` is
  refused for a namespace that holds one, whatever else of the namespace
  is damaged. The label is now read before the `mode`, so a LOCAL run an
  older AutoForge wrote is refused as that older run, never as an unknown
  mode that `run --force` or `epic archive` could set aside as a corrupt
  state. A `mode: "LOCAL"` file labelled 23, or with no label, is still
  refused as an unknown mode. A scheduler admits nothing for such a namespace, and
  nothing at all while the configured standalone state is one.
- A protocol-23 file must carry every field: a missing one is refused as
  corruption instead of being read as its default. A file with no
  `protocol_version` is refused the same way.
- Content that only an older file could hold is refused under label 23
  too: the `agent_publishes` launch label, a progress comment recorded as
  adopted by an `UPDATE_EPIC` entry, a `review_history` entry without its
  per-finding digests or with the `fix_resolutions_unknown` mark, and an
  implementation marker in a saved plan that names no run. The controller
  no longer adopts a progress comment an agent posted, and a FIX of a
  round the review history does not hold stops with a state error.
- A newer label, and a label no protocol has (`6` included), are refused
  as before. `binding.json`, `claim.json`, `scheduler.json`, the stop
  request, the recorded configuration, the sandbox pin, the evidence
  records and the rebind journal are unchanged.

**Issue Working Memory is removed**, completely (the maintainer's decision
on #574). It was added under this Unreleased section and never released,
so its entries (#324, #333) are gone from it. Removed: `memory.enabled`
(a `memory` section in a configuration file is now refused, with a message
that says to remove it), `autoforge memory show` and `memory retract`,
`run --memory-seed`, the `issue_memory` state field and `status --json`'s
`memory` key, `memory.md` in a read context, the optional `memory` list of
an `ANALYZE_EXECUTE` result, and `doctor`'s Memory row. The launch ordinal
`launch_seq` stays.

### The REVIEW/FIX loop stops on a failure class that recurs under new wording (#454)

A new loop rule, `workflow.stagnation_class_rounds` (**default 3**; 0
disables it, 1 is rejected), stops a loop whose reviewers keep raising one
root cause as a fresh finding. It fires when each of the last 3
consecutive rounds with findings holds a blocking finding of one chain of
`same_root_cause_as` links (#452), every earlier finding of the chain in
those rounds was resolved `fixed` by its FIX (#453), and at least one of
those FIX rounds ran in class mode (#455). Below
`review.replan.soft_threshold` the run enters `BLOCKED` with the new reason
code `review-failure-class-recurring` (bounds family) and a reason naming
the chain, its rounds and its `fixed` commits; from the threshold the same
verdict is a replan trigger, as the other `workflow.stagnation_*` verdicts
are. Findings without links are still progress, so a history without links
behaves as before. `unblock` re-enters FIX, and `unblock --rereview` asks
for a fresh review instead. Nothing new is persisted, and the state
protocol is unchanged.

### REVIEW asks for a change of mechanism on a recurring class, and names unbounded criteria (#456)

`review.md` gains two sections. When a finding is another instance of an
earlier finding whose `fixed` commit addressed only that instance, the
reviewer links it through `same_root_cause_as` (#452), and its
`required_resolution` asks for a change of mechanism that removes the
class, not another regression for this example. When an acceptance
criterion cannot be decided or bounded as worded, the reviewer says so in
`spec` and in the finding, states the bounded reading it would accept so
that a human can decide, and files no further instances of the same
unbounded demand. Neither clears a finding: classification and severity
rules are unchanged. The prompt label moves from `v21` to `v22`. Nothing
new is parsed or persisted, and the state protocol is unchanged.

### FIX sees the PR's finding history and a class mode for recurring findings (#455)

Every FIX launch's read context now carries `review-history.md`: the PR's
earlier review rounds, newest first, each finding with its
`same_root_cause_as` links (#452) and the resolution and commit its round's
FIX reported (#453), plus a 200-character excerpt of each demand. It holds
no rationale, keeps at most 20 rounds of 40 findings, and names every cut.
When an open finding's links reach an earlier finding that a FIX resolved
`fixed`, the FIX prompt gains a section that lists the chain and says
another instance fix will not resolve it. A `fixed` resolution of such a
finding must then carry a `rationale` of at least 40 characters naming the
change of mechanism, or the controller asks again through the correction
prompt. Only the rationale's presence is checked; the reviewer judges it.
`fix.md` now says that a demand no bounded design can meet as worded is
answered with `"status": "blocked"` and a `message` stating the requirement
question, not another instance patch. That result goes to `BLOCKED` with
the message as `block_reason`, as before. The prompt label moves from
`v20` to `v21`. Nothing new is persisted, and the state protocol is
unchanged.

### Review history keeps every round's FIX resolutions (#453)

`last_fix_resolutions` still holds only the latest FIX, but each
`needs_fix` round's `review_history` entry now also keeps the resolutions
its FIX reported once that FIX is recorded: `fix_resolutions`, one
`{finding_id, resolution, commit_sha?, follow_up_issue_url?}` record per
resolution, and `fix_resolutions_truncated`. The rationale is not
persisted there. The list is bounded like the per-finding digests, at or
above what the parser accepts, so an accepted FIX is kept whole. The state
protocol moves to 22: a protocol-21 file loads in every phase with each
`needs_fix` round marked `fix_resolutions_unknown`, which reads as unknown
and never as a FIX that claimed nothing, and it is relabelled on its next
save. An older file whose history carries any of the new keys is refused.
A FIX of a round reviewed before `review_history` existed (an older file in
`FIX`, or with a planned FIX, and an empty history) still enters and
completes, and records that round's entry from the reviewed HEAD, open
findings and review comment the state holds, with the FIX's resolutions in
it; the rounds before it stay absent and read as unknown. A present
malformed value fails on load, a record whose finding id belongs to
another round than its entry included. Nothing reads the records yet to
decide anything; later rules may (#454, #455). The prompt label is
unchanged.

### A review finding can say it is the same problem again (#452)

A `REVIEW` finding may now carry `same_root_cause_as`, up to eight ids of
earlier findings of the same PR that it shares a root cause with, and
`criterion`, a one-line label of at most 64 characters naming the
acceptance criterion or standard it is about. The reviewer's prompt
explains both, and when a link is warranted: the same root cause, not
merely the same file. A link to the finding itself, to its own or a later
round, or to an id no earlier round of the PR raised is sent back through
the correction prompt, never clipped or dropped. The round's review
comment shows both when they are given, and `review_history`,
`open_findings` and `prior_findings` keep them. They are the reviewer's
claims: nothing yet reads them to decide anything, and a later rule may
use them only to stop or slow the review loop, never to advance it. The
state protocol moves to 21: a protocol-20 file loads unchanged and is
relabelled on its next save, and an older file whose findings carry
either key is refused. The prompt label moves to `v20`.

### `claim-ambiguous`: `status` goes by what the reason names (#375)

When more than one open PR carries the issue's implementation marker and
the run recorded none of them (`claim-ambiguous` with no PR bound), the
recovery package of `status` used to say "close, delete or unmark every one
that is not the run's own, then 'unblock'". None of them is the run's own,
so read as it stands that closed every PR, the one the issue needs among
them, and the plain `unblock` it named refuses a marked PR the run has no
record of. It now says to decide which PR is the issue's, keep that one
open with its marker, close or unmark the others, and take it over with
`unblock --take-over <PR URL>`, naming no PR itself. The take-over is shown
as the alternative to the plain `unblock`, because the same code also
names a single marked PR headed in a fork, which is never taken over: for
that one the package says to close it or remove its marker, then
`unblock`.

With a PR bound, the package no longer tells the operator to keep one of
two review comments of a round: the controller adopts neither, so the one
kept stopped the next step again. It now says what the reason says: delete
every stray comment, then `unblock`, or, when one is another controller's
run's review, delete none and do not `unblock`. Only the advice changed:
`unblock` decides exactly as it did. The deterministic recovery MVP's
evaluation (`docs/recovery-mvp-evaluation.md`) and its review found these.

### macOS on Apple Silicon is tested in CI on every push to `main` (#501, #684)

The test suite now also runs on GitHub's `macos-latest` runner (arm64),
on Python 3.11 and 3.12, for every push to `main`, every `v*` tag and by
hand, in a workflow of its own (`macos.yml`). It does not run on pull
requests and the required `ci` check does not include it, so a macOS
regression shows after the merge; a release waits for a green run
(`docs/releasing.md`). Until now the macOS claim
rested on the maintainer's own runs, so a regression only macOS shows,
such as the stop Apple's git caused at every launch (#482), surfaced the
next time someone ran AutoForge on a Mac. What macOS gets is unchanged:
no outer sandbox (`sandbox.mode: required` is refused), and a process
that leaves its group can outlive the launch (`orphans_unchecked`). Intel
Macs stay untested, the built wheel is installed and run in CI on Linux
only, and the package's classifiers still name Linux alone.

The first macOS run found one fault in the controller itself: when several
issue engines prepared their sandbox directories at once in a new common
dir, macOS sometimes reported an entry below it missing as it was being
created, and the shared-Git lock (L1) refused the launch, saying the
common dir did not exist. The lock file is now walked to again, up to five
times, while the coordination root exists. A missing root is still refused
at once.

### Claude Code 2.1.326's background agents no longer fail a run (#507)

Claude Code 2.1.326 sends a turn's result while a background agent the
agent started is still running, and the agent's records keep arriving
after it. AutoForge read the first of them as the start of another turn,
so a run that then exited cleanly failed with `claude: exited inside a turn
that has no result event` and automatic recovery refused it. Those records
now open no turn. A reply followed by them no longer stops the CLI early:
the run waits for the turn the agent's end gives it, as it did on earlier
versions, and a CLI that exits before that turn fails the run (`claude:
exited after a background agent's records followed the last result event`)
instead of returning the reply the agent's work overtook. That wait needs
the first of those records within 10 seconds of the reply. A background
agent that writes nothing in that time (one waiting on its model, say) leaves the reply deciding the run, which stops
the CLI then and does not wait for the agent's work, as with any reply
(#439). 2.1.326 also stops every background task ten minutes after the
last turn and exits without another. Every `claude` launch now sets
`CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`, whatever your shell sets, so
the profile's `idle_timeout_seconds` and `max_runtime_seconds` bound that
wait instead. A value in your Claude Code settings' `env` still brings the
ceiling back ([configuration](docs/configuration.md)).

### `sandbox.container` takes the container backend's seed settings (#292)

The configuration now accepts `sandbox.container.history_depth` (0 or more,
or `full`; default 0), `history_tags` (default `false`), `seed_max_bytes`
(default 2 GiB) and `seed_max_objects` (default 1,000,000), and refuses
any other key under `sandbox.container`. They shape the history a
container launch's repository gets and bound its size. Nothing reads them
yet: the container backend is not selectable before #273, and bwrap
launches are unchanged. See "The container backend's seed" in
`docs/configuration.md` for what a container launch will see: a snapshot
of the commit the phase bound, never your checkout.

### A worktree git checked out under the commit's own `eol=crlf` no longer stops `unblock` (#488)

An `unblock` into `REVIEW`, and `unblock --rereview`, compare every tracked
file of the agent worktree byte for byte with the commit under review.
When a commit's `.gitattributes` say `eol=crlf` (`*.bat text eol=crlf`,
say), git's checkout writes that file with CRLF line endings while the
blob holds LF. So the worktree AutoForge created itself failed the
comparison on every run of such a repository, and the refusal sent you
looking for uncommitted changes that did not exist. Now a file may also
hold exactly the bytes a checkout writes under the `eol=crlf` that the
commit's own `.gitattributes` give it. AutoForge computes those bytes
itself from the committed blob, and reads the attributes from the
commit's tree alone. An `eol` that comes from `info/attributes`, the
worktree, `core.autocrlf` or a global attributes file, all of which the
agent can write, is still refused, as are Git LFS, a filter driver,
`ident` and `working-tree-encoding`. An edit that a clean filter hides is
still found. So is a rule rewritten in the shared object store: the
commit, the trees on the file's path and the `.gitattributes` it reads are
re-hashed to their ids, and git reads the attributes only from the
controller's own copies of them, so an agent that rewrites the loose
object of a `-text` rule as an `eol=crlf` one gets the `unblock` refused
rather than its CRLF file taken as the commit's. When files are refused
this way, the message now names up to three of them and gives the
commands that write a file's committed bytes back (`git cat-file blob`,
then `git add`) for a file that holds no edit.

### The `claude-sdk` provider launches (#151)

A profile with `provider: claude-sdk` now runs. Until this release every
such launch was refused. Each launch runs the Claude Agent SDK in a helper
program that AutoForge ships and checks against its packaged sha256. The
helper runs in a Python environment of your own, installed from the
hash-locked `helpers/claude-sdk/requirements.txt`, wheels only
(`helpers/claude-sdk/README.md`). It runs under the same duplex handle,
containment, idle limit, ceiling and outer sandbox as every agent.

What you get:

- **A fixed pair.** The pair is exactly `claude-agent-sdk` 0.2.163 with
  its bundled Claude Code 2.1.286. A launch checks it from the helper's
  first record and refuses any other.
- **The [SDK policy](docs/sdk-policy.md)** is applied on every launch.
- **`ANTHROPIC_API_KEY` only.** It is required, and no login is ever used.
- **A fresh session id each launch.** Every `system/init` and the result
  must report it, and nothing of the turn is read before a `system/init`
  has passed the policy's checks.
- **One persistent root per issue.** The configuration and session root
  lies under the issue's sandbox directory; AutoForge creates it, and under
  `sandbox.mode: required` it is projected writable.
- **Only the completed main turn's result is the reply.** An error result
  (including `subtype: success` with `is_error`), an interrupted turn, a
  deferral, a turn the session injected or whose origin cannot be read, a
  session or policy mismatch, or a subagent fails the launch instead. No
  other text the agent wrote is ever parsed.

With `interaction_policy: prompt` an `AskUserQuestion` call, or a call of
a tool in `ask_tools`, is put to you at the terminal: an answer (several
labels or your own words included), a one-time approval, an approval with
a changed input (checked against the tool's input schema first), or a
denial with guidance. Each was verified on the pinned pair against a
loopback stand-in of the Messages API (ADR 0007 §3's amendment). No model
was called. A call whose input holds a control character or a value
redaction would hide is never put to you: it is denied and the launch
fails, because what you were shown would not be what you approve. So is
a call whose input nests objects and arrays more than 32 levels deep.
Approve-for-session and pausing for a decision (#126) are not available.
Under `fail`, the default, an ask fails the launch. A launch an ask failed
is never relaunched, even when a limit kills the helper while it shuts
down afterwards.

The `opencode-sdk` provider still cannot launch (#152).

### `run` no longer replaces a stopped run that owns a PR without `--force` (#483)

A plain `run` used to replace a `BLOCKED` or `FAILED` run unless it held
operator actions. If that run owned an open PR, its review history went with
the state file, while the PR's marker still named the old run. The new run
then stopped at the PR (`pr-owner`) and, after a take-over, at the old
run's review comment, and the operator had to clean up GitHub by hand. Now
`run` exits 2 over such a run and changes nothing. A run owns a PR once its
state is bound to one, or once its saved plan may have opened, adopted or
taken one over. The refusal names the PR, says whether `unblock` and
`resume` continue the run (they do for a `BLOCKED` run without a replan
journal), and says what `run --force` leaves on GitHub: the PR, whose
marker stops a new run until `unblock --take-over`, and the run's review
comments, one of which can stop the new run again after the take-over
(`unjournaled-write`). A PR or comment whose write was sent and never read
back is named as one the run may own or may have posted. `run --force`
still replaces any run, and now prints the same account first. A `DONE`
run, or a stopped run that owns no PR and holds no operator actions, is
replaced as before. The `stop:` line's new-run route now says when `run`
needs `--force`, instead of always naming it.

### A reply the agent delivered before it was killed or exited badly is kept (#479)

An agent that delivers its whole final reply and then hangs until its idle
limit or maximum runtime kills it, or whose CLI then exits with a failing
status, no longer loses the step: the controller takes that reply as the
step's result, with no relaunch, when it can prove that safe. The provider's
own protocol must show that the reply ended the run, with no tool call left
open and nothing written after it (Claude Code's `stream-json` and Pi show
it, Pi read through its shutdown; OpenCode and Claude's `text` output cannot,
so nothing changes for them), every `CONTROL_RESULT` block in the reply must
say the same thing, nothing the agent started may still be running, and the
reply must pass every check a reply of a clean exit passes (the issue, the
phase, the reported `head_sha` against the worktree, the PR's HEAD and
round). A loop kill, a provider failure or a usage limit is never overridden.
Such a reply is provisional: it is saved in the run's state before the step
goes on from it, and accepted only once the step's own checks (your checkout
unmoved, the PR still the run's, the phase's verification) have applied it.
The step's message then starts with `The agent was killed at its idle limit
after delivering its complete final reply ...` and says whether the reply was
accepted. A crash or `Ctrl-C` before the step concluded leaves it in the
state: the next `resume` checks it again and goes on from it without running
the agent again, or stops in `BLOCKED` (`control-result-invalid`) when the
worktree or the PR moved in between, its base branch or merge base included.
Your checkout is checked before the reply is saved, so a checkout the agent
moved stops the step in `BLOCKED` (`checkout-drift`) with nothing saved to
go on from. A reply counts as accepted once the step saved the plan it made
from it, even when the step then stopped (a review posted at the last allowed
round stops at the round cap, or another run took the PR over before the
review was posted). A crash or an error after that save no longer loses the
acceptance: the kept reply is marked `applied` beside the plan, and the
`resume` that completes the plan records the reply as accepted. Claude Code's
`stream-json` vouches for a reply only when no line of its stream was skipped
past the per-line bound, and when every tool call the stream started could be
followed to its end: a call without an id, one sharing the id of a call still
open, one past the reducer's tracking bound, or one in an `assistant` record
whose content cannot be read can never be shown ended, so it voids the proof
(the stop on a reply of #439 and a clean exit read such a stream as before).
Pi's RPC vouches for one only when every tool execution it started was ended
by its call id: a start sharing the id of an execution still open is two
executions one end would close, so it voids the proof for good, as a start
without an id does. A state file keeping a reply whose launch end is not a
kill at the idle limit or the maximum runtime, or a failing exit with no
limit, is refused, unchanged.

A reply that falls short is not corrected and not relaunched over, as
before: the failure stands, with a line saying why the reply was not taken
(`its output was not accepted as the step's result (<reason>: ...)`), and
the automatic recovery audit's evidence names the same reason. Each such
launch's `execution.json` records the outcome under `delivered_result`
(`provisional` or `refused`), and the step's own `<PHASE>-delivered-result`
record says whether the step accepted it. That includes a step that ends in an
error after refusing the reply for good (a FIX whose PR was closed while the
fixer ran, say): the record says `not-accepted` with the phase the step left
as it was, and the error is still the one the step raised. A reply still kept for
`resume` (GitHub stopped answering, say) gets its record from the step that
settles it.

The automatic relaunch of #434 is now also refused when the platform could
not look for a process the failed launch left outside its process group (a
host with no child subreaper, `orphans_unchecked`): `process-may-survive`.

State protocol 18 -> 19 (`delivered_reply`, the kept reply). Older state
loads with none and is relabelled on its next save; an older controller
refuses a protocol-19 file by its label.

### A failed agent step is relaunched once on its own, when it is safe to (#434)

`run` and `resume` (and a scheduler worker) no longer stop for you after
every agent failure that leaves the phase unchanged. Two of them, an agent
killed at its idle limit and an agent CLI that died inside a running session
before delivering any result (Claude Code's `stream-json` stream showing the
CLI's `init` and a tool call of the model's, then no result record; an empty
stream is not one, whatever the CLI printed on stderr), are
relaunched once per step by the running command itself, exactly as your
`resume` would: the phase is reconciled with GitHub first, so work that
already landed is completed, not repeated. Nothing else is: a maximum
runtime, a loop kill, a provider's usage limit, a request for your decision,
a GitHub failure, a failed verification and any untyped or unknown failure
still stop for you. So does an idle kill of an agent whose provider had
already failed the run (an authentication or permission refusal, a protocol
violation, an error result) and that then stayed alive until the limit: the
failure ended the run, not the limit. A Claude Code CLI that reported a model
API error in its typed message is never relaunched either, also when it was
killed or exited before writing the result that would have repeated it. A
relaunch is refused when a process the failed launch
started may still be running, when the killed agent had already printed a
complete `CONTROL_RESULT`, when the step already used its one automatic
relaunch (a crash, a `resume` or an `unblock` does not give it another),
and when `workflow.max_total_steps` or `--max-steps` has no step left. The
relaunch counts as a step like any other. `step` never relaunches on its
own. The automatic relaunch is the step's only one: each `resume` you run
afterwards launches the step again, within its usual corrections and
transient retries, and `workflow.max_total_steps` is what bounds every
launch of the run.

**Changed:** `workflow.max_total_steps` now counts every agent launch. A
correction of a malformed result and the retry of a transient provider
failure inside a step each count one more step, charged before the launch
starts; with no step left the run stops in `BLOCKED` (`step-budget`) instead
of launching. A run that relaunches often reaches the budget sooner than
before.

Every decision, relaunch or refusal, is saved in the run's state, written
to the run log, and posted as a comment on the PR (on the issue before there
is one) headed `AutoForge automatic recovery`, with the rule, the typed
reason, the evidence, the effect and the budget. Nothing is relaunched until
both are complete. One that cannot be completed is completed by the next
`run`, `resume` or `step`, once, before it executes anything; until then that
command stops, and a comment in conflict (another comment carrying its
marker, or its text edited) or a conclusive GitHub failure stops the run in
`BLOCKED` for you to resolve before `unblock`. A comment goes on the PR only
while the PR is still this run's: when another run took it over while the
agent ran, or before the next command, nothing is posted or relaunched and
the run stops in `BLOCKED` (`pr-owner`); if this run is to drive the PR,
`unblock --take-over` it, and the next `resume` writes the takeover first,
then posts the kept comment once, then goes on. `status` shows the step's
allowance and its decisions.

A provider's usage or rate limit is now its own stop,
`stop: resumable_error (reason provider-usage-limit, ...)`, naming the
provider and the limit: Claude Code's model API error 429, and OpenCode's
`Error: The usage limit has been reached`. It is never relaunched, also
when the CLI then stayed alive until its idle limit killed it, or Claude
Code reported its 429 and ended before writing its result; `resume`
once the limit has reset. No provider reports when that is, so the
controller does not wait for it.

State protocol 17 -> 18 (`auto_recovery`, the recovery journal). Older state
files load with no decision taken. The prompts are unchanged.

### `doctor` checks what an SDK profile needs, and a dry run shows its plan (#150)

The `claude-sdk` and `opencode-sdk` providers still cannot launch: their
helper programs are #151's and #152's. What changed is what you can find
out before they land. For each SDK provider a phase routes to, `doctor` now
checks the pinned pair in its own rows, each with its remedy: the Claude
helper environment's Python (3.10 or newer), the `claude-agent-sdk`
installed in it (0.2.163) and the Claude Code bundled with it (2.1.286);
Node (24 or newer) and the OpenCode runtime `options.server_command` names
(`opencode-ai` 1.18.34). It reads versions only: it imports no SDK, runs
none of the helper environment's `site` startup hooks (an interpreter that
a `._pth` file could make run them, or for which doctor cannot tell, is
not run at all, and its rows are `SKIP`s; and the probe never carries
`PYTHONEXECUTABLE` or `__PYVENV_LAUNCHER__`, which Python reads even under
`-I`, whatever your allow-list forwards), never runs the
OpenCode runtime (which writes to your home when it starts, even for
`--version`: its version is read from its npm package), installs nothing,
starts no session, server or model call, and shows whether the credential
variable is set, never its value. A runtime installed other than with npm
is a `SKIP`, as is model access, since only a model call could show it. A
profile no phase reaches is not checked, so a configuration without SDK
profiles needs no SDK and no Node. One `update_epic` names is checked, and
fails by name when it has no `command`.

The login-shell probe that runs before every launch, and in `doctor`,
now unsets `PYTHONEXECUTABLE` and `__PYVENV_LAUNCHER__` before it starts
AutoForge's own interpreter, so neither can make that interpreter run a
`sitecustomize` from elsewhere. A startup file that makes either
read-only now fails the probe.

A dry run of an SDK-routed phase used to stop with the launch refusal. It
now shows the helper's argv, which never carries the prompt, with notes on
the helper, runtime, policy and environment names, and says the launch is
refused. An SDK profile's `command` or option given as a YAML, TOML or JSON
list is now refused instead of being passed on as the text the loader made
of it. `autoforge.example.yaml` carries both profiles commented out, and
docs/configuration.md says what to install. Nothing changes for a
configuration without SDK profiles.

### A blocked FIX's commits are pushed by AutoForge, not by hand (#433)

When the fixer resolved some findings and had to stop for one only you can
act on, its commits used to stay in the agent worktree: you pushed them by
hand and unblocked to `REVIEW`, and nothing recorded that push. The fixer may
now report `blocked` with its resolutions of the findings it could resolve,
at least one fixed by a commit, and the ones it left, each with a reason.
AutoForge publishes them exactly as it publishes any fix: it checks them,
validates the candidate, publishes what the resolutions ask for (an
acceptance action, operator comments or a new PR description still waits for
your approval or posting, and holds the push), pushes the commit last and
reads it all back, and the run stops with `reason partial-fix`. Every
finding of the round stays open and none is marked resolved; `status` shows
a `Partial fix:` line. Do what the fixer asked for, then `unblock`: a fresh
`REVIEW` round of the pushed commit, with the round's findings to re-check
and the fixer's claims and reasons in its prompt. Nothing is pushed, and the
run stops `agent-blocked` as before, when the candidate fails
`validation.commands` or someone pushed another commit to the PR first;
AutoForge never forces a push over another one, and a branch already at
exactly its candidate, before or during the fixer's report, is recorded as
someone else's push. The fixer also says, for each finding it left, whether
what that finding needs must be on GitHub before its commits are (a PR
description, an acceptance comment or operator comments that the run does
not offer, say). If one must, nothing of the result is published: the
commits stay in the agent worktree for the next fixer launch, and the run
stops `agent-blocked`.

While a review's findings are open or carried, an `unblock` that enters
`REVIEW` is now refused while the agent worktree holds uncommitted work, or a
commit the PR does not, which the next reviewer would read in place of the
PR; move it out first. This holds whatever stopped the run: a partial fix, a
partial fix the controller could not publish, or a plain block after which
you pushed the fixer's commit by hand.

State protocol 16 -> 17 (`partial_fix`, and a FIX plan's unresolved findings
and message) and prompt v17 -> v18. Older state files load with no partial
fix, and a FIX plan saved before the upgrade completes as before.

### A procedure for the end-to-end demonstration, with none recorded yet (#261)

*Historical (2026-12-03, #633): the Public Alpha was cancelled (ADR 0016,
§5), and the procedure and its test were removed. This entry describes
them as they were at `639696c` (`639696c44cc1582df70165832764d28162fcf6d1`),
the last commit that contains them, from which a planned release can
restore them.*

[`docs/demo.md`](https://github.com/iceboundrock/AutoForge/blob/639696c44cc1582df70165832764d28162fcf6d1/docs/demo.md) is the procedure behind Gate 3 of the Public
Alpha. Gate 3 asks for one real run on a public repository, from an issue to
a pull request a separate reviewer passed, published so that anyone can
check what it claims. The page covers:

- for each claim the write-up may make, the GitHub artifact and the trace
  field that show it, and when a fix iteration may be claimed;
- the containment a run needs while its agents read public text;
- the `jq` commands that cut the published excerpts from `status --json` and
  `events.jsonl`, leaving out local paths, prompts and agent output. They
  read the run's own state directory, and write each run's trace to a
  directory of its own, so a run replaced by `run --force` is collected
  before its state is gone;
- what the write-up holds, including the list of human actions, and the
  comment that links the published run from #261;
- how someone else reproduces the run on a fork.

`tests/test_demo_guide.py` runs those commands against a scripted run with
one fix iteration, with its state in the default directory and in another,
and around a replacement of the run, so a renamed field or a fixed path
fails a test rather than a published excerpt. No demonstration has been
recorded, and nothing about a run of AutoForge changes.

### `status` says what a stop allows; `status --live` previews `unblock` (#374)

`status` ends with a `Recovery` block, and `status --json` carries it as
`recovery`: the stop's diagnosis (its reason code, what it means and what it
asks of you), what the controller recorded, which saved action is pending on
which exact target (its id and a reference to its payload), what is
forbidden, what not to touch (an unpushed candidate's worktree, or one that
may hold a FIX candidate no record names, the saved plan, comments already
verified), and the exact next commands with the flags you ran `status` with,
as one sequence `unblock` accepts in order: operator actions to bind go in
one `unblock`, a later wait of the same plan is left to the next stop, and a
withdrawal of operator actions names no more of them than the round's 16
declines leave room for (the stop's reason too). The human block prints each
command as `--json` holds it, a path's repeated spaces included.
Each claim says whether it comes from the state file, the configuration,
GitHub now, or is unknown. Every other field of `status --json` is as
before. In the human output the `Recovery` block is the one place that names
an `unblock`, a `resume`, a payload to post or a comment to bind: the
`Acceptance action`, `Operator actions` and `PR body update` blocks still
describe each action, and their `next:` now sends you there instead of
printing commands of their own, which could offer what the stop refuses (an
approval under `off`, a withdrawal of operator actions while one is in
conflict, a `resume` of a `BLOCKED` run). A PR description update never
approved that meets an edited description now blocks with a reason, and a
plain `unblock` refuses with a text, that name its base only with the
approval of exactly its id, and not at all under `off`.

The code comes from the state: the sink that enters `BLOCKED` or `FAILED`
now saves its reason code with the stop (`stop_code`), so `status`, `resume`
and the package name it in a later process, where they said `reason
unknown` before. `unblock` clears it, and nothing that decides reads it.
State protocol 15 → 16: an older file loads in every phase with no code
(`unknown`, as before) and is relabelled on its next save; an older-labelled
file carrying the field is refused. Where one code is named both before a
plan is saved and by a saved plan's completion (`default-branch`,
`fix-plan-refused`), the saved plan tells the two apart, never the reason's
text: a saved plan's diagnosis says what of it is already on GitHub, keeps
those writes under "do not touch" and names the repair after which `unblock`
and `resume` complete the plan without launching an agent; only a stop with
no plan saved is told that nothing was sent and that `unblock` starts afresh.
A FIX plan's repair names, for each finding, the one issue that must stay
open carrying its follow-up marker (a follow-up the plan reused at FIX's
entry as much as one it created, kept under "do not touch" too), or that
none may yet, and has you close or unmark only an issue it names for none;
the reason `FIX` saves with the stop says the same.

`status --live` adds, for a `BLOCKED` run, the decision `unblock --dry-run`
would print for the same state, read from GitHub, and any drift of the PR
from what the state recorded. It takes no lock and writes nothing. A
`would re-enter` there is a preview: `unblock` reads GitHub again and decides
then. See
[The recovery package and `status --live`](docs/usage.md#the-recovery-package-and-status---live).

### Agents and repository commands get an allow-list key each; credential-looking names are called out (#286)

`execution.env_allowlist` and `env_allowlist_extra` reached every launch. A name
added for a validation command reached every agent, and a provider key added for
an agent reached the candidate's own code when validation and pre-merge commands
ran it.

Two new keys add a name for one class alone:
`execution.agent_env_allowlist_extra` for agents, and
`execution.command_env_allowlist_extra` for `validation.commands` and
`merge.verification_commands`. A config that sets neither behaves as before, and
its validation records stay valid. Nothing moves by itself: if you forward a
provider key with `env_allowlist_extra`, it still reaches your commands until you
move it to `agent_env_allowlist_extra`. Moving a name out of what commands get
changes the validation policy, so the commands run again, and after a clean
review the merge gate refuses until a new round runs. This separates launches,
not code: an agent that runs the repository's tests through its own shell tool
still hands them its environment.

A provider's own names reach its agents whatever these keys say, so a name
listed for commands alone would not stay there under a provider whose prefix
covers it. Such a config is refused at load and before an agent launch
(`OPENAI_TEST_DATABASE_URL` with OpenCode routed), and so is a class's entry a
broader entry passes to the other class. Neither can be a config that worked
before: both involve a new key. The same entry in both class keys loads.

The refusal at config load goes by the names `gh` and git read, so a token under
a name of your own passes it. A command now warns on stderr when it loads the
configuration, and `doctor` has a `WARN` row "credential-looking allow-list
entries", for an entry containing `TOKEN`, `PAT`, `SECRET`, `PASSWORD` or
`GITHUB`, and for a `*` prefix that passes such a variable from your shell, a
provider's own prefix included: `OPENAI_GITHUB_PAT` in your shell is now said to
reach OpenCode. Names only, and nothing is refused. `PATH`,
`TOKENIZERS_PARALLELISM`, a `*_API_KEY` and a variable a CLI signs in with draw no
warning; [Agent environment](docs/configuration.md#agent-environment) has the
list.

### A fix can replace a stale PR description, with no commit and no `BLOCKED` (#423)

A review could find that the code was right and the PR's description was not,
and the fixer, which holds no GitHub credential, had no way to resolve that: the
run blocked and someone edited the description by hand. A `FIX` agent can now
resolve such a finding as `pr_body_update` with the whole new description. The
controller replaces the description of the run's own PR, reads it back byte for
byte, and returns to review; with nothing else to do it makes no commit and no
push. It keeps `Closes #n` and its markers above the agent's text, where nothing
the text leaves open can reach them, and the agent names no target. It replaces
only a description the fixer was shown whole: a very long one, one the read
context redacts or one it could not read is not offered.

**The default is on.** `safety.pr_body_updates` is `auto`; set `approve` to decide
each one (`unblock --approve-action B-...`), or `off` to keep the old behaviour.
`status`, `status --json` (`pr_body_updates`) and `status --action B-...` show it.

A description edited outside the plan is never written over or adopted, also
after the controller verified its write: the run blocks before it pushes or
records the fix, and says how to go on. An edit in the moment between the
controller's last read and its write cannot be seen, because GitHub has no
conditional update of a PR body; it is overwritten and stays in the PR's edit
history.

State protocol 15 and prompt `v17`. Older state files load and are relabelled on
their next save, and a `FIX` already entered offers no update. A file an older
controller is asked to read is refused by its label, so upgrade every controller
of a run together. See [ADR 0004 K12](docs/adr/0004-authority-boundary-and-typed-external-effects.md).

### A replacement agent sees every review round's comment, not only the oldest rounds' (#457)

The review comment text in a `REPLAN_REEXECUTE` prompt came from one budget of
24,000 characters, filled in round order, so on a long PR the newest rounds were
the ones lost: a PR of 12 rounds showed rounds 1 to 7, with round 7 cut
mid-sentence.

Now the rounds share it. A history that fits is rendered as before. One that
does not gives each round an equal share, however small (twenty long comments
show about 880 characters each), and what short bodies leave goes to the clipped
ones, newest first. A clipped body ends with a line that says how much was cut
and where the full text is: the comment's URL, and `pull-request.md` of the read
context. The oldest rounds drop out only when those lines alone overflow the
budget.

The 24,000 now counts everything the collector renders, headers and clip lines
included, as the prompt holds it after the fence escaping, not only comment
bodies. So bodies totalling just under it are clipped a little where they were
whole before, and a body of tilde runs, which the escaping nearly doubles, shows
about half as much as an ordinary one. Findings are rendered in full, as before.
A replan already prepared keeps the text its journal recorded.

### A run drives only a PR whose marker names it; `unblock --take-over` hands one over (#414)

A new state for an issue (a copied checkout, another `--state-dir`, an
EPIC namespace re-admitted after `epic archive`) used to find the issue's
PR by its `ai-implementation` marker and adopt it, even while the run that
opened it was still driving it elsewhere: two controllers then reviewed,
fixed and could merge the same PR.

Now the marker names the run that owns the PR (`"owner_run_id"`), and a
run bound to a PR drives it only while the marker names that run. Any
other body (a marker naming another run or none, no marker, a malformed
one) blocks with stop code `pr-owner` before anything more is launched,
posted, pushed or merged. A fresh run never adopts a marked PR, and `epic
archive` no longer lets the next admission adopt the issue's PR.

**Runs in flight at the upgrade stop once.** A PR opened before this
change carries a marker that names no run, so each run bound to one blocks
at its next step and needs one `--take-over`. A run waiting at
`READY_FOR_MERGE` with the merge gate closed stops at the next `resume` or
`epic recheck`; after its `--take-over` its clean review is stale, so it is
reviewed again. A run with a replan journal cannot be unblocked: if its replan
is refused, start a fresh run for the issue, take the PR over there, and close
any replacement PR the refusal names.

To take a PR over: stop the other controller, run `autoforge unblock
--take-over <PR URL> --reason "..."`, then `autoforge resume`. The
takeover is a new controller write, effect K11 (`owner_takeover`): the
unblock journals it, and the resume replaces only the marker's owner in
the PR body, reads it back, binds the PR and continues in `REVIEW`. The
write goes only over the exact body the unblock read; a body edited since
is a conflict (`effect-conflict`), and nothing is written over it. A
second `--take-over` plans the write over the body as it is then. If the
marker already names this run or the PR is no longer open, a plain
`unblock` decides from the PR as it is, writing nothing. A write
the read-back does not show is sent again by the next `resume`, at most
twice in all. Plain `unblock`, `resume`, `run --force` and `epic archive`
never start a takeover. See "Taking over a PR another run owns" in
`docs/usage.md`.

`state.json` is protocol 14. No field changed: a protocol-13 file loads
and is relabelled 14 on its next save, and one carrying a K11 record is
refused. An older AutoForge refuses a protocol-14 file.

### Agents are told to stop what they started before their final reply (#440)

The shared prompt said the controller "does not wait for the work" and that it
terminates whatever is left, so an agent could reasonably end its turn with a
background task still pending. On Claude Code that task keeps the CLI alive: in
one run a task never stopped held it for 30 minutes after the reply. #439 made
such a run complete on its reply, but the task's result is still lost, and a
reply the controller cannot read, or any reply under `output_format: text`, still
waits for a limit.

Every agent is now told to let what it started finish or stop it before the
final reply, and that the kill is a last resort. A Claude agent also gets a
section of its own: a pending background task or `Monitor` does not let the CLI
exit, so stop each with `TaskStop` and put a bound on every wait. OpenCode and
Pi agents do not get that section, since their CLIs have no such turn. Nothing
checks that an agent obeys it, and no controller behaviour or default changes;
the prompt version is `v16`, and a REMOTE run resumed by this version renders the
new templates and keeps its recorded label. The label is one of the settings the
evaluation protocol pins, so its section 11 records the move as an amendment.

### A Claude reply already in hand is no longer discarded when a background task keeps the CLI alive (#439)

`claude -p` emits a turn's `result` at once but stays alive while a background
task the agent started is pending. If that task never fired, the stream went
silent, the idle limit ran out and the timeout threw away a finished reply:
one 92-minute `ANALYZE_EXECUTE` was lost this way, with `resume` set to rerun
all of it.

Now a stream-json run whose last `result` is a success holding a
`CONTROL_RESULT` block, with no turn or tool call left open, is decided. A CLI
still running 10 s later is stopped with everything it started, a limit that
falls due in those 10 s no longer discards the reply, and the step goes on
with the reply, validated as any other. `execution.json` says `ended_by:
reply`, exit code -1 and no error, and the step's end line says `agent replied
and was stopped while still running`.

A background task that fires after those 10 s no longer gets a turn, so it
cannot revise the reply. One that fires within them does, and that turn's
reply is the run's. A reply with no block is still waited for, so an agent that
ends its turn to wait for its test suite keeps working under the idle limit, as
before. `output_format: text` is unchanged. Nothing changes a default.

Lines the controller received before the stop count first, however far behind
it was in reading them. A later turn or failure among them overtakes the reply,
and a reply among them is kept as one already read would be, so a limit that
falls due before the controller has read it does not discard it. A reply does
not stand once the stream outran the controller's queue and lost lines, because
what was lost could have been that turn: the step fails, or times out if a limit
fell due. What the CLI writes while it is being stopped counts for nothing.

### An evaluation protocol for Issue Memory and multi-agent execution, registered before any real run (#318)

*Historical (2026-12-02, #630): the protocol, its harness and the
`make eval-fixture` target were removed. This entry describes them as they
were at `d367a14` (`d367a1495874e436112a184dcf8e56c14fddb326`), the last
commit that contains them; on a later tree `make eval-fixture` is no longer
a target.*

[`docs/evaluation-protocol.md`](https://github.com/iceboundrock/AutoForge/blob/d367a1495874e436112a184dcf8e56c14fddb326/docs/evaluation-protocol.md) fixes, before
anyone has seen an outcome, what would count as Issue Memory and multi-agent
execution earning their cost: the arms, twelve pinned tasks from this
repository's history with hidden tests and a lesson a Memory arm starts with,
what is held equal, what is measured, and the go/no-go thresholds, margins,
sample and cost ceilings. `make eval-fixture` ran the no-memory baseline on fakes through the unchanged
engine and reported reproducibly on the harness, and said it was no evidence
of model quality. No real run has been made, and nothing here starts one: a real
run is the ordinary `autoforge` command on a disposable repository, separately
approved. Nothing about a run of AutoForge changes.

### A merge whose outcome is unknown is no longer reported as "nothing was merged" (#376)

When the controller's re-read of a PR failed right after `gh pr merge`,
the merge outcome was unknown, yet three `BLOCKED` reasons could still say
nothing was merged: the one at `merge.max_verification_attempts`, the one
a later `MERGE` step gave when it could not read the PR at all, and the
`workflow.max_total_steps` one, which also offered "start a new run". An
operator could take that route for an issue whose PR had already merged.

Now the first two say the outcome is unknown. In `MERGE`, the budget's
reason reads the PR once and says what GitHub holds: `OPEN` or `CLOSED`,
so nothing was merged; `MERGED` and not counted; or unknown, for a read
that fails, answers with another PR, or reports no state GitHub uses. The
same holds in `READY_FOR_MERGE`, which `unblock` enters to reconcile such a
merge, and for a refused checks read whose identity read does not show the
PR's state: it keeps the credential's remedy and says the outcome is
unknown. Each reason where a merge may have landed names the way out
instead of a new run: fix what stopped the run, then `unblock`, which
sends a PR merged at the clean-reviewed HEAD to `READY_FOR_MERGE`, where
`resume --allow-merge` counts it once. The run stops in the same phases as
before, and nothing is counted or merged differently; the one new GitHub
call is that read, made only when the budget stops the run.

### A push to a PR held at `READY_FOR_MERGE` goes back to `REVIEW` with the merge gate closed (#447)

- A run held at `READY_FOR_MERGE` by the closed merge gate (the default)
  kept a clean review of a head its PR no longer had: after a push, a
  rebase or a force push to the PR branch, `resume` re-printed the old
  banner, `step` stopped at the merge gate, and only editing `state.json`
  or `run --force` moved the run on. Now `resume` and `step` read the PR
  from GitHub first (its HEAD and base, then the merge base; not its
  checks or the review comment). A PR that moved since the review, a
  retarget or a base rewritten under its name included, goes back to
  `REVIEW` of the new revision, nothing merged, and `resume` goes on to
  review it; the new round certifies the new head alone. A PR still at
  the reviewed revision holds as before, and nothing is written.
- `resume` of a `READY_FOR_MERGE` run now reads GitHub, so a failed read
  exits 1 with the phase unchanged, where it printed the banner. It also
  checks the run's recorded configuration first, as `step` always did: a
  changed configuration refuses (exit 2) unless `--accept-config-change`.
  `resume --dry-run` reads nothing and prints the banner.
- An answer from GitHub that does not establish the PR's revision is an
  error, never a hold: a PR with no state or one other than `OPEN`,
  `CLOSED` and `MERGED`, an `OPEN` PR with no HEAD or no base, or an
  answer naming another PR makes `resume` and `step` exit 1 with the
  phase and the state unchanged. Only a PR GitHub reports `CLOSED` or
  `MERGED` holds without being compared.
- `autoforge epic recheck <EPIC URL> <ISSUE>` is the same read for an
  issue the parallel EPIC scheduler settled at `READY_FOR_MERGE`, which the
  scheduler never relaunches and a standalone `resume` refuses. While no
  scheduler runs (it takes the repository lock, then the issue's run lock)
  and with no open claim, it reads the PR; one that moved goes back to
  `REVIEW` in the same run, its review history and claims kept, and the
  next `epic resume` admits the issue and reviews the new head. No agent
  runs and nothing is written to GitHub. `epic status` names it, with
  `epic resume`, as the next steps of a `ready-for-merge` issue. The
  scheduler and its workers still never read a settled issue themselves.
  Its step for a moved PR is held to the run's step budget like any other:
  one that leaves the run `BLOCKED` exits 1 and prints the run's reason and
  its `stop:` line, as `step` and `resume` do, with the scheduler's routes.

### `status` shows where an unjournaled review comment may have come from (#416)

When `REVIEW` blocks on a round comment the controller did not journal
(ADR 0004 D9.6), its reason names only the comment, and working out
whether it was a stray comment or another controller's own review meant
reading state files, run logs and GitHub by hand. Now `status` of such a
`BLOCKED` run reads the PR's comments again and, under the reason,
prints what GitHub and this checkout hold about each comment the round
blocks on; `status --json` carries the same as `unjournaled_review`
(`null` when there is none):

- when GitHub says the comment was created, and how long after the run's
  creation and after the run's last reviewer launches in its run log; the
  login GitHub names, the comment's marker (at most 20 of its finding ids
  and 10 of its markers' defects, each with their count), length, SHA-256 and a short excerpt. The length and
  SHA-256 are of GitHub's text: a body `gh` printed with a `^` is read
  again exactly, since `gh` rewrites control characters and the text of
  their escapes. When that read fails, the report gives the print's
  instead and says so. The excerpt is always `gh`'s print;
- every state directory on this checkout that journaled it (a review
  comment effect record observed at it, or `last_review_comment_url`
  naming it); one that holds only a plan for its round (an effect record
  for its marker not observed at it), or whose review history records its
  round at its HEAD, is listed as that, not as the comment's journal, with
  how the plan's payload compares with GitHub's text. A plan names no
  comment, and a foreign comment posted after it was saved carries the
  same marker. Then the state directories bound to the PR. The
  directories read are the one `status` reads, those in it and under the
  configured `state_dir`, those beside it when it lies elsewhere, and the
  scheduler namespaces; an unreadable one is listed, and so is a directory
  that could not be opened or listed, with the search then reported
  incomplete;
- the PR's other `ai-review-result` markers, the commits GitHub lists for
  the PR committed after the comment (author, committer, time after it;
  GitHub records when a commit was made, not when it was pushed), and the
  PR's `ai-implementation` marker (at most 10 of the issues it names and of
  its defects, with their count) and HEAD.

It is evidence only: it names no author, adopts, deletes and writes
nothing, and takes no lock. Bodies, commit messages, names and e-mail
addresses are redacted, put on one line and bounded. A failed read is
reported and `status` still exits 0. The cost is one more GitHub read
(the PR's comments) for a `BLOCKED` run with a bound PR, HEAD, base and
merge base, and two more (the PR and its commits) when such a comment is
found, plus the exact read of each such comment `gh` printed with a `^`
(at most 10). The block reason now names the `status` command to run.

### A body the controller writes back keeps text `gh` rewrites, and an operator's exact comment verifies (#328)

- The controller writes an adopted PR's body (K3), a follow-up issue's
  body (K6) and the EPIC body around its roadmap section back whole. It
  read them through `gh`, which prints control characters and the text of
  their escapes (`\u001b` in a body) as caret notation, so its own write
  replaced a human's `\u001b` with `\^[`. Where `gh`'s print of such a body
  holds a `^`, the body is now read exactly from `https://api.github.com/`
  (#327's read), and the payload, its digest and the read-back use that
  text, so the human's text is written back byte for byte. A body whose
  print holds no `^` costs no extra request.
- An operator comment (K10) holding its payload byte for byte is verified
  as `exact` when the payload holds escape text, where it was a conflict;
  one holding a control character where the payload holds caret text
  (`^C`) is a conflict, where it was `exact`. A bound comment is still
  compared by the digest of `gh`'s print, as when it was bound.
- Work an earlier version left part done never writes the rewrite: a
  planned append is rebased onto GitHub's text, an `UPDATE_EPIC` section
  composed against the print is asked for again on `resume`, and an
  operator comment it would not verify is verified by `unblock`
  ([GitHub safety](docs/agent-guides/github-safety.md#ghs-sanitizer-and-the-exact-read-327)).
- What the controller shows and what it judges are one version. The
  `UPDATE_EPIC` prompt quotes `gh`'s print of the roadmap section while the
  splice is bound to the exact text, and REVIEW's operator evidence quotes
  `gh`'s print of a comment while it compares the exact text's digest. A
  print that is not the exact text's (an edit between the two reads) is
  never paired with it: the EPIC is read again, and blocks before any
  launch when it changes again; the operator comment is reported as having
  changed while it was read, with no body quoted and no digest compared.

### `rebind-epic` moves an existing standalone run to its issue's native parent, and `status` warns when they differ (#435)

A run records its EPIC once, and #293 only fixed how a new run chooses it.
A run created earlier, or whose issue moved under another EPIC after it
started, would still post its `UPDATE_EPIC` progress comment and roadmap
section on the EPIC it recorded. The only ways out were `run --force`,
which discards the run, or editing `state.json`. Now:

- `status` reads the issue's native parent (one `GET` of the issue) and,
  when it is not the recorded EPIC, prints a `WARNING:` line with the
  read-only preview command, and `status --json` carries
  `epic_parent_check`. It changes nothing, and a failed read only says
  so (`status` still exits 0). `status` now needs GitHub access for this
  line, as `run` does;
- `rebind-epic --issue ... --from <recorded EPIC> --to <native parent>
  --reason "..."` replaces the recorded EPIC and nothing else: not the
  run id, issue, PR, branch, reviews, counters, evidence, approvals or
  worktree. It writes nothing to GitHub, runs no agent and does not touch
  the merge gate. `--dry-run` reads and prints the decision and writes
  nothing;
- it is deliberately narrow, and refuses (exit 2, nothing changed) rather
  than migrate anything: only a standalone run whose state directory is in
  the repository the command runs in (so the controller lock it takes is
  the run's own; another clone's state, a namespace in another repository's
  git directory, or a state directory in no repository is refused), only in
  `READY_FOR_MERGE` or `BLOCKED`, only before the run's own PR is merged
  and counted, only with no effect record, entry observation, completion
  context, replan journal, rejected `UPDATE_EPIC` selection or another
  issue's counted merge, only to the issue's open native parent on GitHub,
  only when the old EPIC carries no progress comment for the issue, and
  only when `--from` is the EPIC the run records now. A failed GitHub
  read exits 1;
- the preview reports a held controller lock and a scheduler's issue as
  the applied command would refuse them, without taking the lock or
  writing a lock file;
- the decision goes to the run log and the transition to
  `<state dir>/epic-rebinds.json` before the state's atomic save, so an
  interruption leaves the old or the new binding. A repeat of that very
  rebind reports `already bound`; a request that only names the recorded
  EPIC as `--to` (another `--from`, or a run bound so since it was
  created) is refused.

Runs that reached `UPDATE_EPIC` (their PR counted), or with writes on the
old EPIC, still need the manual fallback the guide describes. See
[Rebinding a run to its issue's parent](docs/usage.md#rebinding-a-run-to-its-issues-parent).

### `unblock --rereview`: a fresh review round instead of another fixer launch (#428)

A run `BLOCKED` with the PR at the reviewed HEAD and the round's findings
open could only be unblocked into `FIX`. When you had resolved a finding
outside the repository (a PR description rewritten by hand), the relaunched
fixer saw neither your change nor your `--reason` and blocked again, and
leaving `BLOCKED` meant editing `state.json`.

`autoforge unblock --rereview --reason "..."` gives up that round's `FIX`
and re-enters `REVIEW`: a new round reviews the same HEAD and reads the PR
as it now stands. The round's findings are not marked resolved: they are
handed to the new round to re-check, as when the PR moves, and it may raise
them again. The new round counts against `workflow.max_review_rounds`.
The flag is refused, with nothing written, when the round's `FIX` plan is
saved; when the merge base moved since the review (the base was rewritten
under its name: unblock without the flag, and `FIX` sends the PR to a fresh
review without launching the fixer) or cannot be proven unchanged; when the
agent worktree's `HEAD` is anything but the reviewed HEAD (an unpushed
commit of the fixer's, say); when the agent worktree holds uncommitted
changes, which the new round's reviewer would read and test instead of the
reviewed commit (move them out, or unblock without the flag to let `FIX`
continue from them), including an edit to a file the worktree's index
marks assume-unchanged or skip-worktree, or one that a clean filter or
another conversion its attributes name maps back to the committed content,
which `git status` does not list: AutoForge compares every tracked file's
bytes with the reviewed commit itself, with no git process reading the
worktree, so a worktree whose checkout converts content (Git LFS,
`eol=crlf`) is refused too; when a submodule's path in the agent worktree
holds anything but the empty directory a checkout leaves an unpopulated
submodule (a populated submodule, or files put there), whose content
AutoForge cannot prove the reviewed commit's and which `git status` lists
only as far as the submodule's `ignore` setting lets it, or not at all
(`git submodule deinit` empties a submodule that holds no change and
refuses one that does); and wherever a plain `unblock` would not re-enter
`FIX` with open findings. It excludes `--approve-action`,
`--decline-action` and `--bind-evidence`.

The history entry records the abandoned finding ids (`action`), the run
log adds `metadata.abandoned_findings`, and `status` shows both. A `FIX`
agent that reports `blocked` now names the flag in the step's message; the
saved block reason is still the agent's own text. The state protocol is
unchanged. The `REVIEW` prompt says when its prior findings come from a
re-review, and whether the PR moved after the request (a push before the
round bound its revision); the prompt version is `v15`, and a REMOTE run
resumed by this version renders the new template and keeps its recorded
label.

### A stopped run says how it stopped and what applies next, from typed facts (#369)

After its last line, `run`, `step` and `resume` print one `stop:` line
naming the outcome (`blocked`, `failed`, `resumable_error`, or `refused`
for an exit-2 refusal), a reason code, its source (the controller sink
that blocked, the agent's own status, the error's class, or the saved
state) and the routes that apply: `unblock` then `resume` for `BLOCKED`,
a new run for `FAILED`, `resume` when the phase is unchanged, the same
command once fixed for a refusal. `status` shows a `Stop:` line for a
`BLOCKED` or `FAILED` run, and `status --json` a derived `stop` object.

The code is advice: no decision reads it, and `unblock` re-reads GitHub
whatever it says. It is not saved in the state file, which is unchanged, so
`resume` and `status` on a stopped run show `reason unknown, from state`;
`Reason:` keeps the text. An error of `unblock` prints no `stop:` line.
A run log refused after a launch's attempt was saved still exits 2 and
still says to repair the log directory and `resume`; its `stop:` line is
`resumable_error`, reason `run-log-refused`, never a refusal that points to
a new run.

Seven `BLOCKED` reasons told you to `resume`, which refuses a `BLOCKED`
run: a conclusive read failure of the default branch or of the branch's PRs
before `ANALYZE_EXECUTE` launched, of the EPIC body before `UPDATE_EPIC`
launched, and of the next issue `UPDATE_EPIC` selected; an EPIC body with
more than one roadmap section; a roadmap section that could not be written
and read back; and more than one open PR, or an unreadable marker, claiming
the issue. They now say `unblock`.

A scheduler namespace's `READY_FOR_MERGE` is routed to a merge by hand
only: its worker never merges, whatever the merge gate says. Where nothing
says whether a state directory is a namespace's (`status` outside a git
repository, `resume --dry-run`, which runs no git), the `stop:` line gives
only the routes both views share, and `status --json` and
`resume --dry-run` work outside a git repository as they did before; the
`stop` object names the view it took.

`tests/stop_corpus.py` counts every run a state directory holds evidence
of, by run id: the current state, an archived or quarantined one, and the
run log of a run a new run replaced. A run whose state does not load or is
gone is `undecidable` with its run log still counted, and operator actions
are counted apart from launches. It never opens a FIFO, a link or an
oversized run log, and counts a line with a field of an unexpected type as
malformed instead of failing. A launch is an agent's or a controller
command's by the producer its line names, so an agent's line from before
#193, which carried its limit in `timeout_seconds`, is still an agent's. A
scheduler namespace's state is classified in the scheduler's view (a
`MERGE` or `UPDATE_EPIC` there is a hand-off, and its routes are the
scheduler's), and a state directory whose view nothing establishes leaves
such a phase `undecidable`. A path given that is missing, a link or no
directory, and a directory on the way down that cannot be listed, is
reported with the stage that failed, and the summary says its input is
incomplete instead of counting fewer runs. A line the controller writes of
itself that records no invocation, such as the EPIC a new run binds, is
counted as bookkeeping (`autoforge.stop-corpus/4`), never as a launch, so
it inflates no launch total and dilutes no failure rate.

### A new run records the issue's native parent as its EPIC, and `--epic` is the fallback (#293)

`run` used to record whatever `--epic` named, so a run of #257 started with
`--epic` #158 recorded #158 although #257's parent on GitHub is #255, and
its `UPDATE_EPIC` would have written to the wrong issue. Now:

- a new run's EPIC is the issue's GitHub-native parent (its direct one, for
  a nested issue). A `--epic` naming another issue is shown and not used;
- `--epic` is optional, and is the EPIC only for an issue GitHub reports
  with no native parent. With neither, `run` refuses (exit 2). A parent
  named in the issue's body, a task list, a roadmap or a title never
  counts;
- `run` refuses (exit 2) a parent in another repository, a closed issue
  and a closed EPIC, and refuses (exit 1) when reading the issue or its
  EPIC fails, is denied or is cut off. A failed read never falls back to
  `--epic`, and a refusal writes nothing;
- the issue is read again after its EPIC, and `run` refuses (exit 2) an
  issue whose parent or state changed on GitHub between the two reads,
  instead of recording the parent it read first;
- `run` checks that the checkout's `origin` is the issue's repository (as
  GitHub names it) before it writes anything, replaces a run with
  `--force` or moves an unreadable state aside, instead of only at
  INITIALIZING after the first save; another repository, or an `origin` or
  repository that cannot be read, refuses with exit 1. So does a `gh repo
  view` answer that does not name the repository, which AutoForge used to
  read as the repository it had asked for;
- `run` and `run --dry-run` print `--epic`, the native parent and the EPIC
  used, and the run log records which source was used. The dry run now
  makes the same checks and read-only reads: the checkout's `origin`
  (`git remote get-url`, so it runs in a checkout of the issue's
  repository) and, through `gh`, the repository, the issue, its EPIC and
  the issue again;
- `status` labels the EPIC as the one recorded when the run was created.
  An existing run keeps its EPIC whatever happens to the issue's parent
  on GitHub; `rebind-epic` (#435, above) is the operator's explicit way to
  change it.

See [Which EPIC a run records](docs/usage.md#which-epic-a-run-records).

### REVIEW's block on a review comment it did not post says what happened and who may own it (#415)

`REVIEW` still blocks on a comment carrying the round's review marker that
the controller did not post, and still never adopts or duplicates it. The
reason changed:

- it says "nothing was launched" only when no reviewer was launched since
  the phase was entered. Found after the reviewer returned, it says a
  reviewer ran, nothing was planned or posted, and names the run log's
  `control-result.json` that holds the result. Found before a correction
  or a transient retry, it says the launch before ended without a usable
  result and names its run-log directory. Found when a run is resumed
  after an earlier launch of the round, it says that reviewer ran or may
  have run and where its step directory is, and claims no result;
- it names another AutoForge controller using the same GitHub login, on
  another machine or in another clone or state directory, as a possible
  author, beside a human and an agent;
- it no longer tells you only to delete the comment. Delete a stray or
  foreign comment (or its marker), then `unblock`. If the comment is
  another controller's review, do not delete it and do not `unblock`:
  stop one of the two runs. Two or more such comments get the same
  remedies, before the reviewer runs and after it returns, instead of
  "remove them, then unblock".

### One troubleshooting guide, indexed by symptom (#260)

[docs/troubleshooting.md](docs/troubleshooting.md) collects what
`docs/usage.md`, `docs/getting-started.md` and the agent guides each said
about a run that stopped: it starts from the message or state you see
(BLOCKED, FAILED, "State unchanged", a killed agent, a provider error, an
interrupted process, a held lock, a change made on GitHub) and says what
the controller did and which command continues. It also has:

- one exit-code table for `run`, `step`, `resume`, `unblock`, `status`,
  `doctor` and the removed `local`;
- a recovery-scenario table in which every row names the tests that hold
  its behaviour, checked by `tests/test_troubleshooting_guide.py`;
- the cases no test covers yet, listed as known limitations rather than
  as recoveries.

No behaviour changes. `docs/usage.md` keeps the sections that AutoForge's
own messages point to by name.

### A Python without `os.memfd_create` cannot enforce the outer sandbox, and says so (#389)

On a Python built without `os.memfd_create` (uv's CPython 3.12.13 build
is one), every sandboxed launch raised `AttributeError`, and so did
`autoforge doctor`, which exited without its report. Such a Python cannot
hand `bwrap` a launch's options, so it now cannot enforce:

- `doctor`'s capability row says `unsupported: this host cannot provide a
  Python with os.memfd_create, ...`, naming the interpreter, and the mode
  row says what the configured mode does about it;
- under `sandbox.mode: required` (or `preferred`), a step that launches is
  refused before anything of it is saved or launched, as on any host that
  cannot enforce;
- the default, `disabled`, is unaffected.

Use another build of the interpreter to enforce the outer sandbox.

### A run a newer controller wrote names the controller that refused it (#265)

- A command that meets a `state.json` labelled with a newer protocol still
  refuses it with exit 2 and writes nothing, and now says which code
  refused it: the state file, the label and what the file records (run id,
  writer), then the controller's version and protocol, the file Python
  imported it from, the interpreter and the working directory, and a
  `status` command with this command's `--config` and `--state-dir` for a
  controller that speaks the run's protocol. It suggests no edit of the
  file and no `run --force`. `status`, `step`, `resume`, `unblock`, their
  dry runs and `run` all print it; the exit status is unchanged.
- A newer label is now refused before the file's phase is read, so a run
  of a newer controller with a phase this one lacks is reported as a newer
  protocol, no longer as `state file has unknown phase`. The mode is still
  read first, so a LOCAL file is still an unknown mode.
- `run` over a newer controller's run, or over a state whose label no
  protocol has, no longer advises `repair it, or use 'run --force'`;
  `run --force` still moves it aside as `state.json.corrupt-<timestamp>`.
- The diagnostic's paths and the `--config` and `--state-dir` values it
  repeats are redacted before they are cut, kept to one printable line
  each and bounded; a value that cannot be repeated exactly as typed is a
  labelled placeholder.
- **Behaviour change:** a standalone state at `config.state_dir` of a
  protocol the controller does not read (newer, or no protocol's) no
  longer holds nothing: `epic run` and `epic resume` admit no issue at all
  while it is there and exit 1 (`degraded`), since the issue that run
  holds is unknown. A standalone state that does not load for any other
  reason still holds nothing and is reported.
- `epic status` shows a namespace state of a newer protocol as
  `uncertain(state-corrupt)` as before, but points at a controller that
  speaks it instead of `epic archive`, and one of a label no protocol has
  says that no controller reads it, with neither `epic archive` nor a
  repair by hand; the scheduler's and a worker's messages name the
  refusing controller.
- The scheduler's lines, `epic status` and `epic run --dry-run` name the
  configured standalone state file redacted, on one printable line and
  bounded, as the CLI's diagnostic does.
- Those reports keep the refusal of a state of a newer protocol, or of no
  protocol's label, and the refusing controller's protocol, import path
  and interpreter whole however long the state file's path, and name the
  file last; a path of several hundred characters used to push them past
  the reports' 1,000-character bound. `epic run --dry-run` now reports
  such a namespace state as the scheduler does.
- `doctor` has a first row, `controller`: the code a command line runs and
  the state protocols it reads. It never fails.
- [Running the remote workflow](docs/usage.md#a-run-a-newer-controller-wrote)
  walks through the case that motivated it (#243, PR #254: a protocol-11
  run resumed by protocol-10 code) and choosing the code with
  `uv run --project` while keeping the working directory and flags.

### A first run, from nothing: the guide, starter configurations, and a `doctor` that a new repository can pass (#259)

- [Getting started](docs/getting-started.md) takes a newcomer from nothing
  to a first run on a repository of their own, a new private one
  (recommended) or an existing one they may change once they accept the
  run's scope and risks: prerequisites, installing, the EPIC and the issue
  to write, keeping `.autoforge/` and `autoforge.yaml` out of git, a
  configuration, what each `doctor` row means, a dry run, a real run,
  `READY_FOR_MERGE` and `BLOCKED`, and the common first-run failures with
  their exact messages. [Clean-room first run](docs/clean-room.md) is the
  procedure that checks it at each release candidate, in a fresh
  environment, with the installed revision, the documents and the starter
  all from the candidate under test.
- Two starter configurations under `examples/`:
  `starter-two-providers.yaml`, the built-in routing written out, and
  `starter-claude-only.yaml`, Claude Code for every phase, whose review is
  therefore not cross-vendor. Tests load and validate both, and the built-in
  defaults do not change.
- **`doctor`'s "default branch requires checks" row is a `WARN`, not a
  `FAIL`, while the merge gate is closed** and the default branch visibly
  does not require the check (no rule, a missing context, an inactive
  ruleset, a bypass actor). Only the merge gate relies on that rule, and a
  run with the gate closed stops at `READY_FOR_MERGE` for a human, so a
  new repository without CI no longer fails its first `doctor`. With
  `safety.allow_merge: true` it is a `FAIL` as before, and the merge gate's
  own checks do not change.
- `doctor` without `gh` installed printed `autoforge: error: executable not
  found: gh` and no row. It now prints every row: `gh available` fails, and
  the rows that read GitHub are skipped, except that "default branch
  requires checks" fails with the merge gate open, as it does whenever it
  cannot read the branch rules. A `gh` that starts for one read and not for
  a later one gets the same rows.
- `doctor` no longer fails `agent 'claude' keeps integrations off` when
  Claude Code cut its `--help` short: 2.1.314 writes only part of it to a
  pipe, before the flags the row looks for. A help that ends mid-line is a
  `SKIP` that says so and how to check by hand.
- The `READY_FOR_MERGE` banner said "Automatic merge is disabled in this
  milestone"; it now says the merge gate is closed and what opens it.
- `make dist-check` also installs the wheel with `uv tool install`, and,
  with no credential and no agent CLI, checks `doctor`'s rows that need
  neither, with the built-in routing and with each starter, and a dry run
  with each starter.

### A sequential run's next issue must be a sub-issue of the EPIC (#287)

**Behaviour change:** `UPDATE_EPIC` switches only to a native sub-issue of
the EPIC, the rule `autoforge epic run` admits by. Until now the controller
accepted any open issue of the repository other than the EPIC and the
issue just finished, so on a public repository injected text could make a
stranger's issue the next task (finding M6 of the #257 audit).

- The selected issue must name the EPIC as its parent on GitHub and have
  no sub-issues of its own. An issue the EPIC body only mentions, in a task
  list or as `#n`, is refused, and so is a nested EPIC. A refusal takes the
  bounded re-selection as before: the agent is asked once more with the
  reason, then the run is `BLOCKED` on the issue it just finished, with
  nothing switched. A sequential run over an EPIC that lists its issues
  only in its body now stops there: add them as sub-issues of the EPIC, or
  start each with `autoforge run`.
- The check is one more read of the selected issue
  (`GET /repos/{owner}/{repo}/issues/{n}`). An answer without the
  sub-issue summaries blocks the run as a conclusive GitHub failure. An
  issue that read reports closed is refused, even when the issue read
  just before said `OPEN`.
- `null` (the EPIC is complete) is no longer taken on the agent's word.
  The controller reads the EPIC's sub-issue listing, which must hold as
  many issues as the EPIC counts, as for `autoforge epic run`. While an
  open sub-issue it would accept remains, `null` is refused and asked
  again once, then the run is `BLOCKED`. A listing short of the EPIC's
  count (GitHub leaves out a sub-issue the token may not read), or one
  that cannot be read, blocks the run instead of ending it as `DONE`. The
  check comes before the roadmap section that reports the EPIC complete
  is written.
- The first issue, the one `run --issue` names, is not held to the rule.
- The agent's read context gains `epic-sub-issues.md`: the EPIC's native
  sub-issues with their state and title, and the EPIC's own count of them,
  so a sub-issue the EPIC body never names is still identified and an
  incomplete listing says so. Both `UPDATE_EPIC` prompts state the rule.
  The prompt version is `v14`; a REMOTE run resumed by this version
  renders the new templates and keeps its recorded label.
- Blockers are not read: the order of a sequential run stays the agent's
  choice. No default or configuration key changes.

### LOCAL mode is removed (#387)

**Behaviour change:** LOCAL mode, the GitHub-free workflow, is removed
without compatibility and without a deprecation release (ADR 0009).
`autoforge local` (`init`, `run`, `doctor`), the `local:` configuration
key, LOCAL runs and `docs/local-mode.md` are gone. No release from this one
on continues, shows, migrates or converts a LOCAL run, and nothing of one
becomes REMOTE evidence.

What an operator with LOCAL files meets:

- `autoforge local …` exits 2 with argparse's
  `invalid choice: 'local'`, before any configuration is read, any lock
  taken or any file touched.
- A configuration file with a top-level `local:` block is refused by every
  command that loads it, the `epic` commands included:
  `<file>: unknown key(s) under 'the top level': local (known: …)`, exit 2.
  `doctor` reports the same text as its failing `config` row and exits 1.
  The controller copies no LOCAL setting into a REMOTE one: commands that
  were in `local.validation_commands` validate REMOTE runs only once they
  are in `validation.commands`, which runs each in a byte-exact export of
  the candidate commit, not in the working tree.
- A command no longer looks for a run at `<git dir>/autoforge/state`, where
  a LOCAL run kept its state by default. Without `--state-dir` it reads
  `state_dir` only (`.autoforge` by default) and, with a LOCAL state only
  in the git directory, says `no state file at .autoforge/state.json — …`.
- A LOCAL state in a directory a command does read (`--state-dir`, or a
  `state_dir` the LOCAL run also used) is refused by `status`,
  `status --json`, `step`, `resume` and `unblock` with
  `state file has unknown mode 'LOCAL'`, exit 2, and nothing is written.
  `run` refuses it as an unreadable state file, exit 2. `run --force`
  moves it aside as `state.json.corrupt-<UTC timestamp>`, never replacing
  an existing file, and starts a REMOTE run that reads nothing of it. The
  `.corrupt-` suffix is what every state file that does not load is moved
  aside under, not a finding that the file is damaged.
- With such a state at `state_dir`, `epic run` admits as before and says
  `the standalone state … cannot be read: state file has unknown mode 'LOCAL'`;
  `epic status` lists the same problem.

No command continues, converts or deletes what a LOCAL run left. A LOCAL
state in a directory a command reads is read only to be refused or
reported as above, and `run --force` moves it aside; `doctor` lists the
LOCAL sandbox cache, by size, among the sandbox directories. Nothing else
of a LOCAL run is read, and keeping it costs disk space only.

What a LOCAL run left, which you may archive or remove by hand:

- its state file and its run logs in its state directory:
  `<git dir>/autoforge/state` by default (`.git/autoforge/state` from a
  main checkout, `.git/worktrees/<name>/autoforge/state` from a linked
  one), or the `--state-dir` or non-default `state_dir` it was started
  with. The state file is `state.json`, or `state.json.corrupt-<timestamp>`
  once `run --force` has moved it aside; its `mode` field is `LOCAL`, and
  its `run_id` field names its logs, `logs/<run_id>/`;
- `<git dir>/autoforge/sandbox/local`, the sandbox cache, if a run used the
  outer sandbox;
- the `local:` block of the configuration file.

A state directory can hold REMOTE runs as well, and removing it whole
destroys them. A REMOTE run started there with the same `--state-dir` or
`state_dir` keeps its `state.json` and `logs/<run_id>/` there, and so does
the REMOTE run `run --force` started: after it, the directory holds that
run's state and logs beside the LOCAL `state.json.corrupt-<timestamp>`.
Before you archive or remove anything in a state directory:

1. Run `autoforge status` on it (`--state-dir <dir>`, or the configuration
   that names it). If it shows a run, that run is REMOTE and may be one you
   are still running: keep `state.json` and `logs/<run_id>/` for the id on
   its `Run:` line. `state.json` is the LOCAL run's only when `status` says
   `state file has unknown mode 'LOCAL'`.
2. Keep everything else that is not the LOCAL run's: the logs of other
   runs, and every `.corrupt-` file whose `mode` field is not `LOCAL` (or
   that has none), which an earlier REMOTE run left.
3. Archive, then remove, only the LOCAL state file and its
   `logs/<run_id>/`: for example `tar -czf local-run.tar.gz -C <dir>
   <state file> logs/<run_id>`, then `rm -r <dir>/<state file>
   <dir>/logs/<run_id>`, where `<state file>` is `state.json` or
   `state.json.corrupt-<timestamp>`. Remove the directory itself only when
   nothing else is left in it: `rmdir <dir>/logs <dir>` refuses otherwise.

Never remove `<git common dir>/autoforge` as a whole: beside LOCAL's
default state directory and sandbox cache, it holds REMOTE's worktrees,
the repository lock, the scheduler's state and REMOTE's sandbox
directories.

`features/<slug>.md` and the changes a LOCAL run made in the working tree
are your own work, not runtime state, and nothing above removes them: keep,
commit or discard them as you would any other change. The working tree
also holds the configuration file and, by default, REMOTE's state
directory `.autoforge`; a clean-up of the working tree must keep both.

`sandbox.mode: preferred` stays an accepted value and now means `required`
everywhere: its fallback to logical isolation existed only in LOCAL. No
REMOTE launch changes, and a REMOTE run pinned to `preferred` compares as
before.

### The state file is protocol 13, without LOCAL's twelve fields (#388)

**Behaviour change:** with LOCAL's code gone (ADR 0009), the state file
is protocol 13 and `status --json` loses twelve keys:
`feature_spec_path`, `feature_spec_sha256`, `base_head_sha`,
`base_branch`, `local_run_contract`, `workspace_fingerprint`,
`reviewed_workspace_fingerprint`, `local_fix_rounds`,
`local_pending_phase`, `local_pending_fingerprint`,
`local_pending_attempts` and `baseline_dirty_paths`. They were LOCAL
mode's, and a REMOTE run always held them empty. `mode` stays, always
`"REMOTE"`. Nothing else in the file changes.

- A REMOTE state file of an earlier protocol loads as before when each of
  the twelve is absent or empty (`""`, `0`, `{}` or `[]`), as every REMOTE
  run saved them. Loading it writes nothing; its next save writes
  protocol 13 without them.
- A file of an earlier protocol with any of the twelve not empty is
  refused and left as it was. Only LOCAL wrote such a value, so the file
  is hand-edited or foreign. Protocol 12 refused only a non-empty
  `local_run_contract` or `local_pending_*`.
- A protocol-13 or unlabelled file carrying any of the twelve, even
  empty, is refused as carrying an unknown field.
- A LOCAL state is refused by its mode under every protocol, 13 included,
  before any of this (#387).
- An older AutoForge refuses a protocol-13 file.

### The outer sandbox says why a kernel lacks the Landlock scope, not only that it does (#349)

- A host whose kernel did not report a Landlock ABI was told "the kernel's
  Landlock ABI is unavailable; the abstract-socket scope needs ABI 6 (Linux
  6.12) with Landlock enabled", even on Linux 7.0 when the call answered
  `EOPNOTSUPP` (an LXC container on a Proxmox VE kernel). The refusal, the
  capability probe and `doctor`'s capability and mode rows now give the
  kernel's answer: an ABI below 6 by its number, `EOPNOTSUPP` (Landlock
  built in but disabled at boot, or a seccomp filter that returned the
  same errno), no Landlock call (`ENOSYS`: a kernel before 5.13 or without
  Landlock, or a seccomp filter that hides it), or any other errno. Only
  the first says it needs Linux 6.12. The `EOPNOTSUPP` refusal names the
  `lsm=` boot parameter that enables Landlock, the host's for a container,
  and says to keep the modules the kernel boots with: `lsm=` replaces the
  whole list, so `lsm=landlock` alone would turn the others off.
  [Compatibility](docs/compatibility.md#outer-sandbox) lists the four, and
  records the Proxmox VE container as unsupported as measured: its seccomp
  filter could have given the `EOPNOTSUPP`, and whether enabling Landlock
  on the Proxmox host is enough inside the container is not yet verified.
- `tests/sandbox_host.py`, which CI's `sandbox` job runs, records the same
  answer in its summary instead of "unavailable".
- Which hosts can enforce does not change, and neither does the
  capability the gate and `doctor` name (`landlock`). No default,
  configuration key or prompt changes.

### An idle timeout names when the silence began, and a Claude run's summary records where its stream stood (#343)

- `last_activity_at` in `execution.json`, and the time in the error
  (`made no progress for 900s (last activity ...)`), counted what an agent
  wrote while it was being killed: Claude flushes a few records on
  SIGTERM, and Pi answers its `abort`. In all nine idle kills in one
  operator's logs it fell 0.04 to 2 s before `finished_at`, so the error
  named a time one idle timeout after the agent had gone silent. It is now
  the last output before the kill or a loop stop. What follows is drained
  but not counted, and only part of it is kept: every `stderr.log` keeps
  what the CLI writes there, and an OpenCode or text-mode Claude run's
  `stdout.log` its stdout, but a stream-json Claude run's and a Pi run's
  stdout records are reduced into `provider_summary` and never logged, and
  Claude's records written while it is killed are not reduced either.
- A Claude run's `provider_summary` adds `turns` (opened) and
  `open_tool_calls` (calls whose result had not arrived). With `results`
  they suggest whether a killed run was between turns, its CLI kept alive
  by a background task or wakeup the agent had left pending, or inside a
  tool call. They are not a verdict: a turn that ends while a background
  agent runs gets its result late and that agent's own calls count as
  open, a skipped oversize `tool_result` leaves its call open, and at most
  1024 open calls are tracked. Five of the nine kills were between turns,
  three of those waiting for a test suite the agent had started in the
  background. The other four were three OpenCode runs hung after a
  dropped connection and one Pi `bash` call that printed nothing.
  [Reading an idle timeout](docs/usage.md#reading-an-idle-timeout) says
  what helps in each case, how to tell from the heartbeats in
  `progress.log` when the silence began, and that the last line printed
  is not always the last thing the agent did.
- Nothing is killed sooner or later than before, and nothing is retried
  that was not. No default, configuration key or prompt changes.

### Agents are told the block goes in their final reply, and a correction quotes the reply it corrects (#393)

- The controller reads the `CONTROL_RESULT` block only from the end of an
  agent's final reply, but the prompts said "stdout", and three Claude
  runs in one operator's logs finished a phase with a reply that held no
  block, one of them after printing the block from a Bash command. Every
  prompt now says the final reply, and that command output, tool results
  and files are never read for it; the rule that an unfinished phase still
  ends with a `failure` or `blocked` block says it covers a reply written
  while work the agent started is still running.
- A correction was a new session that learned only the parser's error. Its
  prompt now also quotes the end of the refused reply, after the
  diagnosis: redacted, then cut to its last 4,000 characters (a line
  outside the fence says how many were dropped), fenced as untrusted data
  that is neither an instruction nor evidence. The correction still checks
  what it relies on against the worktree, and its result passes every
  check a first launch's does. Its `request.json` records the quote's
  sizes (`metadata.correction_reply`); nothing of it is persisted in state.
- Redaction, everywhere it applies, now recognises a credential's name as
  a quoted key (`"GITHUB_TOKEN": "..."`, `"api_key": "..."`,
  `"Authorization": "Bearer ..."`, as JSON, a Python repr, TOML or YAML
  write it). Before, a value of no known token shape under such a key was
  kept in the clear, and a quoted reply would have passed it to the
  correction. A line that starts a code fence is no longer taken for an
  assignment's value, so a quoted reply that ends in an empty
  `GITHUB_TOKEN=` keeps its closing fence in `prompt.md`. Published text
  that holds a credential under a quoted key is now refused by name, as
  the unquoted form already was.
- Limits: this is a mitigation. It does not address a Claude turn that ends
  while a background task the agent started is still running: such a
  reply is corrected within `execution.max_correction_attempts` like any
  reply without a block, and the controller neither tracks the task nor
  reads the reply for whether it finished. A `resume` after a crash,
  `Ctrl-C` or a spent correction budget launches without the quote, as
  before.
- The prompt version is `v13`. A LOCAL run created under `v12` refuses to
  resume, as for every prompt change; start it again. A REMOTE run resumed
  by this version renders the new templates and keeps its recorded label.
  Nothing changes a default.

### A push GitHub has not yet shown on the PR is waited for, not left to `resume` (#403)

- GitHub moves a PR's head a few seconds after a push to its branch. When
  `FIX` read the PR back right after pushing the fixer's commit and still
  found the reviewed HEAD, `run` stopped with `GitHub has not caught up
  yet` and the run waited in `FIX` until an operator ran `resume`. That
  read, and `ANALYZE_EXECUTE`'s two reads after its push (before adopting
  an existing PR, and the read-back of the published PR), now read the PR
  again within the step, after pauses of 1, 2, 4, 8, 15, 15 and 15 s, and
  go on as soon as GitHub shows the pushed commit. The progress output
  says `waiting up to 60s for GitHub to move it`. A PR still at the old
  head after 60 s stops the step as before (`GitHub has not caught up
  within 60s`), and `resume` reads it again. Each read is held to the same
  rules as before: a head that turns into another commit is still a push
  the controller did not make, and another base or branch still blocks.
  In `FIX`, a PR retargeted, its base rewritten or its branch changed is
  routed at once even while its head still lags, not waited out. What a
  step read before the wait is read again after it: `FIX` checks the
  follow-up issues again before recording the fix, and `ANALYZE_EXECUTE`
  blocks when the default branch changed during the wait. The extra reads
  save nothing and send nothing. Nothing changes a default, and there is
  no new configuration key.

### A Claude run that failed on a model API outage is relaunched, as an OpenCode one is (#395)

- Once Claude Code has spent its own retries of a request to the model
  API, the turn ends in an error, and the step failed with the phase
  unchanged until an operator ran `resume`. Under `stream-json` (the
  default), a turn that ended this way with HTTP status 408 or any 5xx
  (529 is overloaded) is now reported as transient, and a REMOTE run
  relaunches it at most twice per step, after re-reading GitHub, as it has
  relaunched OpenCode's listed OpenAI errors since #164. `error.txt` and
  the step's error say `(transient: claude: API error 529)`, and
  `not relaunched: ...` once the bound is spent. A relaunch is the launch
  `resume` would make: a new agent, told what the worktree holds
  uncommitted (#187). The relaunched CLI goes through its own retries again
  before it gives up, so no delay is added. Not relaunched, as before: any
  other 4xx (a 429 may be a plan's usage limit), an error with no status (a
  refused or dropped connection, the CLI's own request timeout), any
  failure of an `output_format: text` profile, and every failure in LOCAL
  mode. Nothing changes a default.

### A Claude run whose stream has failed is stopped, not left to its ceiling (#394)

- A failed turn (an API error once the CLI's retries are spent, a
  non-`success` result, a malformed line) fails the step whatever the CLI
  does next, but it does not end `claude -p`: a background task the agent
  left pending keeps the CLI working on another turn. The controller
  showed nothing more of that work, only heartbeats with an unchanging
  event count; the CLI's output kept the idle limit away; and the run went
  on until `max_runtime_seconds`, whose timeout then replaced the real
  error in the step's message. A CLI still running 10 s after its stream
  failed is now stopped with everything it started, and the step's error
  and end line name the failure (`...; claude was still running 10s later
  and was stopped`). `execution.json` says `ended_by: provider_failure`
  with exit code -1. So is a CLI that closes its stdout and runs on, after
  the failure or without the turn's result. A CLI that exits by itself
  within the 10 s keeps its own status, as before. The state is unchanged and `resume` relaunches
  the phase, as for any failed launch. Nothing changes a default.

### A `prompt_version` other than the controller's own is refused (#302)

- `autoforge.example.yaml` set `prompt_version: v1`, and the controller
  records that key as the run's prompt version, so a config copied from it
  made every run's state file, run logs and prompt headers say `v1` while
  the controller rendered its current templates (`v12`). The key never
  selected templates. The example no longer sets it, and a value other
  than the controller's built-in label is now a load error naming that
  label. The error quotes the configured value only when it is shaped like
  a label (`v1`); anything else is named by its type, never repeated.
- If your config has `prompt_version: v1`, every command, `doctor`
  included, refuses it until you delete the line. A run created under that
  line keeps `v1` as its recorded version: a REMOTE one resumes and goes on
  saying `v1`, as every REMOTE run keeps its creation-time label across an
  upgrade; a LOCAL one refuses to resume once the line is gone, since its
  contract recorded `v1`, so start it again. Nothing changes a default.

### Claude Code's Bash tool keeps the launch's `PATH` in a login shell (#347)

- When Claude Code has no shell snapshot (writing one failed), it runs
  each Bash tool command in a login shell, which reads `/etc/profile`.
  Debian's sets `PATH` outright, so such a command ran with Debian's
  default `PATH` (plus what your login file adds) and missed any other
  directory the launch had on it. The launch's `CLAUDE_ENV_FILE` now sets
  the `PATH` Claude Code starts with back in a login shell, inside the
  sandbox as the sandbox rewrites it. Commands that run after a snapshot
  are unchanged. Nothing changes a default.

### A provider path under `~/.cache` is refused naming `~/.cache` (#301)

- Under `required`, a launch that gets the persistent cache shows it at
  `~/.cache`, so it refuses a provider CLI or a provider's directory under
  your `~/.cache` (C6), as before. The refusal named only the cache's
  directory in the repository (`.git/autoforge/sandbox/<n>/cache`), which
  does not contain the path refused; it now also names `~/.cache`, where
  that directory appears. Nothing changes a default.

## 0.1.0a0 (2026-10-28)

`autoforge-cli` `0.1.0a0` is #295's registration prerelease: a pre-Alpha
snapshot, not validated for unattended production use, and not the Public
Alpha (#255).

### A request an agent CLI refused is named (#258)

- Claude Code and OpenCode never put an agent's permission request or
  question to a person in an unattended run: the CLI refuses it and tells
  the agent to go on without it, and the run usually exits 0 (Claude Code
  2.1.312 and OpenCode 2.1.4, run against a loopback stand-in of the
  model API). Such a run's outcome is unchanged, and its `execution.json`
  now counts the refused requests and names the first
  (`provider_summary.refused_requests`, `refused_request`).
- An OpenCode exit 1 with no error of its own after a refused request (how
  2.0.26 was read to end such a run) now fails the step as
  `the agent asked for permission (read: .env), which an unattended run
  cannot give`, or `an answer to a question`, with what to do, instead of
  a bare `exited 1`. It is never corrected or relaunched; the phase is
  unchanged. Any other failed run keeps its reason and relaunch behaviour
  and adds the refusal to its text. Nothing changes a default
  ([An agent asked for permission or input](docs/usage.md#an-agent-asked-for-permission-or-input)).

### `gh` runs outside your checkout; `merge.delete_branch` deletes only the remote branch (#283)

- Every `gh` the controller starts, `doctor`'s included, runs in an empty
  directory of its own with `GIT_DIR` naming it, so no git `gh` runs can
  reach the checkout you started AutoForge from or any other repository.
  Before, `gh` ran in that checkout, and every `gh pr merge` asked git
  there about the PR's head branch.
- `merge.delete_branch: true` no longer passes `--delete-branch` to
  `gh pr merge`, which deleted the local branch of that name too, checking
  out and pulling another branch first when the checkout had it. After a
  verified merge the controller deletes the PR's head branch on GitHub
  only (`DELETE repos/<owner>/<repo>/git/refs/heads/<branch>`), at most
  once, and never a fork's branch, the base, the default branch, or a
  branch pushed to after the merge. The outcome, read back from GitHub, is
  a note in the step's message, and never blocks the run. The default,
  `false`, deletes nothing
  ([GitHub safety](docs/agent-guides/github-safety.md#deleting-the-merged-head-branch)).
- A run checks the repository it belongs to against the checkout's
  `origin` remote, read with the controller's hardened git and named as
  GitHub names it now (a renamed repository still matches). Before, `gh`
  chose one of the checkout's remotes by its own rules, which can prefer
  `upstream` or `github` over `origin`, so a checkout whose `origin` is a
  fork of the run's repository is now refused.
  So is one whose `origin` does not name a github.com repository in a form
  the `epic` commands and `doctor` already require (`https://github.com/`,
  `ssh://git@github.com/` or `git@github.com:`; an SSH host alias such as
  `git@github-work:` is not one), at the first step, naming the remote.
- A relative `github.command` (`./bin/gh`) is resolved against the
  directory AutoForge starts in, as before; a bare name is still looked up
  on `PATH`, and a relative `PATH` entry (`bin`, `.`, an empty one) still
  means a directory under the one AutoForge starts in, for `gh` and for
  the programs `gh` runs.

### Google API keys are redacted and refused (#282)

- A Google API key (`AIza` and 35 characters of `[0-9A-Za-z_-]`) is
  recognised by its shape, under any name or none: the `GEMINI_*` and
  `GOOGLE_*` variables an OpenCode launch inherits, a URL's `?key=`, JSON,
  and directly after an escape sequence. It is redacted in every run log
  (`stdout.log` and `stderr.log` included), in state and in the CLI's
  output, and published agent text or a commit message carrying one is
  refused under the new class `google-api-key`. Before, an agent that
  printed its environment saved the key in the clear, and agent text
  carrying one could be published under your identity
  ([Secrets and logging](docs/agent-guides/secrets-and-logging.md#google-api-keys-282)).
- Only the whole token is a key: a run of the key's characters longer or
  shorter than 39, a wrong prefix (the shape is case-sensitive) and a shape
  inside a longer identifier are left. OpenCode launches still receive
  `GEMINI_*` and `GOOGLE_*`, and a value of no known shape under such a
  name is still not recognised (#285).

### A step's result is redacted before it is printed as JSON (#281)

- The `result=` line `run`, `step`, `resume` and a scheduler worker print
  for a step redacts each string of the agent's result before it
  serializes the result, rather than the JSON text after: JSON writes a
  quote as `\"`, and a quoted assignment in a result (`GH_TOKEN="..."`,
  `password: "..."`, `refresh_token="..."`) kept its value in the clear on
  the terminal and in the worker's log. The replan escalation `status` and
  a dry run print is redacted the same way, and every note of a dry run's
  plan is redacted now, as its variables were.
- Text that is already escaped, such as the JSON an agent prints to the
  `stdout.log` of its run log, has the quoted value of such an assignment
  redacted behind an escaped quote too (`\"`, `\'`, JSON inside a JSON
  string up to three levels deep), in every run log, in state and in the
  CLI's output; published agent text carrying one is refused. The escaped
  quotes are kept, so redacted JSON text still parses
  ([Secrets and logging](docs/agent-guides/secrets-and-logging.md#escaped-text-redact-the-structure-first-281)).

### Redaction after an escape sequence (#284)

- A recognised credential directly after an ANSI escape sequence is
  redacted: OpenCode writes `ESC[0m` right before an error's text on
  stderr, the patterns started at a word boundary and there is none after
  its `m`, so a token there reached `stderr.log` in the clear. The same holds after a JSON, C or shell
  escape written out (`\n`, `\t`, `\u00e9`, `\u001b[0m`, `\033[0m`,
  `\e[0m`, caret notation's `^[[0m`), after a non-ASCII letter, and after
  any other character that cannot be part of the token, in every run log,
  in state and in the CLI's output; published agent text carrying one is
  refused. The escape itself is kept. A backslash before an escape letter
  counts as an escape wherever it stands, so a token after a path
  separator such as `C:\Users\nghp_...` is redacted too
  ([Secrets and logging](docs/agent-guides/secrets-and-logging.md#where-a-recognised-credential-starts-284)).
- Unchanged: a shape inside a longer identifier (`xghp_...`,
  `risk-assessment`) is still no credential, and a known name behind a
  prefix (`GEMINI_API_KEY=`) is still not recognised (#285).

### A PR, issue or comment whose text `gh` rewrites is no longer a conflict (#327)

- `gh` prints control characters, and the text of their JSON escapes (a
  body explaining terminal output that holds `\u001b`), as caret notation,
  so the read-back of a PR, issue or comment the controller had just
  created byte for byte could show another body, and the run blocked on its
  own object. The read-back now reads that one object's exact text from
  `https://api.github.com/` (a `GET` with the token `gh auth token`
  prints, no redirect, bounded in size and time) and compares it byte for
  byte; every other identity condition is still checked. A payload holding
  a `^` is read this way even when `gh`'s print matches, since an object
  holding the control character it names prints the same. A failure of that
  read never leads to a second write. A run already blocked this way
  recovers with `unblock`
  ([GitHub safety](docs/agent-guides/github-safety.md#ghs-sanitizer-and-the-exact-read-327)).

### The configuration file and a run's sandbox mode (#280)

- Under `sandbox.mode: required` or `preferred`, every command, a
  scheduler's worker and `autoforge doctor` refuse a `--config` file that
  an enforced launch could rewrite: one inside the checkout or inside any
  worktree registered to the repository (the agent worktrees included),
  one inside a directory a provider is given read-write (a dedicated
  `CLAUDE_CONFIG_DIR`, `PI_CODING_AGENT_DIR` or OpenCode database
  directory, of every provider AutoForge knows under the command's
  environment, whether or not the file's profiles name it), one reached
  through a symbolic link in such a directory, one whose path passes
  through one before a `..` (the path is followed as the command opens
  it, a `..` after a link included, never tidied first), and one with a
  second hard link. The command exits 2 with nothing run,
  launched or written, naming the file and the fix; `doctor`'s config row
  fails and runs none of the commands the file names. **Behaviour
  change:** under those modes an `autoforge.yaml` kept in the checkout is
  refused by every command, `status` included. Move it outside, for
  example to `~/.config/autoforge/`, or set `sandbox.mode: disabled`. A
  provider directory given only under another environment than the
  command's is not known to it: run a run's commands from one environment
  ([Security boundaries](docs/security.md#there-is-no-outer-sandbox)).
- Every run, LOCAL and REMOTE, is pinned to the `sandbox.mode` it was
  created under by `run`, `local run` or a scheduler's worker. `step`,
  `resume` and `unblock` refuse a weaker mode with exit 2 before any phase
  executes, writing nothing; that includes a command run without the
  run's `--config`, which falls back to the built-in `disabled`. Weaker is
  what a launch gets: `disabled`, then LOCAL's `preferred`, then
  `required`; in a REMOTE run `preferred` is `required`. Repeated with
  `--accept-config-change`, the command writes the change to the run log
  first (a `<PHASE>-config-change` record naming the pin it replaces),
  pins the run to the weaker mode and continues. A stronger mode is pinned
  without asking. `status` shows the pin and whether this configuration
  keeps it. **Behaviour change:** before, `sandbox.mode` could change
  between the commands of a run without notice
  ([Configuration: outer sandbox](docs/configuration.md#outer-sandbox)).
- A run whose state file predates the pin is not checked once: its first
  `step`, `resume` or `unblock` pins the mode it runs under.
- The state file is protocol 12: an older AutoForge refuses it, and this
  one refuses a file labelled older that carries `sandbox_pin`, even
  empty, and a protocol-12 or unlabelled file without it.

### PyPI publishing through Trusted Publishing (#295)

- New workflow `pypi-publish` (`.github/workflows/pypi-publish.yml`), run
  only for a version tag `v*`: a `build` job without OIDC builds the sdist
  and the wheel once with the dist check CI runs, after checking that the
  tag is `v` and the package's version, and records their SHA-256; a
  `publish` job in the protected `pypi` environment, the only one with
  `id-token: write`, re-verifies exactly those files and uploads them with
  attestations. Every action is pinned to a commit SHA; no PyPI token or
  repository secret exists. An upload needs the maintainer's one-time
  setup, a version tag the maintainer pushed and the maintainer's approval
  of that run's deployment.
- The release build's tools are pinned by content: uv by version and the
  SHA-256 of its archive, the same pin as CI's `dist` job, and the build
  backend by `build-constraints.txt`, whose setuptools `uv build` installs
  only with a listed SHA-256 (`make dist-check` and the `dist` job too).
  The publish action's container image is pulled by a registry tag, which
  a commit pin does not fix; [Releasing](docs/releasing.md#the-workflow)
  records this residual.
- Between releases `main` carries a development version `X.Y.Z[aN].devM`
  (after `0.1.0a0`, `0.1.0a1.dev0`); a release build refuses one.
- [Releasing](docs/releasing.md#publishing-to-pypi) documents that setup
  (the PyPI pending trusted publisher, the `pypi` environment, the tag
  ruleset), rehearsals, troubleshooting and the checks after an upload,
  and the security preflight that keeps a public upload waiting while a
  Critical or High security issue is open. For this version that is #280
  to #284, fixed above; the preflight checks that the tagged commit
  carries each fix and that each issue is closed.

### An empty check rollup never merges; GitHub Free is a plan limit (#289)

- The merge gate refuses a pull request whose status rollup holds no check
  at all, or in which no check succeeded (only `NEUTRAL` or `SKIPPED`
  entries), under every configuration. Before, `safety.verify_check_definition:
  false` or `safety.required_checks: []` let such a PR through unless a
  branch rule required a check. A pull request with a successful check and
  none failing merges as before, and a refused checks read (#291) is never
  taken for an empty rollup.
- GitHub's plan-entitlement answer ("Upgrade to GitHub Pro or make this
  repository public to enable this feature.", GitHub Free's private
  repositories) is a typed error, never an access denial. `doctor`'s
  required-check row names it as the plan and never sends you to the
  token's permissions.
- That row is now a `FAIL` when `safety.allow_merge: true` and the branch
  rules cannot be verified (the plan, a token without access, not found, a
  transient failure, or a ruleset whose bypass list GitHub withholds
  without saying whether this token may bypass it), and a `SKIP` that says
  why with the gate closed. **Behaviour change:** a configuration with the
  merge gate open on a repository whose rules doctor cannot verify now
  fails `doctor`.

### Check results a credential may not read (#291)

- AutoForge reads a pull request in one of two ways: an identity read
  (state, HEAD, base, branch, body, links) that no longer requests the
  check results, and a checks read that does. Only the merge gate and
  `REVIEW`'s read context make the checks read, so a credential GitHub
  refuses a private repository's check runs (a fine-grained personal
  access token, which cannot be given Checks: read) no longer stops
  `REVIEW` and `FIX` with an unclassified error that every `resume`
  repeated. The reviewer's `checks.md` says the check results are unknown,
  not absent.
- `READY_FOR_MERGE` and `MERGE` block at once on a refused checks read, with
  a reason that names the credential and the remedy: `gh auth login`, or a
  classic token with the `repo` scope (a GitHub App installation token
  needs Checks: read). Nothing is merged, and the refusal is never read as
  an empty rollup or retried. A PR that is already merged (a crash during
  `MERGE`, or a merge by hand) is named as merged in that reason, but its
  merge is not reconciled or counted without the checks read, so with
  such a credential the run cannot go on to `UPDATE_EPIC`.
- GitHub's refusal (`Resource not accessible by personal access token`, or
  `by integration`, on a `statusCheckRollup` path) is a typed, conclusive
  error. A 404, a transient failure and bad credentials are classified as
  before, and a PR whose read was refused or failed is no longer reported
  as one that does not exist.
- `autoforge doctor` has a "pull request check runs readable" row: it makes
  the merge gate's checks read on an open pull request with a check run.
  PASS, DENIED (a FAIL with `safety.allow_merge: true`, a WARN otherwise)
  or UNKNOWN (no such pull request, a plan limit, a not-found or a
  transient failure; never a PASS).

### License, packaging and installation (#256)

- AutoForge is licensed under the MIT License ([`LICENSE`](LICENSE)),
  declared as PEP 639 metadata (`License-Expression: MIT`).
- The distribution is renamed **`autoforge-cli`**; the import package and
  the `autoforge` command keep their names. The `autoforge` distribution on
  PyPI is an unrelated project. In a development clone, `make sync` (or
  `uv sync`) replaces the old editable install.
- The wheel now ships every prompt template. Before, a wheel built from
  this repository had none of them, so an installed `autoforge` could not
  render a prompt; only the editable install of a clone worked.
- New CI job `dist` (`make dist-check`, on Python 3.11 and 3.12, part of
  the required `ci` check): builds the sdist and a wheel from it, checks
  their files and metadata, installs the wheel outside the checkout, runs
  `autoforge --version` and `--help`, renders every template from the
  installed package and runs a LOCAL and a REMOTE dry run (the REMOTE one
  calls no `gh`).
- [Compatibility](docs/compatibility.md): what AutoForge runs on, each
  entry labelled supported, untested or unsupported with its evidence. The
  first prerelease claims Linux x86_64 with CPython 3.11 and 3.12 only;
  Windows is unsupported.
- The [README](README.md#installation) documents installing the command
  with `uv tool` from PyPI once `autoforge-cli` is published (#295), from a
  git commit or from a built wheel;
  [Releasing](docs/releasing.md) documents the version and tag scheme and
  the release procedure.

### Security policy and security boundaries (#257)

- [`SECURITY.md`](SECURITY.md): supported versions (the latest commit of
  `main`), private reporting through GitHub's private vulnerability
  reporting, what to expect, and what is in and out of scope.
- [Security boundaries](docs/security.md), for operators: what AutoForge
  protects and what it does not (agents run as you with network access
  and your model credentials; the same-user residual under the default
  `sandbox.mode: disabled`; prompt injection on public repositories; the
  opt-in, Linux-only sandbox; the redaction baseline and the credential
  shapes it misses; what goes to model vendors; pushed code running in
  your CI), the open security issues the audit found, each with its issue
  and a mitigation until it is fixed, the GitHub token permissions it
  needs, the runtime files to keep out of git, and recommended settings.
  No behaviour changes.
- The token permissions record what real fine-grained tokens did on
  disposable repositories. On a private repository whose pull requests
  have checks GitHub refuses a fine-grained token the check runs, so it
  cannot be used to merge there (#291, above). Use `gh auth login` or a
  classic token with `repo` there.
- The documentation no longer says that no credential variable can be
  allow-listed: the names `gh` and git read a credential from are refused,
  but a token under a name of your own is not recognised and reaches every
  launch if you list it. `autoforge.yaml` and `.autoforge/` are git-ignored
  only in AutoForge's own repository; add them, and `autoforge.local.*`,
  to the `.gitignore` or `.git/info/exclude` of the repository you run it
  on. Process containment is described with the escapes ADR 0002
  records (a self-made subreaper's orphans, anything handed to
  `systemd-run`, `at`, a container runtime or an SSH host), and the
  documentation index and configuration reference no longer call #169's
  `preferred`, pre-launch gate, `sandbox.read_only_paths` and `doctor`
  rows unimplemented.

### Operator actions on related issues (#243)

- A `FIX` agent may resolve a finding as `operator_acceptance`: one to four
  comments (four at most per result) on *other* issues of the run's
  repository, those the run's issue body references or the EPIC, as `FIX`
  read them when it started. The controller never posts them: the run
  blocks before anything else of the plan is sent, `status` lists each
  `X-…` action with its target and payload hash, `status --action X-…`
  prints the exact bytes, and the operator posts each, binds an existing
  comment (`unblock --bind-evidence X-… <comment URL>`) or withdraws them
  (`unblock --decline-action X-…`, now repeatable). `FIX` verifies every
  comment on GitHub before it publishes the rest of the plan, one comment
  for one action only, and the next review reads the verified comments
  ([BLOCKED on operator actions](docs/usage.md#blocked-on-operator-actions)).
  Post through the pipe `status` prints: a capture on a scratch issue
  confirmed that it comes back byte for byte, while a paste into the web
  UI did not and is a conflict to repair.
- `safety.acceptance_actions: off` refuses that resolution too; `approve`
  (the default) and `auto` offer it. Acceptance and operator declines share
  the bound of 16 per review round.
- A plain `unblock` of a run waiting on operator actions is refused, with
  nothing written, until one of them is on GitHub or a recorded conflict is
  repaired; a target or comment listing it cannot read refuses it as well,
  naming the target. `--decline-action` reads every pending action's
  target first, as `--bind-evidence` does, and refuses, naming it, on one
  that cannot be read or was transferred; a target that is not found can
  still be declined. `run` refuses to replace a `BLOCKED` or `FAILED` run
  that holds operator actions without `--force`.
- When `FIX` cannot verify an action, because a bound comment was edited or
  deleted or a target cannot be read, `status` and `status --json` report
  it as `verification_failed` with the reason until the next check or a new
  binding, not as merely pending or bound.
- The state file is protocol 11 (prompt version 12): an older AutoForge
  refuses it, and this one refuses a file labelled older that carries
  operator state.

### Pi: DeepSeek and the ChatGPT subscription (EPIC #127)

- `provider: pi` runs any phase through [Pi](docs/pi.md) 1.0.0 or newer, an
  optional multi-model provider: on a DeepSeek API key, its first target,
  or on the ChatGPT sign-in you made in Pi yourself, with no OpenAI
  Platform API key in AutoForge's environment. The RPC adapter, read-only
  `doctor` checks and a per-launch auth check, and the unattended loading
  policy ([ADR 0003](docs/adr/0003-pi-agent-provider.md),
  [Pi policy](docs/pi-policy.md); #129 to #133). It is opt-in per profile:
  every default profile still runs Claude Code or OpenCode.
- The [Pi operator guide](docs/pi.md) (#135): installing Pi and giving it a
  credential yourself, a DeepSeek profile (`deepseek/deepseek-flash`,
  `require_oauth: false`, the key in Pi's store or forwarded with the
  global `execution.env_allowlist_extra`, a dedicated `PI_CODING_AGENT_DIR`
  under the sandbox) and a ChatGPT one to copy, model and thinking-level
  choices, subscription versus API key, each `doctor` Pi row with its
  remedy, security, LOCAL mode, limitations and unattended use.
- `doctor`'s Pi auth row on an API key now reads
  `authType api_key; authenticated ...`: with a `:` there, the redaction
  `doctor` prints through masked the word `authenticated`.
- `doctor` gains a row for Pi profiles, `pi's detached tool processes are
  contained`: OK where the controller can make itself a child subreaper
  (Linux), a warning elsewhere, including a Linux host whose security
  policy denies it. There a process a Pi tool command backgrounds can
  outlive the launch and Pi is attended only (#135). A warning, never a
  failure.
- An opt-in live smoke test, `tests/test_live_pi.py` (#135): one LOCAL
  REVIEW through your own Pi and credential, on the route you name with
  `AUTOFORGE_LIVE_PI_AUTH`: `api_key` (DeepSeek by default) or `oauth` (the
  ChatGPT sign-in, optional), then a credential scan of everything
  AutoForge wrote and checks for left-behind sessions and processes; its
  report names the AutoForge commit, the route and the `authType`. It is
  marked `live` and deselected by default, so `make check` and CI do not
  run it; it needs `-m live` and `AUTOFORGE_LIVE_PI=1`
  ([Development](docs/development.md#the-live-pi-smoke-test)).
