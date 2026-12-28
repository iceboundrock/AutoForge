# Running the remote workflow

How to drive an EPIC and its issues through AutoForge's GitHub workflow:
the commands, where a run stops and what to do there, and how to recover.
For the config file see [Configuration](configuration.md). Installation and
prerequisites are in the [README](../README.md#prerequisites); a stopped or
failed run, by symptom, in [Troubleshooting and recovery](troubleshooting.md).

The commands are written `uv run autoforge ...`, the form inside a
development clone of AutoForge. With the command installed
([Installation](../README.md#installation)), drop the `uv run`.

## Commands

```bash
uv run autoforge doctor                 # environment checks (writes nothing but a state-dir probe)
uv run autoforge doctor --json

# preview: reads the checkout's origin, the repository, the issue and its EPIC,
# writes nothing (no agent, no git write, no state file)
uv run autoforge run --epic https://github.com/owner/repo/issues/1 \
               --issue https://github.com/owner/repo/issues/2 --dry-run

# create a run and drive it until READY_FOR_MERGE / BLOCKED / FAILED; the run
# records the issue's native parent as its EPIC, --epic only when it has none
uv run autoforge run --epic https://github.com/owner/repo/issues/1 \
               --issue https://github.com/owner/repo/issues/2

# an issue that is a native sub-issue of its EPIC needs no --epic
uv run autoforge run --issue https://github.com/owner/repo/issues/2

uv run autoforge status            # human summary
uv run autoforge status --json     # machine-readable; `replan_journal` says whether the
                                   # raw `replan_transaction` beside it is readable,
                                   # `acceptance_actions` lists the acceptance actions,
                                   # `operator_actions` the operator actions,
                                   # `pr_body_updates` the PR description updates,
                                   # `review_certificate_status` the review certificate and
                                   # `recovery` the recovery package
uv run autoforge status --live     # a BLOCKED run: also read from GitHub the decision
                                   # 'unblock --dry-run' would print (with --json too);
                                   # takes no lock and writes nothing
uv run autoforge status --action A-0123456789abcdef   # the exact payload bytes of
                                   # an acceptance action, an operator action (X-…)
                                   # or a PR description update (B-…)
                                   # (exit 1 for an unknown id)

uv run autoforge step              # exactly one phase step
uv run autoforge step --dry-run    # preview the next step

uv run autoforge resume            # continue until a stop phase / --max-steps
# --max-steps bounds one invocation; workflow.max_total_steps (config) bounds
# the whole run and is not reset by resume

# step, resume and unblock refuse a configuration whose profile routing or
# agent worktree root differs from the one the run was recorded under, or
# whose sandbox.mode is weaker than the one it is pinned to; to change it
# deliberately (recorded in the run log):
uv run autoforge --config autoforge.yaml resume --accept-config-change

# only with safety.allow_merge: true in config — the controller verifies on
# GitHub and merges itself (agents never merge); re-run to re-check
# inconclusive GitHub data (bounded by merge.max_verification_attempts)
uv run autoforge resume --allow-merge

# leave BLOCKED explicitly: the controller re-inspects GitHub and re-enters
# the one phase that inspection supports, or refuses and stays BLOCKED;
# then `resume`. --dry-run previews the decision without writing anything
uv run autoforge unblock --reason "reran the flaky check; it is green"

# a FIX acceptance action awaits you (safety.acceptance_actions: approve):
# approve exactly that action id, or decline it (FIX runs the fixer again);
# then `resume`. Mutually exclusive; --dry-run works here too
uv run autoforge unblock --approve-action A-0123456789abcdef --reason "checked the text"
uv run autoforge unblock --decline-action A-0123456789abcdef --reason "overstates coverage"

# FIX operator actions await you: you post each comment yourself (the
# controller never does), or bind a comment already there, or withdraw them
# (repeatable); then `resume`
uv run autoforge status --action X-0123456789abcdef | \
  gh issue comment https://github.com/owner/repo/issues/16 --body-file -
uv run autoforge unblock --reason "posted the note on #16"
uv run autoforge unblock --bind-evidence X-0123456789abcdef \
  https://github.com/owner/repo/issues/16#issuecomment-123 --reason "the note is there"
uv run autoforge unblock --decline-action X-0123456789abcdef \
  --decline-action X-fedcba9876543210 --reason "not this issue's job"

# a standalone run stopped at READY_FOR_MERGE or BLOCKED records an EPIC that
# is not its issue's native parent (`status` warns): preview the rebind, then
# apply it with the command the preview prints; it changes the recorded EPIC
# and nothing else, and writes nothing to GitHub
uv run autoforge rebind-epic --issue https://github.com/owner/repo/issues/257 \
  --from https://github.com/owner/repo/issues/158 \
  --to https://github.com/owner/repo/issues/255 \
  --reason "#257 moved under #255" --dry-run

# a BLOCKED or FAILED run you want someone else to look at: print its evidence
# as a Markdown prompt, or write it to a new private file. No model runs,
# GitHub is not read and nothing is sent; read it before you share it
uv run autoforge advise --export-prompt
uv run autoforge advise --export-prompt --output stop.md

# you resolved a review finding outside the repository (a PR description
# rewritten by hand): give up the round's FIX and have a fresh REVIEW round
# judge the PR as it now stands; then `resume`
uv run autoforge unblock --rereview --reason "rewrote the PR description"
```

Pass a config file with the global option, before the subcommand:
`uv run autoforge --config autoforge.yaml run ...`. `run --force` discards an
existing non-terminal run (an unreadable state file is moved aside rather
than deleted; see [Troubleshooting: the state file](troubleshooting.md#the-state-file)).
`--full-prompt` prints the whole rendered prompt in a dry run.

To run several issues of an EPIC at once, see
[Running an EPIC in parallel](#running-an-epic-in-parallel).

URLs must be HTTPS GitHub issue URLs, and EPIC + issue must be in the same
repository as the current working directory (cross-repo runs are rejected).
Which EPIC a new run records is decided from GitHub, not only from `--epic`:
see [Which EPIC a run records](#which-epic-a-run-records).
`run`, `step` and `resume` must be run inside a git checkout of that
repository, because the repository lock lives in its git directory, and
`run` refuses a checkout whose `origin` is another repository before it
writes anything. `run --dry-run` makes the same check of the checkout's
`origin`; `step --dry-run` and `resume --dry-run` need no checkout.

## Which EPIC a run records

A run records one EPIC when it is created (`epic_url` in its state), and
acts on that record until it ends: `UPDATE_EPIC` posts its progress
comment and writes its roadmap section there, and takes the next issue only
among that EPIC's native sub-issues. `run` decides it from GitHub's native
parent link of the issue (#293):

- **The issue has a native parent** (it is a sub-issue of that issue on
  GitHub): the run records that parent. `--epic` is not needed, and an
  `--epic` naming another issue is printed and not used. A nested issue
  records its direct parent, never an ancestor.
- **The issue has no native parent:** the run records `--epic`, as `run`
  always did.
- **Neither:** `run` refuses (exit 2) and writes nothing.

A parent named in the issue's body, a task list, the EPIC's roadmap or a
title never counts; `run` does not read them. Issue text is untrusted, and
anyone who can edit an issue could otherwise point `UPDATE_EPIC`'s writes
at another issue. Attach the issue to its EPIC on GitHub instead.

`run` and `run --dry-run` print what they decided before anything else.
For an issue #257 whose native parent is #255, started with `--epic` #158:

```text
EPIC binding for issue #257:
  --epic:        #158 https://github.com/owner/repo/issues/158
  native parent: #255 https://github.com/owner/repo/issues/255
  used:          #255 https://github.com/owner/repo/issues/255 (the issue's native parent; --epic names #158, which is not used)
```

The run log records the same (`<state dir>/logs/<run id>/events.jsonl`,
the record whose `phase` is `INITIALIZING-epic-binding`, with
`epic_source` `native-parent` or `epic-option`, `--epic` as given and the
parent GitHub named).

**What is checked, and when it refuses.** `run` first checks that the
checkout is the issue's repository: its `origin`, as GitHub names it
(`gh repo view`, which follows a rename). Another repository, or an
`origin` or repository that cannot be read, exits 1 and writes nothing.
So does an answer that does not name the repository: AutoForge never
assumes the name it asked for.
Then it reads the issue, the EPIC it would record and the issue again
through `gh` (`GET /repos/<owner>/<repo>/issues/<n>` each; nothing else).
The issue and that EPIC must both be open, and the EPIC in the issue's
repository: a native parent in another repository is
refused, and `--epic` does not override it. Each of these refusals exits 2
and says what to change on GitHub or in the command. A read that fails
(GitHub unavailable, a token that may not read the issue or its parent,
`404`, an answer that is malformed or truncated, or an API without native
sub-issues) exits 1 and records nothing. It is never taken for "no
parent", so it never falls back to `--epic`: only an issue GitHub returned
whole, without a parent, does.

`run` reads the binding under the controller lock, after the
existing-run and scheduler-ownership checks, before `--force` replaces a
run or moves an unreadable state aside, and immediately before it saves
the new state, so the state records what GitHub answered at that moment.
The issue is read last, after its EPIC: if its parent or its state changed
on GitHub between its two reads (someone moved it while `run` read the
EPIC), `run` refuses (exit 2, `issue <url> changed on GitHub while the
run's EPIC was being bound`) and records nothing; run it again to bind what
the issue says then. The dry run reads and prints it the same way, without
the lock, and saves nothing.

**Three different things.** GitHub's *native parent* of an issue is a fact
on GitHub that anyone with access can change. A run's *recorded EPIC*
(`epic_url`, `EPIC:` in `status`) is what the run was created with; only
an operator's [`rebind-epic`](#rebinding-a-run-to-its-issues-parent)
changes it. *Scheduler ownership* is whether an `autoforge epic`
namespace holds the issue ([Running an EPIC in parallel](#running-an-epic-in-parallel));
a standalone `run` refuses an issue a scheduler owns before it reads
anything from GitHub. Changing an issue's parent on GitHub after its run
started changes nothing in that run: `resume`, `step` and `unblock` act
on the recorded EPIC, never the issue's current parent. `status` reads
the current parent and warns when it is another issue, and changes
nothing. `run --force` discards a run; it does not migrate one.

## Rebinding a run to its issue's parent

A run created before `run` read native parents (#293), or one whose issue
was moved under another EPIC after it started, records an EPIC that GitHub
no longer names as the issue's parent. Left alone, its `UPDATE_EPIC` would
post the progress comment, splice the roadmap section and choose the next
issue on that old EPIC. `rebind-epic` replaces the recorded EPIC of such a
run with the issue's current native parent (#435). It is deliberately
narrow: a standalone run of this checkout, in a phase where nothing
persisted depends on the EPIC and nothing can have been written to it for
the issue, moved only to the parent GitHub names. When any of that does
not hold it refuses and changes nothing, and the [manual fallback](#when-a-rebind-is-refused-the-manual-fallback)
below applies.

**`status` tells you.** For a run that is not finished, `status` reads the
issue once (`GET /repos/<owner>/<repo>/issues/<n>`) and compares its
native parent with the recorded EPIC. When they differ it prints a warning
under the `EPIC:` line with the read-only preview to run; it never repairs
anything itself:

```text
EPIC:       #158 https://github.com/owner/repo/issues/158 (the run's recorded EPIC; status never changes it)
WARNING:    GitHub names #255 https://github.com/owner/repo/issues/255 as the native parent of #257, not the recorded EPIC; UPDATE_EPIC would write to the recorded one. Nothing was changed. Preview a rebind (read-only): autoforge rebind-epic --issue https://github.com/owner/repo/issues/257 --from https://github.com/owner/repo/issues/158 --to https://github.com/owner/repo/issues/255 --reason '<why>' --dry-run
```

An issue with no parent gets a `Parent:` line instead (the recorded EPIC
came from `run --epic`, or the issue was detached), and a failed read gets
`Parent:     not read (...)`; `status` still exits 0. `status --json`
carries the same as `epic_parent_check` (`recorded_epic_url`,
`issue_url`, `native_parent_url`, `differs`, `problem`), `null` for a
finished run. A scheduler namespace's `status` warns too, but its hint
says that `rebind-epic` acts on standalone runs only.

### Preview, apply, continue

1. **Stop the run where a rebind is allowed.** Keep the merge gate closed
   (no `--allow-merge`) so `resume` stops at `READY_FOR_MERGE`, or leave a
   `BLOCKED` run as it is. Nothing else may run on the repository: the
   applied rebind takes the controller lock as `unblock` does.
2. **Preview it.** `rebind-epic ... --dry-run` loads the state without the
   lock, checks that the state directory belongs to this checkout's
   repository, reads the scheduler's files, asks whether anything holds
   the controller lock now (a probe that neither takes it nor creates a
   lock file), reads GitHub, and prints the decision with every reason it
   would refuse. It writes nothing: no state, no run log, no journal, no
   lock file, nothing on GitHub. What it found is a snapshot: the applied
   command takes the lock and checks all of it again under it. Exit 0 when
   it would rebind, 2 when it would refuse, 1 when a GitHub read failed.

   ```text
   EPIC rebind of run af-20261022T070620Z-8542c2 (dry run: nothing written)
     state file:    /home/me/code/repo/.autoforge/state.json
     phase:         READY_FOR_MERGE
     issue:         #257 https://github.com/owner/repo/issues/257 (open on GitHub)
     PR:            https://github.com/owner/repo/pull/263 (branch autoforge/257)
     worktree:      <git common dir>/autoforge/worktrees/257
     recorded EPIC: https://github.com/owner/repo/issues/158 (matches --from)
     --to:          #255 https://github.com/owner/repo/issues/255 (open on GitHub)
     native parent: #255 https://github.com/owner/repo/issues/255
     old progress:  none (progress comments for #257 on the recorded EPIC, 31 comment(s) read)
     reason:        #257 moved under #255
     note:          a preview reads without the controller lock; the applied command takes it and checks all of this again under it
     decision:      would rebind from https://github.com/owner/repo/issues/158 to https://github.com/owner/repo/issues/255
     apply with:    autoforge rebind-epic --issue https://github.com/owner/repo/issues/257 --from https://github.com/owner/repo/issues/158 --to https://github.com/owner/repo/issues/255 --run-id af-20261022T070620Z-8542c2 --reason '#257 moved under #255'
   ```

   A refusal lists each reason as a `- refused:` line, with what to do.
3. **Apply it** with the printed command. It adds `--run-id`, so it acts
   only on the run you previewed. It checks everything again under the
   lock, re-reads GitHub, writes its record to the run log and the
   transition to its journal, then saves the state, and prints
   `continue with: ... resume`.
4. **Continue** with `resume` as usual. The merge gate is exactly as it
   was: a rebind never sets `safety.allow_merge`, never implies
   `--allow-merge`, and never enters `MERGE`.

**What you must name, and why.** `--issue` must be the run's current
issue, and `--from` the EPIC the run records now; a run recording another
EPIC refuses with `the expected EPIC is stale`, so a rebind acts only on
the binding you saw. `--to` must be the issue's direct native parent on
GitHub, open, in the same repository: a parent named in issue text, a
roadmap or a title never counts, as for `run`. `--reason` is required (at
most 1000 characters) and goes to the run log. `--run-id` (optional,
added by the printed apply command) refuses a state directory that holds
another run. The state directory is the one `--state-dir` or the
configuration names, as for every standalone command, and it must lie in
the repository you run the command in: its working tree, a linked
worktree of it, or its git common dir. The controller lock is keyed by
the repository the command runs in, so a `--state-dir` naming the run of
another checkout (a second clone of the same GitHub repository included)
or a scheduler namespace in another repository's git directory would be
changed under a lock that does not guard it, while that checkout's own
controller may be running. It is refused before any lock is taken, and so
is a state directory in no git repository, whose lock cannot be told.

**Where a rebind is allowed.**

| Phase | Rebind? | Why |
|---|---|---|
| `READY_FOR_MERGE` | yes, unless a refusal below applies | the review is done and nothing of the EPIC has been read or written for this issue yet |
| `BLOCKED` | yes, unless a refusal below applies (a run blocked in or after `MERGE` with its PR counted always refuses) | the run waits for you; `unblock` then re-enters a phase on the new EPIC |
| `INITIALIZING`, `ANALYZE_EXECUTE`, `REVIEW`, `FIX`, `REPLAN_REEXECUTE` | no | a working phase whose entry may hold a journal, a launch or an unpushed candidate: `resume` (gate closed) until it stops at `READY_FOR_MERGE` or `BLOCKED`, then rebind |
| `MERGE`, `UPDATE_EPIC` | no | the merge may be sent, and `UPDATE_EPIC` writes the recorded EPIC: see the manual fallback |
| `DONE`, `FAILED` | no | nothing of the run uses its EPIC again; a new `run` binds to the native parent |

Even in those two phases, a rebind refuses (exit 2) when the run holds
anything persisted that names or depends on the recorded EPIC, because it
never migrates, drops or relabels a journaled write:

- an effect record, an entry observation or a completion context kept for
  `unblock` to re-enter (a `BLOCKED` run keeps them; the message lists
  each effect by kind, stage and target, and says which one targets the
  recorded EPIC: a progress comment, an acceptance comment, an operator
  action on the EPIC);
- a `REPLAN_REEXECUTE` journal;
- rejected `UPDATE_EPIC` selections (`next_issue_rejections`), which are
  choices among the recorded EPIC's sub-issues;
- merges counted for the next roadmap update that are another issue's PR
  (a run that already moved on from an earlier issue);
- the run's own PR merged and counted (`counted_merged_prs`). `MERGE`
  counts it in the save that enters `UPDATE_EPIC`, so `UPDATE_EPIC` runs
  next on the recorded EPIC, or already ran there and stopped. A run that
  `UPDATE_EPIC` blocked before it journaled anything keeps no record of
  what it found or wrote there: a progress comment it would not adopt, a
  comment listing it could not read, what an agent of the previous
  contract published. Nothing rules a write to the old EPIC out, so the
  rebind is refused rather than letting `UPDATE_EPIC` post a second
  progress comment on the new one.

And GitHub must show that nothing of the issue's progress is on the old
EPIC: its complete comment listing is read, and a comment carrying the
controller's progress marker for this issue (for any PR), or a progress
marker that cannot be read, refuses (exit 2). A listing that cannot be
read to its end exits 1 and changes nothing; it is never taken for "no
comment".

It also refuses (exit 2) for: a state directory of another repository or
of none (above); a scheduler's issue or a state directory inside the
scheduler's root, checked before a repeat is recognised, so a scheduler's
run is never reported `already bound`; a held controller lock (`another
AutoForge controller holds ...`, which the dry run reports too); a journal
of applied rebinds that does not parse; a request whose `--to` the run
records already but that repeats no rebind it went through (below);
`--from`, `--to` or `--issue` in another
repository, `--from` equal to `--to`, or either naming the issue itself;
an issue with no native parent, a parent other than `--to`, a parent in
another repository, or a closed `--to`; and an issue whose parent or state
changed between its two reads (run the command again). A GitHub read that
fails exits 1 and changes nothing; it is never taken for "no parent". A
closed issue is not a refusal: a run stopped at `READY_FOR_MERGE` whose PR
was merged by hand can still be rebound, until `resume` reaches `MERGE`
and counts it.

**What changes, and what does not.** The state's `epic_url` and its
`updated_at`, and one entry more in the journal of applied rebinds,
`<state dir>/epic-rebinds.json` (the run id, the issue, the old and the
new EPIC, the prior state's `updated_at` and when; the newest 32 are
kept). Nothing else: the run id, issue, PR, branch, reviewed and
current revisions, findings, review and fix rounds, replan count, step
budget, validation evidence, configuration and sandbox pin, operator
approvals and the agent worktree (with any unpushed candidate) are the
same bytes. No agent runs and nothing is written to GitHub. The run log
(`<state dir>/logs/<run id>/events.jsonl`) gets one record whose `phase`
is `<PHASE>-epic-rebind` (for example `READY_FOR_MERGE-epic-rebind`) with
`decision` (`rebound`, `refused`), `operator_reason`, the run and issue
identity, `recorded_epic_url` (the old one), `from_epic_url`,
`to_epic_url`, the native parent and states GitHub returned, every
refusal, and `prior_updated_at`; that record and the old `epic_url` it
names are the audit trail and the undo information. A refusal under the
lock is recorded the same way; a dry run, an already-bound repeat, and a
refusal of the request itself, of a held lock, of a scheduler's issue or
of another repository's state directory record nothing. From then on `UPDATE_EPIC`
reads the new EPIC (its read context, `epic.md` and the sub-issue lists,
is rendered fresh at each launch) and writes its progress comment and
roadmap section there; nothing is written to the old one.

**Repeats and interruptions.** Running the applied command again once it
succeeded prints `already bound to <url>: nothing to do, nothing written`
(exit 0) without reading GitHub. That answer needs the journal: the run's
latest entry to the EPIC it records must be this issue's, from `--from`
(it is the one in effect, since a binding changes only in a save after
its own entry). A request that only names the recorded EPIC as `--to` is
no repeat and refuses (exit 2): another `--from`, another issue, or a run
that has recorded `--to` since it was created. A request with another
`--to` refuses as stale. The record and the journal entry are written
before the state, and the state file is replaced atomically, so an
interruption leaves exactly one of the two bindings in `state.json`:

- interrupted before the record: nothing changed;
- after the record, before the journal entry or the save: the run log
  says `rebound`, the state still records the old EPIC (`status` shows
  which), and the journal may hold the attempt's entry. Run the same
  command again; it rebinds and records a second time (and a second
  entry, the one in effect);
- after the save: the repeat says `already bound`.

A journal that does not parse refuses every rebind with nothing changed;
moving it aside is safe (a repeat of an earlier rebind then refuses
instead of reporting `already bound`).

**Undoing a rebind.** A rebind always follows GitHub, so to go back, move
the issue back under the old EPIC on GitHub, then rebind with `--from`
and `--to` swapped. The old URL is in the run-log record.

**Scheduler namespaces.** An issue the parallel EPIC scheduler owns keeps
the EPIC whose graph admitted it (ADR 0008), and `rebind-epic` refuses it
in every form (its dry run and a repeat included), as it refuses a state
directory inside the scheduler's root, this repository's or another's; it
never takes a scheduler's locks or touches its claims. There is no transfer of a namespace between EPICs. To continue
such an issue under its new EPIC, stop the old EPIC's scheduler
(`epic stop`), release the issue with [`epic archive`](#epic-archive)
(which moves its state aside and closes its claim), then start a
standalone `run` for it, which binds to its native parent, or let the new
EPIC's scheduler admit it fresh.

### When a rebind is refused: the manual fallback

When a run cannot reach a phase where a rebind is allowed, or holds
records tied to the old EPIC, finish the issue by hand rather than edit
`state.json`, which would bypass the phase, effect and recovery
protocols:

1. Keep the merge gate closed so the run stops at `READY_FOR_MERGE` and
   never enters `MERGE` or `UPDATE_EPIC`. Do not `unblock` a run blocked
   in `UPDATE_EPIC` on the old EPIC.
2. Merge the PR yourself.
3. Post the progress note and update the roadmap on the right EPIC
   yourself, and check what the old EPIC already received (its comments
   carry the controller's markers); never edit or delete a comment the
   controller wrote without reading the [GitHub safety](agent-guides/github-safety.md)
   rules first.
4. Start the next issue with `run --issue <next>`, which binds to that
   issue's native parent (`run --force` when the old run is still
   non-terminal; it discards that state, and its run logs stay).

## What a run does

```text
Issue → ANALYZE_EXECUTE (Claude Code) → controller pushes, opens PR → REVIEW (OpenCode)
       → clean ───────────────────────────────▶ READY_FOR_MERGE
       → findings ────────────────────────────▶ FIX (Claude Code) → REVIEW …
       → excessive / low-finding stagnation ──▶ REPLAN_REEXECUTE (OpenCode)
                                                    → replacement PR → REVIEW round 1
```

Every phase ends with the controller checking the agent's claims against
GitHub before the state advances; an agent claim that cannot be verified
never advances the state machine. In brief:

| Phase | Who | What the controller checks |
|---|---|---|
| `INITIALIZING` | controller | the checkout's `origin` (read locally, named as GitHub names it) is the issue's repo, the issue is in this repo, is not the EPIC, exists and is OPEN |
| `ANALYZE_EXECUTE` | Claude Code (`analyze_execute`), which makes no GitHub write | an open PR already carrying the issue's `ai-implementation` marker blocks without running the agent unless this run recorded it and the marker names this run ([taking over a PR](#taking-over-a-pr-another-run-owns); two block); the agent commits on its worktree's detached HEAD, and the controller checks that HEAD itself (the reported SHA, descent from the default branch head and from the branch head, every commit message), pushes it to `autoforge/<n>`, opens the PR with the agent's title and body (or adopts the open unmarked PR on that branch), journalling each write before it is sent, and reads the PR back at exactly the pushed HEAD; a marker PR or a branch head it did not write blocks |
| `REVIEW` | OpenCode (`review_round_1`, `review_round_2_5`, `review_round_6_plus`), which makes no GitHub write | the round is bound to the PR, HEAD, base and merge base read from GitHub, and a comment already carrying that round's marker blocks (the controller never adopts one it did not post); the reviewer's round and HEAD must match the binding and `needs_fix_round == (len(findings) > 0)`; the controller renders the review comment from the result, journals it, posts it and reads it back, so a crash or `resume` never posts a second one; then controller policy picks `FIX`, `READY_FOR_MERGE`, `REPLAN_REEXECUTE` or `BLOCKED` |
| `FIX` | Claude Code (`fix`), which makes no GitHub write | the PR is still at the reviewed revision (else back to `REVIEW` without running the fixer); the open issues already marked as a finding's follow-up are handed to the fixer to reuse, and one the controller did not hand over or create blocks; the fixer commits on its worktree's detached HEAD and resolves every open finding exactly once, and the controller checks that HEAD itself (the reported SHA, descent from the reviewed HEAD, every commit message, a commit for each `fixed` finding); it creates the follow-up issues the fixer asks for, appends the finding markers to the handed-over issues it defers to, then pushes the commit last, journalling each write before it is sent, and reads the follow-ups and the PR head back, so a crash or `resume` never creates or pushes twice; a push it did not make sends the PR back to `REVIEW` |
| `REPLAN_REEXECUTE` | OpenCode (`replan_reexecute`), which makes no GitHub write | one durable transaction; the agent commits on its worktree's detached HEAD at the default branch head the controller recorded, and the controller checks that HEAD itself (the reported SHA, descent from that base, every commit message), pushes it to `autoforge/<n>-replan-<transaction id>`, creates the replacement PR with the agent's title and body followed by the controller's markers, journalling each write before it is sent, and binds the PR only at exactly the pushed HEAD, so a crash or `resume` never pushes or creates twice; a replacement branch or a marker PR it did not write rejects the transaction; the old PR is closed by the controller only while both PRs still match their checkpoints |
| `READY_FOR_MERGE` | nobody | holding state at the clean-reviewed revision: with the merge gate closed, `step` and `resume` read the PR and send one that moved back to `REVIEW` (#447); with the gate open, the full pre-merge verification runs before `MERGE` is entered |
| `MERGE` (gated) | controller, never an agent | `gh pr merge --match-head-commit <reviewed HEAD>`, counted only once GitHub reports `MERGED` at that HEAD into the reviewed base |
| `UPDATE_EPIC` | OpenCode (`update_epic`), which makes no GitHub write | the controller (not the agent) posts the progress comment and writes the roadmap section, journals each write before performing it and reads it back, so a crash or `resume` never posts a second comment; a marker comment it did not post blocks; the next issue gets the `INITIALIZING` checks and must be a native sub-issue of the EPIC with no sub-issues of its own, as `epic run` admits (#287); `null` -> `DONE` only when GitHub's complete listing of the EPIC's sub-issues holds none the run could still select (a listing short of the EPIC's count is `BLOCKED`) |

In `REVIEW`, `FIX` and `REPLAN_REEXECUTE`, and at the merge gate, the bound
PR's `ai-implementation` marker must also name the run; otherwise the run
blocks with `pr-owner` and nothing more is launched, posted, pushed or
merged ([taking over a PR](#taking-over-a-pr-another-run-owns)).

The complete per-phase verification, including what each phase reads
*before* it launches an agent so a re-entry never duplicates work, is in
[GitHub safety](agent-guides/github-safety.md); the transitions and
review-round routing are in [Workflow](agent-guides/workflow.md); the replan
transaction is in [Replan transaction](agent-guides/replan-transaction.md).

### Loop bounds and replanning

The REVIEW/FIX loop is bounded by the controller, never by prompt wording:
a cap on review rounds per PR (`workflow.max_review_rounds`, default 20),
stagnation detection (`workflow.stagnation_*`), and a cumulative step budget
for the whole run (`workflow.max_total_steps`, default 300, measured on the
persisted step count so `resume` continues it; every agent launch counts,
a correction or a transient relaunch inside a step included, charged before
it starts). Failed agent invocations
consume neither a review round nor the history. Every bound ends in
`BLOCKED` with the reason; findings and the PR stay for a human.

A failed agent step is relaunched automatically at most once, and only for
an idle timeout (never one that followed a failure the provider had already
reported) or an exit its adapter typed as result-less (a CLI that died
inside a running session), inside the running `run` or `resume`; the
relaunch is one more step of `workflow.max_total_steps` and of
`--max-steps`, and is saved, logged and posted as an audit comment first. A
decision whose log record or comment is not complete stops the next command
until it is
([Automatic recovery](troubleshooting.md#automatic-recovery-one-relaunch-per-step)).

Replanning is controller policy, not reviewer advice. After a verified
review with findings, `review.replan` may decide to abandon a
patch-accumulated PR: it preserves compact finding metadata and selected
review comments, then asks the separate `replan_reexecute` high-effort
profile to independently rebuild from the latest verified default branch.
At most two replans per issue are allowed by default
(`review.replan.max_replans_per_issue`); a further eligible trigger blocks
for human intervention. This retains failure knowledge while intentionally
discarding implementation anchoring; it does not guarantee convergence. The
exact triggers are in [Workflow: loop bounds](agent-guides/workflow.md#loop-bounds).

### An issue's kind and its path contract

An issue may carry one label that names its kind. The controller reads the
issue's labels after each producing phase (`ANALYZE_EXECUTE`, `FIX`,
`REPLAN_REEXECUTE`) accepted its result, and checks the paths the candidate
changes before it validates, pushes or publishes anything (#624, ADR 0016
D4). The rules read path names only, never file content
(`src/autoforge/path_contract.py` holds the exact lists):

| Label | What the candidate may change |
|---|---|
| `autoforge:tests-only` | Test paths only: files below `tests/`, `test/`, `__tests__/`, `spec/`, `specs/` or `testing/`, and files named like a test (`test_*.py`, `*_test.go`, `*.test.ts`, `*_spec.rb`). Runner configuration, plugins and hooks are outside the contract even below a test directory: `conftest.py`, `pytest.ini` and `.pytest.ini`, `pytest.toml`, `tox.ini`, `tox.toml`, `pyproject.toml`, `package.json`, pytest plugin module names (`plugin.py`, `pytest_*.py`, `*_plugin.py`), `plugins/` and `hooks/` directories below a test directory, `sitecustomize.py`, `usercustomize.py`, `*.pth`, the JavaScript runners' configuration and setup files (`jest.config.*`, `setupTests.*`, and `setup.*` or `teardown.*` scripts below a test directory), `.github/` and git-hook directories. So are dependency manifests and lockfiles. |
| `autoforge:refactor` | Anything but a checker input: no test path, no runner path, no dependency manifest, no lockfile. |
| `autoforge:dependency-upgrade` | Anything, as long as at least one dependency manifest or lockfile is among the changed paths. |
| `autoforge:docs-only` | Documentation only: `.md`, `.markdown`, `.rst` and `.adoc` files below `docs/`, `doc/` or `documentation/` or at the repository root; `README`, `CHANGELOG`, `LICENSE`, `AGENTS.md` and similar files anywhere; text files and images below a documentation directory. Code and configuration below `docs/` (`docs/conf.py`, `docs/Makefile`, `docs/requirements.txt`) are outside the contract. |

An issue with none of these labels has no contract, and a repository's own
`refactor` or `documentation` label switches nothing on. The labels are
compared without regard to case. Both sides of a rename count as changed
paths. For a `FIX`, the paths are those of the whole pull request (from the
reviewed merge base), not of the fix alone.

A candidate outside its contract stops the run `BLOCKED` with the code
`path-contract`: the reason names the first paths and why each is outside,
and nothing was validated, pushed or published. The same stop is used when
the contract cannot be decided: two of the labels on one issue, or a diff
the controller could not read while a label applies. Change the label if
the issue's kind was wrong, or have the change kept inside the contract,
then `unblock`: the next gate reads the labels and the candidate again. A
replacement produced by `REPLAN_REEXECUTE` is held to the same contract, and
one outside it is rejected like any other refused replacement
([A replan](troubleshooting.md#a-replan)). Labels GitHub refuses to show
stop the run with `github-read-failed`; a transient failure leaves the
state unchanged for `resume`.

The check is a bound on paths, not on behaviour. A module that a test
runner loads by a route no path shows (a name in `pytest_plugins`, an entry
point, an environment variable, a plain import) is not detected, and a file
that is generated or executable but not named like one is judged by its
name.

At the same gate the controller measures the change (`git diff --numstat`
from the slice's base to the candidate, renames detected): authored lines,
with lockfiles, generated files, files moved without a content change and
binary files counted apart. The measure is a shadow: it is written to the
run log (`<PHASE>-slice-facts`), shown to the reviewer and read by
`tests/run_scorecard.py`, and no run stops on it.

### What the controller adds to a pull request description

Every description the controller composes carries a section headed
`## Verification by the AutoForge controller`, rendered from the
controller's own validation records: the commit it describes, each
`validation.commands` entry that ran on that commit with its outcome, exit
status and record number, or a sentence saying that no record exists. For
a new PR and a replacement PR it comes first, before the agent's text; for
a PR the controller adopts it is appended after the existing description,
before `Closes #n`; when a fix replaces the description
([When a fix replaces the PR description](#when-a-fix-replaces-the-pr-description))
it is rendered again for the reviewed HEAD, and nothing of the old
description's section is kept.

The section also says how the agent's own `tests` entries compare with
those records, by entry number and without quoting them: an entry agrees
with a record, disagrees with one, names a command the controller ran
without an outcome that can be compared, or names no command the controller
ran. The comparison reads the entry's words; an entry stays the agent's
claim whichever way it comes out.

What the section is not:

- It is not signed. Anyone who can edit the description on GitHub can
  change it, and the controller does not check it again. The run log holds
  the records.
- It describes one commit, named in its first sentence, and no later one.
  After a fix pushes new commits the section still describes the older
  commit until a description update renders it again.
- A long list of commands is shortened to counts so that the section stays
  under 3000 characters; it is never left out.

An agent's description text that contains the section's heading is refused
and the agent is asked again. A PR the controller would adopt is not
adopted, and the run stops with nothing pushed or written, when its
existing description holds that heading, or ends in Markdown that may hide
an appended block: a code fence that is never closed or is nested in a list
or quote, raw HTML outside code (an unclosed `<details>`, for example), or
`$$`. The check errs on the side of refusing: a description whose HTML is
in fact closed is refused too. Remove or close the construct the reason
names, then `unblock`.

## Where a run stops

`run` and `resume` loop one step at a time until a stop phase:
`READY_FOR_MERGE`, `DONE`, `BLOCKED` or `FAILED`.

### READY_FOR_MERGE: a human merges, unless the gate is open

When the loop reaches `READY_FOR_MERGE` with the merge gate closed (the
default) the CLI prints a banner with the issue, PR, review round and reviewed
HEAD, and states that the merge gate is closed: a human merges the PR.

The run holds the revision its clean review covered, and no other.
Without the gate open, `resume` and `step` read the PR from GitHub first:
its HEAD and base, then the merge base (not its checks or the review
comment). A PR still at the reviewed revision holds and nothing is
written: `resume` re-prints the banner and exits 0, `step` exits 1 with
the merge-gate message. A PR that moved since the review (a push, a rebase
and force push, a retarget, a base rewritten under its name) goes back to
`REVIEW` of the new revision with nothing merged, and `resume` goes on to
review it; the earlier review certificate no longer applies, and the new
round certifies the new head alone (#447). Since `resume` may start a
review from here, it checks the run's recorded configuration first, as
`step` does. `resume --dry-run` reads nothing and prints the banner. A PR
that GitHub answers with no state or an unknown one, or as `OPEN` with no
HEAD or no base, is no hold: both commands exit 1 with the state
unchanged, since such an answer does not show the reviewed revision is
still the PR's. The parallel EPIC scheduler's workers do not make this
read: for an issue they settled at `READY_FOR_MERGE`, the operator runs
[`epic recheck`](#epic-recheck), then `epic resume`.

The banner's `Review certificate:` line says whether the round's certificate
applies, checked against the state and the configuration in force (not
against GitHub): `applies (round N, ...)`, `does not apply (<reason>)` or
`none held`; in the last two cases the merge gate would refuse to merge.
With the gate open (`resume --allow-merge` / `step --allow-merge`) the
controller continues through its own pre-merge verification, `MERGE` and
`UPDATE_EPIC`, and checks the certificate against the PR GitHub returns as
part of it.

The gate opens only when both `safety.allow_merge: true` is set in config and
`--allow-merge` is passed on the CLI. Pre-merge verification fails closed:
conclusive negatives are `BLOCKED`, inconclusive GitHub data keeps the phase
for another `resume --allow-merge` (at most
`merge.max_verification_attempts` times, then `BLOCKED`), and a PR that
changes `safety.protected_merge_paths` (default `.github/workflows/`) is
never merged unattended. The gate needs the PR's check results: where
GitHub refuses them to the credential AutoForge runs with (a fine-grained
personal access token on a private repository whose pull requests have
check runs, #291), the run is `BLOCKED` at once with a reason naming the
credential and the remedy (`gh auth login`, or a classic token with the
`repo` scope), never merged and never re-checked; change the credential,
then `unblock`. `autoforge doctor`'s "pull request check runs readable" row
finds this before a run. A PR whose status rollup holds no check at all,
or no successful one (only `NEUTRAL` or `SKIPPED` entries), is `BLOCKED`
too, whatever `safety.required_checks` and `safety.verify_check_definition`
say (#289): make CI report a success on the PR's head, then `unblock`, or
merge it yourself. Every gate pass also requires the round's review
certificate to apply to the live PR and to the configuration in force,
before the review comment is re-read or any local command runs; a refusal
is `BLOCKED`, never retried (see
[Candidate validation evidence](#candidate-validation-evidence) for the
`unblock` that follows). The full gate, including the check-definition
comparison and the optional controller-run `merge.verification_commands`,
is in [GitHub safety: merge safety](agent-guides/github-safety.md#merge-safety).

### BLOCKED: fix the cause, then unblock

A run in `BLOCKED` is terminal for `step` and `resume`. `autoforge status`
shows the `block_reason`. After fixing the cause on GitHub (closing a
duplicate PR, rerunning a check, raising a bound in the config),
`autoforge unblock --reason "..."` asks the controller to decide again from
live GitHub: it re-runs the recovery inspection of the phase it would
re-enter and either re-enters it (`ANALYZE_EXECUTE`, `REVIEW`, `FIX`,
`READY_FOR_MERGE` or `UPDATE_EPIC`, through the same transition validation as
any other step) or refuses and leaves the run `BLOCKED`, exit code 1, when
the safe state still cannot be determined (two candidate PRs, a closed PR, a
merge no review decided on, a replan transaction on record, an exhausted
bound). An open PR at its clean-reviewed revision re-enters
`READY_FOR_MERGE` only while the round's review certificate applies; with
none, it re-enters `REVIEW` for a fresh round (refused past
`workflow.max_review_rounds`). The reason is recorded in the state file and the run log, `status`
shows the last one, and no agent runs until `resume`. A controller write
that blocked as a conflict (for example the `UPDATE_EPIC` progress comment
after its two attempts, or a marker comment the controller did not post)
names the effect in the reason: perform the write by hand or remove the
conflicting object, then `unblock`; the controller reconciles the write
against GitHub again before it issues anything. `ANALYZE_EXECUTE` blocks the
same way on anything it did not write: a PR carrying the issue's marker
that appeared while the agent ran (if it is the implementation, take it
over: see [Taking over a PR another run owns](#taking-over-a-pr-another-run-owns)), a push to, creation or deletion of `autoforge/<n>` it did not
record (inspect the branch; `unblock` reads it again and the agent continues
from its head), a closed or merged PR on that branch (reopen it to have it
adopted, or finish the issue by hand), an open PR on that branch the entry
did not record, such as one opened while the agent ran (`unblock` reads the
branch again and adopts it, so close it first if it is not the issue's), a
default branch renamed or switched before the plan was saved (`unblock`
starts a fresh entry against the new one), and a push whose branch moved after
the plan was saved (put the branch back, or delete it if it did not exist,
then `unblock`: the plan completes without launching the agent). A default
branch changed after the plan was saved blocks before the planned PR is
created: make the planned branch the default again, then `unblock`.
A run that an earlier version blocked on the controller's own PR, issue or
comment because its text held something like `\u001b` (#327: `gh` prints
that text as `\^[`, so the read-back saw another body) needs only
`unblock`: the read-back now reads the object's exact text from GitHub and
binds it, with nothing written again
([GitHub safety](agent-guides/github-safety.md#ghs-sanitizer-and-the-exact-read-327)).
`REVIEW` blocks on a comment carrying the round's review marker that it did
not post, whether it was there before the reviewer ran or appeared while it
ran: the controller never adopts, edits or duplicates it, whoever wrote it.
Two or more such comments block the same way and are named together; the
controller never chooses between them. The reason says what this run did
before the block:

- found on entering the phase, before any reviewer was launched: nothing
  was launched or posted;
- found before a relaunch (the correction of a result the controller could
  not use, or the retry of a transient failure): a reviewer was launched
  and ended without a usable result, and the reason names that launch's
  directory in the run log;
- found when the run is resumed after a launch of the round that did not
  complete it (a crash, a kill, a failure, a result that did not verify):
  that reviewer ran or may have run, and the reason names the run log, in
  which its step directory (ending in `-review-<attempt>`) says which, if
  the launch got that far. It claims no result;
- found after the reviewer returned a result the controller accepted: a
  reviewer ran, and the reason names the file that holds its result,
  `control-result.json` in that launch's directory of the run log. Nothing
  was planned or posted, so that file is the only record of the result.

The controller cannot tell who posted the comment, and the remedy depends
on it, so check first. `status` shows what it can read about that (#416),
under the reason of a blocked run, and `status --json` carries the same as
`unjournaled_review`. For each comment the round blocks on: when GitHub
says it was created and how long after the run's creation and after the
run's last reviewer launches; its marker (at most 20 of its finding ids
and 10 of its markers' defects, each with their count); the length and SHA-256 of its body as GitHub holds it
(read exactly when `gh` may have rewritten it; when that read fails, of
`gh`'s print, and the report says so) and a short excerpt of `gh`'s print;
and every state directory on this checkout that journaled it (a review
comment effect record observed at it, or `last_review_comment_url` naming
it). A state directory that holds only a plan for its round (an effect
record for its marker that was not observed at it), or whose review
history records the round at its HEAD, is listed as `recorded:`, never as
the comment's journal: a plan names no comment, and a foreign comment
posted after it was saved carries the same marker, with the planned body
or another. Then which state directories are bound to the PR, the
PR's other review markers, the commits GitHub lists for the PR committed
after the comment, with author, committer and the time after it (GitHub
records when a commit was made, not when it was pushed), and the PR's
implementation marker (at most 10 of its issues and of its defects, with
their count). The state directories read are the one `status`
reads, the ones in it and under the configured `state_dir`, the ones beside
it when it lies elsewhere, and the scheduler namespaces; a directory that
could not be opened or listed is named as not searched, and the report then
says its search was incomplete. It names no
author and changes nothing. A comment another directory here journaled is
that run's review; one none of them accounts for may still be the review
of a controller on another machine or in another clone, which this
checkout cannot see.

- **A stray or foreign comment** (a human's, an agent's that still held a
  credential, or one a reviewer of an earlier AutoForge version posted):
  delete the comment or its marker (every one of them, when the reason
  names several), then `unblock`, and the round runs. If a reviewer was
  launched before the block, the reviewer runs again and nothing in the run
  log is reused.
- **Another AutoForge controller's run** under the same GitHub login, on
  another machine or in another clone or state directory: the comment (or
  one of those named) is that run's own journaled review, and its `FIX` may
  already be working from it. Do not delete it and do not `unblock`:
  `unblock` re-binds the PR's HEAD, so once the other run has pushed, this
  one would post a competing review. Stop one of the two runs.

A comment carrying the marker that appears after the reviewer's result was
accepted and its comment planned blocks as a conflict instead: once it is
removed, `unblock` posts the comment from the plan without running the
reviewer again.

`FIX` blocks on follow-up issues it did not write: two open issues
carrying one finding's follow-up marker, or an
unreadable follow-up marker on any open issue (close or repair the extra
or unreadable issue, then `unblock`); a follow-up issue that appeared or
disappeared while the fixer ran (if it is the finding's follow-up,
`unblock` starts a fresh entry that hands it to the fixer; otherwise close
it or remove its marker first); an issue a deferral names that is no
longer open or has moved to another repository (reopen it, or `unblock`
to run the fixer afresh); an issue whose body now holds something shaped
like a credential, so the marker cannot be appended to it (remove it, then
`unblock`); after the plan was saved, a follow-up issue (reused, or one
the controller already created or appended to) that is no longer the one
open issue carrying its finding's marker, or an open issue carrying the
marker of a finding the plan resolved without a deferral (keep open, or
reopen, with its marker, the issue the plan names for each deferred
finding, the one it reused as much as one it wrote, and close or unmark
any other issue carrying such a marker, then `unblock`); a PR whose head
repository GitHub no longer reports, or whose head moved to a fork or
another branch, after the plan was saved; and a write that conflicts
after the plan was saved (reopen the follow-up issue
the controller created, put the issue body back, or leave the PR branch at
the reviewed HEAD or the planned commit, then `unblock`: the plan
completes without running the fixer again). A FIX acceptance action that
awaits you also blocks the run, and so do FIX operator actions; see the next
two sections. A push to the PR branch the controller did not make, before
or after the fixer ran, is not a block: the PR goes back to `REVIEW` of the
pushed HEAD; so does a PR retargeted to another base, or a base rewritten
under its name, at any point of the phase. The decision table is in
[Workflow: leaving BLOCKED](agent-guides/workflow.md#leaving-blocked-the-operators-unblock).

### A finding the fixer cannot resolve

Some findings ask for something no commit can carry, such as a PR
description rewritten to match the code. The fixer cannot edit the PR, so it
reports `blocked`, and the step's message names `unblock --rereview`. A
plain `unblock` after you made the change yourself does not help: it
re-enters `FIX`, and the fixer sees neither your change nor your reason, so
it blocks again. Run
`autoforge unblock --rereview --reason "..."` instead, then `resume`. The
round's `FIX` is given up and a fresh `REVIEW` round reviews the same HEAD,
reading the PR as it now stands. The round's findings are handed to it to
re-check, not marked resolved, so it may raise them again. `status` shows the
abandoned finding ids in the `Unblocked:` line and, while the new round has
not completed, beside `Prior findings to re-check`.

The new round counts against `workflow.max_review_rounds`. `--rereview` is
refused, with nothing written, when the `FIX` plan is already saved (unblock
without it), and when the agent worktree's `HEAD` is anything but the
reviewed HEAD, for example a commit the fixer made before it blocked: that
commit was never pushed or reviewed, and a fresh round would leave it
behind. It is refused too while the agent worktree holds uncommitted
changes (the message names the worktree): the new round's reviewer works
there, and would read and test them instead of the reviewed commit.
AutoForge compares every tracked file's bytes with the reviewed commit
itself, with no git process reading the worktree, so an edit is found
even when `git -C <worktree> status` does not list it: when the
worktree's index marks the file
assume-unchanged or skip-worktree (`git -C <worktree> ls-files -v` shows
the mark as a lower-case letter or an `S`), or when a conversion the
file's attributes name, a clean filter say, maps it back to the committed
content (`git -C <worktree> check-attr -a -- <file>` names it). The
message says how many such files there are and names up to three. The
one conversion AutoForge takes as the reviewed commit's is an `eol=crlf`
that the commit's own `.gitattributes` give a file (`*.bat text
eol=crlf`, say): a file git checked out in that CRLF form is not a
change. A repository whose checkout writes other bytes than the committed
ones any other way (Git LFS, a filter driver, `ident`,
`working-tree-encoding`, or an `eol` that comes from `info/attributes`,
the worktree or `core.autocrlf` rather than from the commit) is refused
for the same reason. If such a file holds no edit, write its committed
bytes back with `git -C <worktree> cat-file blob <commit>:<file> >
<worktree>/<file>`, then run `git -C <worktree> add -- <file>` so the
worktree's index records the file again; the message gives both commands
with the commit filled in. The flag is refused, too, while a
submodule's path holds anything but the empty directory a checkout
leaves an unpopulated submodule: a populated submodule is a repository of
its own whose content AutoForge cannot prove the reviewed commit's, and
`git status` lists a change there only as far as the submodule's `ignore`
setting (in `.gitmodules` or the configuration) lets it, and files put
there without a repository not at all.
`git -C <worktree> submodule deinit -- <path>` empties a submodule that
holds no change and keeps its repository, and refuses one that does.
Unblock without the flag to let `FIX` continue from the work (its prompt lists
what `git status` lists), or move the work out of the worktree yourself
and unblock again; AutoForge never discards it. The flag also checks that
the base branch was not rewritten
under the PR since the review (its merge base moved): if it was, unblock
without the flag, and `FIX` sends the PR to a fresh review of the actual
revision without launching the fixer. Where a plain `unblock` would not
re-enter `FIX` with open findings, the flag is refused and the message says
what the plain decision is. If someone pushes to the PR after the unblock,
the new round reviews the new HEAD, and its prompt says the PR moved after
your request.

### A fixer that fixed some findings and needs you for the others

When the fixer resolves some findings and must stop for one only a human can
act on (a secret to set, access it lacks, a decision the issue leaves
open), it may report `blocked` with its resolutions of the findings it
could resolve (at least one fixed by a commit) and the ones it left, each
with a reason. AutoForge then publishes the fixer's work itself, exactly as
it publishes a successful fix: it checks it, validates the candidate,
publishes what the resolutions ask for, pushes the commit to the PR branch
last and reads it all back. You no longer push the commits by hand. An
acceptance action or a new PR description awaiting your approval, or an
operator comment you have not posted yet, holds the push as it would for any
fix: the run first stops on that, as the sections below describe, and the
push follows once it is approved or verified. The run then stops with
`stop: blocked (reason partial-fix, ...)`, and the reason quotes the fixer's
message and its reason for each finding left. `status` adds a `Partial fix:`
line with the pushed commit, who put it on the branch (AutoForge, or someone
who had already pushed exactly that commit), and the findings claimed
resolved and left open.

No finding is marked resolved, and nothing runs until you `unblock`. Do
what the fixer asked for, then `autoforge unblock --reason "..."` and
`resume`. Because the PR has moved past the reviewed HEAD, the unblock
enters a fresh `REVIEW` round of the pushed commit rather than `FIX`, and
every finding of the round is handed to it to re-check; its prompt says
which ones the fixer claimed resolved and why it left the others. The round
counts against `workflow.max_review_rounds`, and `--rereview` is refused
here (the plain unblock already re-reviews). The next reviewer works in the
agent worktree, where the fixer may have left half-made edits for the
findings it left, so the unblock is refused while that worktree holds
anything the pushed commit does not: an untracked file, a modified or
staged file, an edit an assume-unchanged or skip-worktree mark hides, or a
later commit. A file that git checked out in the CRLF form that the pushed
commit's own `.gitattributes` give it (`eol=crlf`) is not a change; a file
another conversion rewrote is one, as for `--rereview` above, and the
message says how to write its committed bytes back. The message names what
it found. AutoForge never discards it:
move it out of the worktree yourself (commit it elsewhere, or copy it and
remove it), then unblock again. The same check applies to every `unblock`
that enters `REVIEW` while a review's findings are open or carried, whatever
stopped the run: a fixer's commit the PR does not hold counts too, so after
pushing a merge of the fixer's commit by hand, detach the worktree at the
PR's head (`git -C <worktree> checkout --detach <head>`) before you unblock.

For each finding it left, the fixer also says whether what that finding
needs must be on GitHub before its commits are. That is always so when the
finding needs a PR description, a comment on the issue or comments on other
issues that this run cannot carry: the setting is `off`, the fix offered
none, or you declined it. Then AutoForge publishes nothing of the result
and pushes nothing, the commits stay in the agent worktree, and the run
stops `agent-blocked` with the fixer's message and reasons. Do what it asks
(edit the description yourself, say), then `autoforge unblock --reason
"..."`: the fixer is launched again, continues from its commits and reports
afresh.

If the fixer's commits cannot be published, nothing is pushed, they stay
in the agent worktree, and the run stops `agent-blocked` with the fixer's
message and the reason: a candidate that failed `validation.commands`
(the reason names the validation record and its run log; `unblock` then
launches the fixer again, and what it reports is validated afresh),
or a PR that someone pushed another commit to while the fixer ran or before
AutoForge's push (`unblock` then reviews the PR as it is, with the findings
carried). If what someone pushed is exactly the fixer's commit, AutoForge
recognises it, sends no push and records the push as someone else's, unless
the fix also asked for an acceptance action, operator comments or a new PR
description, which should have come before the commit: then nothing is
published and the run stops `agent-blocked`. AutoForge never forces a push
over someone else's.

### BLOCKED on an acceptance action

A finding or an acceptance criterion sometimes asks for text to be posted
on the issue itself (a summary of results, say). The fixer cannot post it:
it resolves the finding as `acceptance_action` with the comment's text, and
the controller publishes one comment on the run's issue, with its own header
line above the text and the finding's `ai-acceptance` marker below it. It
publishes nothing else of the `FIX` plan first: the follow-up issues and the
push of the fixer's commit wait for the comment.

With `safety.acceptance_actions: approve` (the default) the step blocks
before anything is sent. `status` shows an `Acceptance action A-…` block:
the target issue, the PR, the round and the finding, who authorizes it, its
state (`awaiting approval`, `approved, not yet published`, `published, not
yet verified`, `verified: <url>` or `verification failed: …`), the payload's
size and SHA-256, the push held back and the agent worktree that alone holds
the unpushed commit (do not reset or remove it). Its `next:` sends you to the
`Recovery` block below it, whose steps are the ones this stop allows, in order
([The recovery package](#the-recovery-package-and-status---live)). Read the
exact comment with `autoforge status --action A-…`, then either:

- **approve it:** `autoforge unblock --approve-action A-… --reason "..."`,
  then `resume`, which posts the comment, reads it back, and pushes;
- **post it yourself:** post exactly those bytes (marker included) on the
  issue, then `autoforge unblock --reason "..."` and `resume`, which adopt
  your comment and send no second one;
- **decline it:** `autoforge unblock --decline-action A-… --reason "..."`;
  the unsent plan is dropped and `resume` runs the fixer again with your
  reason in its prompt. The same comment for the same finding is refused if
  asked for again. After 16 declines in one review round the controller
  requests no further acceptance comment in that round: the fixer resolves
  the finding another way.

The id names the exact bytes and the target, so an id of another plan or a
changed payload never matches. A plain `unblock` with nothing on the issue is
refused: your reason is not evidence, and a comment without the marker, or
with other bytes, does not fulfil the action (a marked comment with other
bytes is a conflict: delete it, or edit it back to the payload). Approving or
declining is refused, with nothing written, after a push to the PR or a
change of its base; a plain `unblock` then re-enters `FIX`, which sends
nothing, records the action `stale` and goes back to `REVIEW`. A closed issue
holds the comment until it is reopened, and so does the exact payload already
posted on it: nothing else of the fix is published until then. With `auto` the
controller publishes the comment during the `FIX` step without stopping; with
`off` the fixer is told the resolution is unavailable and a result using it is
refused. The comment counts only after the controller read it back from
GitHub, and the next review still judges whether it resolves the finding.

### BLOCKED on operator actions

A finding sometimes asks for text on *another* issue: a coordination note
on an issue the run's issue references, or a status line on the EPIC. The
fixer cannot post it, and neither does the controller: it resolves the
finding as `operator_acceptance` with one to four `related_issue_comment`
actions (four at most per result too), each naming a target issue and the
comment's text, and **you** post each comment. The controller only plans
them, shows you the exact bytes and verifies afterwards what is on GitHub.

The allowed targets are fixed when `FIX` starts: the issues the run's issue
body references (`#N` or a URL of the run's repository; the first 60), plus
the EPIC, minus the run's own issue and PR. An edit of the issue body later
changes nothing for that `FIX` step. A target must be an existing issue of
the run's repository (open or closed), never a pull request. The text is at
most 16000 characters, with no image and no raw HTML, and links only to
`https://github.com/<the run's repository>/...`. A result may not mix
`operator_acceptance` with `acceptance_action`.
`safety.acceptance_actions: off` refuses the resolution (the fixer is told
it is unavailable); `approve` and `auto` both offer it, and it always waits for
you.

The step blocks before anything else of the plan is sent: the follow-up
issues and the push of the fixer's commit wait until every operator action
is verified. `status` shows an `Operator actions (FIX, review round N,
finding F …)` block with one `X-…` line per action (`pending (not yet
verified)`, `evidence bound, not yet verified: <url>`, `verified (exact):
<url>`, `verified (operator-bound; …): <url>` or `verification failed: …`),
why each target is allowed, the payload's size and SHA-256, the push held
back, and the agent worktree that holds the unpushed commit (do not reset or
remove it). Its `next:` sends you to the `Recovery` block below it, which
names the commands this stop allows, in order. For each action, either:

- **post it:** `autoforge status --action X-… | gh issue comment <target>
  --body-file -` posts exactly the payload (its `ai-operator-comment`
  marker included) on the target; then `autoforge unblock --reason "..."`
  and `resume`. The comment counts as `exact` evidence when it is the one
  comment of the target carrying that marker and its bytes are the
  payload's.
- **bind a comment already there:** `autoforge unblock --bind-evidence X-…
  <comment URL> --reason "..."` (repeatable, one pair per action), then
  `resume`. The comment must be an issue comment of the run's repository on
  the action's target, in the target's complete comment listing, carry no
  controller marker (an earlier round's payload of this run for the same
  target may be bound, another action's payload of this plan may not), and
  be bound to, verified for or carry the payload of no other action of the
  round: one comment verifies one action. Every pending action's target is
  read first, and one that cannot be read refuses the binding. The
  binding records the comment's digest: the evidence is `bound`. If that
  comment is edited or deleted before `FIX` verifies it, `FIX` blocks again
  naming both digests: bind it again or post the payload.

`status` reads nothing from GitHub, so it shows what `FIX` last found. When
that verification failed (a bound comment edited or deleted, or a target
that cannot be read or is no longer an issue of the repository), the action
shows `verification failed at FIX's last check: …` (`state:
"verification_failed"` with its `reason` in `status --json`) until the next
`FIX` pass finds otherwise, or a new binding replaces the old one.

`resume` re-enters `FIX`, which reads every target and verifies every
action before anything else; it then publishes the rest of the plan. While
one is still missing it blocks again, naming what is verified so far. A
plain `unblock` is refused, with nothing written, unless something changed
since the block: a pending action is now on GitHub, or a recorded conflict
no longer reproduces (a new conflict is not progress). A target that cannot
be read (a permission lost, say) refuses the unblock, naming it; one that is
not found or answers as a pull request holds its action, and a conflict
recorded on it is not re-checked until it can be read. A conflict blocks
with the comments named; repair it, then `unblock`:

- the payload posted twice: delete one;
- the marker with other bytes (typically a paste in the web UI, which
  changes line endings or whitespace; text copied from a terminal can also
  lose trailing spaces and pick up the shell's end-of-line mark, as the
  web paste of the byte-fidelity capture in `docs/development.md` did):
  edit the comment back to the exact bytes, or delete it and post again
  through the pipe above;
- one action's payload posted on another action's target: delete it there
  and post it on its own target.

A payload posted on an issue that no action targets is neither read nor
detected: check the target in the `gh issue comment` line before you run
it. A comment edited or deleted after `FIX` verified it is not checked again
by the controller; the next review's `operator-evidence.md` shows what is
there now. An edit of the run's issue body after `FIX` started keeps the
actions bound to the targets `FIX` read, and `unblock` says the body
changed; a target transferred, deleted or no longer readable blocks naming
it (a target that is not found can be declined).

To withdraw them instead: `autoforge unblock --decline-action X-…
--reason "..."` (repeatable; name every action you decline). The unsent plan
is dropped: an action already verified stays verified, the named ones are
declined, the others are withdrawn, and `resume` runs the fixer again with
your reason in its prompt. A declined action is never requested again
unchanged, and verified work is never requested again. Declines count with
acceptance-action declines toward the same 16 per review round, one per
action named, and an `unblock` that would pass 16 is refused whole: when the
round has room for fewer declines than actions pending, the stop's reason
and `status` name only as many as it has room for, and the others are
withdrawn with them (a withdrawn action is not declined, and the fixer may
request it again). With no room left no withdrawal is possible. An action in
conflict is repaired, never declined. Every pending action's target is read
first, named or not: a target transferred, in another repository or no
longer readable refuses the decline, naming it, while one that is not found
does not. `--approve-action X-…` is refused: there is nothing for the
controller to send.

A push to the PR or a change of its base while operator actions are pending
makes `unblock` re-enter `FIX`, which only reads: each action is recorded
`verified` or `stale`, and the PR goes back to `REVIEW`. The next review is
handed `operator-evidence.md`, the operator comments verified for the round,
and still judges whether they resolve the finding. `run` refuses to replace a
`BLOCKED` or `FAILED` run that holds operator actions, or owns a PR, without
`--force`; the comments stay on GitHub either way
([Starting over](troubleshooting.md#starting-over)).

### When a fix replaces the PR description

A review can find that the code is right and the PR's description is not. The
fixer has no GitHub credential, so it resolves such a finding as
`pr_body_update` with the whole new description, and the controller replaces it
(#423). The fixer may give a new title with it, or a new title alone, when the
title no longer says what the PR does (#643): one action covers both, under the
same setting, and `status` shows the new title beside the body. A title edited
while the fixer ran blocks the same way a body does; an update that leaves the
title alone never looks at it. `status --action B-...` prints the body, or the
title of an update that leaves the body alone. The fixer gives only the text: the controller keeps `Closes #n` and its
markers above it, and only ever edits the run's own PR. With
`safety.pr_body_updates: auto`, the default, this happens during the `FIX` step,
without a commit or a push when nothing else changed, and the next review round
reads the new description at the same HEAD. With a commit too, the description
is replaced first, and the commit is pushed only after it reads back exactly.

The update applies only to the body the `FIX` step read when it began. A
description edited after that is never written over or adopted:

- **Edited while the fixer ran:** the run blocks (`effect-conflict`) with nothing
  sent. `unblock` launches the fixer again over your text, or `unblock --rereview`
  asks a fresh review to judge it.
- **Edited after the plan was saved:** the run blocks (`effect-conflict`) naming
  the action, the digest it expected and the payload's. Put the body back
  (GitHub keeps its edit history) or set it to exactly the payload (`autoforge
  status --action B-…`), then `unblock` and `resume`: no fixer runs. Under
  `approve`, an update not yet approved still needs its approval when you put
  the body back: `unblock --approve-action B-…` in place of the plain `unblock`.
  Only the exact payload is taken without one, and under `off` that is the only
  way, since `unblock` records no approval then; the stop's reason and a plain
  `unblock`'s refusal name the base only with that approval. To keep your edit,
  `unblock --decline-action B-…` runs the fixer again over it.
- **Edited after the controller verified its write:** the description is read
  again before each later write of the plan and before the fix is recorded, so a
  mixed fix does not push over your edit. The run blocks (`effect-conflict`). Set
  the body to exactly the payload, then `unblock` and `resume`: the plan finishes
  with no second write and no fixer. To keep your edit, `unblock --decline-action
  B-…`, unless a follow-up issue or the push already went out: then put the payload
  back, let the plan finish, and make your edit again for the next review to read.

The fixer must also have read what it replaces. The update is not offered, and a
request for it is refused with nothing written, when the launch's read context
could not show the whole description as GitHub holds it: over 64,000 characters,
text the read context redacts, a control character `gh` rewrites, or a read that
failed. The fixer then resolves the finding another way or reports `blocked`, and
you can shorten or clean the description, or edit it yourself, and `unblock`.

An edit in the moment between the controller's last read and its write cannot be
detected, because GitHub has no conditional update of a PR body; it is
overwritten and stays in the PR's edit history.

With `approve`, the step blocks (`acceptance-action`) with nothing sent, and
`status` names the action, PR, findings, expected digest and payload, and its
`Recovery` block the next commands. Then `unblock --approve-action B-…`, or set
the body to exactly the payload yourself and `unblock`, or `unblock
--decline-action B-…`; then `resume`.
An unblock reason on its own moves nothing. `off` refuses the resolution: the
fixer is told it is unavailable, and a finding only a new description can resolve
makes it report `blocked`, as before.

A decline drops the whole plan, so `unblock --decline-action B-…` is refused while
an acceptance or operator action ahead of the update is not verified: a comment
already posted would lose its evidence. `status`'s `Recovery` block shows that
action's next steps. A plain `unblock` and `resume` save a comment that is there,
and you can decline the update if the run stops at it again. Declining that
action instead, where `status` offers it, drops the update with the plan.

### Taking over a PR another run owns

Each implementation PR the controller opens or adopts names its run in its
`ai-implementation` marker: `<!-- ai-implementation: {"issue": "...",
"owner_run_id": "af-..."} -->` (#414). A run drives a PR only while it is
bound to it and that marker names it. Otherwise it stops with `BLOCKED`
and `pr-owner`, before anything more is launched or written:

- **A run with no record of the issue's PR.** It may be a new
  `--state-dir`, another machine or container under the same GitHub login,
  a scheduler namespace after `epic archive`, or a run whose state was
  lost. Its `ANALYZE_EXECUTE` entry finds the issue's open marked PR and
  does not bind it, whatever run the marker names, this one included. The
  controller cannot tell a PR its own crashed run left behind from one
  another controller is still reviewing (#387). When the marker names this
  run, `--take-over` refuses it too, and the reason names a fresh run's
  `--take-over` instead.
- **A run whose PR's marker no longer names it.** Another run took it
  over, the marker was removed or cannot be read, or the PR was opened
  before #414 and its marker names no run. It stops at its next step, before the agent's
  result is applied, before the review comment is posted, between `FIX`'s
  writes, and at the merge gate. A run waiting at `READY_FOR_MERGE` with the
  merge gate closed stops at your next `resume` or `epic recheck`. A plain
  `unblock` refuses it.

The `BLOCKED` reason names the PR, the run its marker names, and the
command. To take the PR over:

1. Stop the other controller. Stop the run the marker names, on whichever
   machine runs it. AutoForge cannot do this for you: nothing but the
   marker connects two environments, and it is not a lock.
2. Run `autoforge unblock --take-over <PR URL> --reason "..."` on the
   taking run, with the `--state-dir` (or `--config`) it uses. It reads
   the PR and records the takeover, and writes nothing to GitHub yet. It
   refuses, writing nothing, when the PR is not open, is in another
   repository or headed in a fork, is not the issue's one marked PR (or,
   for a bound run, not the PR it is bound to), or its body does not carry
   exactly one readable marker of the issue; when the run journaled other
   writes it has to finish first (other than a `REVIEW` or `FIX` plan,
   which the takeover is added to; see below); and when the marker already
   names this
   run (unblock without the flag if the run is bound to the PR; otherwise
   start a fresh run, since a marker this run did not write hands it
   nothing).
3. Run `autoforge resume` (or `epic resume` for a scheduler's issue). It
   writes this run into the marker, changing nothing else of the body,
   reads it back, binds the PR and continues in `REVIEW`. A run that never
   had the PR reviews it from its own round 1, with no finding, verdict or
   certificate of the run it took the PR from. A run handed back its own
   PR re-checks its open findings at the PR's current revision.
4. If it reports a conflict (`effect-conflict`: the PR body changed since
   step 2 read it, or the PR stopped qualifying), the controller wrote
   nothing over it. Inspect the PR. What you do next depends on what you
   find:
   - The marker names another run or no run: run `--take-over` again. It
     plans the write over the body as it is now.
   - The marker is gone or unreadable: repair the body so it carries the
     issue's one marker, then run `--take-over` again. A run not yet bound
     can instead start a new run, which decides from the PR as it is.
   - The marker already names this run, because the write landed and the
     body was edited afterwards: run a plain `unblock`. Nothing more is
     written, and the run continues.
   - The PR was merged or closed: run a plain `unblock`. A run bound to the
     PR goes wherever a merged or closed PR sends it. A run not yet bound
     is refused, and the reason says to reopen the PR or start a new run.

If the write does not show on GitHub when it is read back, the run stays
in `ANALYZE_EXECUTE` and the next `resume` sends it again, at most twice
in all. A plain `unblock` on a run whose takeover is recorded but not yet
written re-enters `ANALYZE_EXECUTE` to finish it, and a second
`--take-over` is refused. A plain `unblock`, `resume`, `run --force` and
`epic archive` never start a takeover, and `unblock --take-over --dry-run`
writes nothing.

A run that stopped partway through a `REVIEW` or `FIX` step, with its
round comment, follow-ups or push recorded but not all sent, keeps that
work. `--take-over` adds the takeover to that recorded work, and `resume`
continues in the same phase: it writes this run into the marker first,
then finishes what was recorded, checking each write against GitHub so
that nothing is sent twice. If the PR moved while another run drove it,
that phase's own checks send the run back to `REVIEW` instead.

A run with a replan journal is never unblocked. When its replan is refused
for the PR's owner, start a fresh run for the issue and take the PR over
there.

This is cooperative fencing, not a lock: GitHub has no conditional body
update, so a takeover that lands while the old run is between its last
check and a write is seen at its next check. Stop the old run first. If
you take over at the same revision, a second round-1 review comment is
still refused; at a new revision, the taking run posts its own "Round 1".

### DONE and FAILED

`DONE` is reached when `UPDATE_EPIC` reports no next issue. `DONE` and
`FAILED` have no outgoing edges; `autoforge run` starts a new run, and
needs `--force` over a `FAILED` run that owns a PR or holds operator actions
([Starting over](troubleshooting.md#starting-over)).

## Running an EPIC in parallel

`autoforge epic` runs up to `scheduler.max_parallel` issues of one EPIC at
once (1-4, default 2; `--max-parallel N` overrides it for one invocation),
each in a worker process that runs the single-issue workflow above on the
issue's own scheduler namespace and worktree (ADR 0008). The scheduler
decides which issue runs and when; each worker stops at its settlement
boundary (`READY_FOR_MERGE`, `BLOCKED`, `DONE`, `FAILED`) and never goes on
to `MERGE` or `UPDATE_EPIC`, whatever `safety.allow_merge` says, so a human
merges every PR. It is REMOTE only, and every `epic` command refuses
`--state-dir`: a namespace is found from the EPIC, never from a directory.
Every `epic` command also refuses an EPIC of another repository than the
one the checkout's `origin` remote names (exit 2), before it reads or
writes anything: the scheduler's files are this checkout's and are found
by EPIC and issue number, so another repository's EPIC would bind its
issues here, or stop or archive this checkout's EPIC of the same number.

```bash
# the scheduler's own checks too: the coordination root's filesystem, the
# scheduler root's permissions, and that gh can read the EPIC's graph
uv run autoforge doctor --epic https://github.com/owner/repo/issues/1

# the snapshot, every child's verdict and the admission plan; no lock, no
# namespace, no claim, no worktree, no worker
uv run autoforge epic run https://github.com/owner/repo/issues/1 --dry-run

# start a scheduler; it exits when no worker runs and nothing is admissible
uv run autoforge epic run https://github.com/owner/repo/issues/1 --max-parallel 3

# from another terminal, any time: lock-free and read-only
uv run autoforge epic status https://github.com/owner/repo/issues/1
uv run autoforge epic status https://github.com/owner/repo/issues/1 --json

# ask the scheduler to stop: a drain, or --now (Ctrl-C in its terminal)
uv run autoforge epic stop https://github.com/owner/repo/issues/1
uv run autoforge epic stop https://github.com/owner/repo/issues/1 --now

# after a crash, a kill, a reboot or a stop: classify, then continue
uv run autoforge epic resume https://github.com/owner/repo/issues/1

# release one settled or uncertain issue for a fresh run (never automatic)
uv run autoforge epic archive https://github.com/owner/repo/issues/1 7

# after a push to the PR of an issue settled at READY_FOR_MERGE: read the PR
# and send it back to REVIEW if it moved, then let epic resume review it
uv run autoforge epic recheck https://github.com/owner/repo/issues/1 7
uv run autoforge epic resume https://github.com/owner/repo/issues/1
```

### The lifecycle

- **Order.** The EPIC's children are its native GitHub sub-issues, and an
  issue's dependencies are its native "blocked by" links. A child is ready
  when it is open, supported, and every blocker is closed as completed; the
  scheduler admits ready children while a slot is free, those that block the
  most other children first, then the lowest number, and takes a new
  snapshot at most every `scheduler.poll_interval_seconds` while it may
  still admit. A blocker closed as not planned, as a duplicate or with no
  reason never unblocks anything. A child whose PR reaches `READY_FOR_MERGE`
  unblocks its dependents only once a human merged it and the issue is
  closed as completed.
- **One owner per issue.** The scheduler holds the repository lock for its
  whole life, so `run`, `step`, `resume` and a second `epic run` are refused
  while it runs (exit 2). Before a worker starts, the scheduler writes the issue's
  binding and opens a claim for it; the worker holds the issue's run lock
  while it runs. A claim stays open until the scheduler has seen the worker
  settle and closes it.
- **`epic run` vs `epic resume`.** `epic run` starts from what GitHub says
  and refuses (exit 2, nothing written) while any claim of the EPIC is
  open, naming each one: an earlier scheduler ended without closing it, and
  only `epic resume` decides what it means. `epic resume` first reconciles
  every namespace of the EPIC (a settled worker's claim is closed, a run
  that stopped mid-workflow is admitted again as a resume, anything it
  cannot classify is held as uncertain), then admits like `epic run`. While
  a worker of an earlier invocation still runs, it keeps the repository
  lock and `epic resume` exits 2: wait for it, or `epic stop` it.
- **`--force`** (on `epic run` only) moves an unreadable `scheduler.json`
  aside as `scheduler.json.corrupt-<timestamp>` and does nothing else: it
  never closes a claim, moves a state or skips the open-claim refusal.
- **Configuration.** Each worker re-reads the configuration file and
  refuses to start when it no longer matches the one the scheduler
  recorded: stop the scheduler before editing it. A resumed issue's run
  also refuses another profile routing or agent worktree root than the one
  it was recorded under. `epic run` and `epic resume` both admit a run that
  stopped mid-workflow (its claim closed) as a resume, but only
  `epic resume` takes `--accept-config-change`, which it passes to every
  resumed worker, as on `resume`
  ([Configuration](configuration.md#parallel-epic-scheduler)): a run that
  `epic run` resumes refuses such a change, and its issue is held for the
  rest of that invocation.
- **`--max-parallel N`** overrides `scheduler.max_parallel` for one
  invocation, within the same bounds (1-4): there is no unbounded mode.
- **Standalone commands.** The issue of the configuration's own standalone
  state (`.autoforge/state.json`, or `state_dir`) is held until that run is
  `DONE`; finish it with `run`/`resume`. A standalone `run`, `step`,
  `resume` or `unblock` refuses an issue a scheduler namespace owns
  (exit 2) until `epic archive` releases it.

### `epic status`: one category per child

`epic status` takes no lock, writes nothing and never probes the
repository lock: it reads the snapshot from GitHub and each namespace's
claim, state and run lock, so it answers while a scheduler runs. Each child
gets exactly one category, decided only from the snapshot, the claims, the
state and the run-lock probe, with the next command where there is one:

| Category | What it means | What to do |
|---|---|---|
| `blocked-by-dependency` | an open blocker, or one closed other than as completed; the blockers are listed | nothing: it becomes ready when they are done |
| `ready` | open, supported, every blocker completed; no namespace state | nothing: the next admission takes it |
| `claimed` | an open claim and no live run lock: its scheduler ended without closing it | `epic resume` |
| `running` | a live process holds its run lock | wait; the claim's worker PID and process start time are shown as diagnostics and never signalled (a PID may be reused) |
| `ready-for-merge` | its PR is at `READY_FOR_MERGE` | merge it; dependents become ready once the issue is closed as completed. After a push to the PR branch, [`epic recheck`](#epic-recheck) the issue (while no scheduler runs), then `epic resume` |
| `blocked` | the run is `BLOCKED`; the reason is shown | fix the cause, then the printed `autoforge --state-dir <namespace>/state unblock --reason "<why>"` (while no scheduler runs: it takes the repository lock), then `epic resume` |
| `resumable` | a run stopped mid-workflow (a crash, a stop, a killed worker) | `epic resume` |
| `uncertain` | a claim, a state or a run lock that cannot be read or does not agree | repair the files by hand, or `epic archive` the issue, then `epic resume`. Not for a state a newer or an older AutoForge wrote: the row says so, offers neither, and for an older one `epic archive` refuses ([Upgrading to protocol 23](#upgrading-to-protocol-23)) |
| `settled` | `DONE`, `FAILED`, a hand-off or a pause; the scheduler launches nothing more for it | nothing if the issue is closed; otherwise `epic archive` for a fresh run |
| `held` | `standalone-state` (the standalone run's issue), `other-epic` (bound under another EPIC) or `spawn-failed` (its worker could not be started; held for the rest of that invocation) | finish the standalone run; use that EPIC's scheduler; the next `epic run`/`epic resume` tries again |
| `unsupported` | in another repository, or a parent of sub-issues itself | nothing: the scheduler never admits it |
| `closed` | closed on GitHub (and no settled state) | nothing |

It also shows the last scheduler invocation (started, ended and why),
admission (open, closed or degraded, and why), `max_parallel`, the last
recorded snapshot, a pending stop request, and namespaces of the EPIC the
snapshot no longer lists. An invocation recorded as not ended while no
worker runs says so: "not ended: if no `autoforge epic` process is running,
it ended without finalizing (crash or kill); run `epic resume`". Exit 0,
or 1 when the snapshot or `scheduler.json` cannot be read, `scheduler.json`
was written for another repository id than GitHub gives the EPIC's
repository (global uncertainty: `origin` re-pointed, or the name taken by
another repository; a rename keeps the id), a namespace (a child's, or one
the snapshot no longer lists) is `uncertain` (its binding, claim or state
cannot be read or classified, or its run lock cannot be probed) or bound
under another repository, or an entry of the scheduler's `issues/`
directory is not a namespace (a stray file, a link, a name that is no
issue number: never read as one, so move it out by hand). Each of these is
one of the listed problems.

`epic status --json` prints one document, schema `autoforge.epic-status/1`,
redacted. Its keys are fixed; a field without a value is `null`:

```text
schema            "autoforge.epic-status/1"
repository        "owner/repo"
epic              {number, url, issue_id}
scheduler         {state: absent | readable | unreadable, problem,
                   invocation {invocation_id, started_at, ended_at, end_reason, ended, hint},
                   admission {status, reason}, max_parallel,
                   last_snapshot {digest, observed_at, counts}}
stop_request      {present, mode: drain | now, invocation_id, requested_at, applies, problem}
snapshot          {taken, digest, observed_at, problem}
problems          [text]
children          [row], in admission order
other_namespaces  [row], namespaces of the EPIC the snapshot does not list
rejected          [{name, reason}], entries under issues/ that are not namespaces
                  (each is also one of problems)
row               {number, category, hold_reason, detail, verdict, blockers, phase,
                   settlement, classification, pr_url, state_dir, live, orphaned,
                   claim {claim_id, generation, kind, invocation_id, created_at,
                          worker {pid, process_start_time, spawned_at, log}},
                   next: [command]}
```

`category` takes the values of the table above (`null` only for a
namespace outside the snapshot that holds nothing) and `hold_reason` is set
for `held` only; `next` holds the commands in the order to run them. A new key or value is a
new schema version.

### `epic stop`

`epic stop` takes no lock: it publishes a stop request for the invocation
`scheduler.json` names and says what happened. The default is a drain:
admission closes at the scheduler's next tick and each worker returns at
its next step boundary. `--now` behaves like Ctrl-C in the scheduler's
terminal: the workers are interrupted and the scheduler waits
`scheduler.stop_grace_seconds` for them. A drain cannot be escalated by
another `epic stop`: press Ctrl-C in the scheduler's terminal. The outcomes
are distinct:

- delivered to the running scheduler (exit 0);
- delivered, but the invocation `scheduler.json` names has ended (exit 0):
  it lists the workers that still hold their run lock, which drain at their
  next step boundary (`--now` cannot signal them; nothing is ever signalled
  by a recorded PID), and the next scheduler removes the stale request;
- a request is already there, a drain blocking a `--now` among them, or the
  scheduler changed under the write (exit 1);
- no `scheduler.json` for the EPIC, or one of another repository: nothing
  to stop (exit 2, nothing created).

Every outcome that writes or finds a request lists the workers of the EPIC
that hold their run lock. A scheduler that crashed or was killed with
SIGKILL never records its end, so `epic stop` cannot tell its invocation
from a running one without trusting a PID: for an invocation that is not
ended, the listed workers come with the caveat that, if no `autoforge epic`
process of the EPIC is running, they survived it, a request reaches each
only at its next step boundary, and `--now` cannot signal them.

`scheduler.json` and each binding record the repository's numeric id and
its `owner/name` at the time; the name is for display only. A renamed
repository keeps its id under a new name, and a transferred or deleted
one leaves its name free for another repository, so `epic stop` and
`epic archive` read the repository's id from GitHub every time, whatever
name the file records: the same id is the same repository, and the command
goes on; another id, or no answer, refuses (exit 2, nothing written).

### `epic archive`

`epic archive <EPIC_URL> <ISSUE>` releases one issue for a fresh run: a
`settled` issue that is still open, or an `uncertain` one. It is never
done automatically. It refuses a namespace whose state an older AutoForge
wrote, whatever else of the namespace is damaged, and closes no claim and
moves nothing of it: this controller cannot read what that run has in
flight ([Upgrading to protocol 23](#upgrading-to-protocol-23)). Under the repository lock and the issue's run lock
(refused while either is held), it closes the issue's open claim as
archived (an unusable claim file is moved aside), then moves
`state/state.json` aside as `state.json.archived-<timestamp>`, in that
order. It keeps the run logs, the worker logs, the worktree, the binding
and the claim history, and says so; the run's loop-bound evidence (review
rounds, fix attempts, the replan count) and its validation records then
live only in the archived state: the next admission starts the issue fresh.
An open PR of the issue is kept, and stays the archived run's: archiving
moves a local file, while the PR's owner is recorded on GitHub, in its
implementation marker (#414). The fresh state's entry therefore blocks on
the PR; to continue it, [take it over](#taking-over-a-pr-another-run-owns)
with `unblock --take-over` in the namespace's state directory, then
`epic resume`. Re-running `epic archive` completes an interrupted archive;
on an issue with nothing left it says "nothing left to archive". It reads
nothing from GitHub but the repository's id, which the binding's must be
(see `epic stop` above), and does not touch `scheduler.json`.

### `epic recheck`

`epic recheck <EPIC_URL> <ISSUE>` is for an issue a worker settled at
`READY_FOR_MERGE` whose PR moved afterwards: a push, a rebase and force
push, a retarget, or a base rewritten under its name (#447). The scheduler
launches nothing more for a settled issue and its workers never read a held
run's PR, so neither `epic resume` nor a worker notices the move; a
standalone `resume` refuses the namespace's state directory. `epic recheck`
is the namespace's counterpart of what a standalone `resume` does at
`READY_FOR_MERGE`:

- It takes the repository lock and the issue's run lock, so it is refused
  (exit 2) while a scheduler, a surviving worker or a standalone command
  runs. The namespace must be bound under that EPIC, in this repository by
  its numeric id (as for `epic archive`), hold no open claim (run
  `epic resume` first, which closes a settled one) and hold a run settled at
  `READY_FOR_MERGE`; anything else is refused before GitHub is read.
- With the merge gate closed, as a worker's always is, it reads the PR from
  GitHub: its HEAD and base, then the merge base when those are the reviewed
  ones; never its checks or the review comment. A PR still at the reviewed
  revision, or one GitHub reports closed or merged, changes nothing (exit 0;
  the output says which). One that moved goes back to `REVIEW` of
  the new revision in the same run, the review marked stale and its findings
  carried, nothing merged (exit 0, and the command prints the `epic resume`
  to run). That step is held to the run's bounds like any other: when the
  run's step budget (`workflow.max_total_steps`) is already spent, it
  enters `BLOCKED` instead and the command exits 1, printing the run's
  reason and its `stop:` line as `step` and `resume` do, with the
  scheduler's routes (`epic status` names the `unblock` to run, then
  `epic resume`). A read that fails, or an answer that does not establish
  the PR's revision, exits 1 with the state unchanged.
- No agent runs and nothing is written to GitHub, to the claim or to
  `scheduler.json`. The run keeps its id, review rounds, loop bounds,
  validation records and claim history; unlike `epic archive`, nothing is
  discarded.

The issue is then `resumable`: the next `epic resume` (or `epic run`)
admits it and its worker reviews the new head as the next round, which
certifies that head alone and settles at `READY_FOR_MERGE` again when it
is clean. A worker checks the run's recorded configuration before that
review, as for any resume (`epic resume --accept-config-change` accepts a
change).

### Recovery and exit codes

Ctrl-C, a killed scheduler, a killed worker and a reboot all end the same
way: run `epic status`, then `epic resume`. Each crash window between the
scheduler's writes (ADR 0008 D14.5) is recovered by it, and no issue gets a
second worker or a second PR: a PR an interrupted run opened is recovered
by that run's own state
([State and recovery](agent-guides/state-and-recovery.md#per-issue-scheduler-namespaces)).
`epic resume` never signals a process: a worker that survived its
scheduler keeps the repository lock until it exits, so wait for it (or
`epic stop` it) first.

| Exit | `epic run` / `epic resume` |
|---|---|
| 0 | nothing more is admissible and no claim is left open, or a drain finished |
| 1 | global uncertainty: admission degraded (the snapshot, `scheduler.json`, a namespace, or a standalone state of a protocol this controller does not read could not be trusted; [A run a newer controller wrote](#a-run-a-newer-controller-wrote)); see `epic status` |
| 2 | refused before anything ran: the repository lock is held (a scheduler, a standalone command or a surviving worker), open claims (`epic run`), `--state-dir`, an EPIC of another repository than the checkout's `origin` |
| 3 | it ended with claims of the EPIC still open (each is listed with its next command): `epic status`, then `epic resume` or `epic archive` |
| 130 | interrupted: Ctrl-C, a signal, or `epic stop --now` |

The codes are diagnostics for a human or a wrapper script, not a protocol
an automation should branch on: `epic status --json` is the machine-readable
answer.

## Watching an agent run

While an agent runs, `run`, `step` and `resume` print live progress lines
to **stderr**, and each step's outcome to stdout as soon as that step
finishes, not after the whole loop. A progress line is prefixed with the
time since the launch, the phase and the issue:

```text
[00:00:00 ANALYZE_EXECUTE #160] launching analyze_execute (claude, model fable, effort high), idle timeout 900s, max runtime unset, loop detection kill, attempt 1, worktree /repo/.git/autoforge/worktrees/160, log .autoforge/logs/<run-id>/001-analyze_execute-1
[00:00:04 ANALYZE_EXECUTE #160] agent started (claude-fable-5-1)
[00:00:31 ANALYZE_EXECUTE #160] thinking… ~12k tokens
[00:01:02 ANALYZE_EXECUTE #160] Read src/autoforge/engine.py
[00:01:09 ANALYZE_EXECUTE #160] Grep def _invoke_phase
[00:03:40 ANALYZE_EXECUTE #160] Edit src/autoforge/engine.py
[00:04:12 ANALYZE_EXECUTE #160] Bash Run the test suite
[00:06:12 ANALYZE_EXECUTE #160] still running, last activity 14s ago, 312 events
[00:09:55 ANALYZE_EXECUTE #160] agent exited 0, 841 progress events
[run-…] ANALYZE_EXECUTE -> REVIEW: pushed 3f2a9c1d0b7e to autoforge/160 and opened PR https://github.com/…/pull/161; ANALYZE_EXECUTE -> REVIEW
```

- **Before the launch**, one line names the profile, provider, model and
  effort, both agent limits (the idle timeout and the maximum runtime, see
  [Agent limits](#agent-limits)), the loop detection mode
  ([Loop detection](#loop-detection)), the attempt, the working directory
  and the step's log directory.
- **While it runs**: one line per tool the agent starts, with one
  allow-listed input (the file of a read, edit or write, the pattern of a
  search, the *description* of a shell command, never the command itself,
  a tool's result, thinking or the agent's text); thinking and writing are
  shown at most once every 30 s; a failed tool says so; when nothing has
  been printed for two minutes a heartbeat says how long ago the agent last
  did anything; and a `possible loop: …` line warns that the agent may be
  repeating itself.
- **After it returns**, one line says how it ended (exit status, the limit
  that killed it, or provider failure).

What a provider can report differs. Claude Code (with the default
`output_format: stream-json`) and Pi report each tool and their thinking;
OpenCode reports only that it is active, so its run shows the pre-launch
line, heartbeats that say when it last wrote output, and the end line. A
Claude profile with `output_format: text` reports nothing while it runs
([Configuration: Claude profiles](configuration.md#claude-profiles)).

Every line is stripped of escape and control characters, redacted and
bounded before it is printed. The same lines are appended to `progress.log`
in the step's log directory, created before the launch, so
`tail -f .autoforge/logs/<run-id>/<step>/progress.log` follows a step from
another terminal and the record survives a killed run. Progress never goes
to stdout and is never part of `status --json`; redirecting stderr
(`2>/dev/null`) hides it without affecting the run. A dry run launches no
agent and prints no progress.

## Agent limits

An agent is killed when it has made no progress, meaning it wrote nothing
to stdout or stderr, for its profile's idle timeout (default 900 s). Every
tool call Claude or Pi reports, and every line OpenCode prints, resets that
timer, so a long task is not killed for being long. Configure it per
profile; see [Configuration: Agent limits](configuration.md#agent-limits).

- **`max_runtime_seconds` is the only wall-clock bound on an active
  agent.** It is unset by default. Without it, an agent that keeps
  producing output while going in circles is killed by loop detection
  ([Loop detection](#loop-detection)), and one that keeps doing new things
  runs until the executor's one-week backstop. Set `max_runtime_seconds`
  on a profile when an unattended run must end by a known time, and always
  where loop detection only warns or is off: with `warn` or `off`, and by
  default on a Pi profile and in `UPDATE_EPIC`.
- **A silent tool call counts as no progress.** A test suite that runs for
  twenty minutes inside one shell command and prints nothing until it ends
  looks exactly like a hang. If your project has one, raise
  `idle_timeout_seconds` on the profiles that run it.
- **A Claude profile with `output_format: text`** writes nothing until it
  exits, so it has no idle timeout and must set `max_runtime_seconds`.
- **Only the agent's own output counts.** Nothing the controller does
  resets the timer, and neither will a wait for a human answer once agents
  can ask one (#126).
- **A reply in hand is not lost to a limit.** A stream-json Claude run whose
  reply holds a `CONTROL_RESULT` block, with no turn or tool call left open,
  has decided the step. A CLI still running 10 s later is stopped with
  everything it started (`execution.json`: `ended_by: reply`, exit code -1,
  no error, and the end line says `agent replied and was stopped while still
  running`), and a limit that falls due in those 10 s does not discard the
  reply. Work the agent left pending is not waited for, and a later turn can
  revise the reply only if it opens within them. Lines already received are
  read first, so a later turn or failure among them overtakes the reply, a reply
  among them is kept even if a limit falls due before it has been read, and a
  run that lost lines to the queue's bound before the stop fails as any such
  run does (`stdout lines arrived faster than they were read`).

When a limit fires, the error names it, the agent's last output and the
configuration key that set it, for example `agent 'analyze_execute' made no
progress for 900s (last activity 08:31:02 UTC) and was killed. The limit is
set by execution.default_idle_timeout_seconds`, or `... reached its 7200s
maximum runtime and was killed. The limit is set by
profiles.analyze_execute.max_runtime_seconds`. The state is unchanged,
nothing is retried automatically, the error says where to look and how to
resume ([Troubleshooting](troubleshooting.md#state-unchanged-an-agent-launch-failed)), and the step's
`execution.json` records `timeout_limit` (`idle` or `max_runtime`), both
configured values and `last_activity_at`: when the executor last saw
output on the agent's stdout or stderr before it decided to end the run.
What the CLI writes after that (Claude flushes a few records on SIGTERM,
Pi answers its `abort`) is drained from its pipes but not counted, and
only part of it is kept:

- `stderr.log` keeps the agent CLI's stderr, the shutdown's included.
- `stdout.log` keeps an OpenCode or text-mode Claude run's stdout, the
  shutdown's included.
- A stream-json Claude run and a Pi run write records on stdout, which
  their adapter reduces into `provider_summary` in `execution.json`. No
  record is logged: `stdout.log` holds only reply text, the last `result`
  text a Claude run received (an earlier turn's, or none, when it was
  killed inside a later one) or a Pi run's final reply, which a killed Pi
  run never has. The Claude adapter stops reading the stream once the run
  is to end (a limit, a loop stop, a stop after a reply), so the records
  written while the CLI is killed are not reduced either, and its summary
  is the stream as it stood at that moment. Pi's answer to the abort is read
  only to see the abort settle.

Both logs are bounded; `stdout_truncated` and `stderr_truncated` say when
one was cut. A record written before #343 counted the shutdown, so its
`last_activity_at` is a second or two before `finished_at`, and the
silence really began one idle timeout earlier.

### Reading an idle timeout

An idle timeout says that nothing reached the controller for that long,
not why, and the records do not always say what the agent did last. Find
where the silence was before raising a limit:

- **When the silence began.** `finished_at` minus `last_activity_at` in
  `execution.json` is how long the agent wrote nothing on either stream.
  In the step's `progress.log`, a heartbeat (`still running, last activity
  14m02s ago, 812 events`) is printed once no line has been printed for
  two minutes, and every two minutes after that. Its prefix is the time
  since the launch, so the prefix minus the age is when the last progress
  event came, and the event count stops growing once the agent is silent.
  `started_at`, the spawn, comes a little after the prefix's zero, so it
  puts that roughly on the clock of `last_activity_at`. An event is what
  the adapter reports, not every chunk of output, so the two can differ:
  Claude's stderr, and the notices it writes between turns, move
  `last_activity_at` but are no event.
- **What came last.** The last line printed before the heartbeats is the
  last event that was printed, not necessarily the last event. A finished
  tool and bare activity (a notice, a hook, every chunk of OpenCode's
  output) print nothing, and thinking and writing print one line per 30 s
  at most. When the heartbeat puts the last event well after that line,
  unprinted events came in between: a `Bash Run the suite` line can name a
  command that ended long before the silence, and nothing records what
  followed it. Only when the two agree, within those 30 s, is that line
  the last event. `progress.log` keeps its first MiB of lines; a run that
  printed more ends with a line counting the ones left out, and the lines
  around the silence are among those.
- **Where the stream stood.** `provider_summary` says what the adapter had
  counted when the run ended: a Claude run's `turns`, `results` and
  `open_tool_calls` (recorded from #343 on, and read with the caveats
  below), a Pi run's `tool_executions` and `loop_actions`. OpenCode reports
  no tool calls. Nothing records a tool's input beyond the one detail a
  progress line shows, or its output, so where these leave it open, what
  the agent did last is unknown.

These are the causes #343 found in the nine idle kills recorded on one
operator's machine between 2026-10-12 and 2026-10-26, and what helps with
each:

- **Claude waiting between turns** (`results` equal to `turns`,
  `open_tool_calls` 0; five of the nine). The agent ended its turn while
  something it had started was still pending (a background `Bash` task, a
  `Monitor`, a `ScheduleWakeup`), and the CLI stays alive and silent until
  that fires and the next turn begins. A background task's output goes to
  the task's own file, never into the stream, so it cannot reset the timer.
  In three of the five the agent's reply said it would report once the
  test suite it had started in the background finished, and the suite ran
  past the limit: past 900 s once, past 1800 s twice. This repository's
  serial suite took about 24 minutes on a busy 4-CPU workstation
  ([Development](development.md)). Raise `idle_timeout_seconds` on the
  profiles that run the suite (`analyze_execute`, `fix`) above the longest
  it takes on your machine, or make it finish sooner
  (`make test-parallel`). In the other two the reply was already final,
  with its `CONTROL_RESULT` block, and whatever was still pending kept the
  CLI alive anyway. Since #439 such a run is no idle kill: the CLI is stopped
  10 s after the reply and the step goes on with it
  ([Agent limits](#agent-limits)). So an idle kill between turns now means a
  reply with no readable block. Since #440 the prompt tells a Claude agent to
  stop what it started before that reply, so `ended_by: reply` usually means
  it left something pending anyway.
- **Claude inside a tool call** (`results` below `turns`,
  `open_tool_calls` above 0, unless a caveat after this list applies).
  The stream carries nothing while a tool runs. None of the nine was this:
  Claude's `Bash` tool ended every foreground command within about ten
  minutes, below the default limit. A tool that stays silent longer needs
  the profile's limit raised above it.
- **Pi inside `bash`** (one of the nine; `tool_executions` is one more than
  `loop_actions`). Pi 1.3.0 forwards a command's output while it runs, so a
  silent `bash` call is a command that printed nothing: a test run whose
  output goes to a file or through `tail`, or a command that hangs. The
  command is not recorded. Raise the profile's limit above how long that
  command stays silent, or have it print as it goes: `pytest -q` flushes a
  dot as each test ends, so only a single test longer than the limit is
  silent.
- **OpenCode after a dropped connection** (three of the nine). OpenCode
  printed `Transport: The socket connection was closed unexpectedly` on
  stderr and never exited. That is the hang the idle timeout exists for:
  `resume` relaunches it, and a higher limit only keeps it hanging longer.

The Claude counts are what the stream showed, not what the CLI was doing.
`results` equal to `turns` is every turn the stream opened having ended,
but anything else has more than one reading:

- **A background agent.** A turn that ends while an `Agent` call run in
  the background is still working gets its `result` only once no
  background agent is left, and the next turn opens all the same
  (verified on claude 2.1.293). So `results` below `turns` can be turns
  that are over and wait for their results, and the background agent's
  own tool calls count in `open_tool_calls` like the main conversation's:
  a conversation between turns whose background agent runs the test suite
  shows the counts of a foreground tool call. An `Agent` line in
  `progress.log` is the sign to look for; the summary does not tell the
  two apart.
- **No tool running.** `results` below `turns` with `open_tool_calls` 0
  and no background agent is a turn still open with no call in flight:
  after a tool's result, before the model's next record.
- **A skipped record.** A record past the per-line bound, such as a
  `tool_result` quoting a large file, is skipped and counted in
  `oversize_records`. Its call then stays open, so with `oversize_records`
  above 0 `open_tool_calls` can count calls that have ended, and a skipped
  `tool_use` is a call never counted.
- **The bound.** At most 1024 calls are tracked open at once, and a call
  without an id is not tracked; past the bound `open_tool_calls` stops
  growing. `untracked_tool_calls` counts the calls never tracked (no id, the
  id of a call still open, past the bound, or in an `assistant` record whose
  content could not be read): above 0, a reply before a failing exit is not
  taken as the step's result (#479).

`execution.command_timeout_seconds` (default 1800) is not an agent limit:
it bounds only the commands the controller runs itself
(`validation.commands` and the pre-merge commands), and
how long a GitHub CI run took says nothing about either. Whatever the
cause, a higher idle timeout also lets a hung agent hang that much longer,
so raise it only on the profiles that need it, and set
`max_runtime_seconds` when the run must still end by a known time. Do not
make the agent print just to keep the timer alive. A Claude tool's output
reaches the stream only once the tool ends, and a background task's never
does, so it changes nothing there; where it does reach the controller as
it is written (OpenCode's text, Pi's `bash` updates) it hides a hang from
the idle timeout. In OpenCode's output, loop detection's
repeated-lines signal catches a repeated line or a counter, but on Pi only
`max_runtime_seconds` would end it.

## Loop detection

An agent can keep producing output while it repeats itself: the same
command, the same file read, the same answer, round and round. Its output
resets the idle timer, so the idle timeout never fires. The controller
watches what the agent does and reports a loop when the same actions, with
the same inputs and the same results, keep coming back with nothing new in
between ([Configuration: Loop detection](configuration.md#loop-detection)).

From half a threshold the progress output warns, and at the threshold the
agent is killed:

```text
[00:06:40 FIX #160] possible loop: 2-step cycle (Bash, Read) repeated 4×
[00:09:14 FIX #160] agent killed: the same 2-step action cycle (Bash, Read) repeated 8 times over 9m14s with no new action, 1834 progress events
```

The warning repeats at most every two minutes while the loop goes on, and
the step's `execution.json` records it (`loop`, `loop_warnings`).

- **In `kill` mode (the default, except on a Pi profile and in
  `UPDATE_EPIC`)** the agent is killed at the threshold,
  exactly as on a timeout: its whole process group is ended, the state is
  unchanged and nothing is retried automatically. The error names the
  pattern, followed by where to look and how to resume
  ([Troubleshooting](troubleshooting.md#an-agent-was-killed-idle-timeout-maximum-runtime-loop)):

  ```text
  agent 'fix' was killed: the same 2-step action cycle (Bash, Read) repeated 8 times over 9m14s with no new action
  State unchanged.
  ...
  ```

  The step's `execution.json` says `ended_by: loop` and `timeout_limit:
  loop`, with a `loop` entry naming the signal (`action_cycle`,
  `no_novelty`, `repeated_lines` or `retry_storm`), the cycle's period, its
  repeat count, the tool names and when the loop started and was cut,
  measured from the launch. It records no tool input, tool result or
  output line.
- **In `warn` mode** the agent runs on past the threshold, and the
  progress output says `loop detected, not killed (mode warn): …` instead.
  Watch for these lines, and stop the run (`Ctrl-C`) if the agent is
  stuck. A config that does not set `mode` runs a Pi profile and
  `UPDATE_EPIC` this way, because no real run has measured either yet;
  `mode: kill` kills there too. The launch line names the mode in force.

**After a loop kill**, look at the agent worktree and the PR the way you
would after a timeout: the agent may have pushed part of its work. Then
`resume` relaunches the same phase in the same worktree. A loop that comes
back on every attempt usually means the task, or a flaky command it keeps
re-running, needs a person: fix that before resuming. Raising the
thresholds is the last resort.

In every mode, `off` included, `provider_summary` in `execution.json`
records the `loop_*` calibration fields: how close the invocation came to
each threshold. The defaults were checked against those fields from real
runs (#199,
[Configuration: How the defaults were set](configuration.md#how-the-defaults-were-set)).

## Dry run

A dry run invokes no agent, runs no verification or validation command, writes nothing to
GitHub, git or the state directory (no state, no log), takes no lock and
creates no agent worktree. It prints the plan (phase, provider,
model/effort, agent limits, loop detection, round, template, variables,
command, expected transition),
redacted. What it reads depends on the command:

- `run --dry-run` previews a new run. It reads the checkout's `origin`
  (one read-only `git remote get-url`) and the repository it names, then
  the issue, the EPIC it would record and the issue again through `gh`:
  the same reads `run` makes before its first save ([Which EPIC a run
  records](#which-epic-a-run-records)). It refuses as `run` would, runs no
  other `git` and makes no other `gh` call.
- `step --dry-run` and `resume --dry-run` preview the existing run and make
  no `gh` call.
- `unblock --dry-run` reads GitHub to report the decision it would make
  (with `--approve-action`, `--decline-action` or `--bind-evidence` too).

## Where things live

- **State and logs:** `.autoforge/` in the working directory by default
  (`--state-dir` or `state_dir` in config): `state.json` plus one log
  directory per run with the redacted prompt, output, and parsed result of
  every agent invocation, and `read-context/<run-id>/`, the GitHub data each
  REMOTE launch was handed. Layout:
  [State and recovery: runtime artifacts](agent-guides/state-and-recovery.md#runtime-artifacts).
  The directory must be on a filesystem with hard links: run logs are
  published by `link(2)`, so vfat/exFAT and some FUSE, SMB/CIFS and overlay
  mounts are refused before the first launch (and by `doctor`) with an
  error that says so; point `--state-dir` at another filesystem.
- **Repository lock:** `<repo>/.git/autoforge/controller.lock`, the same
  file for every `--state-dir`, subdirectory and linked worktree of one
  checkout. A second controller exits with `LockError`, whose message adds
  that an AutoForge scheduler or its surviving workers may hold it.
  `<repo>/.git/autoforge/git.lock` is held for a moment around each
  controller write to the shared git data (a fetch, the agent worktree's
  creation, the import of an agent's objects); a controller that waited too
  long for it reports that operation as failed, and `resume` tries again.
- **Scheduler namespaces:** `<repo>/.git/autoforge/scheduler/` belongs to
  the parallel EPIC scheduler (ADR 0008;
  [Running an EPIC in parallel](#running-an-epic-in-parallel)): one directory
  per issue, with its own state. `run`, `step` and `resume` refuse a
  `--state-dir` or `state_dir` that resolves inside it (exit 2, before the
  lock is taken); `status` reads such a state directory and `unblock` acts
  on it. An issue whose namespace
  holds a state, or whose run lock a live worker holds, belongs to the
  scheduler: `run`, `step`, `resume` and `unblock` refuse to act on it
  (exit 2, nothing written) until `autoforge epic archive` releases it, and
  a sequential run never selects it as its next issue. Layout:
  [State and recovery: per-issue scheduler namespaces](agent-guides/state-and-recovery.md#per-issue-scheduler-namespaces).
- **Agent worktrees:** `<repo>/.git/autoforge/worktrees/<issue-number>` (or
  under `execution.worktree_dir`), added detached at the checkout's HEAD the
  first time an agent is launched for the issue and reused by every later
  phase of that issue. AutoForge never deletes it: remove it with
  `git worktree remove` once the issue is done.
- **Sandbox directories** (when the outer sandbox is enforced):
  `<repo>/.git/autoforge/sandbox/<issue-number>/` holds the issue's private
  object directory (`objects/`, where an agent's commits land until the
  controller imports them), the overlay's work directory and the cache its
  `ANALYZE_EXECUTE`, `FIX` and `REPLAN_REEXECUTE` launches share. They are
  created at the issue's first enforced launch and never deleted: remove
  them with the worktree
  ([State and recovery: runtime artifacts](agent-guides/state-and-recovery.md#runtime-artifacts)).
  `doctor` lists them with their sizes.

### How agents are separated from your checkout

Every REMOTE agent runs in that per-issue worktree, so its working directory
contains neither `.autoforge/`, the lock, nor the operator's uncommitted
work, and a `git clean -fdx` there cannot reach controller state. It starts
from an allow-listed environment: `execution.env_allowlist` (a documented
default of PATH, HOME, locale, temporary directory, XDG directories, git
author settings and the proxy and CA variables) plus `env_allowlist_extra`
and `agent_env_allowlist_extra`,
plus the names the provider adapter declares for its own CLI (`ANTHROPIC_*`
and `CLAUDE_*` for Claude Code; `OPENCODE_*`, `OPENAI_*`, `ANTHROPIC_*`,
`GEMINI_*`, `GOOGLE_*` for OpenCode); nothing else in the operator's
environment is inherited, and the names (never the values) are recorded in
the invocation's `request.json`, with the names the controller sets
(`env_set`). `validation.commands` and `merge.verification_commands` start
from the same first two lists plus `command_env_allowlist_extra`, and get
neither `agent_env_allowlist_extra` nor a provider's names, so a key you
forward to an agent stays out of those commands, though not out of what the
agent runs itself. A name listed for one class that something else would pass to
the other refuses the config, a provider's own names included
(`OPENAI_TEST_DATABASE_URL` for commands alone, with OpenCode routed)
([Configuration: agent environment](configuration.md#agent-environment)).
Before and after each invocation, including before every
relaunch within a step, the controller reads HEAD and the checked-out branch
of its own checkout; a change enters `BLOCKED` with the drift in the reason,
nothing is rolled back, and `unblock` reconciles the agent's GitHub work. Under
the default `sandbox.mode: disabled` this is process and filesystem-level
separation, not a sandbox: the agent still runs as the operator with network
access. `sandbox.mode: required` adds ADR 0005's outer sandbox to every
launch: the agent sees the system runtime, a private home and `/tmp`, its
worktree, the repository's git metadata read-only, its read context and
what its provider declares; your checkout, the state directory, the lock,
other worktrees and the rest of your home are absent. It still runs as your
UID on the host network, and a host that cannot enforce is refused before
the step rather than running it without the sandbox
([Outer sandbox](#outer-sandbox)).

The agent holds no GitHub or git credential (#165). The controller pushes,
opens the PR, posts the review comment, creates follow-up issues and
updates the EPIC itself; the agent writes the text and commits locally. No
variable `gh` or git reads a credential from can be allow-listed (a token
you forward under a name of your own, `MY_GITHUB_PAT` say, is only warned
about, at config load and in `doctor`, and reaches every launch its key
reaches: do not list one), and each launch
gets an empty `gh` configuration, a placeholder `GH_TOKEN`, a git
configuration holding only your author identity, and git settings no
repository configuration can override that disable credential helpers,
askpass and the SSH agent and keys
([Configuration: agent environment](configuration.md#agent-environment)).
What the agent needs from GitHub (the issue, the PR and its checks, the
review comment it acts on, the EPIC) the controller reads first and writes,
redacted and bounded, into `<state dir>/read-context/<run-id>/`; the prompt
names that directory. Before every launch the controller refuses to start
when a setting would still hand over a credential (a credential helper in
the repository's git configuration, a token in a remote URL, a GitHub entry
in `~/.netrc`, an `export GH_TOKEN=...` in `~/.bash_profile` or
`~/.profile`, an organization connected to OpenCode), naming the setting,
never its value; the run is left untouched, so remove the setting and run
the same command again.
`autoforge doctor` runs the same check. What this does not stop (a
deliberate read of `~/.config/gh/hosts.yml` by absolute path, for one) is
in [GitHub safety](agent-guides/github-safety.md#threat-model); ADR 0005's
outer sandbox (`sandbox.mode: required`, or its alias `preferred`) closes
it for every enforced launch
([GitHub safety: outer sandbox threat model](agent-guides/github-safety.md#outer-sandbox-threat-model-adr-0005)).

### Outer sandbox

`sandbox.mode` (ADR 0005, #168, #169) chooses between two postures, and
every surface names the one in force:

| `sandbox.mode` | the host can enforce | the host cannot enforce |
|---|---|---|
| `disabled` (default) | logical isolation only | logical isolation only |
| `required` | every launch enforced | refused before the step: nothing saved, charged or launched |
| `preferred` (an alias of `required`) | every launch enforced | refused, exactly as `required` |

*Logical isolation* is what every mode has: the per-issue worktree, the
environment allow-list and the controller's own `gh`, git and shell
configuration. The *outer sandbox* is the OS-enforced boundary on top. A
launch is *enforced* only when it ran inside it.

- **Before a run:** `autoforge doctor` shows the capability probe's
  result, one real minimal sandboxed launch that names the first thing the
  host lacks (`bwrap`, an unprivileged user, PID or IPC namespace, a new
  procfs, the sandbox's bind mounts, an overlay mount, Landlock ABI 6), and
  what the mode does with it: `disabled` is a WARN ("logical isolation only", a
  risk); `required` or `preferred` on a host that cannot enforce is a FAIL.
  It also shows the policy each launch class gets; for each provider its
  declaration (paths and credential classes, never a value) and, when the
  sandbox is enabled and the host can enforce, its `--version` run inside
  with the environment its launches get (the provider's own configuration
  isolation, and path-valued variables spelled where they lead inside);
  a keyring login, or a `dir-rw` login inside the provider's own
  configuration root, with the supported alternatives (a login file, a
  dedicated credential directory, an API key variable); a declaration that
  reaches what no launch may see (the run's state directory, the lock,
  another worktree), refused as each of its launches would be; hard-linked files
  in the trees an agent writes (each still aliases an inode outside: remove
  the REMOTE worktree or sandbox directory, or break the link); the sandbox
  directories and their sizes; the TCP listeners on loopback and wildcard
  addresses, which every launch can reach (an X11 port, 6000–6063, is a
  WARN); and `sandbox.read_only_paths` a run would refuse.
- **The dry run** shows the mode and its outcome and the compiled policy by
  launch class. It runs no probe, so it reads the same on every host.
- **`status`** shows the mode and what it means, without probing.
- **At a step:** under `required` or `preferred`, a step that may launch
  first runs the probe (once per controller process). A host that cannot
  enforce is a configuration error, exit 2, before the step saves, charges
  or launches anything; the state is byte-identical.
- **Across commands (#280):** a run is pinned to the mode it was created
  under, and `status` shows the pin. `step`, `resume` and `unblock` refuse
  a weaker mode before any phase executes, a command run without the run's
  `--config` (the built-in `disabled`) included, unless repeated with
  `--accept-config-change`, which writes the change to the run log first
  and pins the weaker mode. A stronger mode is pinned without asking
  ([Configuration: outer sandbox](configuration.md#outer-sandbox)).
- **Where the configuration lives (#280):** under `required` or
  `preferred`, every command, `doctor` and a scheduler's worker refuse a
  `--config` file inside the checkout, any worktree of the repository or a
  directory a provider is given read-write (a dedicated
  `CLAUDE_CONFIG_DIR`, `PI_CODING_AGENT_DIR` or OpenCode database
  directory), or reached through a link into one, passing through one
  before a `..`, or with a second hard link, since an enforced launch could
  rewrite it. Keep it in, for example, `~/.config/autoforge/`, and run a
  run's commands from the same environment: a provider directory given
  only under another one is not known.

AutoForge never commits to the default branch, never deletes a worktree it
created, and never creates or cleans up local branches or any other
worktree: leaving old local work untouched is safer than trying to infer
ownership or discard uncommitted user changes.

## Troubleshooting and recovery

What to do when a run stops, fails or refuses, indexed by what you see, is
in [Troubleshooting and recovery](troubleshooting.md): `BLOCKED`, `FAILED`
and "State unchanged", agent failures and kills, provider errors, an
interrupted process, `resume` versus `unblock`, stopping a run safely, lock
contention, what a change on GitHub does to a run, the exit codes, and the
recovery scenarios with the tests that hold them. The sections below are
the reference it links to for five mechanisms.

### The recovery package and `status --live`

`status` ends with a `Recovery` block, and `status --json` carries the same
as `recovery` (#374). It is built from the state file, the stop's
classification ([ADR 0011](adr/0011-typed-stop-classification-and-recovery-baseline.md))
and the configuration the command loaded, and says, for the stop the run is
in:

- **diagnosis** (a `BLOCKED` or `FAILED` run): the stop's reason code, which
  the controller sink that entered the stop saved with it (`stop_code`),
  what that code means and what it asks of you, for example
  `github-checks-refused`: GitHub refused this credential the PR's check
  runs, so run AutoForge with a credential that may read them; or
  `review-round-cap`: raise `workflow.max_review_rounds` first, since
  `unblock` refuses while the cap holds. `Reason:` stays text for a human
  and is never read for a code; a stop no code was saved with has the
  diagnosis `unknown`. A code named both before a plan is
  saved and by a saved plan's completion (`default-branch`,
  `fix-plan-refused`) is told apart by the saved plan, never by the reason:
  with one, the diagnosis says what of the plan is already on GitHub and
  what to repair, after which `unblock` and `resume` complete the plan
  without launching an agent (before the repair the phase stops again); only
  a stop with no plan saved is told that nothing was sent and that `unblock`
  starts afresh. A saved FIX plan that defers a finding to the run's own
  issue cannot complete, and its steps lead to a new run;
- **proven:** what the controller recorded: the phase, the issue, the PR and
  the HEAD it last verified, the review round, a FIX candidate and its push,
  the effects already observed, and the bounds in force;
- **unknown:** what nothing typed says: a stop saved with no code, the view
  outside a git repository, and whether the agent worktree holds a FIX
  candidate when FIX stopped before it saved its plan (the fixer's commit is
  then in the worktree and in no record);
- **pending:** each record of the saved plan not yet observed: its kind,
  action id, who performs it, its exact target, stage, authorization, what
  it still requires, and a reference to its payload (`status --action <id>`,
  its length and SHA-256). An approval already recorded, yours or the
  policy's, is reported as satisfied, never asked for again; an acceptance
  comment also needs the run's issue open in the run's repository;
- **forbidden:** what would be refused or would lose work: `resume` on a
  `BLOCKED` run, `unblock` on any other, approving an operator action, an
  approval naming another id, an approval while its setting
  (`safety.acceptance_actions` or `safety.pr_body_updates`) is `off`, an
  approval or a decline of an acceptance comment already authorized, and a
  decline of operator actions while one of them is in conflict (repair it
  first: the plain `unblock` that follows clears the saved conflict) or once
  the round holds 16 declines;
- **do not touch:** the agent worktree that holds an unpushed candidate, or
  may hold one no record names, the saved plan, comments already verified as
  evidence, what the saved plan already wrote and verified (a pushed
  branch, a follow-up issue it created or a marker it appended), which the
  plan never writes again, and each follow-up issue a FIX plan reused at its
  entry, which it requires open with its marker as much as one it wrote. A
  saved FIX plan stopped by `fix-plan-refused` names, for each finding, the
  one issue that must stay open carrying its marker, or that none may yet,
  and advises closing or unmarking only an issue it names for none;
- **next:** the exact commands, with the flags this command was given, in
  order, alternatives marked `or:`, each as `--json` holds it, a path's
  spaces included, except that a character that cannot be printed on one
  line (a path holding a line break, say) is spelled as a `$'\ooo'` part,
  which bash, zsh and ksh read back to the same bytes (dash does not); and
  the section of the [troubleshooting guide](troubleshooting.md) for the
  case. This is the one
  place `status` names a command that leaves or continues the stop (an
  `unblock`, a `resume`, a payload to post or a comment to bind): the
  `Acceptance action`, `Operator actions` and `PR body update` blocks above it
  describe each action and send you here, so no line of the output offers a
  command this stop refuses. `Reason:` is the text saved with the stop, and
  `status` says so under it; where it names a command and the configuration
  has changed since (a key set to `off`, say), follow this block, which reads
  the configuration loaded now. The steps are one sequence that can be
  followed as written: an `unblock` that is applied leaves `BLOCKED` at
  once, so they end at the `resume` that continues the run. Operator actions to bind go in one `unblock`, after
  every other one is posted. A later wait of the same plan (a PR
  description update after operator actions, say) is the next stop's: run
  `status` again when the run stops there. Under `off`, an action that awaits
  approval is done by hand instead (the exact payload posted, or set as the
  description), and setting the key to `approve` is the alternative. An
  authorized acceptance comment that waits because the run's issue is closed
  or left the repository asks for the issue first: an `unblock` before
  re-enters `FIX`, which stops on the same hold, and `status --live` does not
  read the issue, so whether it qualifies now is `unknown`.

Every claim is labelled with its freshness: `snapshot` (the state as saved,
at `snapshot_at`), `configuration` (the configuration loaded by this
command), `live` (read from GitHub by this command, at `observed_at`) or
`unknown`. Without `--live` nothing is re-read for the package, so its
claims are as old as the state file, and two runs of `status` over one
state print the same.

`status --live`, with or without `--json`, adds for a `BLOCKED` run the
decision a plain `unblock --dry-run` would print. It makes the same two
checks in the same order: the recorded configuration and sandbox pin, then
the inspection of GitHub `unblock` decides from, so the two cannot disagree
on one state and one GitHub. It shows the phase `unblock` would re-enter or
why it would stay `BLOCKED`, the PR as GitHub returns it, and any drift: a
PR, HEAD or base that differs from the one the state recorded. It needs
GitHub access, takes no lock (it works while another controller or the
scheduler holds one), writes nothing and launches nothing. A configuration
`unblock` would refuse, or a transient read that fails, is reported as not
decided, and `status` still exits 0. For a run that is not `BLOCKED` it
reads nothing for the package.

The package is advice. Every command it names checks again what it acts on
and may refuse: a "would re-enter" is neither a transition nor a
permission, and `unblock` decides again from its own reads. Nothing that
decides a phase, a write or a permission reads it, and no model is
involved. The `recovery` keys are stable (`schema`
`autoforge.recovery/1`), and every other field of `status --json` is as it
was. A state the loader refuses, a LOCAL one included, gets no package.

### The offline evidence bundle

The recovery package is for you, at the machine the run stopped on: it
prints commands, local paths and prose. The evidence bundle (#662) is the
same stop as a document that can leave that machine: typed facts, no
command, no local path and none of the text the run saved. It is what
[the export](#exporting-a-stop-for-an-investigation) renders, and the only
evidence an advisor would ever be given
([ADR 0012 D8 and D13](adr/0012-recovery-and-escalation-stop-authority-and-advisor-gates.md#d13-strictly-advisory-diagnosis-661-2026-12-26)).
No command prints the bundle itself. It is a function of the package
(`src/autoforge/evidence_bundle.py`), and this section is its contract.

It is built from one load of the state file and the recovery package made
from it. It reads no log, GitHub or clock. Only a run saved as `BLOCKED` or
`FAILED` has one, and any other phase is refused. So is a package made from
another state: the package keeps a digest of every field of the state it was
built from, since two runs can stop with the same code at the same time. A
package whose pending actions are not exactly the ones the state's records
give is refused too. The bundle is evidence, never a permission: nothing that
decides a phase, a write or an approval reads it.

**A fact** has a stable `id`, a `value`, and says where it comes from:

| Key | Values |
|---|---|
| `source` | the state field, the configuration key, or the part of the package or the stop's classification it was read from |
| `view` | `saved` (the run as last saved), `current` (GitHub as `status --live` read it) or `configuration` (the bounds in force) |
| `freshness`, `observed_at` | as in the recovery package: `snapshot` with the time of the save, `live` with the time of the read, `configuration` or `unknown` with none |
| `availability`, `reason` | `available`; `absent`: the source was read and holds nothing; `unknown`: nothing read says; `withheld`: the source holds something that is not in the fact's shape. All but the first carry a reason, such as `no_code_saved`, `not_read`, `no_plan_saved` or `credential_shaped` |

A saved value never stands in for a current one. `pr.head.saved` is the HEAD
the run recorded, `pr.head.current` the one GitHub returned, and
`candidate.sha` the commit an agent made. The last is on GitHub only once
`candidate.push` is `observed`.

| Facts | Where they come from |
|---|---|
| `stop.outcome`, `stop.code`, `stop.family`, `stop.source`, `stop.view`, `stop.routes` | the stop's classification: the saved phase and `stop_code`. An unknown code says whether none was saved, the sink named none, or this controller does not know it. The reason's text is never read for one |
| `stop.meaning` | the controller's fixed text for the code. Withheld where the package's text is made from the saved plan, since that quotes branches and URLs |
| `stop.reason_saved` | whether `block_reason` holds a text; `status` shows it |
| `stop.unblocks`, `stop.state_sha256` | the number of `unblock_history` entries, and the digest of the state file as read. With the run id, the phase and the code they identify the stop |
| `run.id`, `run.protocol`, `run.saved_at`, `run.repository`, `run.epic_url`, `run.issue_url`, `run.phase`, `run.settlement`, `run.stopped_phase`, `run.execution_attempt`, `run.phase_attempts`, `run.steps`, `run.review_rounds` | the state. `run.stopped_phase` is the phase whose saved entry or plan the run still holds. `run.phase_attempts` is the saved attempt counter of the phase, not a number of launches: `READY_FOR_MERGE` and `MERGE` count each re-check of inconclusive GitHub data in it and launch nothing |
| `limit.steps`, `limit.review_rounds` | `workflow.max_total_steps` and `workflow.max_review_rounds` as loaded |
| `sandbox.mode`, `sandbox.pinned_by`, `sandbox.pinned_at` | the run's sandbox pin. It is configuration, and does not say that a launch was enforced |
| `replan.stage` | the replan journal's stage |
| `pr.url.saved`, `pr.branch.saved`, `pr.head.saved`, `pr.base.saved`, `pr.merge_base.saved` | the PR as the run last recorded it |
| `pr.url.current`, `pr.state.current`, `pr.head.current`, `pr.base.current`, `unblock.preview`, `unblock.target_phase` | the live read behind `status --live`. A decision to stay `BLOCKED` is a value; a read that failed or was not made is `unknown` |
| `candidate.sha`, `candidate.ref`, `candidate.push` | the saved plan's push. `unknown` when a producing phase saved no plan, because its commit is then in the agent worktree and in no record |
| `review.result`, `review.pr_url`, `review.head`, `review.base`, `review.merge_base`, `review.comment_url`, `review.open_findings` | the last review the run recorded. Findings are the reviewer's claims, so they are only counted |
| `validation.records`, `validation.last.seq`, `validation.last.commit`, `validation.last.outcome`, `validation.last.enforced`, `validation.attempt_pending`, `validation.presented_to_review` | the controller's own validation records |
| `certificate.round`, `certificate.head`, `certificate.issued_at`, `certificate.standing`, `certificate.mismatches` | the review certificate. `standing` is `stale` when it is not of what the run saved, and `mismatches` names what differs. `matches_saved_state` does not say it is valid: the configuration and GitHub are the merge gate's to compare |
| `journal.records`, `journal.not_observed` | the saved plan. A missing plan is `absent`, never a plan of no records |
| `effect.<n>.kind`, `effect.<n>.stage`, `effect.<n>.outcome`, `effect.<n>.attempts`, `effect.<n>.performer`, `effect.<n>.target`, `effect.<n>.action_id`, `effect.<n>.state`, `effect.<n>.observed_url` | record `<n>` of the plan. `outcome` is `observed`, `conflict` or `unknown`; a write that was planned or sent is `unknown` until it is read back. `state` is the recovery package's word for where an action stands (`awaiting_approval`, `changed_after_verification`), derived from the record and the stop, so its source is `package.pending` |
| `recovery_audit.records`, `recovery_audit.not_observed` | the audit comments the [automatic recovery](troubleshooting.md#automatic-recovery-one-relaunch-per-step) journaled, which are in no phase's plan. `absent` when the journal holds no decision; it drops an earlier step's once its audit is complete |
| `recovery_audit.<seq>.kind`, `recovery_audit.<seq>.stage`, `recovery_audit.<seq>.outcome`, `recovery_audit.<seq>.attempts`, `recovery_audit.<seq>.target`, `recovery_audit.<seq>.observed_url` | the comment of recovery decision `<seq>`, a decision's number and never a position of the plan. `outcome` is as for `effect.<n>`, and `target` is the PR or issue it goes to |
| `forbidden.<key>`, `preserve.<key>` | what the package forbids and says not to touch, by its keys only |

**Limits.** A bundle is at most 131,072 characters; a larger one is refused,
not cut. An identity (a URL, a branch name) longer than 300 characters is
withheld. The fixed text is redacted and then clipped at 1,000 characters.
At most 32 effect records are listed, those not observed first, and at most
32 keys each of `forbidden` and `preserve`. The recovery journal holds at most
16 decisions, and the audit comment of each is listed.

**What is left out.** Only the shapes above get in: a number, a word of a
closed list, a SHA, a canonical GitHub URL, a time, a branch name made of
letters, digits and `. _ / + -`. A value of another shape is withheld whole,
because a repaired or shortened identity names something else. So a branch
whose name git allows and Markdown or a terminal would interpret is
withheld. A value shaped like a credential is withheld too, and every string
is redacted once more after the document is assembled. Redaction knows
common shapes and no more: a repository name that is itself confidential is
in the bundle.

`omissions` lists each source that held something the bundle leaves out, how
many items, and one reason: `free_text` (a reason, a finding, an operator's
words: nothing saved says who wrote each part), `raw_output`, `local_paths`,
`payload` (the text of a write), `commands`, `not_allowlisted` (a saved
field with no fact) or `over_limit`. The package's claims are not listed as
omitted: the facts carry what they state, without the prose.

`excerpts` is where quoted text would go, apart from the facts. It is always
empty: ADR 0012 D13.9 admits a source only once its provenance is
established, and none is.

The encoding is canonical JSON (sorted keys, ASCII, one line). The same
state, package and configuration give the same bytes and the same SHA-256.

### Exporting a stop for an investigation

`advise --export-prompt` (#663) turns a stopped run into one Markdown
document you can hand to a colleague or paste into an agent of your choice.
It holds the rules for whoever investigates, a checklist of every fact of the
[evidence bundle](#the-offline-evidence-bundle), what was left out, and the
questions to answer.

```bash
# print it: stdout is the Markdown and nothing else
uv run autoforge advise --export-prompt

# or write the same bytes to a new file, readable by you alone
uv run autoforge advise --export-prompt --output stop.md
```

AutoForge starts no model for it, reads no GitHub, resolves no profile and
sends it nowhere. It needs no login, provider program or configuration
file, so it works when those are what failed. The state is only read, and no
lock is taken. The one process it starts is a local `git rev-parse`, to
tell a scheduler's namespace from a standalone run. Outside a repository that
stays unknown and the export still works. A `--config` file is loaded and
checked as for every command (with an enforced sandbox, where the file lies
too, which reads more of the local git data). If the file itself is refused,
leave `--config` out and name the run with `--state-dir`: only the bounds
under `limit.` come from it.

**The document grants nothing, and neither does the answer you get.** It
carries no command to run. Whatever the answer proposes, you decide, and
`unblock` and `resume` make their own checks as always. AutoForge never reads
the document or an answer back.

**Which run.** The export is of the run in the selected state directory:
`.autoforge/`, or the one `--state-dir` or the configuration's `state_dir`
names. It never looks for another or a latest run. Add `--run-id <id>` to be
sure: another run's state is then refused. For an issue the parallel
scheduler runs, name its namespace:

```bash
uv run autoforge --state-dir .git/autoforge/scheduler/issues/<n>/state \
  advise --export-prompt --run-id <id>
```

Only a run saved as `BLOCKED` or `FAILED` has a stop to export. Every other
phase is refused, as is a state that is missing, damaged or of another
protocol, and one whose EPIC, issue or pull request is not of the repository
it names, or where two of them have one number. A run between two issues has
no issue, and is exported. Nothing is guessed or repaired.

**What is missing says so.** A fact without a value is an unticked line,
`[ ] MISSING`, with its reason. The `current` facts are always missing,
because the export does not read GitHub: `unblock --dry-run` or
`status --live` shows you those. A run that stopped before it recorded
much still gives a complete checklist, most of it missing.

**Portable by default.** No path of your machine is in the document. If the
investigator works on the same machine, `--local-references` adds a section
with the paths of the state file, the run logs and the agent worktree. The
worktree is looked for where the run recorded it, whatever `--config` you
give. They are named and not read. The logs they lead to hold raw command output.

**Read it before you share it.** The document names the repository, its
issues, pull requests and branches, commits and times, and redaction knows
only common credential shapes. A private repository's name is in it.
Sharing it is your decision and your act.

**The file** is created with mode 0600, whole or not at all. One failure
comes after that: if the disk cannot confirm the new name (`exported to
'<file>', but a crash of this machine could still lose the file`, exit 2), the
file is there and complete, and is not removed. Refused, with nothing written:

- a name that exists already, a link included: nothing is ever replaced;
- a directory that does not exist, one reached through a symbolic link, and
  a path with `..`: give the directory's real path (on macOS `/tmp` is a
  link, to `/private/tmp`);
- a place inside a git directory, `.autoforge`, the run's state directory
  or the directory of the agent worktrees (the one the run recorded, and the
  one this command is configured with), and a name that starts with `.git`;
- a filesystem without hard links.

A file in your checkout is an ordinary untracked file, so do not commit it by
accident.

### A run a newer controller wrote

Every `state.json` records the protocol of the controller that saved it
(`protocol_version`). A controller reads its own protocol and no other.
It refuses a newer one: it cannot know what the newer fields and phases
mean, and guessing could act on a run it misunderstands. It refuses an
older one too, since protocol 23, and converts nothing
([Upgrading to protocol 23](#upgrading-to-protocol-23)). The refusal is
correct. What it cannot know is which controller you meant to run, so it
says which one it is:

```text
autoforge: error: state file /home/me/code/AutoForge/.autoforge/AutoForge-issue-243/state.json: unsupported protocol_version '11' (controller speaks '10'): a newer AutoForge wrote it
AutoForge controller/state protocol mismatch
  state:      /home/me/code/AutoForge/.autoforge/AutoForge-issue-243/state.json (protocol_version '11')
  recorded:   run af-20261021T164241Z-60c7a5, written by autoforge 0.1.0 (as the file says; it was not loaded)
  controller: autoforge 0.1.0, protocol 10 (reads 1-5 and 7-10), prompt v11
  import:     /home/me/code/AutoForge/src/autoforge/__init__.py
  python:     /home/me/code/AutoForge/.venv/bin/python
  cwd:        /home/me/code/AutoForge
  result:     refused: the state file and its run logs were not rewritten, the agent worktree was not touched, no agent was launched and nothing was written to GitHub
  next:       a newer controller wrote this run. With one that speaks protocol 11, from the cwd above and with this command's --config and --state-dir, start with:
                <an autoforge that speaks protocol 11> --config /home/me/autoforge.yaml --state-dir .autoforge/AutoForge-issue-243 status
              What an interpreter imports: <its python> -c 'import autoforge as a; print(a.__protocol_version__, a.__file__)'
              Leave the state file as it is: no edit of it, and no older controller, continues this run.
```

This is what a protocol-10 controller with this diagnostic would print in
the case described below; the paths are illustrative. Each line is read
from the running process, not assumed: `import` is the `__file__` of the
`autoforge` package Python actually imported, `python` is
`sys.executable`, and the protocol is what that package declares. Package metadata, the branch of
a checkout and the `uv` project you think you selected are not consulted.
`recorded` is what the refused file says about itself, shown only when
it has the shape a controller writes; nothing else of the file is
vouched for. The `next` command names the flags this command was given,
as typed, and a placeholder for the controller: AutoForge does not know
where a compatible one is. A flag value is repeated only when it can be
shown exactly as typed: one holding a character that is not printable (a
newline, an escape sequence), longer than 1024 characters or shaped like
a credential is replaced by a labelled placeholder (`<the --state-dir
value this command was given>`), and a line under the command says so;
put back the value you typed. Every path in the block, the first line's
included, is redacted, escaped as a Python string when it holds a
character that is not printable, and cut at 1024 characters, in that
order.

**Exit status.** 2, as for any state that does not load; stdout is empty
(`status --json` prints no document) and the diagnostic is on stderr.
`status`, `step`, `resume` and `unblock` (the last three with `--dry-run`
too), and `run` without `--force`, all refuse this way before they take
the lock, open a run log, record a configuration or read GitHub. `step`, `resume`
and `unblock` load the state again once they hold the lock, and only
that load is acted on: a newer run that replaced the file in between is
refused there, the same way, with the same block. Its `result` line says
only what holds in both: taking the lock may already have created or
rewritten the lock's own PID record, so it does not say that nothing was
written. `run` adds `refusing to start a new run over run <id>, which
this controller cannot read` and does not suggest `--force`:
`run --force` would move the run aside as
`state.json.corrupt-<timestamp>` (as it does any state that does not load)
and start another, which does not continue it. Over a run an older
AutoForge wrote, `run --force` is refused as well and moves nothing
([Upgrading to protocol 23](#upgrading-to-protocol-23)).

**A label no protocol has.** A label no AutoForge protocol has (`'6'`,
`'14.0'`, a number instead of a string) is the same refusal with "no
AutoForge protocol has that label", and the same `run` refusal without
`--force`. No controller reads the file as it is, and this one cannot
tell which wrote it: a hand edit, a copy from somewhere else, a file that
is not AutoForge's, or a controller you did not mean to run. Check the
`import` and `python` lines and that `state` is the run's file (the
working directory, `--config` and `--state-dir` you meant). If the run's
own file was replaced, leave every file as it is and take the run to a
maintainer: AutoForge suggests no edit of the file and does not set it
aside for you, and a copy put back from a backup can predate a write the
run saved later.

**In a scheduler namespace**, the same state is held: `epic run` and
`epic resume` report `issue #<n> is uncertain: ...` with the refusal, the
controller's version, protocol, import path and interpreter, and last the
state file, admit nothing for it and continue with the other issues;
`epic run --dry-run` reports the same as `issue #<n> is
uncertain(state-corrupt): ...`. However long the path of the state file,
it never pushes the controller out of these lines. `epic status` shows the row as
`uncertain(state-corrupt)` (exit 1), says that a controller speaking the
newer protocol reads and continues it, and offers no `epic archive`. For
a label no protocol has, the row says so instead, asks you to check that
the controller it names, the checkout and the `--config` are the ones
you meant, and offers no `epic archive` or repair either: as for a
standalone state, neither an edit nor setting the state aside continues
the run (the paragraph above). For an older label, the row says that an
older AutoForge wrote the state, offers no archive, no repair and no next
step, and gives the upgrade runbook's advice; `epic archive` itself
refuses the namespace. Both hold whatever else of the namespace is
damaged (a binding or a claim that cannot be read, a run lock that
cannot be probed): the state file is judged on its own
([Upgrading to protocol 23](#upgrading-to-protocol-23)). A worker that
finds one exits 2 before its first step.

**As the configured standalone state** (`config.state_dir`), it stops
the scheduler from admitting anything. A standalone state this controller
reads holds the one issue it runs (`held:standalone-state`), but one of a
protocol it does not read was not loaded, so the issue it holds is
unknown, and a newer controller may be continuing it. `epic run` and
`epic resume` therefore report `global uncertainty, nothing is admitted:
the standalone state <path> is of a protocol this controller does not
read, ...` and exit 1 (`degraded`) before the first snapshot: no issue is
admitted, claimed or started, the issue that run names or any other.
`epic run --dry-run` says `'epic run' would admit nothing`, and `epic
status` reports it as a problem (exit 1). Each of these names the state
file as the diagnostic above does: redacted, escaped when it holds a
character that is not printable and cut at 1024 characters, so a
configured `state_dir` holding a newline or an escape sequence gives one
visibly odd line, never a forged or coloured one. For a newer label, use a
controller that speaks that protocol for the `epic` commands, from the
same checkout and with the same `--config`: it reads the standalone state
and holds only its issue. For a label no protocol has, see the paragraph
above; for an older one,
[Upgrading to protocol 23](#upgrading-to-protocol-23). Nothing moves,
edits or archives the standalone state for you.

**What led to it, and how to recover.** In the case that motivated this
diagnostic (#243, PR #254), a run was written by PR #254's code, which
declared protocol 11 (prompt v12), and resumed on 2026-10-21 with
`uv run autoforge --config "$CONFIG" --state-dir "$STATE" resume`, which
imported code at protocol 10, as `main` then was. The controller of the
time printed only `unsupported protocol_version '11' (controller speaks
'10')`. With several checkouts, agent worktrees and editable installs of
AutoForge on one machine, which code runs depends on how the command is
started:

- `uv run autoforge` runs the project uv discovers from the current
  directory, upward, or the one `--project` names. That project's `.venv`
  holds an editable install, so it imports that checkout's
  `src/autoforge`, whatever branch is checked out there now.
- An `autoforge` on `PATH` (`uv tool install`, a virtual environment's
  `bin/`) imports the copy it was installed with.
- The run itself is bound to the working directory and the state
  directory: the controller locks and verifies the checkout it is run
  from, and `--state-dir` (or `config.state_dir`) names the run.

So choose the code and keep the rest:

1. Read the `import` and `python` lines: that is the controller that
   refused. `autoforge doctor`'s `controller` row shows the same for any
   command line, with no run needed.
2. Find a controller that speaks the run's protocol. Usually it is the
   checkout or worktree holding the branch that wrote the run, or `main`
   once that branch merged. Check it without running anything:
   `uv run --project <that checkout> python -c 'import autoforge as a; print(a.__protocol_version__, a.__file__)'`.
3. From the same working directory as the refused command, with the same
   `--config` and `--state-dir`, read the run with it, then continue:

   ```bash
   uv run --project <that checkout> autoforge --config "$CONFIG" --state-dir "$STATE" status
   uv run --project <that checkout> autoforge --config "$CONFIG" --state-dir "$STATE" resume
   ```

   `--project` selects the code and leaves the working directory as it
   is. Do not `cd` into the agent worktree to run the command there: the
   controller would take that worktree as its checkout.

Do not edit `state.json` (a relabelled file would be read by a controller
that does not know its newer fields), do not use `run --force` (it sets
the run aside rather than continuing it), and do not check out another
branch in the checkout the controller runs from or reinstall over the
environment that refused: AutoForge changes none of these itself, and the
run is fine where it is.

### Upgrading to protocol 25

Protocol 25 (#643) lets a FIX's PR description update carry the PR's title:
its effect record, the FIX entry's observation, the resolution's receipt and
`pr_body_outcomes` gain the title's digests. It reads a `state.json`
labelled 25 and no other, and refuses a protocol-24 file as an older
AutoForge's: `unsupported protocol_version '24' (controller speaks '25'): an
older AutoForge wrote it`, with exit 2 and the file left unchanged. Nothing
is converted. Finish or retire every protocol-24 run with the version that
wrote it, the last commit of `main` before #643, by the procedure below for
protocol 23, reading 24 for 22 and 25 for 23 in it.

### Upgrading to protocol 24

Protocol 24 (#651) adds the round's inline review and thread resolutions
to a REVIEW plan, the plan's notes of what it left out, a finding's anchor
and the round's inline review id. It
reads a `state.json` labelled 24 and no other, and refuses a protocol-23
file as an older AutoForge's: `unsupported protocol_version '23'
(controller speaks '24'): an older AutoForge wrote it`, with exit 2 and the
file left unchanged. Nothing is converted. Finish or retire every
protocol-23 run with the version that wrote it, the last commit of `main`
before #651, by the procedure below for protocol 23, reading 23 for 22 and
24 for 23 in it.

### Upgrading to protocol 23

Protocol 23 is a baseline (#637): this controller reads a `state.json`
labelled 23 and no other. A file an older AutoForge wrote (protocol 1 to
22) is refused as what it is, `unsupported protocol_version '22'
(controller speaks '23'): an older AutoForge wrote it`, with exit 2, the
block shown [above](#a-run-a-newer-controller-wrote) and a `next:` line
that names this section. The file is left unchanged. Nothing is converted,
and this controller never deletes, moves, archives or replaces a state
file whose label says an older AutoForge wrote it: `run --force` is
refused over one, and so is `epic archive` of a namespace that holds one,
whatever else of the namespace is damaged. A scheduler admits nothing for
a namespace that holds one (`uncertain`), and nothing at all while the
configured standalone state is one; a worker that finds one exits 2 before
its first step.

So every run an older version started is finished or retired **with that
version, before the upgrade**. The steps below use only commands that
version has, and name what the last version before protocol 23 prints
(the last commit of `main` before #637, which speaks protocol 22).

**Finishing and retiring are different.** Finishing lets the run complete
what it started: every write it journaled is performed or read back, and
its PR is merged. Retiring sets a run's state aside and completes nothing:
a journaled write not yet sent is never sent, one sent and not read back
is never accounted for, and a replan stays where it stopped. `epic
archive` retires: it closes the issue's claim and moves the state aside,
and it reads nothing of the run, in its state or on GitHub. So a state is
set aside (step 5) only after step 4 has shown that the run is at a stop
with nothing in flight. That holds for a finished run too.

The older version's own output also offers ways to a fresh run: `epic
archive` and `run --force` in the `next:` list of a `Recovery` block,
`epic archive` or a repair by hand in an `epic status` row. Those are not
part of this procedure. During the upgrade, use only what these steps
name.

1. **Stop every AutoForge process of the repository, and until the upgrade
   is done start none but the commands these steps name.** Stop a
   scheduler with `autoforge epic stop <EPIC_URL>` and wait until it and
   its workers have exited (`epic status` shows no `running` row); let a
   standalone command return. The state under `<repo>/.git/autoforge/`
   and the repository lock are shared by every linked worktree and every
   `--state-dir` of the checkout, so this means all of them, not only the
   terminal you are in.

2. **List the runs.**
   - Standalone runs: each state directory used with this repository.
     That is `.autoforge/` in every checkout and linked worktree you ran
     `autoforge` from (`git worktree list`), the `state_dir` of each
     configuration file, and every `--state-dir` you passed. For each:
     `autoforge --state-dir <dir> status`.
   - Scheduler runs: every directory
     `<repo>/.git/autoforge/scheduler/issues/<n>/` is the namespace of
     issue `<n>`, whatever EPIC it belongs to, and its run's state
     directory is `state/` inside it. List that directory so that none is
     missed, the namespaces of closed issues included. For each EPIC,
     `autoforge epic status <EPIC_URL>` shows each namespace's category,
     and `autoforge --state-dir <namespace>/state status` shows the run in
     one.

   For each run, note its phase (or category) and what `status` shows in
   flight: the `Recovery` block's **pending** list (journaled writes not
   yet read back); a `Replan transaction` block and its `stage`; a
   `Pending attempt` line under `Validation evidence`; and, in an
   `Automatic recovery` block, a decision whose audit comment has no URL
   yet or that says `run log record ...`.

3. **Bring each run to a stop**, with the older version, the way that
   version's own documentation describes:
   - A standalone run that is in a phase other than `READY_FOR_MERGE`,
     `BLOCKED`, `FAILED` or `DONE`: `resume`, until it is in one of them.
   - A scheduler's namespace that `epic status` shows as `claimed` or
     `resumable`: `autoforge epic resume <EPIC_URL>`, until it returns.
     `epic resume` also admits every other ready issue of the EPIC as a
     new run of the older version, and each of those must then be brought
     to a stop and checked like the rest.
   - A run at `READY_FOR_MERGE` or `BLOCKED` is at a stop. Merging its PR,
     or fixing the cause of the block and `unblock`ing it, is ordinary
     work you may do first; a run that then moves on is brought to a stop
     again.
   - A namespace shown as `uncertain`, or a state `status` cannot load:
     stop, and see "When to stop" below.

   A finished run is a standalone run at `DONE`, or a run at
   `READY_FOR_MERGE` whose PR you have merged (a scheduler's worker never
   merges, so a namespace's state stays at `READY_FOR_MERGE`, and `epic
   status` shows it as `closed` once its issue is closed). A run set aside
   at a stop with its PR still open is retired: the PR stays open, for a
   later run to take over ("After the upgrade" below).

4. **Check that the stopped run has nothing in flight.** This is the
   reconciliation. Set a state aside only when every one of these holds,
   as the older version's `status` shows it after step 1 (read it again if
   any AutoForge command has run since):
   - the run is at a stop: `DONE`, `READY_FOR_MERGE`, `BLOCKED` or
     `FAILED`. A run at `DONE` needs none of the checks below;
   - `status` prints a `Recovery` block, and the block lists nothing
     **pending**. A version that prints no `Recovery` block for a stop
     (one from before protocol 16) cannot show what the run has in
     flight: do not set that run aside, and see "When to stop";
   - there is no `Replan transaction` block, or its stage is `rejected`
     (the controller does nothing more for a rejected replan; its reason
     names the PRs involved, which stay as they are on GitHub);
   - there is no `Pending attempt` line;
   - every decision of an `Automatic recovery` block shows its audit
     comment's URL and no `run log record` note;
   - for a namespace, `epic status` shows it as none of `uncertain`,
     `claimed`, `running` and `resumable`.

   A condition that does not hold is met only by continuing the run
   (`resume`, `unblock`), never by editing a file. Then read on GitHub
   what a retired run leaves there: its PR stays open and names the run in
   its marker, and its review comments and follow-up issues stay too.

5. **Set the state aside**, still with the older version, so that the
   upgraded controller finds none it cannot read:
   - a namespace: `autoforge epic archive <EPIC_URL> <ISSUE>`
     ([`epic archive`](#epic-archive): the state becomes
     `state.json.archived-<timestamp>`, and the logs, the worktree, the
     binding and the claim history are kept). Do this for every namespace
     that holds a state, those of closed issues included;
   - a standalone run: there is no command. Rename its state directory
     (`mv .autoforge .autoforge.protocol-22`, say), or give the upgraded
     controller another `--state-dir`. Keep the directory whole: its
     state and logs are the run's record.

6. **Upgrade, then check.** `autoforge doctor`, `status` for each state
   directory you will use and `epic status` for each EPIC. No row may be
   `uncertain` for a state an older AutoForge wrote, and no command may
   report a standalone state of a protocol this controller does not read.
   If one does, a run was missed. The upgraded controller changed no file
   of it, so go back to step 1 with the older version.

**If you have already upgraded.** The upgraded controller changed no file
of an older run. Stop its processes as well (step 1), then use the older
version again, from the same working directory and with the same
`--config` and `--state-dir` ("What led to it, and how to recover" above
says how to select the code without touching the run), and follow the
steps with it. A run the upgraded controller started in the meantime is
protocol 23: the older version refuses it in the same way and changes
nothing of it. If the older version cannot continue one of its own runs
because of that, stop, as below.

**When to stop.** If the older version's `status` cannot load a run, a
namespace is `uncertain` (its claim, binding or state cannot be read or do
not agree), or you cannot establish one of step 4's conditions, do not
set that run's state aside and do not upgrade the controller for this
repository. Keep the older version for it, leave every file as it is, and
take the run to a maintainer with the output of `status` and `epic
status`: reconciling such a run against GitHub is a decision about that
run, and no command makes it. There is no restore step. Do not put back a
state, a claim or a binding from a backup, an archived copy or a
`.corrupt-*` file: a copy can predate a write or a decision the run saved
later, and nothing shows that it does not. A run log with no later entry
is not that proof (the log is not written with every save), and neither
is GitHub agreeing with the copy (a local decision leaves nothing there).
Being unsure about a run is never by itself a reason to archive it.

**After the upgrade.** A retired run's open PR is still that run's: a new
run of the issue stops at it (`pr-owner`) until you
[take it over](#taking-over-a-pr-another-run-owns) with `unblock
--take-over` (for a namespace, in its state directory, then `epic
resume`), and then reviews it from its own round 1. Protocol numbering is
coordinated on #23: the next protocol change takes the next number, and
no label is ever reused.

### An agent asked for permission or input

An unattended run has no one to ask. When an agent wants a permission a
rule only grants on approval, or an answer to a question, the agent CLI
refuses the request itself and, on the versions below, tells the agent to
go on without it. The `claude-sdk` provider (#151) can put either to you
live, under `interaction_policy: prompt` ([Configuration](configuration.md#sdk-profiles-claude-sdk-opencode-sdk));
the CLI providers cannot, and no provider can pause for a decision: a
pause is not pursued (ADR 0016 §7.3, #632).

| CLI (version; how this is known) | A permission that needs approval | A question |
|---|---|---|
| Claude Code (2.1.312; run against a loopback stand-in of the Messages API, no model called) | With `options.permission_mode: bypassPermissions`, the default, nothing was asked, a write under `.git/` or `.claude/` included. Under another mode (`manual`, `dontAsk`, ...) a call the mode does not allow, or one a deny rule of your Claude Code user settings names, is refused at once. The agent is told to go on without it, and the run exits 0. | `AskUserQuestion` is not offered under `-p`. A call to it anyway fails ("No such tool available") and the run goes on. |
| OpenCode (2.1.4; run against the same stand-in, and read from its build) | Without `options.auto_approve`, a rule that asks prints `! permission requested: <permission> (<patterns>); auto-rejecting` on stderr and is rejected. With the empty configuration every launch gets, reading `.env` asked; reading outside the worktree did not. The agent is told to go on without it, and the run exits 0. | The `question` tool is offered, and a question is cancelled: `✗ Asked 1 question failed`, then an error line telling the agent to assume and say so. The run exits 0. The question's text is not printed. |
| OpenCode (2.0.26; read from its build, not re-verified) | Exits 1 with no error line once it has refused one. Whether it printed the `permission requested` line is not recorded. | Not recorded. |
| Pi (1.3.0; read from its build and docs) | Pi has no permission rules: tools run with your account's permissions. | No question tool. Under `--no-extensions` and `--no-approve`, which every launch passes, nothing opens a dialog. One that did would be cancelled and fail the run, naming its method (`pi: an extension asked for input (...)`). |

What AutoForge does with it:

- **A run that ends usable is left to its result.** The agent went on
  without what it asked for, and its `CONTROL_RESULT` decides, as before.
  The step's `execution.json` records how many requests were refused and
  the first one (`provider_summary.refused_requests`,
  `refused_request`).
- **A refused request that is all that failed the run** (OpenCode exiting
  1 with no error line of its own after a `permission requested` or
  cancelled-question line) fails the step as
  `agent '<profile>' failed: opencode: the agent asked for permission (read:
  .env), which an unattended run cannot give; ...`, with what to do and the
  usual "State unchanged" lines. It is not corrected and not relaunched,
  since a relaunch would ask again (ADR 0007 D7.6).
- **Any other failed run** keeps its own reason, exit status and
  relaunch behaviour, and its text adds `during the run the agent asked
  for ..., which <CLI> refused`. The refusal may not be why it failed.
- **A CLI that goes silent** after a request is killed by the idle limit
  like any silent CLI ([Agent limits](#agent-limits)).
- **When nothing in the output identifies a request**, the failure is the
  generic one: Claude Code with `options.output_format: text`, which prints
  no stream, and an OpenCode exit 1 with no error line and no request line.
  AutoForge does not guess from other text.

What to do:

- **A permission:** keep the issue's work inside the worktree, or change
  the issue so the agent does not need it. For OpenCode,
  `options.auto_approve: true` approves every permission no rule denies,
  reading a `.env` file of secrets included, so it is dangerous. For Claude
  Code, `bypassPermissions` (the default) asks for nothing, and a deny rule
  of your user settings (`~/.claude/settings.json`, or the one under
  `CLAUDE_CONFIG_DIR`, which every launch reads) refuses what it names
  whatever the mode.
- **A question:** change the issue so the agent need not ask; it cannot be
  answered yet.
- `resume` starts a fresh agent session with the same prompt, so it may
  ask again.

### The configuration a run was recorded under

When `run` creates a REMOTE run it records the configuration the run is on.
That covers every profile it routes to (the six required ones and
`update_epic`): the provider, the model, the effort, and the idle and
maximum-runtime limits the agent runs under (the profile's own, else the
`execution` default). It also covers the resolved agent worktree root:
`execution.worktree_dir`, or `<git common dir>/autoforge/worktrees`.

The state file holds the record only within bounds it checks on every
load: a provider, model or effort of at most 512 characters, limits that
are positive integers, and paths of at most 4096 characters. A
configuration outside them is refused, naming the key, before anything is
written. `run` exits 2 before it creates the run, and `run --dry-run` and
`doctor` already refuse a profile outside them, `update_epic` included
(otherwise checked only when the run reaches it). `step`, `resume` and
`unblock` likewise refuse to record such a configuration, or to accept it
with `--accept-config-change`.

Before any phase executes, `step`, `resume` and `unblock` (from `BLOCKED`)
compare this command's configuration with the recorded one. On any
difference the command exits 2. It has launched nothing and written nothing
to the state, the run log or GitHub, and it says what changed and how to go
on:

```text
autoforge: error: run af-20261006T101500Z-3f2a9c was recorded under --config /home/me/code/AutoForge/autoforge.yaml (created 2026-10-06T10:15:00.512837+00:00), and this command's configuration differs from it, so 'resume' refuses before any phase executes; nothing was written. Changed (recorded -> this command):
  profiles.analyze_execute.model: "opus" -> "fable"
  agent worktree root (execution.worktree_dir): "/home/me/code/.worktree" -> "/home/me/code/AutoForge/.git/autoforge/worktrees"
To continue under the recorded configuration: autoforge --config /home/me/code/AutoForge/autoforge.yaml --state-dir /home/me/code/AutoForge/.autoforge/AutoForge-issue-159 resume
To continue under this command's configuration instead, repeat it with --accept-config-change: the change is written to the run log and becomes the run's configuration.
```

- **To keep the run's configuration**, run the command the message prints.
  It names the recorded `--config` file and the state directory that found
  the run, both by their absolute paths. The state directory is named even
  when this command took it from its configuration's `state_dir` rather
  than from `--state-dir`: the recorded configuration may name another one.
  A run recorded from the built-in defaults gets no `--config`. Sometimes
  this command already loads the recorded file.
  Then the message says that the file was edited since, or that the
  command runs from another directory or repository than the run's. A
  relative `execution.worktree_dir` and the default worktree location are
  resolved from where the command runs. Undo the edit, or run the command
  from the run's directory.
- **To change it deliberately**, repeat the command with
  `--accept-config-change`. Typical reasons are a limit raised after a
  timeout ([Agent limits](#agent-limits)) or another model for the
  remaining reviews. The change is written to the run log first: a
  `<PHASE>-config-change` record in `logs/<run-id>/events.jsonl` with each
  changed key, the recorded file and this one. Only then does this
  configuration become the run's, and later commands are checked against
  it. An `unblock` that goes on to refuse keeps the accepted configuration.
  A new worktree root moves the issue's agent to another, empty worktree.
  The old worktree keeps whatever the agent left there.

Everything else in the configuration may change between commands without a
refusal: the loop bounds and step budget, the merge gate, the environment
allow-lists, the `sandbox` section, and a profile's `command`, `extra_args` and `options`.
The one exception is a weaker `sandbox.mode`: every run is pinned to the
mode it was created under, and the same commands refuse a
weaker one, with the same `--accept-config-change`
([Outer sandbox](#outer-sandbox)); a refusal that has both lists both. The
record holds none of them, and no value that could carry a secret. The
validation evidence does depend on some of them: `validation.commands`,
the repository commands' allow-list, `execution.command_timeout_seconds` and
the `sandbox`
section are what candidate validation runs under, so editing one after a
clean review is not refused here but makes the merge gate refuse
([Candidate validation evidence](#candidate-validation-evidence)).

`--dry-run` makes the same comparison and writes nothing. It refuses as the
command would, or, with `--accept-config-change`, says what it would accept.
Outside a git checkout it cannot resolve the default worktree root, so it
compares the routing only and says so.

`autoforge status` shows the configuration the run is on, for example
`Config:     --config /home/me/code/AutoForge/autoforge.yaml (created 2026-10-06T10:15:00.512837+00:00)`.
`run` and a scheduler's worker record the configuration of every run they
create. A run created without the record loads and resumes unchecked, and
the first `step`, `resume` or `unblock` records the configuration it runs
on (`upgraded`).

### Candidate validation evidence

`validation.commands` ([Configuration](configuration.md#candidate-validation))
are run by the controller against one exact commit, each in a fresh export
of its tree, and each run leaves a record in the state file
([State and recovery](agent-guides/state-and-recovery.md#validation-evidence)).
They gate every REMOTE candidate (#173; [Workflow](agent-guides/workflow.md#candidate-validation-gates)):

- `ANALYZE_EXECUTE` and `FIX` validate the exact commit the agent hands
  back before anything is pushed or published. A failure publishes nothing:
  the step reports it (`... did not pass ... This is failure 1 of 3`), and
  the next step (of the same `run` or `resume`) launches the agent again
  with the failure in its prompt. The third failure of the phase enters `BLOCKED`, naming the
  commit, the definition index and the record. A `REPLAN_REEXECUTE`
  replacement that fails is rejected, as a replacement whose own tests
  failed is.
- `REVIEW` requires evidence for the PR head before the reviewer launches,
  reusing the producer's records or validating a head someone else pushed,
  and shows the reviewer the outcomes. A reviewer cannot return a clean
  result over a failing record: it is asked to correct it, and at the
  correction bound the step fails with nothing posted.
- A record is reused, never run again, for the same commit, definition and
  policy: a `PASS`, and a `FAIL` or `TIMEOUT` too. When the failure was the
  environment's rather than the change's (a missing tool, a full disk),
  repair it and run `autoforge unblock`: an applied unblock sets the
  validation override watermark (`validation_override_seq`, shown in its
  message, its run-log record, the dry-run plan and `status`) to the
  newest record, so every failure recorded so far is historical and the
  next gate runs the same commit again. Nothing else sets it.

What you can inspect:

- `autoforge doctor` lists the definitions, redacted, and the sandbox mode
  their records are made under (`candidate validation (validation.commands)`,
  informational), and runs none of them;
- the dry-run plan lists the set's digest, policy P and each definition,
  and says that under `sandbox.mode: disabled` every validator runs
  unsandboxed as your UID; it runs none of them;
- `autoforge status` shows a `Validation evidence:` block: the policy line,
  a pending attempt marker if a crash left one, the override watermark, the
  current phase's validation failure count, the round the REVIEW binding is
  for, and the records of the current candidate
  (`#<seq> [<index>] '<argv>': <outcome> (...)`, with the output tail of a
  `FAIL` or `TIMEOUT`). A pending marker is reported,
  never converted: the next `step` or `resume` records it `INTERRUPTED`
  and runs the definition again, and the third interruption of one
  definition blocks the run. A run that reviewed a candidate clean adds
  the review certificate the controller issued for that round (#174): its
  kind, candidate, round, set and policy digests and issue time, whether
  it applies to the state and configuration now (`yes`, or `no:` and the
  first mismatch), and the note that it is not a merge permission. `status
  --json` carries the same as `review_certificate_status` (`null` when
  none is held), beside the raw `review_certificate`.

A review certificate is the controller's own record of one clean review of
one exact validated candidate (ADR 0006 D1.2): it is not a GitHub approval,
a CI result or permission to merge, and it is never shown to an agent or
published. `REVIEW -> READY_FOR_MERGE` is entered only in the write that
issues it; a clean round whose certificate cannot be issued exactly as
recorded blocks instead. If the validation set
or policy changed after the reviewer was presented its evidence, the
certificate is still issued from what was presented and the run blocks
naming the change: restore the configuration and `unblock` (the certificate
then applies and `READY_FOR_MERGE` is re-entered), or `unblock` under the
new configuration, which decides a fresh `REVIEW` round validated under it.

The merge gate requires the certificate too (#175): every pass, in
`READY_FOR_MERGE` and again in `MERGE`, checks that it applies to the PR,
HEAD, base and merge base GitHub returns and to the validation set and
policy in force, before the review comment is re-read or any
`merge.verification_commands` command runs. Every other check is kept, and
`merge.verification_commands` still runs (and is cached) as before. A
refusal is `BLOCKED` with nothing merged or counted:

- **None held** ("no applicable ReviewCertificate for HEAD <sha>; unblock
  to run a new validated REVIEW round"): a state from before certificates,
  or one that reached the gate without the clean round that issues one.
  `autoforge unblock` decides `REVIEW`; the new round validates the head and
  its clean result issues the certificate the gate needs.
- **The validation set or policy changed since the clean review**: editing
  `validation.commands`, the timeout, the repository commands' allow-list or
  the sandbox mode (or, with the sandbox on, `sandbox.validation_network` or
  `sandbox.read_only_paths`) changes the set or policy digest the
  certificate states, and the reason names which.
  Restore the configuration and `unblock`: the certificate applies again,
  `READY_FOR_MERGE` is re-entered and the next `resume --allow-merge`
  re-verifies the PR on GitHub. Or keep the new configuration and `unblock`:
  it decides `REVIEW`, a fresh round validated under it. Nothing reruns the
  review by itself.
- **Any other mismatch** (a hand-edited state, a certificate for another
  PR, base, merge base, comment or round) names what failed and is never
  coerced; `unblock` decides `REVIEW`.

A push to the PR, a retarget or a rewritten base still goes back to
`REVIEW` before the certificate is consulted, and the new round certifies
the new revision; a base that only advanced keeps it. A PR already merged
on GitHub is counted once without one, as before.

## Logging and redaction

Every agent invocation is logged under `<state dir>/logs/<run-id>/`. Logs
and CLI output pass through baseline secret redaction (`GITHUB_TOKEN`,
`GH_TOKEN`, `*_API_KEY`, `Authorization: Bearer` / `Basic`, `ghp_*`,
`github_pat_*`, `sk-*`, Google API keys `AIza...`, JWTs, the
`user:password@` part of a URL, …),
state-derived output included: `status` and `status --json` redact what they
print (a `block_reason` echoes agent text; a journal can be hand-edited)
without rewriting `state.json`. No environment dump is ever written.
Baseline only, with no claim of completeness. See
[Secrets and logging](agent-guides/secrets-and-logging.md).
