# ADR 0004. Authority boundary and typed external effects

- **Status:** accepted, and implemented by #160 (effect records,
  reconciliation, typed operations, the controller git transport, the
  `UPDATE_EPIC` progress comment and the one protocol bump), #161
  (`ANALYZE_EXECUTE`), #162 (`REVIEW`), #163 (`FIX`), #164
  (`REPLAN_REEXECUTE`) and #165 (credential removal and the agent read
  path). The amendments below, and D4.5a (#327, extended by #328), were
  each made by the change that implements them.
- **Amended by #211:** effect kind K9 (the acceptance comment on the run's
  own issue), its authorization precondition (D5.6), the decline of an
  unsent acceptance action (D5.7), its D1.2 row and its own protocol bump
  (D13.9).
- **Amended by #243:** effect kind K10 (a comment on another issue of the
  run's repository, which the operator posts and the controller only
  verifies): the first operator-performed kind (D2.1a), its targets (D5.8),
  operator-bound evidence (D5.9), its D1.2 row and its own protocol bump
  (D13.10); and amendments to D1.1, D2.4, D4.7, D5.1, D5.7, D8.3 and §4.
  [BLOCKED on operator actions](../usage.md#blocked-on-operator-actions)
  is the operator's guide.
- **Amended by #283:** the merge's mechanism (D5.4) deletes the merged
  head branch itself, on GitHub only, and every `gh` the controller starts
  runs where no git it starts finds a repository.
- **Amended by #414:** D9.4a, effect kind K11 and its protocol bump
  (D13.11). The `ai-implementation` marker names the run that owns the PR
  (`owner_run_id`, outside the claim's key), and K2, K3 and K7 render it
  from the record's own run. A run drives its bound PR only while that
  marker names it; every other body blocks (`pr-owner`), a PR bound before
  #414 included, and a fresh state never adopts a marked PR. The operator
  takes a PR over with `unblock --take-over`, and the controller performs
  it as K11 (`owner_takeover`), a journaled body write. No state field is
  added. Coordinated with ADR 0008 D9.5, D17.2 and D17.4, ADR 0011's
  `pr-owner` code, and ADR 0012 D3 and D10.
- **Amended by #423:** effect kind K12 (`pr_body_update`), a `FIX` agent's
  bounded request that the controller replace the description of the run's
  own PR, its markers and closing reference kept by the controller, under
  `safety.pr_body_updates` (D5.1, K12), with its own protocol bump (D13.12).
- **Amended by #434:** effect kind K13 (`recovery_audit_comment`), the
  controller's audit comment of one decision of the bounded automatic
  recovery rule (ADR 0012 as amended by #434), on the run's PR or, while it
  has none, its issue. The first kind no phase plan holds: it lives in the
  recovery journal (`auto_recovery`), with its own protocol bump (D13.13).
- **Amended by #651 (2026-12-08):** effect kinds K14 (`review_inline`,
  a REVIEW round's inline comments as one PR review submitted with
  `event: COMMENT`) and K15 (`review_thread_resolve`, the resolution of a
  thread K14 started a round earlier), and the first **advisory** kinds:
  D2.3's "only `observed` lets the consuming phase advance" holds for every
  other kind. A K14 or K15 record still reaches a terminal stage before
  REVIEW completes, and a write whose outcome is unreadable still
  propagates for `resume` (D4.3). A conflict, or a conclusive refusal,
  ends that record only, and the round completes and reports it. A
  conclusive read failure is such a refusal only before the write could
  have been sent: an `attempted` record whose read-back fails keeps its
  stage and stops the round, since its outcome is unknown. A stale round
  sends no K15, and the revision is read again before each K15 send and
  once more before the round is consumed. What the plan leaves out (a
  finding without an inline comment, a diff or a thread listing that
  could not be read) is saved in the REVIEW completion context, since a
  later entry completes the plan without making those reads again. This is
  allowed only because no decision reads either object: the merge gate,
  FIX and the certificate read K4 and `review_history`. A kind whose
  object a decision reads can never be advisory. D1.2's table gains the
  row. Protocol 24 carries both kinds.
- **Amended by #643 (2026-12-13):** K12 may replace the run's own PR's
  title beside its description, or the title alone. The
  `pr_body_update` object carries an optional `title` beside the now
  optional `body`, at least one; one record and one authorization
  (`safety.pr_body_updates`) cover both, and one write sends both. The
  record binds the title only when it replaces it, and binds the body
  always (K12, "The title"). Protocol 25 (D13.14). ADR 0016 §11 records
  the exception to its D9.
- **Amended by #267 (accepted with required changes, 2026-11-08):** D1.1's sentence naming the
  candidate, for the container backend only ([ADR 0013](0013-container-sandbox-backend-lifecycle-trust-boundaries-and-rollout.md) D5). It
  takes effect when #273 makes that backend selectable. ADR 0013 §5.2
  maps every other decision of this record as preserved.
- **Note:** [ADR 0009](0009-removing-local-mode-strict-refusal-protocol-and-sequencing.md) removed LOCAL mode (#388): §2.1's LOCAL
  prompts and K10's LOCAL refusal no longer apply, and §2.13's refusal of a
  LOCAL state carrying effect state is replaced by ADR 0009 D4's refusal of
  any LOCAL state by its mode.
- **Decides:** #159, for EPIC #158 (Wave 1).
- **Where:** placement is decided in §2.12. Existing code this record
  builds on: `src/autoforge/github.py`, `claims.py`, `result_parser.py`,
  `replan_txn.py`, `premerge.py`, `config.py`, `state.py`, `engine.py`,
  `executor.py`, `runlog.py`, `src/autoforge/prompts/*.md`.
- **Related:** ADR 0001 (LOCAL workspace boundary), ADR 0002 (nothing an
  agent starts outlives its invocation), ADR 0003 (Pi provider); #126 / #134
  (interaction records); #147 / #148 / #149 (SDK providers and their policy);
  #23 (protocol numbering); #166 (the Wave 2A outer-sandbox ADR); #170 /
  #171 (Wave 2B candidate evidence and byte-exact export).

## 1. Context

### 1.1 Who writes what today

In REMOTE mode, the agent performs most externally visible writes with the
operator's credentials. The controller verifies them afterwards, by strict
`CONTROL_RESULT` parsing and GitHub read-back. On `main` `2fff4b9`:

| Phase | Write | Actor | Evidence |
|---|---|---|---|
| `ANALYZE_EXECUTE` | push the controller-named branch | agent | `prompts/analyze_execute.md` :51–52 |
| `ANALYZE_EXECUTE` | create the PR with `Closes #n` and the `ai-implementation` marker | agent | `analyze_execute.md` :53 |
| `ANALYZE_EXECUTE` | edit an existing PR body to add the marker (adoption) | agent | `analyze_execute.md` :31 |
| `REVIEW` | post the round comment with the `ai-review-result` marker | agent | `review.md` :167, :212 |
| `REVIEW` | PATCH an existing round comment in place | agent | `review.md` :139 |
| `FIX` | push fix commits to the PR branch | agent | `fix.md` :89–90 |
| `FIX` | create a follow-up issue with the `ai-follow-up` marker | agent | `fix.md` :80 |
| `FIX` | append a follow-up marker to an existing issue body | agent | `fix.md` :64 |
| `FIX` | close a follow-up the agent created in error | agent | `fix.md` :49–50 |
| `FIX` | optional resolution-summary reply on the PR | agent | `fix.md` :91 |
| `REPLAN_REEXECUTE` | publish the replacement branch and create the replacement PR with the transaction and implementation markers | agent | `replan_reexecute.md` §15, §20 (:679, :699, :730) |
| `REPLAN_REEXECUTE` | close the source PR, post the close receipt, reopen it as compensation | controller | `github.py` :1602, :1619, :1630; `engine.py` `_supersede_source` |
| `UPDATE_EPIC` | post the progress comment with the `ai-epic-progress` marker | agent | `update_epic.md` :22 |
| `UPDATE_EPIC` | edit an existing progress comment in place | agent | `update_epic.md` :35–37 |
| `UPDATE_EPIC` | splice the managed roadmap section into the EPIC body | controller | `engine.py` `_apply_update_epic`; `github.py` `edit_issue_body` :995 |
| `MERGE` | merge bound to the reviewed HEAD; disable auto-merge | controller | `github.py` :1577, :1594 |

Two rows were not in #159's inventory and were found while this record
classified every prompt command: closing an erroneous follow-up
(`fix.md` :49–50) and editing a progress comment in place
(`update_epic.md` :35–37). Both are agent mutations, and both are classified
in §2.1.

`DEFAULT_ENV_ALLOWLIST` (`config.py` :129–169) passes GitHub and git
transport credentials (`GH_TOKEN`, `GITHUB_TOKEN`, `SSH_AUTH_SOCK`,
`GIT_SSH_COMMAND`, and `HOME` / `XDG_*`, which reach the operator's gh and
git configuration). The engine applies that list to every agent launch, to
repository-defined validation commands and to pre-merge commands.

### 1.2 Precedents this record generalises

- **The roadmap splice (#13).** The agent returns content only
  (`UpdateEpicResult.roadmap_section`). The controller refuses controller
  marker openers in it (`CONTROLLER_MARKER_OPEN_RE`), writes the managed
  section itself, checks that the body outside the markers is unchanged, and
  reads the result back.
- **The replan close** (`docs/agent-guides/replan-transaction.md`). The intent
  is persisted before the write (`SUPERSEDE_INTENT`). An append-only close
  watermark identifies the write after a crash, the receipt is posted only
  after the close is observed, attempts are bounded by
  `MAX_CLOSE_ATTEMPTS = 2`, and a compensating reopen exists.
- **The pre-merge evidence fetch** (`premerge.py`). `fetch_pr_head` fetches
  objects only, creating or moving no local ref, and `export_commit_tree`
  exports one exact tree.

### 1.3 Hazards that exist today

- **Blind retries of creates.** `_run_gh` (`github.py` :773–813) retries every
  transient failure on every call, creates included. A create that landed on
  GitHub but timed out locally is sent a second time.
- **Agent-writable git configuration.** The per-issue worktree shares the git
  common dir with the operator's checkout (`engine.py` :939), so the agent
  can write its `config` and hooks. `fetch_pr_head` resolves `origin`, its
  transport settings and its hooks from that config. A network `git fetch`
  can also start automatic maintenance, which runs the `pre-auto-gc` hook.
- **Agent-writable object interpretation.** The common dir also holds
  replacement refs and the graft and shallow files, and the shared object
  store holds the commit-graph. Git honours all four when it reads an
  object, so a controller check that names a commit by SHA can read a
  substitute: other parents, another message or another tree.
- **Credentials are not bounded by tool policy.** Claude Code runs with
  `bypassPermissions` by default, and Pi has no approval layer
  (`docs/pi-policy.md`). While an agent holds the operator's credentials,
  "controller-owned" is an instruction, not a boundary.
- **Authorship proves nothing.** The agent's `gh` and the controller's `gh`
  authenticate as the same GitHub login. An object's author cannot tell
  the controller's write from the agent's.

### 1.4 Terms

- **Effect:** one controller-performed write to one exact remote object (§2.2).
- **Kind:** an effect's type, from the closed set in §2.5.
- **Effect record:** the durable record of one effect in controller state.
  An object is **journaled** when an effect record accounts for it. Effect
  records are not the event journal: `events.jsonl` stays write-only and
  audit-only.
- **Entry observation:** the remote values a phase's effects will take as
  their preconditions. The controller observes them before the phase's
  first agent launch and persists them with that launch's charge (§2.4).
- **Completion context:** the validated result data and entry values a
  phase applies after its effects are observed. It is saved with the effect
  plan, and recovery finishes the phase from it (D4.6).
- **Logical isolation:** what AutoForge *hands* a child process: its
  environment and configuration (#165).
- **Outer sandbox:** what a child can *reach* when it tries (Wave 2A, #166).
- **Process containment:** what may *outlive* an invocation (ADR 0002).

The three isolation terms are kept apart throughout this record.

## 2. Decisions

Each decision is labelled `D<item>.<n>` and names exactly one implementing
child. §5 repeats the assignment as one table. "Unchanged" rows are not
decisions and name no child.

### 2.1 Operation classification (item 1)

**D1.1 (#165).** Every REMOTE operation falls into exactly one of four
classes. The first two divide the local repository where git divides it. A
linked worktree's private git directory (`<git common dir>/worktrees/<id>/`)
holds its index, its `HEAD` and that reflog, and the per-worktree refs under
`refs/worktree/`, `refs/bisect/` and `refs/rewritten/`. Every other ref, the
object store, the configuration and the hooks live in the common dir, which
the operator's checkout and every other worktree share (`git help worktree`,
"REFS").

- **Agent-local.** Anything confined to the agent's worktree and its
  private git directory: edits, builds, tests, staging, local commits on the
  worktree's `HEAD`, and git commands that only read objects and refs
  (`git rev-parse`, `git log`, `git diff`, `git branch -a`).
  - A local commit also writes to the shared object store: objects, and the
    packs, indexes and commit-graph that git's own maintenance derives from
    them. That is the one shared write an agent's work needs, and it grants
    nothing. The controller names every revision by a SHA it read from the
    worktree's `HEAD` or recorded in its own state (D6.4). It reads that SHA
    as the SHA's own bytes: it honours no replacement ref, graft, shallow
    boundary or commit-graph, it re-hashes every commit a decision reads,
    and it proves a published range instead of taking it from git (D7.5).
  - The candidate is the worktree's `HEAD`. Verification and recovery address
    it as that plus the controller-named *remote* branch, never through a
    local ref.
- **Operator-owned local.** Every other write to the common dir:
  - creating, moving or deleting a shared ref (`refs/heads/*`, `refs/tags/*`,
    `refs/remotes/*`, `refs/replace/*`, `refs/stash`), local branch creation
    included;
  - editing the repository configuration or hooks, or the graft and shallow
    files;
  - worktree administration (`git worktree add`, `move`, `remove`, `prune`).

  None of it is externally visible, so it is not controller-only. The
  operator's checkout sees it at once, though, and the operator owns local
  branches and worktrees (AGENTS.md "Runtime model"). Agents perform none of
  it. The controller's only write there is its one detached `worktree add`;
  its fetches write objects only (D6.4).
- **Agent read-only external.** Reads of the issue, the PR, the diff,
  comments and checks, and of revisions the controller fetched. How an agent
  performs these reads after credential removal is §2.10.
- **Controller-only.** Every externally visible write:
  - push;
  - PR create, edit, close, reopen and comment;
  - issue create, edit, close and comment;
  - merge and auto-merge;
  - label, assignee and milestone changes;
  - remote branch deletion;
  - any other REST or GraphQL mutation.

  A controller-only operation is performed by the controller as a typed
  effect (§2.5) or by one of its existing mechanisms (D5.4), or by nobody.

**Amended (#243).** A controller-only operation may also be fulfilled by
the operator, through the operator's own channel, when an
operator-performed kind (D2.1a) records it and the controller verifies it.
K10 is the one such kind: a comment on another issue of the run's
repository (D5.8). Nothing is granted by it. The operator already owns the
repository; no agent gains a capability, credential or permission; and the
controller gains no write, because K10 adds reads only. An operation that
no kind records stays the controller's, or nobody's.

**No phase needs a shared ref.** The controller adds the worktree detached
and fetches objects only (D6.4), and K1 pushes the candidate SHA to an
explicit remote ref. An agent therefore commits on the worktree's detached
`HEAD`. That `HEAD` keeps its commits reachable, `git gc` included, as a
branch would. #161, #163 and #164 remove the prompt steps that create a local
branch (the D1.2 rows). A phase that ever needs to name a local revision for
an agent uses `refs/worktree/*`, which git keeps in the worktree's private
git directory. No Wave 1 phase needs one.

**Enforcement, in Wave 1 and after.**

- **Wave 1 enforces the operator-owned class by instruction only.** An agent
  can still write shared refs, configuration and hooks (§2.11). What Wave 1
  guarantees is narrower. No controller verification or recovery reads a
  shared ref (D6.4), and no controller git process lets a replacement ref,
  graft, shallow boundary or commit-graph change what a SHA reads as
  (D7.5). The controller's network git reads no shared configuration or
  hook (§2.7), and its local git runs whatever that state can make it run
  with no more authority than the agent (D7.3). A shared ref an agent
  writes anyway therefore grants nothing, and a moved `HEAD` or branch of
  the operator's checkout still blocks the run.
- **A read-only common dir changes the enforcement, not the classes.** If
  Wave 2A (#166) makes the common dir read-only to agents, operator-owned
  writes become impossible, and no phase loses anything it needs. #166 must
  still give an agent what the agent-local class uses: a writable private
  git directory, which lives under the common dir, and somewhere to write
  objects, such as the private object directory and strict import that §4
  names.

*Amended by #267 (2026-11-08), for the container backend only
([ADR 0013](0013-container-sandbox-backend-lifecycle-trust-boundaries-and-rollout.md) D5; in effect once #273 makes that backend
selectable).* The four classes stand. A container launch has no worktree
on the host. The agent commits on a detached `HEAD` in a private
repository inside its container. The candidate is the commit of the
artifact the controller exported and strictly imported into the shared
store, not a worktree's `HEAD`. Verification and recovery still address
it as a SHA plus the controller-named remote branch, never through a
local ref.

**D1.2 (#165).** The classification is provider-neutral: it names
operations, not tools. #165 records it in `docs/agent-guides/github-safety.md`,
where #148 and #149 cite it. The table below covers every mutation in §1.1
and every `gh` and `git` command in the current REMOTE phase prompts. LOCAL
prompts make no GitHub call and are out of scope.

| Operation | Where today | Class | After Wave 1 | Owner |
|---|---|---|---|---|
| push the controller-named branch | `analyze_execute.md` :51–52 | controller-only | effect K1 | #161 |
| `gh pr create` (implementation PR) | `analyze_execute.md` :53 | controller-only | effect K2 | #161 |
| `gh pr edit <url> --body-file` (adoption) | `analyze_execute.md` :31 | controller-only | effect K3 | #161 |
| `gh pr comment` (round comment) | `review.md` :167, :212 | controller-only | effect K4 | #162 |
| `gh api -X PATCH …/issues/comments/<id>` | `review.md` :139 | controller-only | removed; correction in place is not a kind (D5.2) | #162 |
| push fix commits | `fix.md` :89–90 | controller-only | effect K1 | #163 |
| `gh issue create` (follow-up) | `fix.md` :80 | controller-only | effect K5 | #163 |
| `gh issue edit <url> --body-file` (marker append) | `fix.md` :64 | controller-only | effect K6 | #163 |
| close an erroneous follow-up | `fix.md` :49–50 | controller-only | removed: the agent no longer creates follow-ups, and an issue close is not a kind | #163 |
| optional resolution reply on the PR | `fix.md` :91 | controller-only | dropped (D5.3) | #163 |
| replacement branch publication and `gh pr create` | `replan_reexecute.md` §15, §20 :679, :699, :730 | controller-only | effects K1 and K7 | #164 |
| `gh issue comment` (progress) | `update_epic.md` :22 | controller-only | effect K8 | #160 |
| comment on the run's own issue as acceptance evidence (a finding or acceptance criterion asks for text posted on the issue) | no prompt before #211; `fix.md` "Acceptance actions" (the `acceptance_action` resolution) | controller-only | effect K9, authorized per D5.6 | #211 |
| comment on another issue of the run's repository as acceptance evidence (a finding or acceptance criterion asks for a note on an issue the run's issue references, or on the EPIC) | no prompt before #243; `fix.md` "Operator actions" (the `operator_acceptance` resolution) | controller-only | operator-performed: effect K10, which the operator posts and the controller verifies and never issues (D2.1a) | #243 |
| replace the owner in a PR's implementation marker (a takeover) | no prompt before #414; `unblock --take-over` | controller-only | effect K11, on the operator's command (D9.4a) | #414 |
| replace the description or title of the run's own PR (a finding says it is stale) | no prompt before #423; `fix.md` "PR description" (the `pr_body_update` resolution) | controller-only | effect K12, under `safety.pr_body_updates` | #423, #643 |
| audit an automatic-recovery decision (a relaunch or a refusal of the bounded rule) on the run's PR or issue | no prompt: no agent requests it (#434) | controller-only | effect K13, from the controller's own text | #434 |
| submit a REVIEW round's inline review (`event: COMMENT`); resolve a review thread it started a round earlier | no prompt before #651; `review.md` lets a finding claim an `anchor`, and no agent requests a resolution | controller-only | advisory effects K14 and K15, from the controller's rendering of the round's findings; never approve, request changes, reply or unresolve | #651 |
| edit the progress comment in place | `update_epic.md` :35–37 | controller-only | removed (D5.2) | #160 |
| `gh issue edit` on the EPIC | `update_epic.md` :62 (forbidden to agents) | controller-only | unchanged: the controller's roadmap splice | — |
| source PR close, receipt, compensating reopen | `github.py` :1602, :1619, :1630 | controller-only | unchanged mechanism (D5.4) | — |
| merge; disable auto-merge | `github.py` :1577, :1594 | controller-only | unchanged mechanism (D5.4) | — |
| `gh pr merge`, auto-merge | `common.md` :37 (forbidden) | controller-only | unchanged: the controller merges behind `safety.allow_merge` | — |
| `gh pr close`, `gh pr comment`, `gh pr edit` on the source PR | `replan_reexecute.md` :503–504, :807 (forbidden) | controller-only | forbidden today; impossible for the agent once its credential is gone | #165 |
| `git push --delete` | `replan_reexecute.md` :534 (forbidden) | controller-only | forbidden to agents; no kind, so the controller never does it either | #165 |
| labels, assignees, milestones, any other REST or GraphQL mutation | no prompt | controller-only | no kind, so nobody performs them in Wave 1 | #165 |
| `git branch -D`, `git branch -d` | `replan_reexecute.md` :534 (forbidden) | operator-owned local | unchanged prohibition | — |
| `git worktree add/move/remove/prune` | `common.md` :50–51, `replan_reexecute.md` :536–537 (forbidden) | operator-owned local | unchanged prohibition; the controller's single `worktree add` is unchanged | — |
| `gh issue view … --comments`, `gh issue view <url>` | `analyze_execute.md` :38, `review.md` :29, :94 | read-only external | controller-supplied read context (§2.10) | #165 |
| `gh issue view <url> --json url,state` | `update_epic.md` :88 | read-only external | read context: states of the EPIC's referenced issues | #165 |
| `gh pr view … --comments`, `gh pr view --json headRefOid,baseRefName` | `review.md` :32, :35 | read-only external | read context; the binding is already in the prompt | #165 |
| `gh pr diff` | `review.md` :34 | read-only external | agent-local `git diff` over the controller-fetched bound HEAD and merge base | #165 |
| `gh pr checks` | `review.md` :46 | read-only external | read context: the check summary | #165 |
| `gh pr view <url> --json url,headRefOid,headRefName` (read-back) | `analyze_execute.md` :59 | read-only external | removed with the result fields it fed | #161 |
| `gh pr view <url> --json headRefOid` (read-back) | `fix.md` :93 | read-only external | removed with `new_head_sha` as a target | #163 |
| "SHAs that `gh pr view --json headRefOid` returned" | `common.md` :81 | read-only external | reworded: SHAs come from the agent's local `git rev-parse` | #165 |
| `gh pr list --state open` (prior work) | `analyze_execute.md` :42 | read-only external | the controller's own pre-launch reads | #161 |
| `git fetch` | `analyze_execute.md` :42 | network read | controller pre-launch fetch, objects only (D6.4) | #161 |
| `git fetch origin <sha>` | `review.md` :39 | network read | controller pre-launch fetch of the bound HEAD and merge base | #162 |
| `gh pr checkout`, `git pull` | `fix.md` :73–74 | network read, and a local branch (operator-owned local) | controller pre-launch fetch of the reviewed HEAD; the agent checks it out detached and creates no local branch | #163 |
| "Fetch the remote repository" | `replan_reexecute.md` §15 | network read | controller pre-launch fetch of the verified default branch | #164 |
| `git branch -a`, `git rev-parse HEAD`, local commit | `analyze_execute.md` :43, :51; `fix.md` :74, :89 | agent-local | unchanged; the commit lands on the worktree's detached `HEAD`; never load-bearing | — |
| create or check out the local branch `{{BRANCH}}` | `analyze_execute.md` :46–48 | operator-owned local | removed: the agent commits on the detached `HEAD`, from the controller-fetched default branch or prior-work head; K1 creates the remote branch | #161 |
| create the replacement branch | `replan_reexecute.md` :542, §15 :565 | operator-owned local | removed: the agent commits on the detached `HEAD`, from the controller-fetched verified default branch; K1 creates the remote replacement branch | #164 |
| "Use the `gh` CLI for GitHub reads/writes"; "git and gh credentials"; "inspect the real current state … (branch push, PR creation, comment, follow-up issue)" | `common.md` :45, :55, :64–66 | — | reworded once every write has moved | #165 |

**D1.3 (#165).** **A provider interaction approval never grants a
controller-only operation.** An approval (a #126 / #134 interaction, a
provider permission prompt, an SDK permission callback under #147–#149)
changes what a provider tool may *attempt*. It never changes which
credentials the process holds. #165 makes the rule hold by construction,
because the credential a controller-only operation needs is absent from
every agent and repository-command runtime.

*Rationale.* A classification by operation outlives any provider's tool
names, and the approval rule follows from it. Tying the boundary to
credentials means no provider permission mode, interaction answer or SDK
callback can widen it.

*Rejected.*

- **A per-provider deny list as the boundary.** Claude Code runs with
  `bypassPermissions`, Pi has no approval layer, and a tool can reach `gh`
  through a shell. #149 may still map this table into SDK deny rules as
  defence in depth.
- **Classifying by command name** (`gh pr …`, `git push`). `gh api` and
  GraphQL make every write reachable through one command.
- **Letting an approval grant a write for one invocation.** That makes the
  authority depend on interaction state, which #126 keeps separate (§4).

### 2.2 What an external effect is (item 2)

**D2.1 (#160).** An effect is one controller-performed write to one exact
remote object. It is defined by six things:

- **a kind** from the closed set in §2.5;
- **a deterministic identity** derived from controller state, never from
  agent text. For a GitHub object, the identity is the existing durable
  marker (`claims.py`, or the replan transaction marker) plus the object's
  container. For a push, it is the repository, the ref and the candidate SHA;
- **an exact target:** a repository, plus a PR or issue number or a ref;
- **a precondition:** the expected old value of the target, taken from the
  entry observation (§2.4). Examples are "no object with this identity", a
  ref that is absent or at a recorded SHA, and "this body equals a recorded
  base and carries no marker for this identity" (D5.5);
- **a payload:** the exact bytes to publish (title and body), or the exact
  candidate SHA;
- **a completion criterion:** a specific read-back, defined per kind in §2.5.

**D2.1a (#243).** **Operator-performed kinds.** A kind may be
*operator-performed*: the write is the operator's, made through the
operator's own channel, and the controller only verifies it. Such a kind
has the six things of D2.1, and its records share one per-phase journal
with the controller-performed ones: the same owner, identity, plan
position, load validation, reconciliation before anything else, and hold.
Two things differ:

- **The precondition never licenses a write.** Where a create would be
  issued, the record is *held* (nothing is sent, the record is unchanged,
  and the phase blocks with a controller-rendered reason) until the
  operator's object is there.
- **Its stages are `intended → observed | conflict`.** `attempted` is
  invalid for it, and its attempt count stays 0.

K10 is the only operator-performed kind. "Never issued" is enforced at six
layers, each tested:

1. the kind's spec (`effects.py`) marks it operator-performed, and no
   other kind;
2. its operation (`effect_ops.py`) has no write: its `issue` raises a
   typed error naming the record, and the operation table and the module
   docstring list it as read-only;
3. its pure decision holds where a create's decision would issue;
4. the record's transition to `attempted` and `drive` refuse an
   operator-performed record before anything is read, persisted or sent;
   `verify`, which persists only an observation or a conflict, is its one
   path;
5. the load cross-check refuses a record of the kind that is `attempted`
   or records an attempt;
6. its action id has the prefix `X-`, which `unblock --approve-action`
   refuses.

No policy, approval or configuration value makes the controller issue it,
`safety.acceptance_actions: auto` included. Audit uses the existing
channels: the records, the outcome history (`operator_comment_outcomes`),
`unblock_history[].action` and the run log.

*Rationale.* Some acceptance evidence is a write no kind may make: a
coordination note on another issue, say. Before this, a fixer that needed
one could only return `blocked` with prose; nothing recorded what was asked,
and the run was unstuck by assertions the controller never verified (PR
#242's run). A record the operator fulfils and the controller verifies
keeps the request durable and the evidence a read-back, without widening
any write surface.

*Rejected.*

- **Controller-performed K10 after an approval, or under `auto`.** It
  widens the controller's write surface to other issues, from agent text,
  and breaks ADR 0008 D13.2's argument that every worker write targets an
  object derived from its own issue. It needs its own decision here and a
  D13.2 row.
- **Broadening K9 to more targets.** Under `auto` it becomes an unattended
  write channel to other issues.
- **A generic "operator task" kind, or a separate obligation journal.**
  The first is §2.5's command language and a task queue; the second
  duplicates the effect journal's order, reconciliation, hold and recovery.
- **A scoped token or `gh` allowlist for the fixer.** It contradicts D1.1,
  D1.3 and #165.

**D2.2 (#160).** An effect record persists the six fields above, plus:

- the attempt count;
- the stage;
- the observed result (URL, number or SHA, as read back);
- the binding to its owner: the run, the phase, the issue, the PR, and,
  for `REPLAN_REEXECUTE`, the transaction id;
- its position in the phase's ordered effect plan.

The record is written through the existing atomic persistence and validated
on load like every persisted field. A corrupt or incomplete record fails
loudly and is never replaced by defaults.

A record holds what one write needs, and nothing the phase does after its
writes. The result data the consuming phase applies once its effects are
observed, such as a review's verdict and findings or `UPDATE_EPIC`'s roadmap
section and next-issue selection, is the phase's completion context (D4.6).
That context is saved with the plan.

**D2.3 (#160).** The stage values form a closed set:

| Stage | Meaning |
|---|---|
| `intended` | validated, persisted, never issued |
| `attempted` | an issue is about to happen or has happened; the count is persisted before each issue |
| `observed` | the read-back matched |
| `conflict` | `BLOCKED`, naming the object |

Only `observed` lets the consuming phase advance.

**D2.4 (#160).** A record's lifetime is one phase entry. The atomic save that
commits the consuming state drops the phase's records and its completion
context (D4.6) in the same write that folds their observed results and the
context's data into the existing state fields. That save is the phase
transition, or `VERIFIED` for `REPLAN_REEXECUTE`. A re-request (D4.7) happens
inside the phase entry and keeps both. State therefore holds at most one
phase's records and one completion context. Each record is bounded as
follows:

- **Count.** The largest plan is `FIX`: one push plus at most one follow-up
  effect per open finding (`MAX_FINDINGS_PER_REVIEW = 50`).
- **Payload.** The payload of each field is bounded by GitHub's limit for
  that field. That limit is 65,536 characters for a body or comment at the
  time of writing; #160 re-checks it against the live API.
- **Total.** #160 fixes a total bound, over the payloads and the completion
  context together, that keeps the state file far below
  `MAX_STATE_FILE_BYTES`. It counts each context value at its stored bound
  (D4.6).

**Amended (#243).** The largest `FIX` plan now holds operator comments:
at most `MAX_OPERATOR_ACTIONS_PER_FIX` (4) K10 records, which resolve one
finding that is then not deferred. That plan is 49 K5 or K6 records, 4 K10
and one K1, so `MAX_EFFECTS_PER_PLAN` is 54 (51 before). The total bound
holds it with every K10 payload at its largest rendering, and both bounds
are tested on that plan. A K9 plan (one comment for one finding) is
smaller.

Only bounded values are persisted, and each is either redacted or
redaction-invariant. Every payload is redaction-invariant (D8.3), a body
append's preserved base included (D5.5). No credential, header or
environment value is ever stored.

*Rationale.* Each of the six fields closes one ambiguity. The identity makes
the write findable after lost local state. The precondition separates "not
written yet" from "written by someone else". The payload makes completion a
comparison rather than a judgement. Per-entry lifetime keeps state bounded
and keeps a later phase's recovery free of earlier phases' records.

*Rejected.*

- **An identity carried in the agent's result** (a URL or branch the agent
  names). That would make the target agent-chosen.
- **A random nonce embedded in each published marker.** It would change the
  marker schemas that #161–#164 keep. It is also unnecessary: the entry
  observation and ADR 0002 already tell the controller's write apart from an
  agent's (§2.4).
- **Keeping records for the whole run.** That grows state without bound, and
  no later phase needs them, because the observed results already live in
  the existing fields.

### 2.3 Request vs execution vs observed result (item 3)

**D3.1 (#160).** The four steps are distinct:

1. **Request.** An agent's `CONTROL_RESULT` may carry *requested content*:
   bounded text and structured data.
2. **Intent.** The controller turns validated content into *effect intents*.
   It persists all of a phase's intents in one atomic save (the effect plan)
   before the first write. The same save persists the phase's completion
   context (D4.6).
3. **Execution.** Each intent is executed as one write.
4. **Observation.** The *observed result* is what the read-back returns.

Only the observed result advances workflow state. A write's exit status, a
reply body and the agent's claim are never evidence of completion.

*Rationale.* This is the existing rule that `CONTROL_RESULT` is a claim and
GitHub is the source of truth, applied to the controller's own writes.
Persisting the whole plan first makes the effect order durable. For `FIX`,
the follow-ups are created before the push.

*Rejected.* **Advancing state on a successful reply.** A reply can be lost,
and a successful reply does not prove the object still matches, because a
human can edit it before the read.

### 2.4 Crash and idempotency invariants (item 4)

**D4.1 (#160).** The intent is persisted before the write. The record moves
to `attempted`, with its count incremented, in a save made before every
issue. At most one write is issued per reconciled attempt.

**D4.2 (#160).** **Reconciliation comes before any re-issue.** A step that
finds a record in `intended` or `attempted` first reads the target by its
identity. It then decides as follows:

- **The target is in the intended end state** (identity and payload
  match): `observed`.
- **The precondition still holds** and the attempt bound is not exhausted:
  issue once.
- **Anything else:** `conflict`, which is `BLOCKED` naming the object. That
  covers two objects, a different payload, a closed or merged object, or a
  moved ref.

A target already in the intended end state at `intended` is accepted as
observed. Since the agent exited, only the controller and humans can have
written it (D4.4), and the end state is exactly the one intended.

Body appends (K3, K6) refine the second case. An append that was never
issued, and whose target body has changed since its base was recorded, is
rebased, and the rebased payload is checkpointed before it is issued. A
rebased payload that fails D5.5's credential check is a `conflict` instead
(D5.5).

**D4.3 (#160).** **No blind retry of a create.** An ambiguous outcome (a
timeout, a transient error or an unparsable reply) is never re-sent at the
transport level; it is reconciled instead. The rules around it:

- Reads keep `_run_gh`'s transient retry.
- The attempt bound is 2 issues per effect, following the
  `MAX_CLOSE_ATTEMPTS` precedent.
- A definitive refusal (a non-transient 4xx such as a validation error, or
  a rejected push lease) is `conflict` and is never retried.
- A transient failure during a reconciliation *read* leaves state unchanged.
  `resume` retries it, and it is not charged as a step.

**D4.4 (#160).** **The entry observation is the launch fence.** Before a
publishing phase's first agent launch, the controller reads the values its
effects will need as preconditions:

- the remote branch head (absent, or a SHA);
- the base revision a candidate must descend from;
- the marker-bearing objects for the phase's identities;
- for a phase that may adopt an unmarked PR (K3), the open PR headed at the
  derived branch, or none.

It persists them in the same save that charges the launch (the existing
`attempt` save). Values already persisted are reused, not copied: the review
binding, and the replan `PREPARED` checkpoint. #160 persists the observation
in a kind-neutral shape, and defines every phase's completion context
(D4.6). #161 adds one optional key to that shape, `prs` (a ref the
observation read, mapped to the open PR headed at it or to none), because
the PR K3 adopts carries no marker the marker-keyed objects could record it
by; it is stored only when PRs were read, so every other phase's
observation is unchanged. `ANALYZE_EXECUTE` records the default branch it
read as a ref at the base, so K2's base is explained by the observation as
well. Otherwise #161–#164 add no persisted field.

When the agent returns, ADR 0002 guarantees that nothing it started still
runs. The precondition read made before the intents are persisted therefore
compares the remote against a baseline the agent could not influence. Any
difference is something the agent, or a human during the agent's run,
published, and §2.9 applies to it.

**D4.5 (#160).** Identity reads are complete:

- an open-object listing read to the end (the existing #20 rule);
- for create kinds, an all-states read that also sees closed and merged
  objects, bounded either by a natural filter (a PR's head branch) or by a
  number watermark taken before the create (the replan precedent);
- never the search API, whose index lags.

A listing that cannot be read to the end is `BLOCKED`, as today.

**D4.5a (#327).** A complete identity read through `gh` proves which
objects carry an identity, but not their text: `gh` rewrites control
characters, and the literal text of their JSON escapes, into caret
notation before printing, and the rewrite is not reversible. A create
kind's completion read-back that finds exactly one object, whose
conditions other than its title and body hold and whose text differs on
`gh`'s read or whose payload holds a `^` (every rewrite leaves one, so only
such a payload can read back equal from other bytes), reads that object
again through the client's exact read (one bounded, read-only REST `GET`
under `https://api.github.com/`, with the credential `gh` holds, never
redirected) and judges the whole completion predicate on it, byte for
byte. Two holders, or one whose other conditions fail, are decided as
before, without it. An exact read that fails raises as an identity read
does: nothing is persisted or sent, and a conclusive failure blocks.
#328 applies the same read to text the controller writes back or verifies:
an append's base (K3, K6), the EPIC body around the roadmap section, and
the comment K10 judges as `exact` evidence. Each is read through `gh`
first; where that print holds a `^`, the object's exact read replaces it,
so a human's text outside the controller's block is written back byte for
byte and an operator's comment is compared as GitHub holds it.
[GitHub safety](../agent-guides/github-safety.md#ghs-sanitizer-and-the-exact-read-327)
has the boundary and its limits.

**D4.6 (#160).** **The completion context.** Once its effects are observed,
a phase still has work to do: `_apply_review` consumes the round and applies
the replan policy, `_apply_fix` records the resolutions, and
`_apply_update_epic` writes the roadmap section and switches issues. That
work reads validated result data, and entry values the result was checked
against. Neither is in an effect record, and the rendered payloads do not
carry them all. A K8 payload, for example, is the progress text and the
marker only: two results with the same progress text but different roadmap
sections or next issues publish byte-identical comments. The controller
therefore persists a **completion context** in the same atomic save as the
effect plan (D3.1). Its properties:

- **Phase-bound.** It names its phase, the run's issue, and, where they
  exist, the PR, the review round (`REVIEW`, `FIX`) and the replan
  transaction id. On load, a context whose binding differs from the state
  it is loaded with is corrupt. It is never carried into another phase,
  because the save that commits the phase drops it (D2.4).
- **Stored as the consuming state stores it.** Each value is stored in the
  form its state field takes, and both paths complete from that stored
  form: an uninterrupted step completes from the context it has just
  saved, as recovery does, never from the in-memory result. A completion
  after a crash therefore persists exactly what an uninterrupted completion
  persists. A value has one of two forms:
  - **Parsed form.** Published text is redaction-invariant (D8.3), so its
    parsed bytes are its stored bytes. Shape-checked values (ids, enums,
    SHAs, the next-issue URL) are stored as parsed too.
  - **Redacted form.** Text that is not published, in Wave 1 only the `FIX`
    rationale, is stored as `redact` returns it, the bytes
    `last_fix_resolutions` holds today. Completion copies it unchanged and
    never redacts it again. Redaction changes its length in both
    directions: it can lengthen an accepted rationale past
    `MAX_FIX_RATIONALE_CHARS`, and shorten one below `MIN_RATIONALE_CHARS`.
- **Closed and strictly validated.** #160 defines one closed schema per
  phase in its one protocol bump (D13.1), and the schema names each text
  field's form. On load, an unknown key, a missing key or a wrong type is
  refused, and every value is validated again under the rules of its
  stored form:
  - **A parsed-form value** gets the rules the parser applied to its field:
    - text bounds and control characters;
    - the finding-id shape and round;
    - `needs_fix_round == (findings > 0)`;
    - one resolution per open finding;
    - the shape of an issue URL;
    - the follow-up source rules of `FIX` (below).
  - **A redacted-form value** gets rules of its own, never the parser's
    rules for the raw text. A stored `FIX` rationale is a string:
    - of at most `MAX_FIX_RATIONALE_CHARS × MAX_GROWTH_FACTOR` characters.
      `redact` never returns more than `MAX_GROWTH_FACTOR` times its input
      (`redaction.py`, pinned by `tests/test_redaction.py`), and
      `tests/test_result_parser.py` already pins that product at or below
      `loop_guard.MAX_REQUIRED_RESOLUTION_CHARS`;
    - with no minimum length. `MIN_RATIONALE_CHARS` judged the agent's raw
      text when the parser accepted it, and the stored text is not that
      text;
    - with no control character other than a newline or a tab, as for the
      raw text. Redaction inserts only its fixed marker, so it introduces
      none.

  A context that fails is corrupt (`StateError`). It is never defaulted,
  never clipped and never repaired from GitHub.
- **Bounded.** A parsed-form value keeps its field's parser bound
  (`MAX_FINDINGS_PER_REVIEW`, `MAX_RESOLUTIONS_PER_FIX`,
  `MAX_ROADMAP_SECTION_CHARS` and the per-field caps). A redacted-form value
  has the bound above. D2.4's total bound counts every value at its stored
  bound, so it holds `MAX_RESOLUTIONS_PER_FIX` rationales of
  `MAX_FIX_RATIONALE_CHARS × MAX_GROWTH_FACTOR` characters each.
- **The only source.** Recovery reads the context and the records. It never
  parses a rendered payload or a remote object's Markdown, and it never
  reads `events.jsonl` or the run log.
- **Saved even with an empty plan.** A `FIX` that pushes nothing and defers
  nothing, or defers only to follow-ups it reuses (below), and a legacy
  `UPDATE_EPIC` whose progress comment was adopted (D13.7), still save
  their context before they complete. The context, not a record, is what
  makes resume journal-first.

What each phase's context holds. The entry values already in state are
referenced, not copied (D4.4):

| Phase | Validated result data | Entry values the completion checks against |
|---|---|---|
| `ANALYZE_EXECUTE` | none: the PR, HEAD, base and branch that completion persists are K1's and K2's or K3's observed results | the entry observation |
| `REVIEW` | the round, `needs_fix_round`, the structured findings in result order, and the prose sections the comment renders; K4's body must be exactly their rendering (#162); since #651, the notes of what the inline plan left out and why (`inline_notes`), reported by the step that completes the round | the review binding in state (PR, HEAD, base ref, merge base) |
| `FIX` | one resolution per open finding: the finding id, the resolution, the rationale (redacted form) and the reported `commit_sha`. A deferred finding names its follow-up's source, and never a URL: the plan position of the K5 or K6 effect that carries its marker, or `entry` for a follow-up the entry observation already holds (below) | the reviewed HEAD the fix started from (`current_head_sha`), `open_findings`, and the follow-ups handed over at entry: each open finding's own follow-up or none, and the earlier rounds' deferrals |
| `REPLAN_REEXECUTE` | the validated `historical_findings_considered` and `unique_failure_constraints` that the K7 marker renders | the `PREPARED` checkpoint |
| `UPDATE_EPIC` | the roadmap section when one is required, or none (a section that is not required is ignored, as today); the selection, either `null` (the EPIC is complete) or the validated next-issue URL | two SHA-256 digests of the EPIC body outside the roadmap markers: as the entry read before the result's launch saw it (today an in-memory value, `_epic_roadmap_at_entry`), and as the splice of the context's section into that body leaves it |

**The source of a `FIX` follow-up.** The entry observation (D4.4) records,
for each open finding, the one open issue that carries its marker, or none.
It comes from the complete open-issue listing read with `at_most_one`, as
the entry reads it today, and two such issues block before launch. Such an
issue already *is* the finding's follow-up: for example a human created it,
an older fixer created it without pushing (D13.6), or `unblock` made it
pre-existing (D9.2). Neither publishing kind can produce it again. K5
requires that no open issue carries the marker, K6 requires that the body
carries none of its block's markers, and a second copy of a marker makes
the issue unreadable to the marker scanner. A deferred finding therefore
has exactly one source, fixed when the plan is derived:

| The entry observation holds, for the finding | Source | Effect |
|---|---|---|
| its own follow-up | `entry` | none: the issue is reused as it is |
| none, and the result asks for a new issue | its K5's plan position | K5 creates the issue with the marker |
| none, and the result names a handed-over issue | that issue's K6's plan position | K6 appends the marker to that issue |

- **Reuse publishes nothing.** It has no effect record, and no block
  carries the reused marker. Another finding may still be deferred to the
  same issue: its K6 appends only that finding's marker, over a base that
  already holds the reused one (D5.5).
- **A finding with its own follow-up is resolved by reuse only.** Wave 1
  has no kind that closes an issue (D1.2). A result that resolves such a
  finding another way, or defers it to another issue, is refused through
  the correction path before any effect. The URL is the entry
  observation's. A URL in the result is at most a cross-check (D8.1), and
  never the source. An operator who wants the finding resolved otherwise
  closes the issue. The re-verification below then blocks, and the entry
  after `unblock` observes no follow-up for the finding.
- **Reuse is re-verified, never trusted.** The precondition read before the
  plan (D4.4) and the completion, once every record is `observed`, both
  read the complete open-issue listing again. The finding's marker must
  still resolve `exactly_one` to the recorded issue, which must be open, in
  this repository and not the current issue. Anything else is `BLOCKED`,
  naming the issue. It is never a write, and never another issue's URL.
  The check is a read with no record, so a crash before or after it
  repeats it, on the uninterrupted path and on resume alike.
- **Strictly validated on load.** A `FIX` context is corrupt when:
  - an `entry` source names a finding the entry observation holds no
    follow-up for;
  - a K5 or K6 source names a finding it holds one for;
  - the named record is not a K5 for that finding, or a K6 whose block
    carries that finding's marker;
  - a finding with its own follow-up is not resolved through `entry`;
  - a block carries the marker of a finding with its own follow-up.

How each phase completes from its context, once every record is
`observed`:

- **`ANALYZE_EXECUTE`** persists the PR, HEAD, base and branch from the
  observed results, as `_apply_analyze` does today.
- **`REVIEW`** runs `_apply_review`'s post-review re-read, round
  consumption, carry-forward, stagnation check and replan policy on the
  context's verdict and findings. The comment's URL is K4's observed result.
- **`FIX`** folds the resolutions into `last_fix_resolutions`, each
  rationale in its stored form. Each follow-up URL comes from the
  resolution's source: the observed result of the K5 or K6 effect it names,
  or, for `entry`, the entry observation's issue once the completion has
  re-verified it. The new HEAD is K1's observed result, or the reviewed
  HEAD when the plan pushes nothing.
- **`REPLAN_REEXECUTE`** binds the replacement under the existing
  predicates. It compares the marker's attestation with the context, not
  with the agent's stdout. Supersede and activation then run from the
  transaction journal, unchanged.
- **`UPDATE_EPIC`** runs the roadmap splice (D5.4), and then the
  next-issue verification, on the context's section and selection. Whether
  a section is required is decided before the plan, from the existing rule
  (merges pending, and an update due or the EPIC complete). A missing
  required section is refused through the correction path, before any
  effect. The splice reads the body and compares its outside bytes with the
  two digests. The digests differ only when the splice appends a new
  section:
  - equal to either: the splice proceeds as today. A body that already
    carries the section is not written again, so a splice that landed
    before a crash is never written twice;
  - equal to neither, before the write or on its read-back: the body
    changed outside the markers since the agent composed against it. As
    today, it is not written over, and the section is re-requested (D4.7).

  A read-back that shows another section is not a rejection of the input:
  `resume` runs the splice again from the context. The merge counter is
  reset only after the read-back, as today.

**D4.7 (#160).** **Re-requests after publication.** A phase's publication is
complete once every record in its plan is `observed`. An `observed` record
is terminal: no step reconciles it into another write. A controller step
after publication can still reject an input of the context. In Wave 1, two
existing rejections in `UPDATE_EPIC` do:

- the next-issue verification (bounded re-selection);
- the roadmap splice, on a body changed outside the markers (D4.6).

Either can lead to a new agent launch, a **re-request**. A re-request is not
recovery, and these rules keep the two apart:

- **It starts only from a persisted rejection.** The save that records the
  rejection also voids the rejected input in the context, and keeps every
  `observed` record. A selection's rejection is also recorded, as today, in
  `next_issue_rejections`. A re-request launches only when the context
  names a void input and every record of the plan is `observed`. A crash,
  an `intended` or `attempted` record, or a missing value never launches
  one: recovery finishes from what is persisted (D4.6).
- **It asks only for the void input.** Its prompt names the published
  objects as done, and its result is validated against a re-request schema:
  - a selection re-request carries the selection, plus a roadmap section
    whenever merges are still pending, because a `null` selection can make
    one due;
  - a roadmap re-request carries the section.

  A re-request result never carries progress text, findings or
  resolutions. A field outside its schema is refused through the
  correction path, so a re-request cannot plan an effect.
- **It republishes nothing.** The validated inputs replace the void ones in
  the context in one atomic save, and the controller step runs again from
  there. When the re-request's result carries a roadmap section, the same
  save replaces both digests, computed from the body read before its
  launch.
- **It keeps the existing bounds.** A rejected selection counts against
  `MAX_NEXT_ISSUE_SELECTIONS`, and reaching it is `BLOCKED` with nothing
  switched, as today. Which verification outcomes count as a rejection is
  unchanged. Both re-requests are made, as today, only on the operator's
  `resume`. A re-request whose result was never saved is made again under
  the existing attempt accounting.
- **No other phase re-requests.** `ANALYZE_EXECUTE`, `REVIEW`, `FIX` and
  `REPLAN_REEXECUTE` complete from their context or block. None asks the
  agent again after its effects are observed.

**Amended (#243).** A `FIX` plan may hold up to four operator-performed
records (K10), its prefix, observed one at a time and each saved as it is
observed, so a plan can be partly observed while it waits. An observed K10
is still terminal: it is never reconciled into a write, and never verified
again. It does not, however, always outlive its plan as a record. When the
operator declines the remaining actions (D5.7's amendment), the plan is
dropped and each observed K10 survives as a `verified` entry of the
outcome history, which the relaunched fixer and the next `REVIEW` receive.
That relaunch is not a re-request: no input is voided, the fixer is
launched afresh (D5.7), and no controller write of the plan was sent,
because every one of them follows the prefix. An observed K10 is the
operator's write, not the controller's.

**The crash windows,** common to every kind. §2.5 gives each kind's
concrete reads.

| Window | Record on disk | Resolution |
|---|---|---|
| **W1** before the plan and context are persisted | none | Nothing was published: no write is issued before `attempted` is saved. The step re-runs. Neither the result nor its context was persisted, so the agent is relaunched under the existing attempt accounting, and its local commit is still in the worktree. Entry reconciliation runs first, and any phase identity that differs from the entry observation is unexplained (§2.9). |
| **W2** intent persisted, write not issued | `intended` | Reconcile (D4.2). Intended end state: `observed`. Precondition holds: save `attempted`, then issue once. A body append whose target body changed is rebased in that same save, if the rebased payload passes D5.5's credential check. Otherwise `BLOCKED`, naming the object. |
| **W3** write issued, outcome unknown | `attempted` | Reconcile by identity before anything else. Intended end state: `observed`. Precondition still holds and fewer than 2 issues made: save the incremented count, then re-issue. Bound exhausted: `BLOCKED`, naming the effect and the manual step. Otherwise `BLOCKED`. |
| **W4** write landed, state not saved | `attempted` | The W3 reconciliation finds the intended end state: `observed`, with no second write. Once every record of the plan is `observed`, the phase completes from its context (D4.6). |
| **W5** read-back mismatch | `attempted` → `conflict` | The identity resolves to an object whose target, payload or state differs, or to two objects. The record becomes `conflict`, which is `BLOCKED` naming every object found. Never repaired in place, never duplicated. |

Two rules apply in every window:

- A record or a completion context never makes the controller relaunch the
  agent. A phase whose plan and context are saved completes from them
  (journal-first resume, D4.6). The one later launch a phase may make is a
  re-request (D4.7), which starts from a persisted rejection, never from a
  crash.
- Dry-run executes no effect and runs no network git. Its plan names the
  effects it would perform and any recorded effect it would reconcile.

*Rationale.* These are the replan close's rules (intent first, a bounded
attempt count, reconcile before retry), made common to every kind. Without
the entry observation, a value the agent changed during its run would become
the precondition and be adopted as the baseline.

The completion context (D4.6) is what makes journal-first resume complete.
The effect records prove what was published, but the consuming phase also
needs what was decided. A roadmap section, a next-issue selection, a review
verdict or a resolution is not recoverable from the published bytes: K8
renders none of the first two, and a rendering is not a schema. Saving the
context with the plan makes the decision exactly as durable as the writes
it leads to. A re-request (D4.7) keeps the two existing reasons to ask the
agent again, a rejected selection and a roadmap section composed against a
body that has since changed, without turning a crash into a second agent
decision.

*Rejected.*

- **Idempotency keys on GitHub writes.** GitHub's REST API does not offer
  them for these writes.
- **Retrying creates at the transport and de-duplicating later.** A second
  create cannot be undone safely, and de-duplication has to choose which
  object to keep.
- **Reading the event journal for recovery.** It is audit-only by contract.
- **An outbox table, queue or worker.** This is a single process under a
  local lock; the effects run inside the existing step.
- **Recovering completion inputs from the published objects.** A review
  comment's findings or a progress comment would have to be parsed back from
  Markdown. A rendering is not a schema, a template can change across an
  upgrade (D8.4), and K8's payload holds neither the roadmap section nor the
  selection at all.
- **Persisting the raw `CONTROL_RESULT` and parsing it again on recovery.**
  A parser changed by an upgrade would judge again a result whose effects
  had already landed, and the raw result carries unbounded and target-naming
  fields that the context leaves out.
- **Putting the result data into the effect records.** The data belongs to
  the phase, not to one write: `FIX`'s resolutions span several effects, and
  a plan with no records still needs it.
- **Relaunching the agent to regenerate the inputs.** A new result can
  disagree with what was already published, for example the same progress
  comment followed by another roadmap section or next issue, and a review
  comment whose findings no longer match the round's verdict.
- **Validating a stored rationale under the parser's bounds.** Redaction
  lengthens or shortens accepted text, so the controller would refuse, on
  resume, a context it saved legitimately, after its effects had landed.
- **Storing the raw rationale and redacting it at completion.** That
  persists a secret in the state file for as long as the phase is open.
- **Refusing credential-shaped strings in a rationale,** to make its stored
  form its parsed form. The rationale is not published (D5.3), and the
  refusal would cost the agent a correction for text no one publishes.
- **Planning a K6 for a finding whose own follow-up exists.** The marker is
  already in the issue's body, so K6's precondition fails, and appending it
  again makes the issue unreadable to the marker scanner.
- **Taking a reused follow-up's URL from the result.** That makes the
  target agent-chosen (D2.1). The entry observation names the issue, and
  the controller re-verifies it.

### 2.5 The closed Wave 1 effect-kind set (item 5)

**D5.1 (#160).** The Wave 1 set is closed at these eight kinds. #160
implements a typed operation for each one, and the phase children own the
wiring. Adding a kind later changes the persisted schema, so it is a
protocol bump; this is why the set is closed now.

**Amended (#211).** A ninth kind, K9 (the acceptance comment), is added
under that rule: one kind, one target class (the run's own issue), its own
protocol bump (D13.9). It is not a generic write kind: the agent requests
only bounded text, and the kind, target, identity and marker are the
controller's. Its write also needs an authorization (D5.6).

**Amended (#243).** A tenth kind, K10 (the operator comment on another
issue), is added under the same rule, with its own protocol bump (D13.10).
It is the first operator-performed kind (D2.1a): journaled like the
others, and never issued by the controller. It is not a generic write kind
either: the agent requests only a target issue *number*, checked against a
set the controller read itself (D5.8), and bounded text; the kind, the
target URL, the identity and the marker are the controller's.

**Amended (#414).** An eleventh kind, K11 (the takeover of the issue's
implementation PR), is added under the same rule, with its own protocol
bump (D13.11). The operator decides it by command (`unblock --take-over`)
and the controller performs it. It is not a generic body edit: its
payload is the body the command read with only the marker's owner
replaced, and its precondition is that exact body.

**Amended (#423).** A twelfth kind, K12 (the description of the run's own
PR), is added under the same rule, with its own protocol bump (D13.12). It is
the one kind that carries agent text into an existing body, and it is still not
a generic edit: the target is derived and fixed to the bound PR, the text is
bounded and policed, and everything the controller owns is kept byte for byte.
A new object, or a new way to reach one, is a further amendment.

**Amended (#434).** A thirteenth kind, K13 (the audit comment of one
automatic-recovery decision), is added under the same rule, with its own
protocol bump (D13.13). No agent requests it and no agent text is in it:
the controller writes it of its own decision, from typed values. It is the
first kind no phase plan holds. A decision is taken between steps, about a
step that failed, so its record would otherwise join, and hold up or be
completed with, the plan of the phase it is about; it is kept in the
recovery journal instead (`auto_recovery`, ADR 0012 D11 as amended), and
`effect_records` refuses it.

#### K1. Push an exact candidate (the Git publication layer, §2.6)

- **Consumers:** #161 (the implementation branch), #163 (the fix push),
  #164 (the replacement branch).
- **Identity:** the verified repository, the ref and the candidate SHA. The
  ref is one of:
  - `refs/heads/<derived branch>`, where the implementation branch is
    derived from the issue number (`branch_name_for`);
  - the bound PR's verified head ref, when its head repository is the base
    repository;
  - the replacement branch, derived as a pure function of the issue number
    and the transaction id.
- **Target:** that ref on the verified repository, through the explicit
  URL of §2.7.
- **Precondition:** the ref's expected old value from the entry observation,
  either absent or a full SHA. In addition:
  - the candidate descends from that value and from the recorded base, and
    differs from the base, all proven by D7.5's range walk over
    controller-fetched objects;
  - the ref is never the default branch.
- **Payload:** the candidate SHA, which the controller reads from the
  worktree. The agent's reported SHA is only a cross-check. The commit
  messages in the published range (base..candidate, as D7.5's walk proves
  it, never as git enumerates it) pass the content policy for commit
  messages (D8.5).
- **Completion read-back:** the remote ref, read through the GitHub client,
  equals the candidate. When the ref is a PR's head, the consumer also reads
  the PR's head SHA.
- **Windows:**
  - W2: ref = candidate → `observed`; ref = expected → push once; otherwise
    `BLOCKED` naming the branch and both SHAs.
  - W3 and W4: ref = candidate → `observed`; ref = expected → re-push within
    the bound; otherwise `BLOCKED`.
  - W5: a reported success but ref ≠ candidate → `BLOCKED` as head drift.
  - Inside the replan transaction, `BLOCKED` takes the form of the
    transaction's existing rejection path.

#### K2. Create the implementation PR

- **Consumer:** #161.
- **Identity:** the issue's `ai-implementation` marker and the derived head
  branch, in the verified repository.
- **Target:** the verified repository, base = the default branch the entry
  observation recorded, head = the derived branch.
- **Precondition:**
  - no PR in any state has the derived branch as head;
  - the complete open listing has no PR with the issue's marker
    (`at_most_one` gives zero);
  - the base is still the repository's default branch, read before the
    plan is persisted and again before anything of the plan is sent, at
    every entry that completes it: a default branch renamed or switched
    since the entry is `BLOCKED` with no PR created;
  - K1 is `observed`.
- **Payload:** a title and body. The body is the agent's validated text
  followed by a controller-rendered `Closes #n` line and the implementation
  marker, which names the record's run as the PR's owner (D9.4a). *Amended
  by #624:* the body opens with the controller's verification section of
  the candidate (ADR 0016 D6), before the agent's text, so no agent text
  precedes it (PR #655 R1-F3); it is rendered from the controller's own gate
  facts and validation records when the record is planned and saved in this
  payload, so a recovery sends the same bytes and the completion read-back
  compares them as before. It is one paragraph run under a fixed heading
  with a budget of its own (`MAX_VERIFICATION_CHARS`), and the load check
  splits it off (`split_verification`) and holds the agent's text alone to
  the parser's `pr_body` rules. Its minimal form, counts only, always fits
  that budget, so the body never goes out without it (PR #655 R2-F2). The
  agent's text may hold no line whose words are the section's heading
  (`verification_title_problem`), at the result's check and at the load
  (R2-F1). K7's body opens with the same section, rendered from the
  replacement's facts and records. K3 appends it, and K12 renders it again
  from its records (PR #655 R1-F4, R2-F1).
- **Completion read-back:** the all-states listing filtered by head branch
  shows exactly one PR, and it is:
  - open;
  - based on the default branch;
  - at head = the candidate;
  - titled and bodied exactly as the payload.

  Among open PRs, the marker resolves `exactly_one` to it. The controller
  then persists PR, HEAD, base and branch, as `_apply_analyze` does today.
- **Windows:** the generic ones. A closed or merged PR on the branch is a
  conflict and never a reason for a second PR.

#### K3. Adopt an existing PR (append markers to its body)

- **Consumer:** #161.
- **Identity:** the PR number and the issue's implementation marker.
- **Target:** the PR the entry observation recorded on the derived branch
  (`prs`), which is:
  - open;
  - in this repository, not from a fork;
  - headed at the derived branch;
  - onto the default branch;
  - without an implementation marker.

  An unmarked PR that first appears on the branch after the entry, or one
  that replaced the recorded PR, is not that PR: it is `BLOCKED` with
  nothing pushed or written, at the plan and at every re-entry, and the
  persisted plan loads only when its target is the recorded PR.
- **Precondition:**
  - the PR is still open and still onto the default branch;
  - its head equals the K1 candidate (K1 is `observed` first);
  - its body equals the recorded base and carries no implementation marker
    for the issue (D5.5).
- **Payload:** a body append (D5.5). The block is `Closes #n` and the
  implementation marker naming the record's run as the owner (D9.4a), and
  the base is the PR body. *Amended by #624 (PR #655 R1-F4, R2-F2):* the
  block opens with the controller's verification section, as K2's body
  does, which says how many lines of the base read as its heading. The base
  is a person's text, appended after and kept byte for byte, so the PR is
  not adopted, and the step blocks with the line to fix, when the base
  could hide the section (`result_parser.appended_block_problem`: a fence
  or `$$` block left open, a fence in a list item or quote, raw HTML outside
  code but a comment closed on its line and an autolink) or leaves no room
  within GitHub's limit for even its minimal form; the load check refuses
  such a plan too. D5.5's credential
  check judges the whole payload, base included.
- **Completion read-back:**
  - the body equals the payload, byte for byte;
  - the marker resolves `exactly_one`.
- **Windows:** D5.5's reconciliation.
  - A body edited before the first issue is rebased and checkpointed, then
    issued.
  - A body that differs from both the payload and the base after an issue
    is a conflict, including one that carries the block but has otherwise
    drifted.
- **Residual:** GitHub offers no conditional body update. A human edit that
  lands between the last read and the write is overwritten. The roadmap
  splice accepts the same window, and the record states it.

#### K4. Create the review round comment

- **Consumer:** #162.
- **Identity:** the `ai-review-result` marker for the bound PR, round,
  reviewed HEAD, base ref and merge base.
- **Target:** the bound PR's top-level comments.
- **Precondition:** no comment carries this round's marker at the bound
  revision. This is read at entry and again before the intent.
- **Payload:** the controller-rendered comment, built from the validated
  result:
  - the heading;
  - the binding line, from the controller's binding;
  - the findings;
  - the agent's prose sections;
  - the needs-fix line;
  - the marker, including `finding_ids`.

  The total is checked against the comment limit (D8.6).
- **Completion read-back:** exactly one top-level comment carries this
  round's marker at the bound revision, and its body equals the payload.
  Its URL is persisted as `last_review_comment_url`, the #80 handoff. Then
  `_apply_review`'s post-review re-read runs unchanged: stale detection,
  round consumption and carry-forward. It runs on the completion context's
  round, verdict and structured findings (D4.6), never on the comment's
  text.
- **Windows:** the generic ones. A second matching comment is `BLOCKED`,
  naming both.

#### K5. Create a follow-up issue

- **Consumer:** #163.
- **Identity:** the `ai-follow-up` marker for the PR and finding id.
- **Target:** the verified repository's issues.
- **Precondition:**
  - the entry observation holds no follow-up for the finding. A finding
    that has one is reused, never created again (D4.6);
  - no open issue carries the marker;
  - no issue created after a number watermark carries it. The watermark is
    persisted with the plan, and the all-states listing is read newest-first
    down to it.
- **Payload:** the agent's validated title and body, followed by a
  controller-rendered reference to the PR and finding, and the marker.
- **Completion read-back:** exactly one issue above the watermark carries
  the marker, and it is:
  - open;
  - in this repository;
  - not the current issue;
  - titled and bodied as the payload.

  The existing rule of one open issue per finding holds.
- **Windows:** the generic ones. A follow-up the controller created and a
  human closed before the save is a conflict, never a reason to create a
  second one.

#### K6. Append a follow-up marker to an existing issue

- **Consumer:** #163.
- **Identity:** the referenced issue number and the `ai-follow-up` markers
  it receives in this phase, one per finding. All of a phase's markers for
  one issue form one effect (D5.5).
- **Target:** an issue the controller handed over at entry
  (`FOLLOW_UP_ISSUES` or `EXISTING_FOLLOW_UP_ISSUES`) that is open, in this
  repository and not the current issue. A K5 issue is created in this phase,
  so it is never a K6 target in the same phase.
- **Precondition:**
  - the issue is open, and its body equals the recorded base and carries
    none of the effect's markers (D5.5);
  - the entry observation holds no follow-up for any finding of the block.
    A finding that has one is reused (D4.6), so its marker is never in a
    block.
- **Payload:** a body append (D5.5). The block is the markers, one per line
  in plan order, and the base is the issue body. Markers already in the base
  are kept: an earlier round's, and a reused finding's when the target is
  that finding's own follow-up. D5.5's credential check judges the whole
  payload, base included.
- **Completion read-back:**
  - the body equals the payload, byte for byte;
  - each marker resolves to one open issue per finding.
- **Windows:** D5.5's reconciliation, as for K3.
- **Residual:** the same as K3.

#### K7. Create the replacement PR

- **Consumer:** #164.
- **Identity:** the replan transaction id, carried by the
  `autoforge-replan-transaction` marker, and the derived replacement branch.
- **Target:** the verified repository, base = the verified default branch.
- **Precondition:**
  - no PR above the PR-number watermark carries the transaction marker;
  - no PR in any state is headed at the replacement branch;
  - K1 to that branch is `observed`.
- **Payload:** a title and body. The body is the agent's validated text,
  followed by controller-rendered `Closes #n`, the implementation marker
  (naming the record's run as the owner, D9.4a) and the transaction marker.
  The transaction marker's counts come from the validated result.
- **Completion read-back:** the existing `_bind_replacement` predicates:
  - above the watermark;
  - exactly one valid attestation;
  - the sole implementation claimant;
  - linked to the issue;
  - based on the verified default branch.

  Two checks are added: the bound HEAD equals the recorded candidate, and
  the title and body equal the payload. `verify_attestation` stays as a
  check of the controller's own rendering.
- **Windows:**
  - W3 and W4: the existing marker binding finds the PR → `VERIFIED`.
  - A human closed the new PR before binding: the existing durable rejection
    (`find_non_open_claimant`).
  - W5: a rejection through the transaction's existing path, naming both
    SHAs. It never becomes a new checkpoint.

#### K8. Create the EPIC progress comment

- **Consumer:** #160 (its first consumer).
- **Identity:** the `ai-epic-progress` marker for the implemented issue and
  PR, on the EPIC issue.
- **Target:** the EPIC issue's comments.
- **Precondition:** no comment on the EPIC carries this marker.
- **Payload:** the agent's validated progress text followed by the marker.
- **Completion read-back:** exactly one comment carries the marker (the
  existing `exactly_one`), and its body equals the payload. The roadmap
  splice, the `next_issue_url` verification and EPIC batching are unchanged,
  and take their inputs from the completion context (D4.6). The comment
  carries neither the section nor the selection, so two results with the
  same progress text publish the same comment and still complete
  differently, each from its own context.
- **Windows:** the generic ones. Two comments block before launch, as today.
  A rejected selection or roadmap section is re-requested (D4.7). The
  `observed` comment is never posted again.

#### K9. Create the acceptance comment on the run's issue (#211)

- **Consumer:** #211 (`FIX`). A REMOTE fixer may resolve at most one open
  finding per result as `acceptance_action`, with
  `{"kind": "issue_comment", "body": "<Markdown>"}`. The request names no
  target: a `url`, `issue`, `repository`, `target`, `method`, `path` or
  `command` key is refused, as is any other kind (D8.1).
- **Identity:** the `ai-acceptance` marker for (issue, PR, review round,
  finding id), on the run's issue. One marker per comment.
- **Target:** the comments of the run's `current_issue_url`, which must be
  the owner's issue. The controller derives it from state.
- **Precondition:** no comment of the issue carries the marker; the issue
  is open and in the repository of the run's PR; and the record's
  authorization holds (D5.6). A precondition that fails with nothing found
  *holds* the write: nothing is sent, the record is unchanged, and `FIX`
  blocks with a controller-rendered reason. The issue's eligibility is
  read with every reconciliation of a pending record, so it also holds the
  adoption below (PR #221 R1-F2).
- **Payload:** the controller's header line (naming the PR, the round and
  the finding, and saying the text below is the FIX agent's), a blank line,
  the agent's validated text, a blank line and the marker. Rendered once and
  persisted (D8.4); the text passes D8.2 and D8.3 at validation and again
  when the record loads.
- **Completion read-back:** the complete comment listing of the issue holds
  exactly one comment carrying the marker, and its body equals the payload
  byte for byte. Whoever posted it is irrelevant (D9.3): an operator who
  posts the exact payload has done the write, and it is adopted. It is
  adopted only while the issue is open and in the run's repository: the
  exact payload on an issue that was closed or left it is held like a due
  write, unchanged and naming the comment, so nothing later in the plan is
  sent; once the issue qualifies again, `unblock` and `resume` adopt it.
- **Plan order:** K9 is first in the `FIX` plan, before K5, K6 and the K1
  push. Nothing of the plan is sent while K9 waits, so a decline (D5.7)
  voids a plan that sent nothing, and the push stays the commit point. At
  most one K9 per plan; the plan still fits `MAX_EFFECTS_PER_PLAN`, because
  the finding K9 resolves is not deferred.
- **Windows:** the generic ones, plus the hold. An issue that stops
  qualifying between the write and its read-back holds the record too, as
  the conclusive answer it is rather than a write not visible yet: it stays
  `attempted`, `FIX` blocks with the issue's reason and says the comment
  was sent, and nothing later in the plan is sent; a write GitHub refused
  meanwhile is still a conflict (PR #221 R2-F1). A comment with the marker
  and other bytes, or two comments, is W5 (`conflict`, naming them); it is
  never declined (D5.7). A comment without the marker is not evidence. The
  observed comment is never posted again, and the next `REVIEW` receives its
  URL as data and still judges the round.

#### K10. Verify the operator's comment on another issue (#243)

- **Performer:** the operator (D2.1a). The controller never issues it,
  under any policy or approval.
- **Consumer:** #243 (`FIX`). A REMOTE fixer may resolve a finding as
  `operator_acceptance`, with `{"actions": [...]}` holding 1 to 4
  `{"kind": "related_issue_comment", "issue": <number>, "body":
  "<Markdown>"}` actions, at most `MAX_OPERATOR_ACTIONS_PER_FIX` (4) per
  result and one per (finding, target). `issue` is a JSON integer, never a
  string, URL, `#n` or `owner/repo#n`; a `url`, `repository`, `owner`,
  `repo`, `target`, `method`, `path` or `command` key is refused by name,
  any other key as unknown (D8.1). The resolution needs a rationale and
  carries no commit, follow-up or `acceptance_action`. It is refused in
  LOCAL, under `safety.acceptance_actions: off`, and in a result that also
  carries an `acceptance_action`: mixing would let a K9 write land before a
  K10 the operator then declines.
- **Identity:** the `ai-operator-comment` marker for (the run's issue, the
  PR, the review round, the finding id, the target issue), on the target.
  One marker per comment. The issue the comment is *on* is not part of the
  key, so a payload posted on the wrong issue still carries its key and is
  found there (below). Two rounds, two PRs, two targets of one finding, or
  two scheduler workers never share a key.
- **Target:** the comments of one issue of the allowed set the `FIX` entry
  recorded (D5.8), open or closed, never the owner's issue or its PR. The
  load cross-check requires the canonical URL of an issue of the run's
  repository, equal to the marker's `target`.
- **Precondition:** `{"allowed_by", "issue_body_sha256", "binding"}`:
  why the target is allowed (`issue_body`, `epic`, or both) and the digest
  of the issue body the set was read from, both as the entry observation
  records them, and the operator's binding (D5.9), `null` until one is
  made. No absence is required, because nothing is ever issued.
- **Payload:** the controller's header line (naming the run's issue, the
  PR, the round, the finding and the target, and saying the text below
  was prepared by the FIX agent for the operator to post and is only
  verified by the controller), a blank line, the agent's validated text, a
  blank line and the marker. Rendered once and persisted (D8.4); the text
  passes D8.2, D8.3 and its amendment's operator rules, link rule included,
  at validation and again when the record loads.
- **Completion read-back:** a read of the target (still an issue of the
  run's repository; closed is fine) and its complete comment listing. The
  conflict rows are evaluated first, so an exact or bound match never
  hides a conflict:

  | The target's listing holds | Decision |
  |---|---|
  | a comment with this record's key and other bytes; two with the key; a marker of another K10 of this plan whose target is another issue (a misplaced payload); an unreadable `ai-operator-comment` marker | `conflict`, naming every comment; the reason says when the bytes differ only in line endings or trailing whitespace |
  | exactly one comment with the key, byte-equal to the payload | `observed`, evidence `exact` |
  | (a binding) the bound comment, the SHA-256 of its listed body equal to the bound one | `observed`, evidence `bound` |
  | (a binding) the bound comment gone or changed | held, naming both digests |
  | nothing of the above | held: awaiting the operator |

  A target that is not found, answers as a pull request or as another
  object (transferred), or cannot be read for a conclusive reason holds
  the record, naming it. Such a hold, and one on a bound comment that
  changed, is gone or is another action's evidence, is a failed
  verification: the prefix pass saves its redacted, bounded reason on the
  still-`intended` record, which `status` shows as `verification_failed`.
  The next pass replaces it, or clears it when it finds nothing wrong, and
  a new binding clears it (PR #254 R3-F3). The observed result is
  `{"url", "comment_id", "evidence", "body_sha256"}`. Whoever posted the comment is irrelevant
  (D9.3). Markers of earlier rounds or of dropped plans carry no key of
  this plan, so they never block it.
- **Action id:** `X-` and the first 16 hex digits of the SHA-256 of the
  canonical encoding of the owner, identity, target and payload, computed
  as D5.6's `A-` id. The binding is a precondition and never changes it.
  It is recomputed wherever it is shown or used, never stored as authority,
  and `--approve-action` refuses it: there is nothing to approve.
- **Plan order:** the K10 records are the plan's prefix, in result order,
  then K5, K6 and the K1 push. At most four per plan, one identity each,
  never beside a K9. The **prefix pass** reconciles every K10 before
  anything else of the plan, read-only: it does not stop at the first hold
  or conflict, it saves each observation or conflict as it is made, and
  while any K10 is not observed it blocks with one controller-rendered
  reason naming each action, its state and its next commands, and sends
  nothing after the prefix. Nothing the controller sends therefore
  precedes an action the operator may still decline (D5.7), and the push
  stays the commit point. A K9 plan is driven as before.
- **Windows:**
  - W1: the generic one. After the plan save, `resume` runs the prefix pass
    and blocks with the same ids, with no launch.
  - W2: a read-only reconciliation; the hold replaces the issue. Each
    observation is its own atomic save, so after a crash between two of
    them the next pass re-reads only the records still pending.
  - W3 and W4 do not exist: the record is never `attempted`.
  - W5: a `conflict` is never repaired by the controller, never duplicated
    and never declined (D5.7); once the operator edits or deletes the named
    comment, `unblock` reopens it to `intended` (its attempt count is 0).
  - Drift while waiting (a push to the PR, a retarget or a base rewritten
    under its name): the `FIX → REVIEW` route reconciles each pending K10
    read-only first and records it `verified` if the operator completed it,
    otherwise `stale`.

  The observed comment is never re-verified after `FIX` completes, the
  merge gate included; the next `REVIEW` receives it as data
  (`operator-evidence.md`, with its current body) and still judges the
  round. A payload posted on an issue no record targets is not read, so it
  is not detected.

#### K11. Take over the issue's implementation PR (#414)

- **Decided by:** the operator, by command:
  `autoforge unblock --take-over <PR URL> --reason ...` on the taking run.
  Nothing else plans it: a plain `unblock`, `resume`, `run --force` and
  `epic archive` never start a takeover (D9.4a).
- **Consumer:** #414. `unblock` plans the record from its own read of the
  PR and saves it with `BLOCKED → ANALYZE_EXECUTE`, writing nothing to
  GitHub; the next step (`resume`) completes it in `ANALYZE_EXECUTE`,
  launching no agent.
- **Identity:** the PR and the issue's implementation marker naming the
  record's run. A record whose marker names another run or another issue,
  whose payload does not carry exactly that marker, or whose target is not
  the PR its run is bound to (when it is bound) is refused on load.
- **Target:** the PR the command names, read by the command, which is:
  - open;
  - in the run's repository, not headed in a fork, with a readable head
    and base;
  - for an unbound run, the one open PR the strict marker listing finds
    for the issue; for a bound run, the PR it is bound to;
  - carrying exactly one readable implementation marker, the issue's,
    naming another run or none.

  At every reconciliation the target still has to be open, in the
  repository and headed there, and the only open PR carrying the issue's
  marker.
- **Precondition:** `base_sha256`, the SHA-256 of the body the command
  read (GitHub's own text, D4.5a), and `replaced_owner`, the run that body's
  marker named (`""` for none), which is never the record's run.
- **Payload:** that body with only the marker replaced by the one naming
  this run. Every other byte is kept. D8.3's credential check judges the
  whole payload.
- **Completion read-back:** the body equals the payload, byte for byte.
  The same step then re-reads the PR and binds it only when it is open, in
  the repository and headed there, with a readable head and base, and its
  marker names this run; otherwise `BLOCKED` (`read-back-mismatch`).
  Binding records PR, HEAD, base and branch (`REVIEW` reads the merge base)
  and enters `REVIEW`. A run rebound to the PR it was already bound to
  keeps its open findings as prior findings to re-check, with its last
  result stale. Any other binding starts the review state fresh, with no
  finding, verdict or certificate of another run.
- **Windows** (`decide_replace`):
  - W1: the record is saved by `unblock`, so a crash before it leaves the
    run `BLOCKED` with nothing planned. A dry run saves nothing.
  - W2: body = payload → `observed`, whoever wrote it (D9.3); body = base
    → issue; anything else → `conflict`.
  - W3 and W4: an ambiguous reply is read back in the same step, never
    resent blind. A crash after the write landed completes on `resume`
    with no second write. A write the read-back does not show leaves the
    record `attempted` and the run in `ANALYZE_EXECUTE`; the next `resume`
    reconciles it, and a body still equal to the base is sent again within
    the bound (`MAX_EFFECT_ATTEMPTS`, 2). A write GitHub refused
    conclusively is a conflict and is not retried.
  - W5: a body equal to neither the payload nor the base, before or after
    an issue, is a `conflict` (`effect-conflict`). There is no rebase, so a
    concurrent edit is never written over. A target that stops qualifying
    (closed, a second marked PR) is a conflict too. What the PR is when the
    operator unblocks then decides (PR #460 R2-F1); see "A settled K11"
    below. On an open PR whose marker names another run or none, a plain
    `unblock` refuses and names the command, and `unblock --take-over` of
    the same PR plans a fresh K11 over the body as it is then.
  - W6: the record is `observed`, but the read-back that binds the PR
    refuses it. A marker another run wrote since blocks with `pr-owner`
    and names the command; any other refusal is `read-back-mismatch`.
    Nothing is bound. On an open PR a plain `unblock` reads it back again,
    sending nothing, and `unblock --take-over` of the same PR plans a fresh
    K11 over the body as it is then, unless the marker names this run. See
    "A settled K11" below.
- **A settled K11** (`conflict` or `observed`; PR #460 R2-F1) is decided on
  a fresh read of its PR, so no run is left with two refusals pointing at
  each other:
  - An open PR whose marker names this run needs no write. A plain `unblock`
    or `--take-over` of that PR settles the record as `observed`, and the
    phase binds or drops it on its own read. Authority comes from the
    operator's journaled record plus that read, never from the marker text
    alone (D9.3), so a marker naming this run with no K11 journaled is still
    refused. No field remembers an owner. A second marked PR refuses, as K11
    itself does.
  - A PR no longer open is not taken over. A run bound to it is routed by a
    plain `unblock` as if no K11 were journaled, and the record is dropped
    if that route enters a phase, so a merge by hand is reconciled as it
    always was; `--take-over` of it is refused and names the plain
    `unblock`. The save of that transition drops the record with the rest of
    the phase's journal, and the unblock's audit entry says so. A run bound
    to nothing has no phase to enter on it, and both forms refuse and state
    the route: reopen it, or start a new run.
  - An open PR whose marker names another run or none is unchanged: W5 and
    W6 above. So is one with no readable marker of the issue on a bound run,
    whose `--take-over` asks for the body to be repaired. A run bound to
    nothing refuses both forms there, stating that route or a new run,
    because its plain re-entry would find no marked PR at all (R3-F1).
  - Any other flag is refused until a plain `unblock` has settled the record,
    since the plan's own decisions come after the takeover.
- **Refusals,** each with nothing written:
  - `--take-over` naming a PR other than the bound one, or than the one
    the listing finds;
  - a K11 already journaled and pending (a plain `unblock` re-enters
    `ANALYZE_EXECUTE`, or the phase of the plan it is appended to, to
    finish it);
  - the run's own `ANALYZE_EXECUTE` plan, or records of a phase other than
    `REVIEW` and `FIX`, journaled: those are finished first, never
    discarded by a takeover;
  - a marker that already names this run with no K11 journaled: a bound run
    is told to unblock without the flag; an unbound one to start a fresh
    run, since a marker the run did not write hands it nothing (D9.3);
  - no marked PR, or a body without exactly one readable marker of the
    issue;
  - a run with a replan journal, which `unblock` never re-enters (D9.4a).
- **Appended to a `REVIEW` or `FIX` plan** (PR #460 R1-F1). A bound run
  that journaled its `REVIEW` or `FIX` plan and stopped before it was
  sent, as a run in flight when #414 was installed may have, keeps the
  plan: `--take-over` of its own PR appends the K11 record to it as its
  last record, with the plan's owner, and re-enters the plan's phase
  rather than `ANALYZE_EXECUTE`. The phase's next step sends the takeover
  before anything else, with the windows above, and drops the record once
  it reads back; the step's owner check then reads the PR, and the plan
  completes as journaled, each record reconciled with GitHub first. The
  takeover rebinds nothing and marks nothing stale: the plan's own reads
  of the PR decide whether it is still current, as on any entry after a
  stop. A conflicted takeover sends nothing of the plan. It is decided as
  "A settled K11" above: a plain `unblock` refuses and a second
  `--take-over` of the same PR replaces the record only on an open PR
  whose marker names another run or none. The unblock reopens none of the
  plan's records: a conflict
  of the plan is reported by its phase once the takeover is through, and
  a plain `unblock` decides it then. A plan holds at most one K11, last;
  it does not count toward the plan's record or size bounds, and its
  phase's completion context is validated against the plan alone.
- **Residual:** as for K3, GitHub has no conditional body update. An edit
  that lands between the reconciliation's read and the write is
  overwritten. D9.4a's operator procedure stops the old controller first.

#### K12. Replace the description of the run's own PR (#423)

- **Why an amendment.** D1.1 lists a PR edit as controller-only as a typed
  effect, and D5.1 closes the kinds. K3 and K11 edit an implementation PR's
  body for their own purposes (they add a closing block, or swap the owner in
  a marker), and neither carries agent text into an existing body. So
  replacing a description was **not** inside the authority model, and this is
  an amendment for this one operation. #306's proposal for comment effects
  excludes PR body edits and authorizes nothing here.
- **The operation.** A `FIX` agent resolves one or more findings as
  `pr_body_update` with the text of the new description. It supplies no URL,
  PR, issue, repository, target, method, path or command; any of them is
  refused by name. The controller derives the target (the run's bound PR) and
  everything below the text. REMOTE `FIX` only, never another phase or object.
- **Identity:** the PR URL and the implementation marker, byte for byte as the
  entry's body holds it.
- **Target:** the bound PR: open, in the owner issue's repository, not headed
  in a fork, and the one open PR carrying the issue's marker (the complete
  listing, D4.5).
- **Precondition:** `base_sha256`, the digest of the exact body the `FIX`
  entry read (`EntryObservation.pr_body_sha256`, D4.4); the reviewed HEAD, base
  and merge base; the authorization, below.
- **Payload:** `Closes #n`, the marker and every other controller marker the base
  holds, each byte for byte and in its order (`protected_pr_body_block`), then
  the agent's text. *Amended by #624 (PR #655 R1-F4, R2-F1):* between the
  two, the controller's verification section, rendered again from its
  records when the record is planned (`change_brief.k12_section`: the
  reviewed HEAD, its changed lines from the reviewed merge base read from
  the store, and the records the round's validation binding names), never
  copied from the base, whose bytes anyone who can edit the description
  could have written. It is derived from state and the store only, so the
  plan at the result's check and at its apply render the same bytes. A text
  with a line whose words are the section's heading is refused, and so is
  one too long to leave the section's minimal form room. The base qualifies only with exactly one readable
  implementation marker, for this issue and naming this run; the `Closes #n`
  line; no closing reference to another issue, which a replacement would drop;
  and no controller marker that never closes. A base that does not qualify is
  not offered: the prompt says so, and a request is a correction. The text
  obeys the published-content policy (no marker, no closing reference, no
  mention, no credential) and so does the composed body; `_cross_pr_body_update`
  splits the persisted body again at load, because a resumed write publishes
  it with no agent result in between.
- **The controller's block comes first.** Its bytes are not enough if the Markdown
  around them changes what they mean: an unclosed fence, HTML comment or `<pre>`
  in the text runs on to whatever follows it, and an unclosed `<details>` folds
  it away. CommonMark reads blocks forward, so a block already closed when the
  text begins cannot be reached from it. Validating the agent's Markdown instead
  would mean approximating a parser and refusing legitimate text; this takes no
  judgement of the text at all. What the text leaves open affects only the text,
  and the next review reads it. K2 and K7 compose their closing block after the
  agent's text, and #423 leaves them as they are.
- **Completion:** the exact body read back equals the payload at the reviewed
  binding.
- **Authorization.** `safety.pr_body_updates`: `off` refuses the resolution;
  `approve` holds the record until `unblock --approve-action B-...`; `auto`, the
  default, authorizes it by policy. The value is recorded on the record when
  the plan is saved, so a later change never widens it. The action id is
  recomputed from owner, identity, target and payload, as K9's (D5.6).
  `auto` is the default on this reasoning: the same agent's text already
  becomes the same PR's description unattended at K2 and K7, on the same trust
  and under the same content policy; the target is derived and fixed to the
  PR the run owns; and every protected byte is the controller's. The change is
  on a PR that is still to be reviewed, and the next round reads it. It widens
  nothing beyond the run's own PR. Agent text never authorizes anything.
- **Base at entry, not at plan.** The digest is taken before the fixer is
  launched, so an edit made while it ran is seen: the fixer wrote from the older
  body. `_apply_fix` then blocks with `effect-conflict`, nothing planned, naming
  both digests. A plain `unblock` launches the fixer afresh over the body as it
  is, and `unblock --rereview` asks a fresh review to judge it. An entry that
  recorded no digest (not qualified, the policy `off`, an empty review binding,
  an exact read that failed conclusively, or a `FIX` entered under protocol 14)
  offers nothing.
- **The fixer must have read what it replaces.** The digest says what an update
  would replace and proves nothing about what the fixer saw: the read context is
  bounded and redacted, a read that fails makes its file a note saying so, and
  `gh`'s print can differ from GitHub's bytes. Each launch therefore decides
  again (`_add_pr_body_view`): the update is offered only when that launch's read
  of the PR has the entry's digest and its `pull-request.md`, as written, quotes
  those bytes unchanged (`pr_body_view_problem`). That one comparison covers a
  body over the quoted bound, redacted text, the bounds on the file and on the
  directory. A failed PR or comment read, a body edited since the entry and a
  control character `gh` rewrites are refused the same way. The exact text is not
  handed to the agent to fill the gap: it may hold what the sanitizer exists to
  keep out. Under `approve` as under `auto`, the prompt says the resolution is not
  available and why, a request is a correction, and nothing is planned or written;
  the fixer can resolve the finding another way or report `blocked`.
- **Several findings.** One record per result. Findings resolved this way carry
  byte-identical text or the result is a correction: the controller neither
  composes nor orders whole-body replacements. Each counts for its own finding,
  and `pr_body_source` on each resolution names the one record.
- **Plan order:** K9 or K10, K12, K5, K6, K1. K12 comes after the prefix because
  those are what the operator can already have acted on, and before everything
  else because it may wait for the operator or be declined, which must leave no
  issue created and nothing pushed. The push is last, so a mixed fix publishes
  its commit only after the description is verified; a conflict or a hold leaves
  the candidate in the agent worktree, and the block names it. A metadata-only
  `FIX` has no K1: `head_sha` equals the reviewed HEAD and no empty commit is
  made. `validation.commands` run first, as for any plan.
- **Reconciliation** (`decide_pr_body_update`, exact reads per #328, with the
  body read last): the body equals the payload, `observed`, with no write, also
  when it already held it before any write (`changed: false`) or when the
  operator pasted it; the reviewed binding left, a conflict, and the route is
  decided by what moved (below); a body that is neither base nor payload, a
  conflict: "the PR body changed outside the plan", never rebased or written
  over; base and not authorized, held; base and authorized, written once, up to
  `MAX_EFFECT_ATTEMPTS`.
- **The read-to-write race.** GitHub has no conditional update of a PR body, so
  this is **not** a compare-and-swap. `PrBodyUpdateOp` reads the listing, the
  merge base and then the exact body last, and writes immediately after. An edit
  that lands in that window is overwritten, and GitHub's edit history keeps it.
  Every edit before that read is a conflict, as is an edit its own read-back
  sees. The window is the same one K3, K6 and K11 accept, and the two-step
  check narrows but cannot close it. Nothing claims otherwise.
- **Crash windows.** Journaled before the write (D4.1), so a resumed step reads
  first (D4.2) and completes with no fixer launched (D4.6). An answer lost after
  the write lands is observed by that read, with no second write. A lost answer
  with no landing leaves the base, and is written once more within the bound.
  A refusal from GitHub is not retried. A failed read-back fails closed.
- **Verified is not forever.** An observed record is settled and never reconciled
  again, and a human may edit the body after the save, also across a crash. So
  `_complete_fix` reads the exact body again before each later write of the plan
  and before it records the fix (`_pr_body_edit_outcome`). A body that no longer
  holds the payload blocks with `effect-conflict`: nothing is written over it,
  nothing more is sent, the fix is not recorded and the findings stay open. The
  record stays observed, because the payload was on GitHub when it was read; the
  check is repeated on every entry, so the journal needs no new transition. The
  plan's own base is no exception here: the payload is the one state that lets the
  plan finish, and that needs no second write. A failed read fails closed the same
  way, and a transient one propagates for `resume`. An edit after the last of these
  reads is not seen here: the next review reads the description as it stands.
- **What moved.** A HEAD off the reviewed one (K12 precedes the controller's own
  push), or a base or merge base off the binding, routes `FIX -> REVIEW` of the
  actual revision through `_fix_drift`, and the update is recorded `stale`. A
  verified K12 stays verified when a later record of the plan drifts: the body
  is on GitHub, and the next review reads it as it is. A closed or merged PR is
  the usual refusal.
- **Recovery.** Awaiting approval: `status` and the block name the action, PR,
  findings, expected digest, payload size and digest, the print command, and
  every way on. `unblock --approve-action` re-reads and refuses on a stale
  binding or a body off the plan, and records the approval; `resume` then
  writes with no fixer. A plain `unblock` re-enters `FIX` only when the body
  holds the exact payload, and otherwise refuses: **an unblock reason is not
  evidence, and a human edit is not adopted.** Conflict on the body: restore the
  base or set the exact payload, then `unblock`; to keep the edit,
  `--decline-action`, which drops the plan and runs the fixer again over that
  body with the decline in its prompt. A declined id is refused for the round,
  and declines share K9's and K10's bound. A decline is also refused while a K9
  or K10 ahead of the update is not `observed`, because the drop forgets those
  records, and a comment that landed or was posted before a save has no other
  record. The decision reads nothing for this: a read here would be a second
  reconciliation of K9 and K10 that has to agree with the prefix pass, and each
  of those records already has its own way on, including its own decline where it
  has one, which drops the update with the plan. `--rereview` stays refused while a
  plan is saved; declining is the way to a fresh `FIX`. Edited after it was
  verified: set the exact payload, then `unblock`, and `FIX` finishes with no
  second write and no fixer; or decline to keep the edit, recorded `declined`
  rather than `verified`. A decline is refused once a later write of the plan
  may be out, since dropping the plan would abandon it: the payload goes back,
  `FIX` finishes, and the edit can then be made again for the next review to read.
- **Evidence.** The resolution records a receipt: action id, PR, base and body
  digests, the reviewed HEAD, and `changed`. `pr_body_outcomes` keeps what became
  of each update (`verified`, `declined`, `stale`). A receipt proves bytes and
  nothing else: the next reviewer is told so, reads the current description in
  `pull-request.md` and judges it against the diff. A finding the description
  still fails to resolve is raised again, so an idempotent update resolves
  nothing by itself.
- **The title (#643).** A finding about the description often asks for an
  accurate title too, so K12 may replace the title beside the body, or the
  title alone. It is not a kind of its own, and nothing above changes for a
  record that leaves the title alone, which sends the same write as before.
  - *Request.* The `pr_body_update` object carries `body`, `title` or both,
    and nothing else. The title is validated as ANALYZE_EXECUTE's
    `pr_title` (`validate_pr_title_update`: one non-blank line of at most
    256 characters, under the published-content policy), stripped, and names
    no target. Several findings resolved this way carry the same body and
    the same title, or leave the same one out. The controller holds no title
    convention (K2 and K7 publish `pr_title` as written), so it keeps
    nothing of the old title and publishes the new one as written.
  - *Precondition.* The entry records `pr_title_sha256`, the digest of the
    title read with the body, exactly when it records `pr_body_sha256`. A
    record that replaces the title carries `base_title_sha256`, that digest,
    and a title edited while the fixer ran blocks `_apply_fix` with
    `effect-conflict`, nothing planned, as an edited body does. A record that
    leaves the title alone carries `""` and never reads the title: a human
    retitle is not its business, and no exact read of a title `gh` printed
    with a `^` is made for it (`held_pr(..., title=True)` only where the
    title is written or judged; PR #653 R3-F1). An entry that needs the exact
    read for the title alone, and cannot make it, records `pr_title_sha256`
    as `""`: the description stays on offer, the title is not. The fixer must have been shown that title,
    as it must have read the body (above): each launch offers a title only
    when its read of the PR has the entry's title digest and its
    `pull-request.md`, as written, holds that title unchanged in its header
    (`pr_view_problems`, `pr_title_view_problem`; PR #653 R1-F3). A redacted
    title, one with a control character the file escapes or `gh` rewrites,
    and one edited between the entry's read and the launch's are not
    offered, even when the title is back at the recorded bytes by the time
    the result is checked: a result carrying a title is then a correction,
    and the description alone stays on offer. The body stays bound either way: a
    title-only record is planned only over a body that qualifies (its
    marker is the record's identity), and that body must still be its base,
    since the title was written over it.
  - *Payload and write.* The payload holds `body`, `title` or both; the
    action id is computed over it as before, so the operator approves the
    exact title with the exact body. With a title, the one write is a PATCH
    of the PR carrying the title and, when replaced, the body
    (`write_pr_description`); without one it is K12's body write as before.
    GitHub's PATCH is no more conditional for a title than for a body: the
    read-to-write race above is the same window.
  - *Completion and reconciliation* (`decide_pr_body_update`,
    `pr_update_holds`): the PR holds the payload when each part the record
    replaces equals it and a body it leaves alone is still its base. Each
    replaced part that is neither its base nor its payload is a conflict
    naming its digests; a body a title-only record leaves alone that is no
    longer its base is one too. The observation adds `title_sha256` (`""`
    when the title is left alone), and `_pr_body_edit_outcome` reads both
    parts again before each later write.
  - *Recovery and evidence.* `status` shows the new title, its base digest
    and whether the body is replaced; `status --action` prints the body, or
    the title of a record that leaves the body alone. The block, the
    conflict and the Recovery steps name the title's base and payload beside
    the body's, and each step that sets the PR to the payload names exactly
    the parts the record replaces (`pr_update_set_text`; PR #653 R1-F2): a
    title-only record's step sets the title, with the description at its
    base, and never directs the description to the payload `status --action`
    prints, which is that title. Every other K12 hold, conflict, decline and
    adoption text, and each recovery step, takes its words about the PR from
    one table keyed by the payload's shape (`PR_UPDATE_WORDS`; PR #653
    R2-F1): a decline refused over a title-only payload already on the PR
    asks for the title to be changed, never the description. The receipt and `pr_body_outcomes` add `base_title_sha256`
    and `title_sha256` (both `""` when the title is left alone), and
    `changed` says whether the body's or the title's digests differ.

#### K13. Create the audit comment of an automatic-recovery decision (#434)

- **Consumer:** #434, the bounded automatic recovery rule (ADR 0012, as
  amended by #434; `src/autoforge/auto_recovery.py`).
- **Identity:** the `ai-recovery-audit` marker for the run's issue, the run
  and the decision's sequence number in the run, on the run's PR, or on its
  issue while the run has no PR (`audit_target`).
- **Target:** that object's comments.
- **Precondition:** no comment of the target carries the marker.
- **Payload:** the controller's audit text (the rule, the typed category,
  the typed evidence of the failed launch, the decision and its refusal, the
  effect, the step's and the run's budget, and that no human approved it),
  a blank line and the marker. It names no user, no issue number and no
  local path, and is redacted whole.
- **Completion read-back:** exactly one comment carries the marker, and its
  body equals the payload (the complete comment listing of the target,
  never the search API), as for K8.
- **Where the record lives:** in the decision's entry of the recovery
  journal (`state.auto_recovery`), never in `effect_records`, which refuses
  it on load. It is planned with the decision, in the save that records the
  decision and its accounting, and driven by the generic `drive` (D4.1:
  `attempted` saved before the write, an ambiguous write read back). Its
  owner is the step the decision is about.
- **Windows:** the generic ones. A crash before the decision's save planned
  nothing. A crash after it leaves the record `intended` or `attempted`, and
  the next `run`, `resume` or `step` reconciles it before it executes
  anything: a comment that landed is adopted, one that did not is posted
  within the attempt bound. A failure to read or write GitHub leaves the
  record as saved, and nothing is relaunched while it is unconfirmed. The
  record is never dropped while it is not observed, and the command that
  finds it so executes nothing until it is (R1-F5 of PR #480): a GitHub that
  cannot be read now stops that command with the phase unchanged; a
  conclusive failure, or a `conflict` (a second comment with the marker, or
  one whose body is not the payload), enters `BLOCKED`, and an applied
  `unblock` has the conflict reconciled again, its attempt count kept, as
  for a phase plan's record (ADR 0012 D11.5).
- **Owner (D9.4a; R4-F1 of PR #480):** a comment on a PR is driven only
  after the PR is read right before it, on every entry that would send it,
  and its implementation marker names the decision's issue and this run,
  as for K4. Otherwise nothing is read, persisted or sent: the run enters
  `BLOCKED` (`pr-owner`), the record kept as it was, and only the
  operator's `unblock --take-over` of the PR hands it back; the comment
  waits for that journaled takeover, which its step writes first without
  launching an agent, and is then posted once, or adopted, before anything
  else. A comment on the run's issue has no owner marker to read.

**D5.2 (#160).** **Correcting a controller-authored object in place is not a
kind.** Every payload is rendered from persisted bytes (D8.4), so the
controller has nothing to correct. A remote object that differs from its
payload is a conflict (W5), and an operator resolves it. The agent's PATCH
instruction (`review.md` :139) and its in-place edit instruction
(`update_epic.md` :35–37) go away with their phases (#162 and #160
respectively).

**D5.3 (#163).** **The `FIX` resolution reply (`fix.md` step 6) is dropped.**
It is not made a controller-rendered effect. Nothing reads it as authority.
The resolutions are already validated and persisted, redacted, as
`last_fix_resolutions`. #163 supplies the previous `FIX` round's validated
resolutions to the next `REVIEW` prompt as data, since today the reviewer
can only learn them from PR comments. Human readers keep:

- the commits;
- the follow-up issues, each linked to its finding;
- the next round's review comment.

**D5.4 (unchanged; no child).** **The existing controller writes keep their
own mechanisms:**

- merge;
- disable auto-merge;
- the replan close, receipt and compensating reopen;
- the roadmap splice.

Each is already controller-owned, durable, tested and bound to
phase-specific evidence:

- merge is bound to the reviewed HEAD, with idempotent merge counting;
- the close has its watermark, `MAX_CLOSE_ATTEMPTS` and compensation;
- the splice checks the body before and after its write.

Migrating them into effect records would add risk with no new safety.

#160 only pins with a test that the close receipt is presence-checked
(`has_close_receipt`), so a duplicate receipt is harmless.

**Amended (#283).** `merge.delete_branch` no longer passes
`--delete-branch` to `gh pr merge`, which deletes the local branch as well
as the remote one. The merge's mechanism deletes the merged PR's head
branch on GitHub itself, one `DELETE` of `refs/heads/<branch>` in the run's
repository, after the merge is verified and counted, at most once, and
never a fork's branch, the base or the default branch. It stays outside the
effect kinds (D6.3: no kind deletes a ref).

**D5.5 (#160).** **A body append is a frozen block over a recorded base.**
K3 and K6 are the two kinds whose payload contains bytes the controller did
not render: the target's existing body. Both follow one rule.

- **The block** is the controller-rendered text the kind appends. It is
  rendered once, persisted, and never re-rendered (D8.4).
- **One effect per target.** All of a phase's appends to one object form
  one effect, whose block carries every marker for that object in plan
  order. Two findings deferred to one existing issue are one K6 effect with
  two markers. They are never two effects composed over the same body,
  where the second write would drop the first marker.
- **The base** is the target's body as read in the precondition read
  before the plan is persisted (D4.4). Markers already in it stay in it:
  an earlier round's, and a reused finding's (D4.6).
- **The payload** is the base, a fixed separator that #160 defines, and
  the block. The record holds the full payload, the block, and a SHA-256
  digest of the base. A payload over the target's body limit (D2.4) is
  refused before the plan is persisted, as `BLOCKED` naming the object.
- **Credential check.** The base holds bytes no agent wrote, so D8.3's
  field checks never judge them. The whole payload (base, separator and
  block together) must be redaction-invariant: `redact` returns it
  unchanged. The check runs on the composition, never on the parts one by
  one, because a pattern can span the separator (D8.3). It runs before the
  plan is persisted, and again on every rebase, before that rebase's save.
  A payload that fails it is never persisted, issued or logged. No reason
  or event line quotes the matched text or the body it was found in,
  redacted or not: the refusal names the object and the redactor's pattern
  class only.
  - **Before the plan:** `BLOCKED`, naming the object, as for an oversized
    payload. No plan, record or completion context is saved.
  - **On a rebase:** the rebase is not allowed. The record becomes
    `conflict` (below), still holding its earlier payload, which passed
    this check when it was saved.

  The refusal is neither a correction nor a redaction. The agent did not
  write the base and cannot change it. The operator removes the string
  from the body, and treats the credential as exposed.
- **Only the credential check judges the base.** D8.2's marker-opener
  refusal and D8.3's closing-keyword and mention rules judge agent text,
  never the base. The base legitimately carries controller markers, such as
  an earlier round's `ai-follow-up` markers or a reused finding's (D4.6).
  Its other bytes are already published on the target, and the append
  sends them unchanged.
- **Precondition:** the target's body equals the base, by digest, and
  carries none of the block's markers. The kind adds its own conditions
  (K3, K6).
- **Completion:** the body equals the payload, byte for byte.

Reconciliation reads the body and decides as follows. It refines W2–W5 for
these two kinds:

| Record | Body read now | Decision |
|---|---|---|
| `intended` or `attempted` | equals the payload | `observed` |
| `intended` or `attempted` | equals the base, attempt bound not exhausted | save `attempted` with the count incremented, then issue the persisted payload |
| `intended` | equals neither; the target still meets the kind's other conditions and carries none of the block's markers; the rebased payload passes the credential check | **rebase**, then issue (below) |
| any | anything else | `conflict`, naming the object |

- **A rebase** is one atomic save. It replaces the payload with the body
  just read followed by the persisted separator and block, replaces the
  base digest with that body's, and moves the record to `attempted` with its
  count incremented. The new payload is issued only after that save.
- **A rebased payload that fails the credential check** falls to the last
  row. The `conflict` save keeps the record's earlier payload and base
  digest. It saves nothing taken from the body just read, and its reason
  names the object and the pattern class.
- **A rebase is allowed only from `intended`.** No write has been issued
  then (D4.1), so the record still describes everything sent, which is
  nothing. After the save, the journal holds the exact bytes of the one
  write that follows, and a crash at any point reconciles against them.
- **From `attempted`, a body that equals neither the payload nor the base
  is a conflict.** The controller cannot tell a write that landed and was
  then edited from one that never landed, and it does not guess.
- The rebase consumes an attempt, so the bound of D4.3 also bounds rebases.

*Rationale.* The eight kinds are exactly the agent writes that must move;
the inventory has no others. A closed set keeps the effect layer from
becoming a general write channel. Dropping step 6 and in-place correction
removes two places where agent text could be republished under the
operator's identity.

For body appends (D5.5):

- **The journal must hold every byte sent.** Recovery compares the target
  against the bytes actually issued, so a composition over a new base is
  checkpointed before it is issued, and never reconstructed afterwards.
- **A rebase only from `intended`** is the one case where the controller
  knows that nothing was sent. It turns a benign human edit made while the
  run was stopped into a normal write instead of a block.
- **One effect per target** removes ordering between effects. Each write
  replaces the whole body, so two effects on one body would either drop a
  marker or make one effect's base depend on another's completion.
- **The base is checked, not trusted.** Its bytes are already public, but
  the payload that holds them is persisted, and D2.4 stores no credential.
  Recovery also compares the target against the payload byte for byte.
  Only a refusal keeps both: the state holds no credential, and the stored
  payload stays exactly the bytes sent.

*Rejected.*

- **A generic "GitHub write" kind** carrying a method, a path and a body.
  That is a command language.
- **Making the step-6 reply a ninth kind.** It widens the published surface
  for text nobody consumes.
- **Making in-place correction a kind.** It would need its own precondition
  over the controller's earlier write and its own conflict rules, for a
  case that rendering from persisted bytes removes.
- **Migrating the existing writes now.** That is churn with no new safety,
  and #160's non-goals exclude it.
- **Re-reading the body and appending at write time without a checkpoint.**
  The published bytes would then differ from the journal, and a crash after
  the write could not be reconciled.
- **Freezing the payload and blocking on any body change.** It blocks a run
  on a benign edit made while no write was in flight, which is the case a
  rebase handles safely.
- **One effect per finding, chained on one issue.** Each effect's base
  would be its predecessor's payload. That adds ordering and a dependency
  between records for no gain over one effect per target.
- **Redacting a credential-shaped string in the base.** Either the
  controller publishes a human's body altered under the operator's
  identity, or it stores a payload that differs from the bytes it sends,
  and recovery can no longer compare the target with them.
- **Refusing the base through the correction path.** The agent did not
  write the base and cannot change it, so the correction would cost
  attempts and end in the same block.
- **Applying the agent-text policies to the base.** The marker-opener
  refusal would refuse every base that carries an earlier round's marker,
  which K6 must keep. The closing-keyword rule would refuse a human's PR
  body that already says `Closes #n`, which K3 adopts as it is.

**D5.6 (#211).** **K9's write needs an authorization, recorded with the
record.** `safety.acceptance_actions` is `off`, `approve` (the default) or
`auto`, and its value at plan time is recorded in K9's precondition:

- `auto` records `authorization: policy` with the record's own action id
  approved. The comment is published during the `FIX` step, with no human.
  This matches K5's exposure (agent text published on the run's
  repository), so it is configuration only, with no per-invocation flag.
- `approve` records `authorization: operator` and no approval. The step
  blocks before sending anything; `unblock --approve-action <id>` records
  the approval and `resume` publishes.
- `off` refuses the resolution through the correction path.

The **action id** is `A-` and the first 16 hex digits of the SHA-256 of a
canonical encoding of the record's owner, identity, target and payload. It
is recomputed from the record wherever it is shown or used, and never
stored as authority. An approval stores the id it approved, and a record
whose stored id is not its recomputed id fails to load: an approval cannot
outlive a change to the bytes or the target it approved. An `attempted`
record without a matching approval fails to load too. A persisted
authorization is never widened by a later configuration change; an
unapproved record under `off` still blocks, naming the setting.

An approval authorizes exactly one K9 write of the persisted bytes to the
run's issue. It grants no agent any capability, credential or tool
permission, and it is not an interaction approval (D1.3, §4).

**D5.7 (#211).** **Declining an unsent acceptance action.** `unblock
--decline-action <id>` is allowed only while K9 is `intended`, unapproved,
and its identity read finds nothing, and only while the PR is still at the
reviewed HEAD, base and merge base. Nothing of the plan was sent then, so
the plan and its context are dropped and `FIX` is entered afresh: the fixer
is relaunched at `resume`, under the existing attempt accounting, with the
declined id, finding and the operator's reason in its prompt. The same text
for the same finding is the same id, so a result that requests it again is
refused through the correction path. A decline does not advance the review
round, so the round's declines are kept for as long as the round is: the
bounded outcome history drops earlier rounds' entries, never one of them
(PR #221 R3-F1). They are bounded per round instead, below the history's
bound: once a round holds `MAX_DECLINES_PER_ROUND` (16) declines, a result
requesting any acceptance action of that round is refused the same way, so
the run fails closed (no comment, the finding resolved another way) rather
than forgetting a decline.

*Rationale.* This is not a D4.7 re-request: nothing was published, so no
`observed` record is kept and no void input is re-asked for; it is the
fresh entry the existing "OPEN with a persisted `FIX` plan" unblock row
would make if the plan had never been saved. D4.6 is untouched: a plan with
anything sent is completed from its context or blocks. Hence a decline is
refused once the marker is on the issue (adopt it, or remove it first) and
a `conflict` is repaired, never declined.

*Rejected.*

- **A new waiting phase or status.** `BLOCKED` already means "the safe
  next step needs a human", keeps the saved plan and has the one operator
  exit that completes `FIX` from the journal. A waiting phase would
  duplicate those edges and blur §4's split between effect and interaction
  records.
- **Treating the operator's reason as evidence.** A plain `unblock` with an
  action waiting re-enters `FIX` only when the exact payload is on the
  issue; otherwise it is refused and the state is left byte-identical.

**Amended (#243).** `unblock --decline-action` also declines operator
actions (K10), and may repeat for them (`X-` ids only; an `A-` id is
declined alone). A K10 plan may be partly observed, so the rule is
extended:

- **When.** The PR is at the reviewed HEAD, base and merge base; each
  named record is pending; no record of the plan is in `conflict` (a
  conflict is repaired, never declined, and dropping the plan would discard
  it silently); and across every target's complete listing no key of a
  record not yet observed, no misplaced marker of the plan and no bound
  comment now verifiable appears. Every pending record's target is read
  first, named or not (PR #254 R4-F1). A target that is not found holds no
  marker; any other read failure, and an answer for another object or
  another repository (a transfer), refuses, naming the action and the
  target, and a transient one propagates. The rationale's "a decline is
  refused once the marker is on the issue" thus applies to the records not
  yet observed only: an observed K10 is no reason to refuse. A key left on
  GitHub for a record the decline drops would wait to conflict with a
  later request; the refusal says to run a plain `unblock` and `resume`
  first, so the comment is saved, or to remove it.
- **What, in one save.** The plan and its context are dropped; each
  observed K10 becomes a `verified` outcome (D4.7's amendment), each named
  one `declined` with the operator's reason, and each other pending one
  `withdrawn`, which may be requested again. `FIX` is entered afresh, and
  at `resume` the fixer is relaunched with the round's declined actions and
  this PR's verified operator evidence in its prompt. D4.6 is untouched:
  K5, K6 and K1 follow the prefix and were never sent.
- **Re-requests.** The same text for the same (finding, target) is the
  same id, so a declined one requested again is a correction. A (finding,
  target) with a `verified` outcome in the round is never requested again;
  the outcome is carried into the `operator_evidence` of whatever
  resolution the finding gets.
- **One bound.** `MAX_DECLINES_PER_ROUND` (16) counts the round's
  `declined` entries of the acceptance and the operator outcome histories
  together; a withdrawal is not counted. A decline that would pass it is
  refused, and a result requesting an acceptance or operator action of a
  round at the bound is a correction. The operator outcome history is
  bounded at 80, at least `(MAX_DECLINES_PER_ROUND + 1) ×
  MAX_OPERATOR_ACTIONS_PER_FIX` (68), so one round always fits, and its
  pruning never drops an entry of the round being fixed.

A plain `unblock` with a K10 not yet observed re-enters `FIX` only on
progress (a pending record now observable, or a recorded conflict that no
longer reproduces; a new conflict is not progress) or on drift. Otherwise
it is refused, naming each pending action, and the state is left
byte-identical: a reason, a URL in prose, a checkbox or an unbound comment
is never evidence. With every K10 observed, the existing "OPEN with a
persisted `FIX` plan" row decides.

**D5.8 (#243).** **K10's targets: an allowed set read at entry.** The
`FIX` entry reads the run's issue once, through the controller's client,
and records the issues an operator comment may target, never from the
result:

- the issue numbers its **body** references (`#n`, or an issue URL of the
  run's repository; another repository's URL is ignored), in order of
  first mention, without the run's issue and PR, at most
  `MAX_LISTED_ISSUES` (60);
- plus the run's EPIC, when it is an issue of the run's repository;
- never the run's own issue (that is K9) or its PR.

The set is persisted in the entry observation as `operator_targets`
(`{"numbers", "allowed_by", "issue_body_sha256"}`) in the save that charges
the launch (D4.4), so a relaunch of the entry offers the same set. It is
absent under `safety.acceptance_actions: off`, in LOCAL, for an entry
observed under protocol 10, and when the run's issue cannot be read
conclusively (a transient read failure propagates before the launch); no
target is then offered. The prompt's target list is rendered from the
persisted set and the result is checked against it, so an issue-body edit
during the fixer run cannot make the two disagree. At result check, before
the plan save, each requested target is read:

| Outcome | Result |
|---|---|
| not in the set; a (finding, target) already verified in the round; answers as a pull request; not found | correction, naming the number and the rule |
| an issue of the run's repository, open or closed | accepted |
| a transient failure | propagates; nothing is saved |
| any other conclusive failure (transferred, permission, another repository) | `BLOCKED`, naming it; nothing of the result is saved |

Each record keeps `allowed_by` and the body digest, and the completion
context loads only when they equal the entry's set. A later edit of the
run's issue body changes nothing for the plan; `unblock` says the body
changed, and `REVIEW` judges against the current issue.

*Rationale.* The issue body is the run's specification and the EPIC its
parent: the places an acceptance criterion can name another issue.
Comments, the PR body and finding text are writable by agents, reviewers
and anyone who can comment, so they never widen the set. A number checked
against a controller-read set leaves the agent nothing to inject.

*Rejected.*

- **Any issue of the repository.** Agent text would choose where the
  operator posts.
- **A URL in the request, or agent-proposed evidence URLs.** Another
  target-injection surface; the fixer cannot read target threads anyway.
- **Re-reading the set at result check.** A body edited during the fixer
  run would make the prompt's list and the check disagree.

**D5.9 (#243).** **Operator-bound evidence and its limits.** `unblock
--bind-evidence X-… <comment URL>` (repeatable, one pair per pending
action) binds an existing comment as a pending K10's evidence, under five
rules checked by fresh reads:

1. the URL parses as an issue-comment URL of the run's repository;
2. GitHub places the comment on the record's target, compared canonically,
   and the target's complete listing holds the same comment id; the digest
   is taken from the listing's body;
3. that body carries no controller marker, except an `ai-operator-comment`
   marker of this run's issue and PR for the same target with a key that
   is no record's of the plan (an earlier round's payload). A comment with
   the record's own key is exact evidence or a conflict, never bindable;
   one with the key of another record of the plan is that record's exact
   evidence or conflict, observed or not yet, and never bindable either
   (PR #254 R2-F1);
4. no other record of the plan is bound to it or observed on it, and no
   action of the round was verified on it before a decline dropped its plan;
5. the record is `intended`, not in conflict, and the PR is still at the
   reviewed HEAD, base and merge base (drift refuses it as stale).

Every pending action's target is read first, named in the command or not:
a target that cannot be read conclusively refuses the binding, naming the
action and the target, and a transient failure propagates; a target that
is not found or answers as another object refuses only a pair that names
its action (PR #254 R2-F3).

The record's `binding` stores the canonical comment URL, its id and the
SHA-256 of its body, in the unblock's save; binding the same comment with
the same digest again is no progress, and refused. `resume` verifies it in
the prefix pass, and the evidence is `bound`.

One comment verifies one action, at verification as at binding: the prefix
pass, a plain unblock's read-only reconcile and drift's never record a
comment for an action when another action of the plan is observed on it,
when it carries another record's marker, or when it was verified for
another action of the round. Such a binding holds, naming the other action,
and such an exact payload is a conflict naming it. A plan in which two
records are observed on one comment fails to load.

The two evidence classes prove different things, and every consumer
(`status`, `last_fix_resolutions[].operator_evidence`,
`operator-evidence.md`) says which:

- **exact:** the requested bytes are on the target, in the one comment
  carrying the action's marker;
- **bound:** only that the comment the operator chose is on the target,
  unchanged since it was bound. The controller never compares it with the
  requested text, and labels it "operator-bound; adequacy not verified by
  the controller".

Neither proves the note is adequate: `REVIEW` judges that, from the
comment's current body. A bound comment edited or deleted before it is
observed holds the record, naming both digests; after it is observed, a
change is reported to the next `REVIEW` as data and reopens nothing.

*Rejected.*

- **Controller heuristics for "equivalent" comments.** That is semantic
  guessing; a binding is explicit and digest-pinned.
- **Normalizing line endings or whitespace before comparing.** It adds a
  second equality beside K9's exact bytes. Exact evidence stays exact; a
  conflict reason names a whitespace-only difference so the operator can
  repair it. #243's M2 prerequisite, the byte-fidelity capture
  (`tests/fixtures/operator_comment_fidelity/capture.json`, replayed by
  `tests/test_operator_comment_fidelity.py`), supports this: a payload
  posted through the documented pipe came back from the complete listing
  byte for byte, and a web paste did not.
- **Treating an unblock reason, a URL in prose, a PR checkbox or a comment
  on the run's issue as evidence.** That is how PR #242's run was unstuck
  without anything being verified.

### 2.6 The Git publication layer (item 6)

**D6.1 (#160).** A push is a kind (K1) in a narrower **Git publication
layer**. It is not a GitHub API effect. It shares the effect records,
stages, bound and reconciliation, but it has its own transport (§2.7) and
its own rules:

- an exact SHA to an exact controller-derived ref (K1);
- compare-and-swap against the expected old value, either "absent" or the
  last observed head, through the push lease;
- never the default branch;
- never a non-fast-forward in Wave 1;
- ancestry and the published range proven from re-hashed
  controller-fetched objects, with GitHub deciding where the range ends
  (D7.5).

**D6.2 (#160).** **The lease is not the fast-forward check.** A lease that
holds still permits a non-fast-forward update. The controller proves,
before the push, that the candidate descends from the expected old value
(D7.5). It refuses the push otherwise, and the refusal names both SHAs.

**D6.3 (#160).** **There is no force, no delete and no history rewrite.** No
kind deletes or rewinds a ref.

**D6.4 (#160).** **Fetched revisions live as objects only.** The controller
fetches into the shared object store and creates or moves no local ref:
the `premerge.py` precedent, now through the hardened transport. The
authority for a fetched revision is the SHA the controller recorded in its
own state, read as that SHA's own bytes (D7.5).

- An object that is missing when the controller needs it (pruned by
  `git gc`, for example) is fetched again immediately before the check.
- A check that still cannot find it fails closed. It is never read as "not
  an ancestor, so allowed".

Each phase child fetches, before launch, the revisions its prompt names:

- #161: the default branch, and the remote branch head if one exists;
- #162: the bound HEAD and merge base;
- #163: the reviewed HEAD;
- #164: the verified default branch.

*Rationale.* A push differs from an API write. Its identity is a ref value,
its precondition is a lease, and its safety depends on the ancestry of
commits GitHub does not hold yet, which no API write can check.
Objects-only fetches keep AutoForge from owning any ref lifecycle that the
operator would have to clean up (AGENTS.md "Runtime model"). They also
compose with Wave 2A's strict object import (#168), because nothing ever
trusts a ref.

*Rejected.*

- **One layer for API writes and pushes.** Pushes need ancestry and lease
  semantics that API writes do not have.
- **A controller-owned ref namespace** (`refs/autoforge/…`). In Wave 1 the
  shared refs are agent-writable, so such refs could never be trusted, and
  they add a lifecycle the operator would see.
- **Allowing non-fast-forward pushes with a lease.** That is a history
  rewrite, which no Wave 1 phase needs.

### 2.7 Controller-side git hardening (item 7)

**D7.1 (#160).** Every controller network git operation, fetch and push
alike, runs in a **controller-owned git context**. No repository state the
agent can write steers or runs anything. The context has these parts:

- **Its own git directory.** A minimal git directory that the controller
  creates for the one operation and removes after it. It has no hooks and a
  configuration the controller wrote, which disables automatic gc and
  maintenance. `GIT_OBJECT_DIRECTORY` points at the shared object store, so
  fetched objects land where the worktrees read them and candidates are read
  from there.
- **No other configuration.** Repository, worktree, global and system
  configuration are not read: `GIT_CONFIG_NOSYSTEM`, an empty global
  configuration, and no `GIT_CONFIG_*` taken from the operator's
  environment. Hooks are additionally disabled at command-line precedence.
- **An explicit environment.** The child gets only the controller's
  standard proxy and CA variables, the locale and `PATH`, never the
  operator's whole environment.
- **An explicit HTTPS URL,** built from the verified repository identity and
  the host the controller's `gh` is authenticated to. `origin`, `pushurl`,
  `insteadOf` and SSH settings are never consulted.
- **The credential from the controller's own authenticated `gh`.** It is
  supplied through a mechanism #160 verifies against the installed `gh` and
  `git`, for example `gh`'s git credential helper named at command-line
  precedence. The credential never appears in argv, a URL, the environment
  of any other process, a log or state.

**D7.2 (#160).** **The rule applies to the existing pre-merge fetch.**
`fetch_pr_head` moves onto the same context. It currently takes `origin` and
its transport settings from the shared configuration, so a planted `pushurl`,
`insteadOf` rewrite or `core.sshCommand` could steer it. A network fetch can
also trigger automatic maintenance and run a planted `pre-auto-gc` hook with
the controller's environment.

**D7.3 (#160).** **Every other controller git process** runs through the
executor (ADR 0002 unchanged) with:

- hooks and the file-system monitor disabled at command-line precedence;
- an environment that carries no GitHub or git credential.

This covers `rev-parse`, `merge-base`, the one-time `worktree add`, and the
`read-tree` / `checkout-index` export. A program that repository
configuration can still make such a process run, such as a filter driver
during the export, therefore runs with no more authority than the agent
itself. The export's byte fidelity under filters is #171's (Wave 2B) and is
not decided here. Every one of these processes that reads an object by SHA
also follows D7.5.

**D7.4 (#160).** The controller's `gh` invocations name the repository
explicitly (`--repo`, or an API path) and never resolve it from a git
remote. `gh` is invoked with no working directory inside a worktree.

**D7.5 (#160).** **A SHA reads as its own bytes.** Every controller git
process that reads an object by SHA reads the object stored under that
SHA, never a substitute that agent-writable state supplies. The rule
covers:

- object existence checks (today's `commit_is_local`);
- K1's ancestry and fast-forward checks (D6.2) and its published range and
  commit messages (D8.5);
- every tree the controller derives from a commit, the pre-merge export
  (D7.2) and the one-time `worktree add` checkout;
- the network fetch and push of D7.1.

Reads of a ref, such as the worktree's `HEAD` for the candidate or the
operator checkout's `HEAD` and branch for the anchor check, read no object
and are unchanged.

**No substitution.** Git honours four kinds of substitution state. In Wave 1
an agent can write all four, and each changes what a SHA reads as without
changing the SHA:

| State | Where | What it substitutes | Excluded by |
|---|---|---|---|
| replacement refs (`refs/replace/*`) | common dir | a whole object: parents, message or tree | `--no-replace-objects` and `GIT_NO_REPLACE_OBJECTS=1` |
| the graft file (`info/grafts`) | common dir | a commit's parents | a controller-owned git directory, which has none |
| the shallow file (`shallow`) | common dir | a commit's parents, cut off | a controller-owned git directory, which has none |
| the commit-graph (`info/commit-graph`, `info/commit-graphs/`) | shared object store | parents and root tree, read without the commit | `core.commitGraph=false` at command-line precedence |

No one switch is enough. Measured with git 2.55.0 in an isolated
repository: `--no-replace-objects` still honours a graft file and a forged
commit-graph, and a private git directory still reads a forged
commit-graph from the shared object store. So the rule needs all three
mechanisms:

- **Every such process** runs with replacement objects disabled and the
  commit-graph off, both at command-line precedence.
- **Every process that reads parents** runs in a per-operation
  controller-owned git directory, as D7.1 defines it, with
  `GIT_OBJECT_DIRECTORY` pointing at the shared store. That directory has
  no refs and no graft or shallow file. These processes are the commit
  reads of the range walk below, which proves ancestry and the published
  range, plus the network fetch and push, which run there already (D7.1).
  The network operations hold the credential and the local reads do not.
- **Tree reads** (the pre-merge export and `worktree add`) keep the
  repository they use today. Graft and shallow state change parents only,
  never a tree. The configuration-driven conversions of the export are
  #171's (D7.3).

**Verified bytes for every decision.** Git does not re-hash every object it
reads, and in Wave 1 an agent can rewrite the object store's files
directly. A decision therefore reads only commits whose ids the controller
recomputes from the bytes git returned, in the object format of the
recorded SHA (40 or 64 hexadecimal digits), never in a format read from
agent-writable configuration. A commit whose bytes hash to its id is
*authenticated*, and so are the parent links those bytes name.

- **The range is proven, not enumerated.** Git decides which commits Y..X
  holds by also reading Y's ancestors, which lie outside the range, and a
  re-hash of what git returns never sees them. Measured with git 2.55.0
  and every switch above applied: base B has parent A, and the candidate C
  merges B with a side commit H. When A's loose object is rewritten to
  claim H as a parent, `rev-list B..C` returns C alone. C re-hashes
  correctly and names B as a parent, yet the authentic B..C holds H as
  well. The controller therefore computes the range itself and takes no
  range from git:
  - **Inclusion follows authenticated links only.** The controller walks
    from X through the parent links of authenticated commits. Every commit
    the walk reaches is in the range unless the next rule stops it there.
  - **Exclusion is GitHub's word only.** The walk stops at a commit, and
    leaves it out of the range, only when it is Y itself or GitHub reports
    it in Y's history. GitHub holds Y's authentic history, and it
    re-hashed every object it holds. The controller asks through
    `github.py` with the repository named (D7.4), comparing Y as the base
    with the commit as the head. The commit is in Y's history exactly when
    it is ahead of Y by no commit, which GitHub reports as `behind` or
    `identical`; measured against the live API, any other commit is
    `ahead` or `diverged`. A commit GitHub does not hold, such as one the
    agent made since the fetch, is "not found" (HTTP 404). That is no
    transient failure, and it counts as "not in Y's history".
  - **Nothing below the range is read.** The walk never reads the parent
    links of a commit it excluded, so no rewritten ancestor of Y can shrink
    the range. A withheld or rewritten object can only enlarge the range or
    fail the walk, never hide a commit from it.
- **Ancestry.** "X descends from Y" holds only when the walk for Y..X
  reaches Y. On a path from X that leads to Y, every commit before Y has Y
  as an ancestor, so GitHub cannot report it in Y's history, and the walk
  cannot stop on that path before Y. D6.2's fast-forward check is the same
  walk with the expected old value as Y.
- **Bounds and failure.** #160 fixes a bound on the commits the walk
  reads, and each GitHub read keeps `_run_gh`'s bounded transient retry
  (D4.3). Each of these fails closed and is never read as "allowed":
  - a walk over the bound;
  - an id mismatch;
  - a commit the walk needs that is still missing after D6.4's re-fetch;
  - an ancestry answer GitHub has not given when the read retries run out;
  - a walk that never reaches Y.
- **Messages.** D8.5 reads the message of every commit in the proven range
  from the same authenticated bytes.
- **Trees.** A tree id the controller derives from a commit comes from that
  commit's re-hashed bytes. The bytes of the trees and blobs the pre-merge
  export writes are proven by #171's hash-back (Wave 2B), which already uses
  §2.7's hardening; until it lands, Wave 1 guarantees the export no
  substitution, not byte integrity.

Beyond these reads, the integrity of the shared store is not a Wave 1
guarantee (§2.11). GitHub re-hashes every object a push sends, and a whole
store the agent cannot write is Wave 2A's private object directory and
strict import (#166, #168).

*Rationale.* Neutralising the shared configuration key by key is a deny
list: every key that is missed is a hole, and new git versions add keys
(`include.path`, `includeIf`, `url.*.insteadOf`, `http.*`, `core.sshCommand`,
credential helpers). A private git directory with no global or system
configuration is an allow list by construction. Creating it for each
operation leaves no persistent private state to drift or to plant into.

D7.5 has three layers, because hardening configuration does not cover
object interpretation:

- **Re-hashing makes each decision a proof.** An ancestry chain, every
  parent link that puts a commit in the published range, and every commit
  message are read from bytes that hash to the ids the controller holds. A
  substituted or rewritten commit fails the comparison, whichever mechanism
  supplied it.
- **GitHub's history decides where the range ends.** Leaving a commit out
  is the one decision a local re-hash cannot prove, because it rests on
  Y's ancestors, which the range does not contain. GitHub holds them
  authentically, so a rewritten ancestor in the shared store is never
  consulted.
- **No substitution keeps the rest honest.** Every tree read is git's
  answer, and no re-hash checks it; the substitution switches keep that
  answer about the named SHA. For the walk, they keep an operator's own
  replacement refs from failing it on an id mismatch.

The proof is cheap: the walk reads only the commits of the published range,
and it asks GitHub one question for each commit it reaches other than Y.

*Rejected.*

- **`-c` overrides on the shared configuration.** That is a deny list
  (above).
- **A persistent private git directory with a drift check.** It has a
  window between the check and the use, and it is state to maintain.
- **Reusing `origin` and SSH transport.** Both honour `~/.ssh/config`, the
  SSH agent and repository configuration.
- **Exempting the pre-merge fetch** because it predates the effect layer.
  It has the same exposure.
- **`--no-replace-objects` alone.** A graft file and a forged commit-graph
  still change parents (D7.5).
- **Blocking when substitution state exists.** The operator may keep
  replacement refs or grafts of their own, and git's maintenance writes a
  commit-graph by itself. The controller must ignore that state, not
  refuse it, and a check followed by a use leaves a window.
- **Trusting git to verify object ids.** Git re-hashes only some of the
  objects it reads, and which ones depends on the command and its version.
- **Re-hashing the commits git enumerates in the range.** Git chooses what
  to omit by reading Y's ancestors, which that re-hash never sees, so one
  rewritten ancestor hides a commit (above).
- **Walking Y's history locally to decide exclusion.** A re-hash would
  authenticate every link, but proving that a commit is *not* in Y's
  history needs all of that history or generation numbers. The
  commit-graph that would supply generation numbers is agent-writable, and
  commit dates are no proof: the agent writes its own commits' dates.
- **Stopping the walk at commits the remote already holds.** A side commit
  on another branch is on the remote but not in Y's history, and merging
  the candidate still brings its message onto the default branch (D8.5).

### 2.8 `CONTROL_RESULT` evolution (item 8)

**D8.1 (#160).** **Requested content is bounded data.** Titles, bodies,
prose sections, structured findings, follow-up text and progress text are
rendered into controller templates. Fields that name targets the controller
can read for itself are either removed or kept as cross-checks only:

- PR, comment and replacement URLs;
- branch names;
- the replacement and new-head SHAs.

The cross-check form is the issue URL, the candidate SHA and `round`. A
cross-check that disagrees is a correction, never a retarget. Each phase
child changes its own phase's schema and bumps the prompt version in its
own PR.

**D8.2 (#160).** **Controller marker openers are refused** in every agent
text field: both `<!-- ai-…` (`CONTROLLER_MARKER_OPEN_RE`, extended where
needed) and `<!-- autoforge-…` (the replan markers). Today's opener pattern
covers only the `ai-` prefix.

**D8.3 (#160).** **The published-content policy, applied at validation:**

- **Credential-shaped strings: refuse, never redact.** A field is refused
  when the run-log redactor (`redaction.py`) would change it. The agent is
  asked through the existing correction path, bounded by
  `max_correction_attempts`. A refusal message names the field and the
  pattern class, never the matched text.
  - **Each payload is also judged whole,** once it is rendered and before
    the plan is persisted. Fields that pass one by one do not make a
    payload that passes, because a pattern can span a field's end and the
    text rendered after it. An agent body that ends in `GITHUB_TOKEN=`
    passes alone, but in a K2 payload the redactor takes `Closes`, the
    first word of the line rendered after it, for the token's value.
  - **A payload of agent text and controller rendering** (K2, K4, K5, K7,
    K8) that fails is refused through the same correction path, naming the
    payload and the pattern class. The one exception is a payload whose
    controller rendering fails alone, with every agent field empty, for
    example one that names a repository the redactor matches. No correction
    can fix that, so it is `BLOCKED`, naming the payload.
  - **A body append** (K3, K6) also holds the target's existing body, which
    no agent wrote. D5.5 refuses it instead, at composition and at every
    rebase.

  Every persisted payload is therefore text the redactor leaves unchanged.
  The persisted payload, the published body and the logs are
  byte-identical, and redaction stays defence in depth.
- **Closing keywords: refuse.** A closing keyword (`close`, `fix` or
  `resolve`, in any form and case) followed by an issue reference is
  refused in agent text. The reference may be `#n`, `owner/repo#n` or an
  issue URL. The controller renders `Closes #n` for the run's own issue
  itself, in the kinds that need it (K2, K3, K7).
- **`@`-mentions: refuse.** An `@` that starts a GitHub mention (preceded
  by a line start, whitespace or punctuation, and followed by a name
  character) outside a code span or fenced block is refused. The correction
  asks the agent to put such tokens in code spans.

**Amended (#243).** Operator text (K10's body) is posted by the operator
under their own identity, often piped unedited, so it passes the policy
above and three rules more, at validation and again whenever the record
loads:

- **At most `MAX_OPERATOR_COMMENT_CHARS` (16,000) characters.**
- **No Markdown image and no raw HTML** (a tag, a comment or an autolink)
  outside a code span or fenced block.
- **The link rule.** Every link or bare URL is
  `https://github.com/<owner>/<repo>/…` of the run's repository (owner and
  name compared case-insensitively, the prefix ending the URL or followed
  by `/`, `?` or `#`). A relative link, another scheme, host or repository,
  a `www.` or e-mail autolink, and a path that climbs out with `..` or a
  backslash are refused. The rule is judged anywhere in the text, code
  included, because the operator copies it whole; each URL is judged as
  written and again after entity and percent decoding; and a link
  reference definition is recognised wherever `]:` occurs.

The rendered comment is then judged whole: the credential rule on the
payload, the mention, image and raw-HTML rules on what precedes the
marker, and GitHub's comment limit. A refusal is a correction that names
the field, an index and the rule, never the text.

**D8.4 (#160).** **A phase persists the rendered payload.** It does not
re-render on recovery. The exact bytes to publish are stored in the effect
record (D2.2). A write that landed while the state save did not then
completes without relaunching the agent: the read-back compares against the
stored bytes, and the phase's remaining work reads its completion context
(D4.6). A body append (K3, K6) persists its rendered block once.
If the body it was composed over changes before any write is issued, the
controller composes the persisted block onto the new body. It checkpoints
that payload, once it passes D5.5's credential check, before issuing it.
Nothing is re-rendered from a template, and every byte issued is in the
record first.

**D8.5 (#160).** **Commit messages are published content too.** K1 refuses a
candidate when a commit message in the published range does either of
these:

- names any issue other than the run's own with a closing keyword. On
  merge, GitHub closes issues named that way in commits;
- contains a credential-shaped string.

The published range is the one D7.5 proves, never git's enumeration. It
holds a commit the remote already has under another ref, such as a side
branch the candidate merges, unless GitHub reports that commit in the
base's history: merging the candidate brings its message onto the default
branch all the same. A range the controller cannot prove within D7.5's
bounds fails closed, and is never read as passing.

The agent rewrites its local commits through the correction path. The
committed tree is the work product: it is not filtered, and `REVIEW` and the
merge gate own it.

**D8.6 (#162).** **The review comment's total size is checked on the rendered
body.** Today's per-finding bounds times `MAX_FINDINGS_PER_REVIEW` (about
127,000 characters) already exceed the 65,536-character comment limit. A
result whose rendered comment would not fit is refused through the
correction path, and the per-finding bounds are unchanged. Each phase child
bounds its own text fields so that its rendered body fits.

*Rationale.*

- **Refusing beats rewriting.** A refusal never silently changes what the
  operator's identity publishes, and an imprecise refusal fails closed (a
  correction), while an imprecise rewrite publishes.
- **Why mentions are refused.** Mentions and closing keywords are external
  effects in their own right: notifications, and issue state changes on
  merge. A prompt-injected agent must not trigger them.
- **Why persist rather than re-render.** Persisted bytes survive an upgrade
  that changes a template between the intent and the write. Re-rendering
  byte-identically would tie recovery to template and prompt versions.

*Rejected.*

- **Redacting credential-shaped strings.** That publishes altered text
  under the operator's name, and it makes the persisted payload differ from
  the agent's text.
- **Neutralising mentions** with zero-width characters or code spans. That
  is silent alteration, and a Markdown approximation that misses a case
  publishes the mention.
- **Allowing closing keywords for the run's own issue in agent text.** The
  controller renders that link itself, and one rule for all references is
  simpler to check.
- **Re-rendering on recovery.** It breaks across template changes (above).

### 2.9 Unjournaled marker-bearing objects (item 9)

**D9.1 (#160).** Whenever a phase reads one of its identities, at entry or
in the precondition read before the intents, every object found falls into
one of three classes:

- **Journaled:** an effect record of this phase accounts for it. It is
  reconciled under §2.4.
- **Pre-existing:** recorded in the entry observation, that is, observed
  before this phase's first launch. It is handled by the per-kind rule below.
- **Unexplained:** neither. This covers an object an agent published with a
  credential it still held, a human's object, and a run persisted by an
  older version (§2.13 handles that case first).

**D9.2 (#160).** **An unexplained object is `BLOCKED`.** The reason names
its URL, its identity and this rule. It is never adopted and never
duplicated. The operator has two ways out:

- **Remove the object, or its marker, and run `resume`.**
- **Run `unblock`.** The controller re-inspects GitHub, the decision is
  recorded in `unblock_history`, and the next entry runs with `attempt == 0`.
  The object is then pre-existing, and the per-kind rule decides. For
  kinds whose pre-existing rule refuses, only removal helps.

**D9.3 (#160).** **Authorship is not proof.** The agent and the controller
share the operator's GitHub login, so no object is adopted, or refused, on
its author. Only the effect records and the entry observation prove origin.

**The per-kind pre-existing rules,** one owner each:

- **D9.4 (#161) `ANALYZE_EXECUTE`.**
  - An open marker-bearing PR is recovered at entry by the existing
    `_try_recover_pr` rule, without a launch. The rule requires an open PR
    in this repository with exactly one marker, and the step reports it.
    `REVIEW` then binds and reviews every byte, so adopting it grants
    nothing.
  - An unmarked open PR in this repository on the derived branch is adopted
    through K1 and K3 after the agent returns.
  - A fork-head PR is never adopted.
  - A closed or merged PR on the branch is `BLOCKED`.
  - A remote branch with no PR is prior work: its head becomes K1's expected
    old value, and it is fetched so that the agent continues from it.

  **Amended by D9.4a (#414):** the first rule above recovers only the PR
  the run's own state persisted, and only while its marker names this run.
  Any other marked PR blocks, whatever run it names.
- **D9.4a (#414) A run drives only a PR whose marker names it.** The
  first rule of D9.4 recovered the one open marked PR of the issue at any
  fresh entry. A fresh state could not tell a PR its own crashed run left
  behind from one another controller was still driving, and nothing else
  could: L0 does not coordinate independent clones, and the ownership
  guards of ADR 0008 read local files only. In #387 a second environment,
  under the same GitHub login, adopted a PR a live controller was
  reviewing and launched a second reviewer. Only D9.6's read before the
  post stopped it, and only because both runs had bound the same revision.
  GitHub is the one place two environments meet, so the owner is recorded
  there, and authority stays with the state.
  - **The owner on the marker.** The `ai-implementation` payload gains
    `owner_run_id`, the `run_id` of the state that publishes the PR. K2's
    body, K3's block and K7's body carry it, rendered from the record's own
    run, and a record whose marker names another run is refused on load.
    It is metadata, not identity: `ImplementationClaim.key` stays the
    issue, so an issue still has one implementation PR, and K2, K3 and
    K7's preconditions, listings and read-backs are unchanged. The value is
    held to the run-id rule (`RUN_ID_RE`, at most 128 characters); any
    other value is a defect of the PR that carries it. A marker without the
    field names no run, as on every PR opened before #414. The review
    marker's identity gains no run id: two runs' round-1 comments must stay
    one key, so that D9.6 refuses the second. The run id becomes published
    text, so a run whose id has a credential shape (it is read from
    `state.json`, #6) cannot publish its marker, and its entry blocks
    (`pr-owner`) before the launch.
  - **One rule.** A run bound to a PR drives it only while the PR's marker
    is the issue's and names that run. Each of these blocks with stop code
    `pr-owner`: a marker naming another run, a marker naming no run, no
    marker, another issue's marker, a malformed or duplicate marker, and
    an empty body. A transient read error propagates with nothing saved.
    The check is the body read now against the run's id. It writes
    nothing, and no state field remembers an owner, so a refusal is the
    ordinary `BLOCKED` save and a read lost to a crash loses nothing. A
    marker naming this run is necessary, not sufficient: it never lets a
    run bind a PR (D9.3). Binding is K2, K3, K7 or K11's.
  - **A fresh state never adopts a marked PR.** `ANALYZE_EXECUTE`'s entry
    recovers only the PR this state persisted, under the rule above. Any
    other open marked PR blocks before a launch, whatever run its marker
    names, this one included, and the reason names the PR, its owner and
    `unblock --take-over`. The one-shot legacy re-entry of D13.4 adopts
    nothing either: an ownerless marker does not show that this run's
    agent opened the PR.
  - **Bindings made before #414 block once.** A state bound to an
    ownerless PR blocks at its next step, with the takeover command in its
    reason; it does not keep driving. A K2, K3 or K7 record saved before
    the change holds the ownerless marker. It loads and completes, and the
    binding it makes then blocks the same way. A run stopped mid-`REVIEW`
    or mid-`FIX` with its plan journaled blocks the same way, and its one
    `--take-over` is appended to that plan, which then completes (K11
    below; PR #460 R1-F1). A run held at `READY_FOR_MERGE` by the closed
    merge gate takes no step until something reads it, so it blocks at the
    next `resume`, `step` or `epic recheck`; its `--take-over` makes its
    clean review stale, and `REVIEW` decides again.
  - **Where the check runs.** On a read the step already makes wherever
    one exists, and on one more read where it does not:
    - at the start of each step in `REVIEW`, `FIX` and
      `REPLAN_REEXECUTE` (for a replan whose transaction is journaled the
      replan's own checks below apply instead);
    - as the last read before every agent launch, after the read context
      is gathered;
    - after an agent returns, before its result is applied;
    - right before K4 is sent, and before each `FIX` effect after the
      plan's first;
    - on the merge gate's read in `READY_FOR_MERGE` and `MERGE`, where a
      `MERGED` PR is refused only for another run's marker or a defect,
      so a merge this run made is still counted;
    - with the merge gate closed, on the held run's read of the PR, the
      only read that step makes. The rule for a PR no longer open is the
      merge gate's, so a merge by hand of a PR opened before #414 still
      holds, and a refusal records no move to `REVIEW`. A scheduler's
      worker does not read a run it settled there; `epic recheck` does;
    - at `ANALYZE_EXECUTE`'s discovery, and in the K3 plan's read of the
      PR it adopts before anything of the plan is sent, which refuses a
      marker naming another run or one that cannot be read;
    - in `unblock`, whatever the PR's revision, so a run whose PR another
      controller pushed past the bound HEAD re-enters nothing; a PR no
      longer open is refused there, as at the merge gate, only for another
      run's marker or a defect, and is never taken over;
    - in a replan: at preparation, after the decision-point checks; right
      before each write of its push and replacement-PR plan; and before
      the source is closed, on both the source read and the open-PR
      listing the replacement check uses.

    Before a launch, before a `FIX` effect after the first and before a
    write of the replan's plan, no read of the phase follows the check
    before the launch or the write, so there it passes only an open PR,
    read as itself, whose marker names this run. A read that fails
    conclusively, or is answered with another PR, leaves the owner not
    knowable and refuses with `pr-owner`, as does a PR no longer open
    whose marker names another run. A PR no longer open whose marker
    still names this run is not driven either: the launch or the `FIX`
    effect is not sent and the phase's entry routes the PR on `resume`,
    and the replan is rejected, since its source has nothing left to
    replace (PR #460 R1-F2, R1-F3).

    `UPDATE_EPIC`, after the merge, and a replan past its close run as
    journaled.
  - **A replan refusal is terminal.** An owner refusal inside a replan
    rejects the transaction durably, with stop code `pr-owner`. Before a
    write of the push and replacement-PR plan, a record already
    `attempted` is reconciled read-only first, so the reason says whether
    it landed and names a replacement PR it created, which is left open
    for the operator; nothing is sent. A run with
    a replan journal is never unblocked, so the reason tells the operator
    to start a fresh run for the issue and use `--take-over` there.
  - **Takeover is the operator's decision and the controller's write
    (K11, ADR 0012 D3).** The operator stops the run that owns the PR and
    runs `unblock --take-over <PR URL> --reason ...` on the taking run.
    The command reads the PR, journals K11 and moves `BLOCKED →
    ANALYZE_EXECUTE`, recording `take-over <url>` as the `unblock_history`
    action. The next step writes this run into the marker, reads it back,
    binds the PR and enters `REVIEW`. The same command hands a PR back to
    a run bound to it, a binding made before #414 included. A run that
    never ran the command never takes a PR over.
  - **What a takeover carries.** A fresh binding inherits no finding,
    verdict, round count or certificate, and D9.6 still refuses a round
    comment already on the PR at the bound revision. A run rebound to its
    own PR keeps its open findings for `REVIEW` to re-check, its last
    verdict stale.
  - **K3.** K3 adopts only an unmarked PR, which no run owns. Its block
    names this run, so a run still bound to that PR is displaced at its
    next check rather than left driving beside it.

  *Rejected.*
  - **Keeping bindings made before #414 driving their PR** (PR #459). To
    tell "owner removed" from "never had one" after the first read, the
    state had to remember the owner it had read, so every read of the
    bound PR became a state write on every failure path. A read and a
    write cannot be made atomic: in #459, a process killed between a
    bound-PR read and its write lost the observation, and after the owner
    was removed and the run restarted, `REVIEW` proceeded. That design did
    not converge in nine review rounds.
  - **The operator editing the marker by hand before `--take-over`.** It
    needs no new effect kind and no protocol bump. The controller-performed
    write was chosen instead, at the cost of K11 and protocol 14.
  - **An owner generation (a fencing epoch).** A run id belongs to one
    state, and two copies of one state directory share an id, so they
    would defeat an epoch the same way.
  - **Refusing only a PR that carries markers the state never recorded**
    (the issue's option 2). It is blind before the first review comment,
    which is exactly when #387's second run started.
  - **Documenting one controller per issue** (option 3). It prevents
    nothing.
  - **Adopting a marker that names this run.** Anyone with the login can
    write it.

  *Residual.*
  - **Cooperative fencing, not a mutex.** GitHub has no conditional body
    update and no compare-and-swap between the owner read and the next
    write, so a takeover that lands between a run's last check and its
    write is seen at the next check. The operator stops the old controller
    before taking over; K1's lease, D9.6 and the merge gate still bound
    what slips through.
  - **Reads inside an effect's own reconciliation** (K7 listing every PR,
    say) are part of that write, not owner checks.
  - **Copied state directories** share a run id and are one run to GitHub,
    as they are to L0.
  - **A stripped marker.** If a human removes a live run's marker
    entirely, a fresh run's K3 can adopt the now-unmarked PR on the
    derived branch; the live run blocks at its next check. Left to a
    follow-up.
  - **Review rounds after a takeover.** At the same revision, D9.6 blocks
    a second round 1. At a new revision, the taking run can post another
    "Round 1". The numbering rule is left to a follow-up; merge still
    requires the taking run's own review certificate.
  - **Upgrade cost.** Every run in flight at the upgrade stops once and
    needs one `--take-over`. A run stopped mid-`REVIEW` or mid-`FIX` with
    its plan journaled keeps the plan: the takeover is appended to it and
    the plan completes after it (PR #460 R1-F1).
- **D9.5 (#163) `FIX`.** Marker-bearing follow-ups found at entry are handed
  over and are never republished, as with #90's `EXISTING_FOLLOW_UP_ISSUES`
  today. An open finding's own follow-up is that finding's follow-up: it is
  reused, re-verified and never written (D4.6). Every handed-over issue,
  such a follow-up included, is referenceable through K6 for another
  finding.
- **D9.6 (#162) `REVIEW`.** A round comment for this round at the bound
  revision is refused, even when pre-existing. It cannot be completed without
  the validated result it would need, and adopting it would let any author
  define the round's findings. The operator removes it, or its marker.
- **D9.7 (#160) `UPDATE_EPIC`.** A progress comment for this issue and PR is
  refused unless it is journaled, or §2.13 applies.
- **D9.8 (#164) `REPLAN_REEXECUTE`.** A PR carrying this transaction's marker,
  or a branch with the derived replacement name, that the records do not
  account for is refused through the existing provenance rejections. The
  transaction id is random and new at `PREPARED`, so only §2.13 can produce
  a legitimate one.

*Rationale.* Agent-side publication must never be adopted silently. A
detected leak, before #165 or after a credential slips through, then stops
the run instead of being rewarded. A PR is the one object that may still be
recovered on sight: its authority comes from the later review, not from its
existence. Review comments carry authority, because the merge gate re-reads
the last one (#94), so they are never adopted.

*Rejected.*

- **Adopting a marker-bearing object when its author is the operator's
  login.** Agents use that login too.
- **Adopting on byte equality with what the controller would have
  rendered.** The template is public, so an agent could match it.
- **Deleting unexplained objects.** That is a destructive write with no kind,
  on an object the controller does not own.

### 2.10 The agent read path (item 10)

**D10.1 (#165).** After credential removal, agents read through
**controller-supplied read context** only. No separately configured
read-only credential is used.

**D10.2 (#165).** **What #165 implements:**

- **Collection.** The controller reads, through its typed GitHub client,
  everything each phase prompt currently tells the agent to read with `gh`:
  - the issue title, body and comments;
  - the PR title, body and comments;
  - the check summary for the bound HEAD (name, status, conclusion);
  - earlier review comments the prompt points at;
  - the follow-up issues handed over;
  - for `UPDATE_EPIC`, the EPIC body and the state and title of each issue
    it references;
  - for `REPLAN_REEXECUTE`, the historical evidence its prompt's §6 and §7
    name: the source PR, its review comments, the issue and the EPIC.
- **Delivery.** Identity values stay inline in the prompt, as today. Bulky
  items go into a per-launch directory the controller writes before the
  launch. It sits under the controller's state directory, outside the issue
  worktree and outside the state file, and is written through the
  controller's filesystem boundary. The prompt names it by absolute path.
  The controller never reads it back as authority.
- **Bounds and redaction.** Every item and the total are bounded.
  Truncation is explicit, with an omission marker that states the counts,
  and never silent. Everything is redacted with the run-log redactor.
- **The diff** is agent-local: `git diff` over the bound HEAD and merge base
  the controller fetched (D6.4).
- **Trust.** The supplied context is project data. The trust-boundary
  rules of `prompts/common.md` apply to it as quoted evidence.
- **Prompts.** They stop instructing `gh` reads (the read rows of D1.2).
  Until #165 lands, agents keep their `gh` reads.

Git revisions are not part of this decision. #161–#164 fetch them before
launch (D6.4).

*Rationale.* Supplied context needs no credential at all, so no
misconfiguration can restore write authority through it. It is also bounded
and redacted, and it is the same for every provider. Files rather than argv
avoid prompt-length limits. A per-launch directory outside the worktree
keeps the reviewed tree clean, and Wave 2A can project it read-only.

*Rejected.*

- **A read-only credential.** AutoForge cannot establish that a token is
  read-only. Fine-grained token permissions are not reliably introspectable,
  and a misconfigured token silently restores write. A read token also
  widens what a prompt-injected agent can read beyond the phase's needs.
- **Supplying context inside the worktree.** It would enter the reviewed
  tree, and could be committed.
- **Replacing every read with tool calls brokered by the controller.** That
  is an interaction protocol, owned by #126 / #148, and not needed for a
  fixed per-phase read set.

### 2.11 Supported threat model (item 11)

**D11.1 (#165).** #165 records the threat model in
`docs/agent-guides/github-safety.md`, beside the classification.

**Actors.**

- **Trusted:** the operator and the controller.
- **Untrusted:**
  - the agent: its output, and anything a prompt injection in project data
    makes it do;
  - repository-defined validation and pre-merge commands, which are the
    PR's code;
  - humans acting concurrently on GitHub.
- **GitHub** is the source of truth.

**What Wave 1 guarantees** (once #165 lands):

1. **No delegated authority.** Agents and repository-defined commands
   launched by AutoForge receive no GitHub write authority through anything
   AutoForge controls:
   - the environment;
   - `gh` or git configuration (global, system, repository or worktree);
   - credential helpers and askpass programs;
   - the SSH agent;
   - provider integrations that AutoForge configures.
2. **No steering of the controller.** The controller's own git network
   operations and `gh` invocations cannot be steered, and cannot be made to
   run code, by repository state the agent can write. That state covers
   repository and worktree configuration, hooks, `origin`, and include
   directives. The controller's local git processes hold no credential
   (D7.3). Nor can that state, or a rewritten object file, change what a
   SHA the controller reads means or which commits a published range
   holds: replacement refs, grafts, shallow boundaries and the
   commit-graph are ignored, every commit a decision reads is re-hashed,
   and the range ends only where GitHub's history says it does (D7.5).
3. **Every write is accounted for.** Every Wave 1 externally visible write
   is a typed controller effect with a durable record. Anything else that
   appears with a Wave 1 identity is detected and blocks; it is never
   adopted.
4. **Agent text is bounded data.** Agent text is published only inside
   controller framing. It cannot:
   - forge a controller marker;
   - close or link an issue;
   - mention a user or team;
   - carry a credential-shaped string.

**What Wave 1 does not guarantee** (the outer-sandbox wave, Wave 2A, owns
the first four):

- **Absolute-path reads.** A same-UID process that deliberately reads
  credential files, keychains or sockets by absolute path. Examples are
  `~/.config/gh/hosts.yml`, `~/.git-credentials`, `~/.ssh/`, and a keyring
  over the session bus.
- **Absolute-path writes.** A same-UID process that deliberately modifies
  the operator's own `gh` or git configuration by absolute path. The
  controller's own `gh` reads that configuration. After #165, an agent's
  ordinary `gh` and `git config --global` writes land in controller-supplied
  locations, not the operator's.
- **Shared local repository state.** An agent can still create, move or
  delete shared refs and edit the configuration and hooks of the common dir,
  which the operator's checkout shares. D1.1 forbids it by instruction only;
  §2.7, D6.4, D7.3 and D7.5 bound what that state can do to the controller.
- **Network egress.** An agent can send whatever it can read.
- **Exposure outside the boundary.** Credentials the operator exposes
  outside AutoForge's controlled execution boundary, for example a token in
  a worktree file or in a service the agent can reach.
- **The committed tree.** Its content is not filtered; `REVIEW` and the
  merge gate own it.
- **Integrity of the shared object store.** An agent can rewrite the
  store's files. That cannot turn a K1 decision into "allowed". D7.5
  re-hashes every commit a K1 decision reads, proves the published range
  against GitHub's history instead of taking it from git, and fails closed
  on what it cannot prove; GitHub re-hashes every object a push sends. A
  rewrite can still make a K1 decision fail closed. The bytes of the trees
  and blobs the pre-merge export writes still come from the store; #171's
  hash-back covers the export in Wave 2B, and a store the agent cannot
  write is Wave 2A's (#166, #168).

**Tool permission is not the boundary.** Provider permission modes and
approvals are defence in depth at most (D1.3).

*Rationale.* Wave 1 can enforce only what AutoForge hands a child (logical
isolation). What a child can *reach* by trying is a filesystem and process
boundary (outer sandbox), and promising it here would be a claim no code
backs.

*Rejected.* **Claiming protection from same-UID reads by hiding paths in
the child environment.** An absolute path defeats that.

### 2.12 Module ownership (item 12)

Placement follows `docs/agent-guides/architecture.md`:

- no provider semantics in the effect layer;
- no GitHub effect semantics in providers;
- no CLI flags outside `providers.py`;
- no workflow semantics in `executor.py`;
- no raw `gh --json` outside `github.py`.

This record names modules, not classes or functions.

- **D12.1 (#160) Effect records and pure verifiers** live in a new module in
  the engine layer. It holds:
  - the record type and its validation on load;
  - the per-phase completion context types and their validation on load
    (D4.6);
  - the stage rules;
  - reconciliation decisions as pure functions of (record, observed remote
    values).

  It does no I/O and knows no provider.
- **D12.2 (#160) Typed GitHub writes** live in `github.py`:
  - one typed method per GitHub kind;
  - create methods outside the transient-retry loop (D4.3);
  - typed results;
  - no generic passthrough of `gh` arguments.

  The module docstring's "the controller only *verifies*" changes with it.
- **D12.3 (#160) The controller git transport** lives in a new module beside
  `premerge.py`. It owns:
  - the per-operation git context (D7.1);
  - the credential plumbing;
  - lease checks and the range walk (D7.5), which takes GitHub's ancestry
    answers through a typed read in `github.py`;
  - typed results.

  Every process runs through `executor.py`. `premerge.py`'s fetch moves onto
  it.
- **D12.4 (#160) Rendering.**
  - Markers stay in `claims.py`, with unchanged schemas.
  - Published bodies come from template files rendered by the strict prompt
    renderer, where a missing variable fails. The templates live in a
    subdirectory of `src/autoforge/prompts/`, kept apart from agent prompts.
  - #160 creates the directory and the progress-comment template. Each phase
    child adds its own template as part of its wiring.
- **D12.5 (#160) The content policy** (D8.2–D8.3) lives in `result_parser.py`
  and reuses `redaction.py`'s patterns. #160 implements it for its first
  consumer, and each phase child applies it to its own fields.
- **Phase wiring** belongs to `engine.py`, with `replan_txn.py` for the
  replan side. The wiring is:
  - pre-launch fetches;
  - the entry observation;
  - the effect plan and the completion context;
  - the read-back;
  - dry-run plan text.

  This is not one decision with several owners. Each phase's wiring is
  owned by that phase's child alone, as the "K wiring" entries of §5 list
  it: #161 (`ANALYZE_EXECUTE`), #162 (`REVIEW`), #163 (`FIX`),
  #164 (`REPLAN_REEXECUTE`) and #160 (`UPDATE_EPIC`).
- **D12.6 (#165) Read-context assembly** lives in `engine.py`. It reads
  through `github.py`'s typed reads and writes through the controller's
  filesystem boundary.

**D12.7 (#164)** Replan effects are ordinary effect records that carry the
transaction id. The replan journal gains no stage, and only the replan stage
machine advances that phase. The replacement branch name is a pure function
of persisted values, so it needs no new field.

*Rationale.* Each boundary already exists in `architecture.md`, and this
placement only extends it. Reconciliation decisions are pure, so every crash
window can be tested without a process or a network. The GitHub client
stays the one place that speaks `gh`, and the executor stays the one place
that runs a process. Published bodies follow the prompt convention, so a
missing value fails instead of publishing an empty field. No effect module
imports a provider, so an SDK provider inherits the layer unchanged.

*Rejected.*

- **Effect logic inside `github.py`.** That mixes workflow semantics into
  the client.
- **Git transport inside `executor.py`.** That puts workflow semantics in
  the executor.
- **Bodies as Python string literals.** The repository convention forbids
  large prompt text in code.

### 2.13 Upgrade across the boundary (item 13)

**D13.1 (#160).** **One protocol bump, made alone by #160.** It is numbered
at merge time and never takes the 5 → 6 that #23 reserves for #126 (with
#134 riding it). That reservation was the state when this was decided: on
2026-10-23 #23 released it, label 6 stays skipped for good, and #126 takes
the next number like every other bump. The current rule is
[state-and-recovery.md](../agent-guides/state-and-recovery.md), "Numbering
a new protocol". Whichever bump lands second rebases its migration rule onto
the other, and the number is settled on #23 first. A field that a phase
child finds it needs follows the EPIC's rule:

- while #160 is open, it joins #160's bump;
- afterwards, it becomes its own bump, announced on #158 and #23.

**D13.2 (#160).** **The migration rule.** A file of the previous protocol
loads with three settings:

- no effect records;
- no entry observation;
- no completion context;
- if `attempt >= 1`, its in-flight launch labelled as launched under the
  *agent-publishing* contract.

That is exactly what the previous version meant, so nothing is inferred
from GitHub and nothing is rebound. LOCAL state that carries effect records,
an entry observation or a completion context is refused as corrupt.

**D13.3 (#160).** **The launch label and the one-shot legacy re-entry.**

- **The label.** Every launch in a publishing phase records, in its
  pre-launch save, which contract it runs under: the agent publishes, or
  the controller does.
- **The re-entry.** A step that resumes a phase with `attempt >= 1`, whose
  label is agent-publishing while the running version publishes that phase
  itself, performs one **legacy re-entry**. The objects the old contract
  authorised that phase's agent to publish are classified pre-existing
  instead of unexplained, and the per-phase outcome below applies. The next
  pre-launch save records the new label, so the re-entry happens once.
- **Without a launch.** With `attempt == 0`, the entry is normal.

The label is what keeps the rule correct across the intermediate versions
between #160 and the last of #161–#164. A run persisted while a phase was
still agent-published resumes correctly under a version where it no longer
is.

**The per-phase legacy outcomes:**

- **D13.4 (#161) `ANALYZE_EXECUTE`.**
  - An open marker-bearing PR is recovered by `_try_recover_pr`.
  - An unmarked open PR on the derived branch is adopted (K1 and K3).
  - A remote branch with no PR is prior work.
- **D13.5 (#162) `REVIEW`.** A legacy round comment at the bound revision is
  `BLOCKED`, naming it: the validated result it would need does not exist.
  The operator deletes the comment, or its marker, and resumes, and the
  round re-runs. Without such a comment the launch is normal.
- **D13.6 (#163) `FIX`.**
  - A PR head past the reviewed HEAD takes the existing drift route
    (`FIX -> REVIEW`), so the old agent's push is reviewed.
  - Marker-bearing follow-ups are pre-existing, handed over and
    referenceable. The re-entry's pre-launch save records them in the
    entry observation. A follow-up an old fixer created for an open finding
    without pushing (today's
    `test_fix_entry_hands_an_existing_follow_up_issue_to_the_fixer`) is
    that finding's own follow-up: the new fixer's deferral reuses it with
    no write (D4.6).
- **D13.7 (#160) `UPDATE_EPIC`.**
  - Exactly one legacy progress comment is adopted as the phase's observed
    progress comment, named in the step message and the run log.
  - The agent is relaunched under the new prompt for the roadmap section and
    the next issue only, with D4.7's selection re-request schema. Its
    result carries no progress text, so nothing of it is published as a
    comment. The validated result is saved as the completion context, with
    no record, and the phase completes from it (D4.6).
  - Two comments: the existing refusal.
- **D13.8 (#164) `REPLAN_REEXECUTE` at `PREPARED`.**
  - A replacement found by the transaction marker above the watermark is
    bound under the existing predicates without the candidate-HEAD equality,
    exactly as today (`require_checkpoint_head=False`). No recorded
    candidate exists, and the replacement is reviewed from scratch after
    activation anyway.
  - With no replacement found, the new path runs.
  - A transaction past `VERIFIED` is unaffected.

*Rationale.*

- **Why the per-phase outcomes.** Under the old contract, the agent's write
  was legitimate. Calling it "unexplained" after an upgrade would block runs
  for having done what the previous version asked. The outcomes still give
  authority only where it is re-established: `REVIEW` re-reviews an adopted
  PR, a drifted head is reviewed, and a legacy review comment is refused
  because nothing can re-establish its findings.
- **Why a recorded label.** The label keeps the rule tied to a recorded
  fact, never to the shape of the file (`state-and-recovery.md`).

*Rejected.*

- **Refusing every legacy file mid-phase.** That needlessly strands runs at
  `ANALYZE_EXECUTE`, `FIX` and `UPDATE_EPIC`, where re-entry is safe.
- **Inferring the contract from the absence of records.** That reads the
  shape of the file, and it fails for the intermediate versions.
- **Relaunching the reviewer to adopt a legacy comment.** The comment's
  findings and the new result could disagree, and the marker's cardinality
  forbids a second comment.

**D13.9 (#211).** **K9 is its own protocol bump.** Under D13.1's rule a
field added after #160 is its own bump, made alone. The implementation
labels it `8`: never 6 (reserved for #126 at the time; #23 released the
reservation on 2026-10-23 and label 6 stays skipped, D13.1), and not
combined with #126's or #172's bump. The number is settled on #23 and #158
before it merges, and the label moves with that decision. The migration
rule follows D13.2, by label and never by shape:

- a protocol-7 file loads in every phase and is relabelled on its next
  save: no acceptance outcomes, `acceptance_source: null` on each `FIX`
  context resolution and `acceptance_comment_url: ""` on each recorded
  resolution, because no earlier controller published an acceptance
  comment;
- a protocol-7 (or older) file carrying any of the new fields, a K9
  record or an unblock `action` is refused, unchanged, as a hand edit or a
  foreign file;
- LOCAL state carrying any of them is refused as corrupt.

**D13.10 (#243).** **K10 is its own protocol bump.** Under D13.1's rule
it is made alone: protocol 10 → 11, and the prompt version `v11` → `v12`.
It is never 6 (reserved for #126 at the time; #23 released the reservation
on 2026-10-23 and label 6 stays skipped, D13.1) and is not combined with
#126's bump or any other; whichever of the two lands second rebases its
migration rule onto the other. The number is announced and confirmed on
#23 before the change merges, and the label moves with that decision.
D13.1 and D13.9 also name #158, the EPIC this record decides for, as the
place to announce a bump; #158 is closed and #243 belongs to no EPIC, so
#23 is the place of record, and an EPIC-side mirror is the owner's choice.
The migration rule follows D13.2, by label and never by shape:

- a protocol-10 file loads in every phase and is relabelled on its next
  save, with `operator_comment_outcomes: []`, no `operator_targets` in the
  entry observation, `operator_sources: null` on each `FIX` context
  resolution and `operator_evidence: []` on each REMOTE
  `last_fix_resolutions` entry, because no earlier controller recorded an
  operator action. A `FIX` entry observed under protocol 10 therefore
  offers none, and a result requesting one is a correction;
- a protocol-10 (or older) file carrying any of them, or a K10 record, is
  refused, unchanged, as a hand edit or a foreign file;
- every protocol-11 save writes `operator_comment_outcomes`, `[]`
  included, so a protocol-11 file missing it is refused: read as empty, it
  would forget a declined action of the round and let the same request
  through again;
- LOCAL state carrying any of them is refused as corrupt.

The bump defines the full `binding` schema and the `bound` evidence value
(D5.9), so operator-bound evidence needs no field and no bump of its own.
`acceptance_outcomes` and every K9 field are untouched: a separate history
avoids migrating K9 entries, which carry no target.

**D13.11 (#414).** **K11 is its own protocol bump.** Under D13.1's rule
it is made alone: protocol 13 → 14. No state field is added. The bump
exists because `EffectKind` is a closed set: a K11 record is a value no
protocol-13 loader accepts. The number is announced on #23 before the
change merges, replacing the announcement made for PR #459, and the label
moves with that decision. The migration rule follows D13.2, by label:

- a protocol-13 file loads in every phase as it is and is relabelled 14
  on its next save, since no protocol-13 controller planned a takeover;
- a file labelled 13 or older that carries a K11 record is refused,
  unchanged, as a hand edit or a foreign file;
- an older controller refuses a protocol-14 file by its label.

**D13.12 (#423).** **K12 is its own protocol bump.** Under D13.1's rule it is
made alone: protocol 14 → 15, with the prompt label moving from `v16` to `v17`.
It adds the kind; the field `pr_body_outcomes`; `pr_body_source` on a `FIX`
context resolution; `pr_body_update` on a `last_fix_resolutions` entry; and the
optional `pr_body_sha256` on a `FIX` entry observation. The number is announced
on #23 before the change merges, and the label moves with that decision. The
migration rule follows D13.2, by label:

- a file of an older label loads in every phase, with no outcomes, every
  resolution's `pr_body_source` and `pr_body_update` null, and no entry digest,
  so a `FIX` entered before the upgrade offers no update; it is relabelled 15 on
  its next save;
- a file labelled 14 or older carrying any of these, or a K12 record, is refused,
  unchanged, as a hand edit or a foreign file;
- a protocol-15 file missing `pr_body_outcomes` is refused: every save writes it;
- an older controller refuses a protocol-15 file by its label.

**D13.13 (#434).** **K13 and the recovery journal are their own protocol bump.**
Under D13.1's rule it is made alone: protocol 17 → 18; the prompts do not
change. It adds the kind and the field `auto_recovery` (the journal that
holds each K13 record). The number is announced on #23 before the change
merges, and the label moves with that decision. The migration rule follows
D13.2, by label:

- a file of an older label loads in every phase with `auto_recovery: {}`: no
  decision was taken, so every step's allowance is unspent; it is relabelled
  18 on its next save;
- a file labelled 17 or older carrying the field, even `{}`, is refused,
  unchanged, as a hand edit or a foreign file;
- a protocol-18 file missing `auto_recovery` is refused: every save writes it;
- a K13 record in `effect_records`, under any label, is refused;
- an older controller refuses a protocol-18 file by its label.

**D13.14 (#643).** **K12's title is its own protocol bump.** Protocol 24 → 25,
with the prompt label moving from `v23` to `v24`. It changes K12's stored
shape: the payload's `body` becomes optional beside an optional `title`; the
precondition gains `base_title_sha256` and the observation `title_sha256`; a
`FIX` entry observation gains `pr_title_sha256` beside `pr_body_sha256`; a
receipt and a `pr_body_outcomes` entry gain `base_title_sha256` and
`title_sha256`. Since the protocol-23 baseline (ADR 0016 §8, A5) nothing is
migrated: a protocol-24 file is refused as older, and an older controller
refuses a protocol-25 file by its label. The number is announced on #23
before the change merges.

## 3. What does not change

- **`CONTROL_RESULT` stays untrusted, and read-back stays authoritative.** The
  controller's own writes are read back too.
- **`MERGE` stays controller-owned,** behind `safety.allow_merge`, with its
  merge gate, merge counting and disable-auto-merge mechanism.
- **The PR, HEAD, base and merge-base binding** of `REVIEW`, stale-round
  handling, carry-forward and the merge gate's re-read of the last review
  comment (#94).
- **LOCAL makes zero `gh` calls,** has no effect machinery, and keeps its
  prompts and run contract.
- **Dry-run makes zero writes:** no effect and no network git.
- **ADR 0002:** every controller git process, network operations included,
  runs through the executor, and nothing it starts outlives it.
- **The event journal (`events.jsonl`) stays audit-only.** An effect
  transition may append a line, but no recovery path reads it. Completion
  inputs come from the completion context only (D4.6).
- **State and logs stay bounded and redacted.** Effect records are bounded
  (D2.4). Every persisted payload is redaction-invariant as a whole (D8.3),
  a body append's preserved base included (D5.5). Record errors and the
  stored `FIX` rationale are redacted within `MAX_GROWTH_FACTOR` (D4.6).
- **Marker schemas and cardinality** (`at_most_one` at entry, `exactly_one`
  on read-back), review-round routing, loop bounds, stagnation and the replan
  policy. **Amended (#414):** the implementation marker's payload gains
  `owner_run_id`, outside its key (D9.4a).
- **The replan transaction's lifecycle,** close, receipt, compensation and
  activation.
- **The controller's own credentials:** its `gh` and git network calls keep
  the operator's authority (§2.7).

## 4. Composition with other decisions

- **ADR 0001 (LOCAL workspace boundary).** Unchanged. LOCAL has no effects,
  no entry observation, no completion context and no read context, and its
  state is refused if it carries them. LOCAL agents receive #165's environment policy, which the
  LOCAL run contract does not record, so the contract is unchanged.
- **ADR 0002 (executor).** Unchanged, and relied on. Controller git runs
  through the executor. The entry observation (D4.4) is a sound launch fence
  only because nothing an agent starts outlives its invocation: after the
  agent returns, no process of its own can publish.
- **ADR 0003 (Pi).** Unchanged. The rules are provider-neutral. A Pi
  `provider_failure` is a provider failure like any other, and no effect is
  planned from it. Pi's tool policy is not a credential boundary. #165 edits
  only the credentials paragraph of `docs/pi-policy.md` §8.
- **#126 / #134 (interaction records).** **Effect records are not interaction
  records.**
  - They are separate durable records with separate lifecycles.
  - A pending interaction happens inside the agent run, before any effect is
    planned.
  - Effect recovery never reads the interaction journal.
  - An interaction answer reaches a payload only through a validated
    `CONTROL_RESULT`.
  - An approval never creates an intent or widens a kind (D1.3).
  - An acceptance-action approval (#211, D5.6) is the other way round: it
    is an effect precondition, recorded on an existing K9 record after a
    validated `CONTROL_RESULT` planned it, with no provider session
    involved. It shares no field, verb, exit code or protocol number with
    #126, and nothing is ever delivered back to an agent.
  - **Amended (#243).** An operator action (K10) is an effect record too,
    not an interaction record. It starts only after a validated
    `CONTROL_RESULT`, has no provider session, and is never delivered to
    an agent while it waits; a declined or verified one reaches a later
    agent only as data in a fresh launch's prompt or read context. It
    shares no name, verb, exit code, key or protocol number with #126:
    `--bind-evidence` and `--decline-action` are `unblock` flags, while
    `pending`, `answer`, `approve`, `reject` and exit 3 stay #126's. A
    waiting K10 parks the run in `BLOCKED`; there is no new phase or
    status.
- **#147–#149 (SDK).** SDK adapters inherit the boundary with no engine
  branch. #149 owns SDK tool and permission policy, and may map D1.2 into
  deny rules as defence in depth.
- **Wave 2A (#166–#169).** #166 decides the outer sandbox's git surface. A
  read-only common dir, a private object directory and a strict import
  compose with this record. Nothing here depends on an agent-written shared
  ref, and the only shared state an agent's work writes is the object store
  (D1.1), which a private object directory and a strict import take over.
  Until then, D7.5 bounds what that store can do to the controller. D1.1
  states what #166 must keep writable for agents: the worktree's private git
  directory, which lives under the common dir. The controller's own runtime
  directories, the per-operation git contexts and the read-context
  directories are never projected writable to agents.
- **ADR 0008 (parallel EPIC scheduler), added by #243.** K10 is not a
  controller write, so ADR 0008 D13.2's table of the writes a worker can
  make needs no row. A worker verifies operator actions only in the
  engine's prefix pass, as a standalone `FIX` does; it never binds or
  declines, and the scheduler never interprets, performs or verifies an
  action. `BLOCKED` settles the issue (ADR 0008 D15.1), and ADR 0008 D9.4,
  as amended, names the commands `epic status` points the operator to.

## 5. Decision ownership

Each decision has exactly one implementing child. D5.4 records that existing
mechanisms are unchanged and has no child.

| Child | Decisions |
|---|---|
| #160 | D2.1–D2.4, D3.1, D4.1–D4.7, D5.1, D5.2, D5.5, D6.1–D6.4, D7.1–D7.5, D8.1–D8.5, D9.1–D9.3, D9.7, D12.1–D12.5, D13.1–D13.3, D13.7; the K8 wiring |
| #161 | D9.4, D13.4; the K1, K2 and K3 wiring; the D1.2 rows it owns |
| #162 | D8.6, D9.6, D13.5; the K4 wiring; the D1.2 rows it owns |
| #163 | D5.3, D9.5, D13.6; the K1, K5 and K6 wiring; the D1.2 rows it owns |
| #164 | D9.8, D12.7, D13.8; the K1 and K7 wiring; the D1.2 rows it owns |
| #165 | D1.1, D1.2 (the guide entry and the rows it owns), D1.3, D10.1, D10.2, D11.1, D12.6 |
| #211 | the D5.1 amendment, K9, D5.6, D5.7, D13.9; the K9 wiring; its D1.2 row |
| #243 | the D1.1, D2.4, D4.7, D5.1, D5.7, D8.3 and §4 amendments, D2.1a, K10, D5.8, D5.9, D13.10; the K10 wiring; its D1.2 row |
| #414 | the D5.1, D9.4 and §3 amendments, D9.4a, K11, D13.11; the owner checks and the K11 wiring; its D1.2 row |
| #423 | the D5.1 amendment, K12, D13.12; `safety.pr_body_updates`; the K12 wiring; its D1.2 row |
| #434 | the D5.1 amendment, K13, D13.13; the K13 wiring in the recovery journal; its D1.2 row |
| #651 | the amendment of 2026-12-08: K14 and K15 as advisory kinds; their wiring in the REVIEW plan; its D1.2 row |
| #643 | the amendment of 2026-12-13: K12's title, D13.14; its wiring (`pr_description.py`) |

## 6. Tests the implementing children must add

### 6.1 Per kind

These tests run at the operation level against `FakeGitHub` and a local bare
repository (#160), and at the phase level by the consumer. Each test
interrupts the step after each persisted stage and resumes.

| Kind | Crash-window tests (W1–W5) | Conflict tests | Owner(s) |
|---|---|---|---|
| K1 push | intent saved, no push; push landed, save lost; timeout landed and not landed; read-back drift | default branch refused; non-fast-forward refused; lease mismatch (a human push); an ancestor missing after the fetch fails closed; a planted `pushurl`, `insteadOf`, `core.sshCommand`, `core.hooksPath`, `pre-push` or `pre-auto-gc` hook neither redirects nor runs; a commit message with another issue's closing keyword refused; planted substitution state or a rewritten commit object passes neither the ancestry check nor the message check; a rewritten ancestor of the base does not shrink the published range (D7.5, below) | #160; #161, #163, #164 |
| K2 implementation PR | create landed, save lost; timeout landed and not landed; duplicate invocation after a restart | a PR on the branch already closed; two marker-bearing PRs; a marker-bearing PR that appeared during the agent run (unexplained) | #160; #161 |
| K3 adopt PR | append landed, save lost; a body edited before the first issue is rebased, checkpointed, then issued; a crash after the rebase save and before the write, and after the write and before the next save, reconciles against the rebased payload with no second write; a body edited after an issue, payload not present, is `BLOCKED` | a fork-head PR refused; a closed PR on the branch; a body that carries the block but has otherwise drifted; a payload over the body limit refused before the plan is persisted; a credential-shaped string in the PR body refused before the plan is persisted, and one edited into the body before a rebase makes the record `conflict` (D5.5, below) | #160; #161 |
| K4 review comment | create landed, save lost (round completes with no relaunch); timeout | a second matching comment; a pre-existing round comment refused; an oversized rendered body refused before any effect; a stale round still gets its comment | #160; #162 |
| K5 follow-up issue | create landed, save lost; timeout | created then closed by a human; two issues for one finding; a human-created marker-bearing issue that appeared during the agent run (unexplained); a finding whose own follow-up existed at entry is reused, and no K5 is planned for it (D4.6) | #160; #163 |
| K6 marker append | append landed, save lost; a human body edit before the first issue is rebased, checkpointed, then issued; a crash after the rebase save and before the write reconciles against the rebased payload; a body edited after an issue, payload not present, is `BLOCKED`; two findings deferred to one issue are one effect, and both markers survive, across a crash after the write as well; a later round's append keeps every earlier round's marker | a body already equal to the payload (`observed`); a block marker in a body that is not the payload; an issue the controller did not hand over refused; a payload over the body limit refused before the plan is persisted; a credential-shaped string in the issue body refused before the plan is persisted, and one edited into the body before a rebase makes the record `conflict` (D5.5, below); no block carries the marker of a finding whose own follow-up existed at entry (D4.6) | #160; #163 |
| K7 replacement PR | push landed with no PR; create landed, save lost; no second agent run | a branch with the derived name at another SHA; a human push before binding; a human close before binding; a marker-bearing PR created during the agent run | #160; #164 |
| K8 progress comment | create landed, save lost; timeout | an unjournaled comment refused; two comments block before launch | #160 |

In addition:

- **Completion context and journal-first resume (D4.6, D4.7), phase level.**
  Each test saves the plan and the context, crashes in W2, in W3 (the write
  landed, and it did not) and in W4, and resumes. It asserts that no agent
  is launched, and that the consuming state equals an uninterrupted run's.
  - **#160 (`UPDATE_EPIC`).**
    - Two validated results have the same progress text, so their K8
      payloads are byte-identical. One carries roadmap section R1 and next
      issue A; the other carries section R2 and `null`. After each window,
      resume splices exactly its own context's section, then switches to A
      or finishes the EPIC, and never posts a second comment.
    - A crash after an appending splice landed completes with no second
      body write.
    - A body edited outside the markers voids the section, which is
      re-requested.
    - A rejected selection keeps K8 `observed`, and its re-request asks only
      for the selection (and the section while merges are pending). A
      progress text in the re-request's result is refused, and reaching
      `MAX_NEXT_ISSUE_SELECTIONS` blocks with nothing switched.
    - A crash after the rejection save launches the re-request again,
      never a full relaunch, and a crash with any record not yet `observed`
      launches nothing.
  - **#162 (`REVIEW`).** The round completes from the context's verdict and
    structured findings. `open_findings`, `prior_findings` on the stale
    path, `review_history`, the replan policy decision and the `FIX`
    handoff all equal an uninterrupted run's, and no step parses the
    comment.
  - **#163 (`FIX`).** `last_fix_resolutions` equals the context's
    resolutions, each follow-up URL taken from its source: the observed
    result of the effect it names, or the re-verified entry observation.
    Two findings deferred to one existing issue both map to that issue's
    K6. The new HEAD is K1's observed result, or the reviewed HEAD with no
    push. In addition:
    - **Redaction growth and shrinkage.** The result pushes a fix and
      resolves two more findings as `no_change_with_rationale`. One
      rationale is `MAX_FIX_RATIONALE_CHARS` long, and redaction lengthens
      it past that bound. The other is accepted, and redaction shortens it
      below `MIN_RATIONALE_CHARS`. After each window, resume completes with
      the uninterrupted run's `last_fix_resolutions`: both rationales
      whole, unclipped and redacted, and no secret in the state file.
    - **Reuse with an empty plan.** An open finding's own follow-up exists
      before the entry (a human created it), and the result defers only
      that finding. The plan is empty and the context is saved. Uninterrupted,
      and after a crash between that save and the transition save, the
      phase completes with that issue's URL, no agent launch on resume, no
      write, and no second issue.
    - **Legacy reuse.** The interrupted old fixer that created its
      finding's issue without pushing
      (`test_fix_entry_hands_an_existing_follow_up_issue_to_the_fixer`)
      re-enters under D13.6, and the new fixer's deferral completes the
      same way, with an empty plan.
    - **Reuse beside an append.** Finding A's own follow-up exists at
      entry, and the result defers finding B to the same issue. The plan
      holds one K6 whose block carries B's marker only, over a base that
      carries A's. After each window, the body carries each marker exactly
      once, no issue is created, and A maps to the issue through `entry`
      and B through the K6.
    - **Refusals.** A result that resolves a finding with its own
      follow-up as `fixed` or `no_change_with_rationale`, or defers it to
      another issue, is refused before any effect. A reused issue that is
      closed, or that a second marked issue joins, before the plan or at
      completion, is `BLOCKED`, naming it, with no write.
  - **#161 (`ANALYZE_EXECUTE`).** The PR, HEAD, base and branch come from
    the observed results of K1 and K2, or K1 and K3.
  - **#164 (`REPLAN_REEXECUTE`).** Binding compares the attestation with
    the context's counts, and a mismatch is a rejection through the
    transaction's existing path.
- **Object interpretation (#160, D7.5).** Each case plants one of a
  replacement ref, a graft entry, a shallow entry or a forged commit-graph,
  for the candidate, a commit of its range or the base:
  - an unrelated candidate fails the ancestry check, and a non-fast-forward
    candidate fails the fast-forward check;
  - a commit message with another issue's closing keyword is still read
    and refused;
  - the existence check reports a missing commit as missing, even when a
    replacement for it exists;
  - a tree derived from a commit, the pre-merge export and the
    `worktree add` checkout all see the named commit's own tree;
  - a rewritten loose commit object in the range fails closed on its id,
    for both the ancestry and the message check.
- **Range completeness (#160, D7.5).** A local bare repository serves as
  the remote, and `FakeGitHub` answers ancestry from that repository's
  authentic history:
  - the base B has parent A, and a valid merge candidate C has parents B
    and H. H is already on the remote under another ref, and its message
    carries another issue's closing keyword. A's loose object in the shared
    store is rewritten to claim H as a parent. K1 still puts H in the range
    and refuses C on H's message, and it never reads A;
  - with H's message clean, the same graph publishes C. A commit of the
    base's history whose message carries a closing keyword is left out of
    the range without being read, and refuses nothing;
  - a walk over the bound, an ancestry read that still fails when its
    retries run out, and a commit the walk needs that is still missing
    after the re-fetch each fail closed, with no push.
- **Transport and dry-run (#160):**
  - a create is never re-sent after a transient failure, while a read is
    retried;
  - the close receipt's presence check is pinned;
  - attempt-bound exhaustion is `BLOCKED`;
  - dry-run under `ExplodingGitHub` performs no effect and no network git.
- **Content policy:** a marker opener (both prefixes), an `@`-mention, a
  closing keyword or a credential-shaped string in any agent text field is
  refused before any effect, and the correction carries no secret.
  - #160 tests the policy itself. That includes the whole-payload check
    (D8.3): a K2 body ending in `GITHUB_TOKEN=` passes as a field and is
    refused as a payload, through the correction path. A rendering that
    fails with every agent field empty is `BLOCKED`.
  - Each phase child tests its own fields.
- **Body-append credential safety (D5.5).**
  - **#160, the shared rule, at the operation level:**
    - the check judges the composed payload, never its parts;
    - a base with a credential-shaped string is refused before the plan is
      persisted;
    - one edited into the body while the record is `intended` makes the
      record `conflict`, with no rebase save, and the record keeps its
      earlier payload and base digest;
    - in both cases, the reason names the object and the pattern class,
      no state, record, event or log line contains the string or a
      redacted copy of the body, and no body write is issued;
    - a base that carries controller markers (an earlier round's
      `ai-follow-up` markers, a reused finding's), a closing keyword or an
      `@`-mention passes, and keeps them byte for byte.
  - **#161 (K3) and #163 (K6), each at the phase level:**
    - **an unsafe initial base:** the target's body holds a
      credential-shaped string at the precondition read. The phase is
      `BLOCKED`, naming the object, with no plan, record or context saved;
    - **a credential introduced before the rebase:** the plan is saved over
      a clean base, the step crashes in W2, a human edits a
      credential-shaped string into the body, and `resume` reconciles. The
      record becomes `conflict`, with no rebase save;
    - both assert that the state file does not contain the string, and
      that no body write is issued.
- **State (#160):**
  - records and completion contexts round-trip;
  - corrupt records fail loudly;
  - a context that is corrupt, out of bounds, carries an unknown key, or is
    bound to another phase, issue, PR, round or transaction fails loudly;
  - a `FIX` context round-trips unchanged when redaction has lengthened a
    stored rationale past `MAX_FIX_RATIONALE_CHARS` and shortened another
    below `MIN_RATIONALE_CHARS`. A stored rationale over
    `MAX_FIX_RATIONALE_CHARS × MAX_GROWTH_FACTOR` fails loudly, and the
    total bound holds a context of `MAX_RESOLUTIONS_PER_FIX` rationales at
    that bound;
  - a `FIX` context with an `entry` source round-trips, and one that
    breaks any follow-up source rule of D4.6 fails loudly;
  - the transition save drops the records and the context together;
  - LOCAL state with records, an entry observation or a completion context
    is refused;
  - a previous-protocol file loads under D13.2;
  - each legacy re-entry outcome is tested, by its owner (D13.4–D13.8).
- **K9 (#211):**
  - the generic per-kind tests above, for an authorized record;
  - an unauthorized record is held with nothing saved or sent, refuses to
    become `attempted`, and fails to load as `attempted`;
  - an approval of other bytes, a malformed authorization, a policy record
    without an approval and a body that is not the controller's rendering
    fail to load;
  - the action id is deterministic and changes with the owner, the target,
    the marker and the payload;
  - the exact payload posted by anyone is adopted; an edited body or two
    comments are a conflict; a closed issue or one outside the run's
    repository holds the write, and the adoption of an exact payload
    already there, in every pending stage, also when it stops qualifying
    between the write and its read-back;
  - the plan holds at most one K9, first, named by exactly one resolution;
  - approve, decline and plain unblock: each precondition, each refusal
    leaving the state byte-identical, dry runs writing nothing; drift makes
    the action `stale`; a declined id is a correction;
  - a protocol-7 file migrates under D13.9, and one carrying the new fields
    is refused.
- **K10 (#243):**
  - each of D2.1a's six layers; under `approve` and `auto` alike no K10
    write is ever made; an `attempted` K10, or one recording an attempt,
    fails to load;
  - the action id is deterministic, changes with the owner, the target,
    the marker and the payload but not with the binding, and is never an
    approvable id;
  - every row of K10's read-back, a conflict row winning over an exact or
    bound match, a misplaced payload blocking the issue it landed on, a
    whitespace-only difference named, and earlier rounds', other plans' and
    siblings' markers never blocking an action;
  - the prefix pass reconciles every K10 past a hold or a conflict, saves
    each observation, and sends nothing after the prefix; a partly
    observed plan blocks, and completes later from the journal with one
    fixer launch in all;
  - the allowed set persisted at entry and used for both the prompt and
    the check, an issue body edited mid-run included; D5.8's table; a
    corrupt or unexplained `operator_targets`, K10 or context fails to
    load;
  - the five binding rules; a bound comment edited before it is observed
    holds; one comment is never evidence for two actions;
  - a plain unblock without progress, a decline refused while anything of
    the plan is on GitHub unsaved or in conflict, and every other refusal
    leave the state byte-identical, also as dry runs; a decline reads
    every pending target, named or not, refuses on one it cannot read or
    that answers as another object, and declines beside or of one that is
    not found; a decline after partial completion keeps the verified
    comment and withdraws the others; the decline bound is shared with K9;
    `--approve-action X-…` is refused; drift records each action
    `verified` or `stale`;
  - the 54-record plan fits both bounds of D2.4;
  - a protocol-10 file migrates under D13.10, and one carrying the new
    state is refused;
  - end to end (PR #242's reproduction): two notes on closed related
    issues block with nothing posted, a ticked checkbox, a "done" comment
    and a reason with URLs fulfil nothing, each exact payload is verified
    as posted, a partial completion survives a restart, and REVIEW reads
    both as evidence, with one fixer launch, no push and no merge; a
    process killed after either observation save or before the completion
    save completes from the journal with one marked comment per target;
    and the bound and withdrawn variants.
- **K12:** (`tests/test_pr_body_update.py`, with the CLI's in
  `tests/test_cli.py`)
  - the resolution's parser bounds and closed schema; the target, the marker
    and the closing line come from the controller, and text that carries a
    closing reference, a controller marker or a credential is refused;
  - the PR description incident's reproduction: one stale-description finding,
    no commit, one exact write, a clean review of the unchanged HEAD and
    `READY_FOR_MERGE`, with no push and no `BLOCKED`; a mixed fix sends the
    description before the push and loses neither;
  - a body already equal to the payload is observed with no write and
    `changed: false`, and the finding stays open to the next review;
  - a missing, duplicated or altered marker, a broken binding, a removed
    closing line, and a closed, merged, fork or moved PR refuse with nothing
    written; a stale digest at plan time and a concurrent edit at any later
    read conflict and never overwrite; a conclusive refusal is not retried,
    and an unknown outcome is decided by a read within the attempt bound;
  - a body with a literal `^` is read exactly, so the sanitizer is neither a
    false conflict nor a false verification;
  - a body the fixer could not read whole (over the quoted bound, redacted, cut
    by a file bound, unreadable for a PR or comment failure, edited since the
    entry, or rewritten by `gh`) is not offered under `auto` or `approve`, a
    request is a correction, and nothing is written;
  - text leaving a fence, an HTML comment or another HTML construct open is
    published through the whole path with the controller's block ahead of it;
  - a body edited after it was verified stops the plan before each later write
    and before the fix is recorded, across a crash and within one process,
    including after the push; only the exact payload lets it finish, with no
    second write, and a decline is refused once a later write may be out;
  - a process killed at each step of the journal finishes from the journal
    with one write and no second fixer launch; an operator's approval, decline
    and plain unblock each do what `status` says, and a reason is not evidence;
  - `off` offers nothing and refuses the resolution, `approve` holds the exact
    target and payload, and a configuration change neither widens nor narrows
    a saved record; a dry run writes nothing; a tampered record and a label
    older than 15 carrying K12 state are refused.

### 6.2 The EPIC #158 test-matrix ownership

The table below is EPIC #158's ownership table, copied verbatim; this
record does not change it. The per-kind tests of §6.1 refine these rows and
assign no owner the table does not.

| Scenario | Owner(s) |
|---|---|
| effect write succeeds, state save crashes | #160; #161 #162 #163 #164 |
| effect intent saved, write never happens | #160; #161 #162 #163 #164 |
| timeout during the write | #160 |
| duplicate invocation after restart | #160; #161 #162 #163 #164 |
| human mutation between intent and effect | #160; #161 #163 #164 |
| remote resource already exists | #160; #161 #162 #163 |
| existing resource has a conflicting identity | #160; #161 #162 #163 |
| duplicate PR / comment / follow-up markers | #161 #162 #163 |
| branch / HEAD drift; external push by a human | #161 #163 #164 |
| provider failure before / after a local commit | #161 #163 #164 |
| malformed `CONTROL_RESULT`; correction path | #161 #162 #163 #164 |
| stale `REVIEW` | #162 |
| `FIX` finding-resolution mapping | #163 |
| `REPLAN` old/new PR transaction | #164 |
| LOCAL zero-GitHub | #160 (no effect machinery), #165 (environment) |
| dry-run performs no external effect | #160; each phase child for its own plan output |
| logs and state bounded and redacted | #160 (records), #165 (environment, doctor) |
| ADR 0002 cleanup unchanged | #160 (controller git through the executor), #165 |
| Claude Code / OpenCode / Pi do not regress | #161 #162 #163 #164 #165 |
| SDK providers consume the same authority policy with no engine branch | #165 |
| an agent-side write attempt fails closed, and a leaked one is detected rather than adopted | #165 (with #161–#164's unjournaled-object rule) |

## 7. Non-goals

- No change to ADR 0001, 0002 or 0003 (§4 states how this record composes
  with each).
- No redesign of `MERGE`, the merge gate, or the replan close and
  compensation.
- No class or function names imposed on the implementation. Only modules
  are placed (§2.12).
- No OS sandbox design beyond naming its boundary (§2.11). That is Wave 2A.
- No SDK-specific policy (#149), and no interaction design (#126, #134,
  #148).
- No production code, tests, prompts or configuration in this change.

## 8. Consequences

- **The source of authority moves.** After Wave 1, an agent's work product
  is a local commit plus a validated `CONTROL_RESULT`. Every externally
  visible write is the controller's, and it is durable, reconciled and
  bounded.
- **Recovery after lost state gets stricter.** Recovery of a review round,
  or a progress comment, whose local state was lost (for example after
  `run --force`) no longer hands the old object to a new agent invocation
  to adopt. It blocks, naming the object, and an operator removes it. This
  is the price of never adopting authority-bearing objects on sight.
- **The `FIX` resolution reply disappears from PRs.**
- **Documentation follows behaviour.** Each child updates the guides its
  change affects. #165 also updates AGENTS.md's "Project" and "Runtime
  model" wording, which still says agents own GitHub content creation.
  If implementation contradicts a decision here, the implementing child
  amends this record, with a recorded rationale.
