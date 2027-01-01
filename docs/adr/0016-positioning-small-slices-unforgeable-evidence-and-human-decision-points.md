# ADR 0016. Positioning: small slices, evidence the agent cannot forge, and human decisions where change is expensive

- **Status:** the positioning (D1 to D3) is accepted by the maintainer,
  recorded by merging the pull request that adds this record. D4 to D10
  are the technical direction that follows from it. Their boundaries
  were tightened in that pull request's
  [architecture reviews](https://github.com/iceboundrock/AutoForge/pull/621#issuecomment-7273342087),
  which are review opinion, not authorization. Each item is implemented
  and authorized through its own issue and the ADR amendments it needs;
  none is implemented by this record. §7 lists what the maintainer has
  not decided yet.
- **Amended (2026-12-04, #626).** §8 records the decisions the
  maintainer took on 2026-11-30 on #574's architecture audit: corrected
  coupling figures for §1.2 and D10, an incremental, seam-first engine
  decomposition, composition rather than permanent mixins, Issue Working
  Memory removed unconditionally, protocol 23 as the state baseline, the
  container backend retired, and an agent's `failure` routed by the
  controller to `BLOCKED`. The passages they supersede are kept as
  written and marked. The amendment changes no code, protocol number or
  gate; each decision says what `main` does and which issue owns the
  rest.
- **Amended (2026-12-07, Q13 / #617).** §9 records the maintainer's
  decision on how #617 restarts: the operational baseline pinned at
  `main` `69bafe05` (protocol 23), which is not a pre-remediation
  baseline; #617 as a small first slice; #628's stale dependency on
  #617 removed; and the limits of the pin's evidence. §5 step 1 is kept
  as written and marked. The amendment changes no code, protocol number
  or gate.
- **Amended (2026-12-08, #651).** §10 records the maintainer's
  exception to D9's first freeze for inline review comments: a change of
  how a REVIEW round is published, which adds no routing, bound, verdict
  input or gate. Implemented with protocol 24 by the change that adds
  this section.
- **Amended (2026-12-13, #643).** §11 records the maintainer's
  exception to D9's first freeze for the PR's title: what K12 may
  replace on the run's own PR is the title beside the description. It
  adds no routing, bound, verdict input or gate. Implemented with
  protocol 25 by the change that adds this section.
- **Amended (2026-12-29, #682).** §12 records the maintainer's decision
  to remove the `bwrap` outer sandbox: isolation of the operator's
  machine is left to the agent CLIs, and `sandbox.mode: disabled` is the
  only mode. D2's "`bwrap` (ADR 0005) stays" is superseded and marked.
  No protocol number changes. The change that adds this section makes
  the operator-visible part; the code goes in the pull requests that
  follow it.
- **Written at:** `main` `17c0d54` (2026-11-29). Every figure in §1.2 not
  attributed to the local audit was measured there.
- **Changes no code, configuration key, state field, protocol number,
  prompt or default.** It changes what new work is for, which work stops,
  and what an agent working on this repository should build first.
- **Related:** ADR 0004 (typed effects; K10, the controller-verified
  operator comment, which D4 reuses), ADR 0006 (candidate evidence; D6
  needs an amendment of its D2.5 for checks that read the base), ADR
  0008 (the scheduler, which runs D5's slice chains), ADR 0011 (stop
  codes, needed before D5's budget or D4's drift check may stop a run),
  ADR 0015 (D7.5's independent verification and its `checker-altered`
  outcome, which D6 makes a first-class check; D14's fresh sessions,
  which §7.3 keeps); #184 (the roadmap), #255 (the Public Alpha,
  cancelled; §5), #548 to #552 (risk floor, tiers, plan binding,
  decision packet, drift), #520 (the review packet), #524 (post-merge
  outcomes), #595 (WIP and admission pacing), #616 (admission exclusion), #574
  (architecture audit), #576 (engine decomposition), #617 (run
  scorecard), #318 and #582 (evaluation of EPIC #315). The 2026-12-04
  amendment (§8) adds ADR 0009 (the protocol 23 baseline), ADR 0012 (the
  stop matrix #627 amends), ADR 0013 (the retired container backend), ADR
  0015 (Memory's removal), `docs/architecture-audit.md` (#574's audit,
  decided on #625), #579 and #627, #628 and #637 (the decisions' owners).
  The 2026-12-07 amendment (§9) adds #573 (the remediation EPIC #617
  belongs to), #505, #575 and #632 (changes that landed before the pin).

## 1. Context

### 1.1 The external argument

Ten pieces of practitioner evidence from 2026, mostly talks from the
same conference season, were read for this record. They disagree on how
far autonomy can go, and the disagreement is informative. The figures
in this section are the speakers' own and were not verified here; those
of §1.2 were measured on this repository.

The case for keeping humans in the loop at the right places:

- **Dex Horthy, *Why software factories fail*** (HumanLayer, AI
  Engineer World's Fair 2026). RLVR rewards a passing test and never
  penalises damage to maintainability, because the cost of bad design
  arrives in weeks or months, not in a verifier's seconds. More reviewer
  agents and more loops raise the floor and catch cheap mistakes; they do
  not raise the ceiling. The high-leverage human work is upstream:
  product intent, architecture, program design (types, signatures,
  call-stack and file-tree diffs) and vertical slices reviewed 100 to 200
  lines at a time. The realistic target is a steady 2 to 3 times, not 10
  to 100. Verification of your own code is the one part nobody can sell
  you.
- **Lauren ("Potato"), on a desktop client most of whose PRs agents
  write.** Invest in the agent's environment in order: code and API
  design, then lint rules and types, then runtime and formal
  verification, and prose last. Every correction of an agent becomes a
  deterministic check or an API that removes the problem. The codebase
  is the agent's largest input, and comments and Markdown are where
  agents write their justifications for not doing the right thing.
- **Jarred Sumner (Bun).** The verification strategy decides the
  implementation strategy. The trustworthy oracle is a test that
  predates the change and that the agent could not touch. A scorecard
  that is re-measured continuously keeps a large agent-written project
  from silently getting worse. For a large project that has not shipped,
  rewriting is easier than refactoring, as long as the oracle stays
  fixed.
- **Armin Ronacher (Earendil, the Pi agent).** Pi's core harness has not
  changed in a year, yet it became much more capable as models improved;
  most harness tricks and plugins of a year ago are no longer needed. In
  his own sessions the corrections and aborts he needed fell with each
  model generation, while the 90th-percentile run time of one task grew
  from about 2.5 to over 14 minutes. His prompts per day stayed flat
  (120 to 190) while agent-active time grew many-fold; of 141
  repositories he started in a year, the ones he keeps maintaining stayed
  at 10 to 15. Human attention is the constant that paces everything. He
  has the agent write a short summary and a typeset HTML page before it
  verifies, so he can understand a change without reading the code, and
  warns against uncontrolled growth of code and dependencies.
- **Steve Yegge (Gas Town, beads).** Two orchestrators he wrote to make
  models better at engineering work such as code review were "a really
  bad idea, complete failure": huge monoliths that fought the bitter
  lesson. Every model generation builds something slightly too big for
  it to handle, and the next one has to burn it down; his own factory is
  rewritten about every two months. At 50 to 100 features a day it
  overwhelmed his users, who asked him to slow down. Agents write every
  ruling into an append-only record nobody cleans up, and a factory
  scolded into caution fences itself until no legal work is left. The
  mechanical layer of a factory (merge queue, CI, reviews, loops) is, in
  his words, something Claude can build in an afternoon and not worth
  buying. More agents need more humans, not fewer.
- **Sydney (LangChain), on proactive personal agents.** An agent given a
  goal gives the human work, so the human's attention becomes the scarce
  resource. Her taxonomy of a notification: relevant, noise, a missed
  signal (the costly case) or useful silence. Edits to an agent's draft,
  a rejection and no response at all are all feedback, and the outcome
  of an action matters more than the draft. Her nightly job that distils
  feedback into memory at first kept every correction, generalisable or
  not. Organization-wide memory changes only through PR review, while
  personal memory is unguarded. An agent looping on a goal
  over-optimizes it against constraints nobody stated. Autonomy should
  be extended progressively, as trust is earned.

The case for autonomy, and where it holds:

- **Walden (Cognition, Devin)** reports 40 times more merged PRs in a
  year against 2.7 times the headcount, with quality "just as high if not
  higher". These are self-reported figures with no quality data shown.
  What makes the autonomy work in his examples is the oracle: an Android
  app kept at parity with an existing iOS app tested pixel for pixel,
  every service runnable locally against mocks in a VM rebuilt hourly,
  and review done on evidence (videos) rather than code. His team also
  runs agents over the factory's own records to propose improvements
  (a faster CI step, a lint rule that would catch bugs before review).
- **Justin McCarthy (Diffusion)** argues the opposite of his title, "stop
  building software factories", in part: put work that keeps existing
  "promises" (features, cost, security) into a continuous background
  factory and keep it there, ask it for "the same but faster, cheaper,
  safer", and keep anything that needs "better", meaning new intent and
  taste, out of the factory. A loop without a feedback leg amplifies
  noise. Factories simplify over time as models improve, and production
  must be rate-matched to what customers can absorb.

Two production systems closest to AutoForge's own shape:

- **Kush (Duolingo)** describes a pipeline that backfilled unit tests in
  a ten-year-old iOS codebase: more than 700 merged PRs and about 225,000
  lines of tests, every PR approved by a human, MVVM coverage from 9% to
  59%. Its first quality layer is a deterministic contract: a test PR
  that touches any file other than a test, mock, fake or stub is closed.
  An AI review and a narrow LLM judge come after it (the judge rejected
  73 of about 1,200 PRs). A lifecycle state machine takes one action per
  open PR per pass: close it as stale after about three weeks, give a
  rejected file a 30-day cool-down, cap CI repair at five attempts, and
  route review by `git blame`. Pre-commit failures are fixed by a
  deterministic action, not an agent. At one point 13.6% of PRs failed
  on lint, 62% of those on two rules; the fix that worked was running the
  agents where they could build and lint, plus removing low-signal rules.
- **Stephen Chin and Cassandra Chin (TraceTune, Relate)** find that
  agent-written PR descriptions often state things that are not true,
  because the agent writes from its compressed session context. Their
  example is a PR claiming its checks passed when the trace shows two
  commands run concurrently that only pass when run in sequence. They
  build a deterministic evidence brief that links each fact to its
  source, have a strong model write and cheaper models check the draft
  against the brief, and report about half the tokens with slightly
  better scores (2 to 4 points out of 100, judged by LLMs on their own
  benchmark: weak evidence).

Read together, autonomy holds in proportion to the strength of the
oracle, and human attention is needed in proportion to the novelty of
the intent. Bun's rewrite and Cognition's Android port had strong,
pre-existing oracles; the failures Dex and Steve describe did not. That
is the rule D4 and D6 encode.

### 1.2 The internal evidence: AutoForge is the codebase that argument describes

| Measurement at `17c0d54` | Value | How |
|---|---|---|
| `src/autoforge/engine.py` | 22,851 lines; `ControllerEngine` alone 20,852 lines and 489 methods | `wc -l`; `ast` over the module |
| Python under `src/autoforge` | 112,827 lines | `find src/autoforge -name '*.py' \| xargs cat \| wc -l` |
| State protocol bumps since 2026-09-01 | 21 | `git log -G'__protocol_version__ = ' -- src/autoforge/__init__.py` |
| Prose an agent is pointed at | `docs/agent-guides/` 135,826 words; `docs/adr/` 235,271 words, with "amendment" or "amended" on 262 lines | `wc -w`; `grep -c` |
| Prompt templates | `review.md` 3,485 words, `fix.md` 2,813, `analyze_execute.md` 959; prohibitions ("never", "must", "do not" and the like) 37, 33 and 17 | `wc -w`; `grep -o -i -w` |
| PRs merged since 2026-10-01 | 165, of which 149 from `autoforge/*` branches | `gh pr list --state merged` |
| Their size (additions + deletions) | p25 619, **median 1,710**, p75 3,637, p90 5,992; 10% at 200 lines or fewer, 39% at 1,000 or fewer | same |
| Tests | 6,626 test functions; 6 module-level `autoforge.engine.*` names patched; 24 of 134 test files reference 76 private engine members, 383 times | `grep` over `tests/`; the private-member count is lexical (`(engine\|eng\|self\.engine)\._[a-z_]+`), an order of magnitude |

*Corrected on 2026-12-04 (§8, A1).* The Tests row is kept as written
and understates the coupling: its own regex matches 42 test files, not
24, and an AST reading finds 89 private members, 448 references and 16
patched `autoforge.engine` names. The other rows were not re-examined.

Most of this code was produced through AutoForge's own loop. A
read-only audit of the maintainer's local runtime state on 2026-11-30
found 50 of 60 runs reaching `READY_FOR_MERGE`; it is local, has a
selection bias (cleaned-up runs are invisible) and recorded no cost. The
PR figures above are GitHub's. They show the size and origin of what was
merged, not that every merged PR had a clean review, and not that REVIEW
and FIX caused the engine's growth. What they support is narrower: a
review of each change's local correctness has not, on its own, kept the
codebase changeable, and adding rounds to that review does not change
what it can see.

The most recent work raised that floor further: #452 to #456 teach
REVIEW and FIX to recognise a recurring failure class and stop on it.
That work is useful and stays. The direction it extends, more
sophistication inside the REVIEW/FIX loop, is the kind of orchestrator
Steve Yegge describes abandoning, and the prompt sizes above show where
it has accumulated.

Roughly 32k of the 113k lines are subsystems around the agent's own
execution: the container backend (4.7k), Issue Working Memory (5.0k),
SDK providers and the interaction broker (6.5k), the parallel scheduler
and its worker (9.1k), and stop recovery (6.8k). Implementation quality
inside a harness is the layer where model vendors, who own the weights
and train inside their own harness, hold the advantage AutoForge cannot
match. Some of that code also compensates for one CLI version's
behaviour (#439, #507, #479, #434); Armin Ronacher's and Justin
McCarthy's observation that such compensation goes stale as models
improve is what D3's expiry rule answers.

## 2. Decisions

### D1. What AutoForge is

> AutoForge turns a GitHub issue into a chain of small pull requests,
> each carrying evidence the agent could not forge, and asks the
> maintainer only for the decisions that are expensive to change later.

The user is an individual maintainer or a small team on GitHub with a
codebase that has to stay changeable for years, using models from more
than one vendor. The value AutoForge can hold against vendor factories,
and against a factory its user builds in an afternoon, is not the
mechanics of a loop. It is a discipline: the tier and plan gate that put
human attention where change is expensive, slices sized for review,
evidence the repository owner controls and the agent cannot alter, an
attention budget the controller enforces, and human decisions bound to
a SHA or a digest and verified on GitHub. The kernel's crash safety and
authority boundary are what make that discipline trustworthy.

**What "could not forge" means.** It is a claim about provenance, not a
proof against manipulation. A reviewer is shown five kinds of statement,
each labelled with its kind:

- an agent's claim (its summary, its `tests` field, a FIX resolution):
  recorded, never evidence;
- controller-observed execution: a command the controller ran on the
  exact candidate, with its status and output;
- trusted-definition validation: a check whose definition and inputs come
  from the base, not the candidate (ADR 0006, ADR 0015 D7.5);
- an independent oracle: such a check that also predates the change;
- a human's judgment, bound to a digest or a SHA and verified on GitHub.

The candidate's code still runs inside every check, so it can still
influence a test, a report or a benchmark. Frozen checker definitions
and inputs, report integrity and binding to the exact candidate narrow
that; they do not close it.

### D2. What AutoForge is not

- Not a lights-out factory. Unattended merging is not a goal; a human
  merges. The controller-owned `MERGE` stays behind `safety.allow_merge`
  as it is. Its rehearsal (#618) was a gate of the Public Alpha; with
  that Alpha cancelled (§5) it gates nothing, and #184 decides whether
  it is kept.
- Not a competitor on implementation quality. The agent CLIs implement;
  AutoForge does not build a better harness around them, and does not
  try to make the models smarter.
- Not a multi-agent system inside one issue, not an LLM task planner
  across issues, and not a long-running agent given a goal to optimise.
  Slices come from a plan a human approved (D4, D5); an issue whose goal
  is a metric is accepted on D6's measured delta, not by an agent's
  judgment.
- Not a sandbox platform. `bwrap` (ADR 0005) stays; further backends
  stay frozen. *Superseded in part on 2026-12-04 (§8, A6):* the
  container backend is retired, not frozen, and #628 removed its code.
  `bwrap` stays and no other backend is pursued. *Superseded in part on
  2026-12-29 (§12, #682):* `bwrap` is removed too. No other backend is
  pursued, and AutoForge has no outer sandbox.

### D3. The kernel stays, stops growing, and its workarounds expire

The state machine, typed effects (ADR 0004), GitHub read-back, candidate
evidence and review certificates (ADR 0006), the repository lock and
crash recovery are kept. They are the foundation of D1, not its selling
point. From this record on:

- `LEGAL_EDGES` (`src/autoforge/transitions.py:105`) changes only for a
  decision that needs a new edge and records why none of D4 to D6 can do
  without it.
- A new capability does not go into `ControllerEngine`. It is a module
  with an explicit interface that the engine calls, which is the shape
  #576 part A moves the existing phases toward.
- **Workarounds are registered and expire.** Code that exists to
  compensate for one provider's or one CLI version's behaviour (for
  example a CLI kept alive by a background task, a result delivered
  before a timeout, an idle-timeout relaunch) is listed with the provider
  and versions it answers, a test that shows the behaviour it compensates
  for still occurs, and a counter in #617's scorecard. A workaround that
  has not fired in a configured number of real runs becomes a removal
  candidate. Its test is what proves it is still needed. Inactivity is
  a signal, not proof: a mechanism for a rare failure, such as a crash
  window, is not removed because it has not fired.

### D4. A plan gate before code, sized by a deterministic tier

Four parts, owned by #548 to #551 and the minimal part of #552:

1. **Tier.** A deterministic floor on two axes, computed from the issue
   (labels, paths it names) and again from the plan's file-tree diff.
   - **Kind of change.** *Promise-keeping* work (refactor, performance,
     dependency upgrade, security fix: behaviour must not change) versus
     *intent-changing* work (a feature, a change of behaviour).
   - **Risk and oracle.** Protected paths, the state protocol, CI,
     credentials, public API, estimated lines, a **new third-party
     dependency** (a change to `pyproject.toml`, `package.json`,
     `go.mod` and the like) all raise the tier. The strength of the
     oracle is whether the files changed are covered by checks that
     predate the change, with no `checker-altered` outcome (D6).

   | Tier | When | Before ANALYZE_EXECUTE | Approval |
   |---|---|---|---|
   | Direct | small, no risk factor | nothing | none |
   | Short spec | intent-changing, or any risk factor | one page: intent, non-goals, file-tree diff, validation | configurable, off by default |
   | Full | intent-changing and large, or touching the protocol, the state machine or a public API | the above, plus call-stack diff, key types and signatures, slice plan | required |

   **Risk obligations dominate oracle strength.** A risk factor's
   obligations (Full for the protocol, the state machine or a public
   API; a protected path's review) apply whatever the kind of change and
   however strong the oracle: a refactor of transition code can pass
   every existing test and still lose crash or authorization semantics.
   Oracle strength relieves only intent approval: promise-keeping work
   with a strong oracle and no risk factor needs no product approval
   however large it is, but it is still sliced (D5) and still carries
   D6's evidence. Promise-keeping work with a weak oracle is treated as
   intent-changing.

   **Every candidate is assessed again,** Direct included, from trusted
   policy and the paths it actually changed. A candidate assessed above
   its approval stops before review and needs the missing approval before
   it goes further; a risk that cannot be assessed counts as the highest.
   The assessment is #549's single shared classifier (decision S2 on
   #548), with its monotonic escalation and independent obligations; D4
   adds no second classifier.

   **Autonomy is extended by the maintainer, on data.** A clean record
   in #617 for a kind of issue (D4's path-contract kinds first) may
   justify proposing a scoped policy reassessment. It does not by itself
   establish that an approval requirement is unnecessary: the record may
   be clean because the requirement worked. Relaxing a discretionary
   threshold needs a bounded evaluation, the maintainer's explicit
   approval and a versioned rollback path under #594. Nothing lowers a
   tier automatically, and mandatory risk floors and authorization
   obligations stay unchanged.

   **A path contract per kind of issue.** An issue's kind, from its
   labels, carries a deterministic contract on the paths a candidate may
   change, checked at `_gate_producer` before any review: *tests only*
   (test files and test doubles, not runner configuration, plugins or
   hook files that change how checks are discovered or run), *refactor*
   (no checker input changed, added or removed, so no
   `checker-altered`), *dependency upgrade*
   (manifests, lockfiles and the code that adapts to them), *docs only*.
   A candidate outside its contract is a stop, not a finding: it is the
   cheapest check there is and it runs first. The contract is narrower
   than plan drift and needs no plan.

   A model, including a cheap classifier, may raise the tier, never lower
   it, and its output never approves anything.
2. **Plan.** A read-only launch writes it; the controller verifies the
   worktree's HEAD did not move and its tree is clean. Its reply is a
   typed block parsed as strictly as `CONTROL_RESULT`. The controller
   renders it and posts it as an issue comment with a marker and the
   content's digest, as #551's decision packet: the question, a
   recommendation, the verified facts, the uncertainty and the
   consequences, with the detail on demand.
3. **Approval.** A plan approval is a claim kind of its own. K10's
   `OPERATOR_COMMENT` decoder (`src/autoforge/claims.py`) requires a PR,
   a review round and a finding, which a plan made before any code does
   not have. The approval reuses K10's authorization and read-back
   (write permission, posted after the plan comment, verified on GitHub)
   and binds the repository, the issue, the plan digest, the approved
   scope, the base revision and the policy identity. A change to any of
   them voids it.
4. **Binding and drift.** `run` refuses a Full-tier issue without a valid
   approval and hands the plan to ANALYZE_EXECUTE. `_gate_producer`
   (`src/autoforge/engine.py:7937`) checks that the files changed are a
   subset of the plan's file-tree diff.

The approval's durability is #548's and #550's to define: across `run`,
`step`, `resume`, `unblock`, worker admission, takeover and replan, and
for an approval edited, deleted or revoked, a material change of plan or
policy, and GitHub being unavailable. One rule is fixed here: recovery
never substitutes a newly approved plan for the one that governs an
existing candidate. Keeping the approval on GitHub with no `state.json`
field, and adding no phase or edge, are preferences that would keep the
gate out of the pre-Release protocol window. They do not outrank durable
binding or crash safety; #548 chooses the minimum persistence that holds
both.

### D5. Slices are native sub-issues, every slice has a budget, and output waits for attention

A Full plan's slice plan becomes a chain of native sub-issues, each
naming the plan digest and its slice. v1: the operator creates them; a
later controller-owned typed effect may. ADR 0008's scheduler admits the
next slice when the previous one closes as completed, so the human's
merge sets the pace by design.

`_gate_producer` gets a changed-lines budget per tier (from `git diff
--numstat` between the base and the candidate). It runs in shadow first,
as a fact shown to REVIEW; it becomes a stop only after ADR 0011 has
added its code (`slice-over-budget`) and #617 has measured it. The
alternative of several ANALYZE rounds inside one PR was rejected: it
needs a new edge, a protocol bump and a change to certificate binding,
and still ends with one large PR to merge.

The budget is a reviewability heuristic, not a universal cap; §1.1's
100 to 200 lines are Dex Horthy's figure, not a limit this record sets.
Mechanical moves, generated files and lockfiles are counted apart or
covered by an authorized exception, so the budget does not reward
cutting one coherent change into fragments. A slice has one intent, its
own verification, and is safe to merge alone.

**A review WIP limit.** Production is rate-matched to the maintainer's
attention, which is the one point every source of §1.1 that measured it
agrees on. `scheduler.max_parallel` bounds concurrent work; this bounds
finished work nobody has looked at. #595 owns it inside ADR 0008's
scheduler, and this record adds no admission logic of its own. Its
boundaries:

- What it counts is named exactly. The `ai-implementation` marker says
  which issue and run own a PR, not that the PR is at `READY_FOR_MERGE`:
  PRs in REVIEW, FIX or `BLOCKED` carry it too. A limit counted from the
  marker alone is an open-implementation-PR limit and is called that. A
  verified-backlog limit takes its count from the run's state, its
  current valid certificate and candidate, and the PR's live status.
  Active work, open PRs, the verified backlog, waiting human decisions
  and stale or unknown observations are reported apart.
- It refuses admission of new work only, never the continuation,
  resumption or recovery of an existing run.
- Admission capacity is reserved under the scheduler's existing locking,
  so two concurrent admissions cannot both take the last place.

**A lifecycle after `READY_FOR_MERGE`.** Today a run stops managing its
PR once it is ready, so a PR nobody reviews holds a WIP place forever.
The rules, all read from GitHub and taking at most one action per PR per
pass:

- a PR unreviewed for a configured time is marked stale in the
  operational status (D8), and the maintainer decides whether to close
  it;
- when a human closes a run's PR unmerged, its issue is kept out of
  admission for a configured cool-down, through #616's admission
  exclusion rather than a second mechanism; #595 and #616 decide whether
  the close sets it or only proposes it;
- a reviewer may be requested from `CODEOWNERS` or from the most
  frequent author of the changed lines, through a new controller-owned
  typed effect (ADR 0004), since requesting a review is a GitHub write.

### D6. Controller-run evidence is the quality authority; LLM review raises the floor

The checks below are run by the controller, from inputs no agent wrote,
and each runs in shadow (a finding for REVIEW) before it may gate:

- the changed-lines budget (D5) and plan drift (D4);
- **checker inputs left alone:** ADR 0015 D7.5's contract is kept as
  written. A candidate that changed, removed or added any checker input,
  a new test included, is `inconclusive` (`checker-altered`) for the
  trusted checks, with the changed paths. That covers an addition that
  changes what the checks discover or how they run (runner
  configuration, a plugin, a `conftest.py`) without editing an old file.
  Nothing implements the outcome yet. The evidence contracts are
  language-agnostic, built on commands the repository declares;
  diff-hygiene heuristics are opt-in rule packs reported alongside, the
  first for Python (deleted `assert` lines, a new bare `# type: ignore`,
  a new `except` that only passes);
- **candidate-authored tests as supplemental evidence:** the trusted
  checks still run from the base's inputs. Separately, the candidate's
  new tests run on the merge base and on the candidate under the
  controller's inputs. For an issue the controller can verify is a bug,
  a relevant behavioural failure on the base and a pass on the candidate
  is expected (the `[QG-C2]` proposal); for a characterization backfill,
  a pass on both. An import, collection or environment failure on the
  base proves nothing about behaviour. These tests join the trusted
  checks only once merged through a human-reviewed PR (D7);
- **named promises, judged against the base:** the repository declares
  its promises as named checks with a direction (tests pass; a benchmark
  does not slow by more than a stated margin; a bundle does not grow; an
  API stays compatible), and the controller runs each on the merge base
  and the candidate and reports a regression. This is what lets
  promise-keeping work (D4) run with less human attention, and what
  accepts an issue whose goal is a metric. Such an issue names the
  promises it must keep alongside its metric, since an agent given a
  goal optimizes it against whatever nobody stated;
- the target repository's own lint and complexity ratchet, when it has
  one.

The supplemental evidence and the named promises are the first
validation definitions that read the base. They need an amendment of ADR
0006 D2.5 (their evidence key includes the merge base, and a moved base
voids them alone) and of ADR 0015 D7.5 (supplemental evidence as a
category beside `checker-altered`). Neither gates before those
amendments are accepted, and this record narrows neither contract.

Evidence is only as usable as it is cheap and repeatable. `doctor`
should say whether the configured checks run under
`validation_network: isolated`, and caching a check's environment per
base SHA is the first optimisation to measure.

**Environment parity.** An agent that cannot run the repository's own
checks in its worktree finds out only from the controller's validation,
after a whole launch; Duolingo's lint figures (§1.1) are what that
costs. `doctor` should report whether each configured validation command
runs in an agent worktree's environment, and ANALYZE_EXECUTE and FIX
are told the exact commands. Duolingo's figures are also the kind of
measurement ADR 0010 asks for before a controller FAST pre-check is
built.

**The facts in a PR body are the controller's.** `analyze_execute.md`
asks the agent for a PR body that says "how it was tested", and the body
is published as returned. That is the claim TraceTune found most often
wrong. The controller renders a verification section from its own
validation records (commands, SHAs, results) and appends it; the agent's
body carries the why, the judgment and the risk, which is what
`docs/non-code-rules.md` already asks of a PR description in this
repository. The agent's `tests` field is compared with the records, and
a disagreement is shown to REVIEW. Changing the template follows
`docs/agent-guides/control-result-protocol.md` and is its own task.

**A change brief built from controller records.** REVIEW and FIX
launches get a deterministic brief: diff statistics, the files changed
against the plan or the path contract, the evidence above, and the PR's
earlier findings with how each was resolved. `validation_evidence.md`
is its starting point. Every line carries its source and its kind (D1):
what the controller ran and observed is stated as such, and an earlier
finding or FIX resolution is shown as the claim it was, with whether
anything verified it. The agent need not reconstruct what happened, and
nothing agent-proposed is presented as fact.

**The review packet** (#520), the post-code counterpart of D4's decision
packet, sets two things side by side: the agent's
account of the change (a structured summary in its result: intent, what
changed, what was deliberately left alone) and what the controller
verified (diff statistics, files against the plan, the evidence above).
Where they disagree, for example a file the summary names that the diff
does not touch, the packet marks it. The account helps a human
understand quickly; it is never evidence. Artefacts a reviewer looks at
(screenshots, command output, benchmark tables) are produced by
commands the repository configures and the controller runs on the
candidate, never by the agent's own recording.

LLM review stays and keeps its role of catching what is cheap to catch.
It is not where a new quality investment goes.

### D7. A correction becomes a check, and prose is pruned

When a finding class recurs (#454's detection), the run's way out
includes a proposal: a lint rule, a test or an API change for the target
repository that would have prevented the class, delivered as its own
slice for a human to accept or decline. A recurring class is not
answered with more prompt text. An agent may propose a check or a
verification procedure; it joins the trusted checker inputs only through
such a human-reviewed PR, never by the agent's own write.

This repository follows the same rule, because every source of §1.1
that discussed prose found it accumulates and is never deleted:

- Guidance is biased toward concise, relevant, non-duplicated text, not
  held to a quota. A recurring failure a check can detect objectively
  becomes a check, and a "must" or "never" in `docs/agent-guides/` that
  a test or import contract already enforces names it instead of
  restating it. Judgment and operational instructions no check can
  replace stay. Retiring a rule goes through #594's policy lifecycle and
  promoting a failure to a check through #519 and #566; neither relaxes
  a mandatory gate or a safety invariant.
- An ADR whose dated amendments have accumulated is consolidated into a
  current text; the history stays in git.
- A prompt template states what the controller enforces and verifies,
  and drops a prohibition the controller already enforces (an agent
  holds no GitHub credential; every claim is read back; an illegal
  transition is refused). What stays is what an agent must know to do
  the work right. Changing a template follows
  `docs/agent-guides/control-result-protocol.md` and is its own task.
- The pruning is done on a schedule by a human or by a different model
  reading with the instruction to delete, since the agent that wrote a
  passage is the one least willing to remove it.
- Checks are pruned too. A validation command or lint rule is kept for
  the problems it catches, measured by #617 against the rework it causes.
  One that mostly produces churn becomes a candidate for refinement,
  retirement or an authorized deterministic fix, subject to #594's
  policy lifecycle, a risk assessment, and the preservation of mandatory
  safety and quality gates. Low frequency or churn alone never retires a
  safety-critical check, and this authorizes no controller-run code
  modification (§7.6).

### D8. The scorecard measures human leverage, and the factory reports on itself

#617's run scorecard records every launched run and attempt, including
failed, canceled, blocked, abandoned and no-PR outcomes, with missing
data marked as missing; counting only merged PRs would measure the
survivors. Per run: changed lines, tier, review rounds and token cost,
with total cost and rework attributed to verified outcomes separately.
The primary measure is **human interventions**, counted as actions a
human took: `unblock`, operator comments, rework requested after
`READY_FOR_MERGE`, an interrupted run resumed. A `BLOCKED` is recorded
with its stop code as an event and counts as an intervention only
through the human action that follows it. Review-specific metrics stay
with #360.

Two further signals follow. **What each ask of the human led to:**
approval with or without edits, rejection, rework, continuation or no
response. An unchanged approval is not evidence that the approval was
unnecessary, since it may discharge a mandatory authorization, and an
edit is not by itself evidence that the interruption was necessary.
Mandatory authorizations are kept apart from discretionary requests for
attention, and avoidable interventions are assessed separately, with
the uncertainty explicit. Silence is never approval. **Outcomes after
the merge:** a revert or a later change to the same code is a candidate
outcome signal, not proof of a defect or of a missed human decision;
normal evolution produces the same signal. #524 owns collecting and
attributing them, with observation windows and uncertainty, once its
stale split note pointing at the withdrawn #607 is cleaned up. #617's
minimal baseline does not depend on them; these are the lagging signal
of maintainability a per-PR review cannot give (§1.2).

The scorecard also records each launch's duration, so that the idle
timeout, launch timeout and step budgets are set from measured
percentiles rather than from what a model generation did once, and each D3 workaround's
counter. It records which provider and model served each role (writer,
reviewer, fixer), so that routing by role is decided on data: TraceTune
reports that writing needs the stronger model and checking against
evidence does not, which runs against the usual practice of putting the
strongest model on review, and its evidence is weak.

These numbers decide when a shadow check of D5 or D6 may gate, whether
D4's tier thresholds hold, and what a tier's token budget is. The same
local audit found no cost in any run log, although
`src/autoforge/claude_stream.py` already parses `total_cost_usd` from
Claude's `stream-json` into its summary; the gap looks like one of
recording, not of the CLI, and #617 owns finding and closing it.

Two read-only reports come from these records, with no authority of
their own (they are not ADR 0012's advisor, which acts on a stop):

- **an operational status** across the repository's runs: stalled runs,
  runs waiting on a human gate, `BLOCKED` stops and their reasons, the
  review queue against D5's limit, and the cost so far;
- **a periodic improvement report**: recurring finding classes, the
  most frequent stop codes, the slowest checks, workarounds that have
  stopped firing. Counting is deterministic; a model may group and
  phrase. Recurrence across distinct issues is the default signal for
  proposing a generalized guardrail, so a single correction is not
  promoted into a rule; a single independently verified high-impact
  defect, or repeated failure within one issue (#451), may also justify
  a scoped proposal. Proposing authorizes nothing: every proposal goes
  through D7's human-reviewed route and #519, #566 and #594.

### D9. What stops

- New elaboration of the REVIEW/FIX loop after #452 to #456.
- The review layers queued after #352 (#184's Phase 4), until #617's data
  shows review, not size or intent, is the bottleneck.
- EPIC #315's multi-agent expansion (#319, #321, #322, and the
  multi-agent parts of #320 and #332) and EPIC #353's task DAG planner,
  which D4 and D5 replace with a plan a human approved. The freeze does
  not reach single-agent correctness, crash safety, credential isolation
  or evidence integrity. ADR 0015 D5.3 assigns #332 the closing of the
  clean-exit window for the single-agent path too; that obligation stays
  and is scoped on its own, without the reducer. #320 and its PR #533 are
  audited for parts justified without the reducer; neither is assumed to
  land whole, and #184 records the dispositions.
- The container backend (#266), already frozen. *Superseded on
  2026-12-04 (§8, A6):* retired, and its container-exclusive code
  removed by #628.

Issue Working Memory and the SDK providers are open questions (§7), not
decisions of this record. *Superseded for Memory on 2026-12-04 (§8,
A4):* Memory is removed unconditionally. The SDK providers stay an open
question.

### D10. The engine's decomposition may be a re-implementation

#576 part A was planned as behaviour-preserving moves of methods into
mixins, then explicit phase handlers, and incremental decomposition
stays the default. A re-implementation of the phases as handlers with
explicit dependencies, held to the existing test suite **unchanged** (the
oracle condition Jarred Sumner names), is an option only once evidence
supports it, and today it does not. Only 6 module-level
`autoforge.engine.*` names are patched, but 24 of 134 test files reach
into 76 private engine members (§1.2), and limited patch coupling never
showed that the suite covers the engine's behaviour. #574 maps the
safety invariants, crash windows, external-effect ordering and recovery
behaviour to the tests that hold them, names the gaps and sets an
independent characterization baseline before either option is chosen.
This record approves neither.

*Superseded on 2026-12-04 (§8, A1 to A3).* The figures above
understate the coupling: 42 test files, 89 private members, 448
references and 16 patched module names, with 45 of the 63
engine-driving test files depending on the engine's internals. The
premise of limited patch coupling does not hold. #574 answered the
question this decision left open, and the maintainer chose incremental
decomposition, seam first, into composed modules rather than permanent
mixins. A re-implementation is not pursued.

## 3. Alternatives considered

- **Keep the position and move up the autonomy ladder** (a real
  controller `MERGE`, `UPDATE_EPIC`, unattended EPIC runs). Rejected: the
  retained local sample shows 50 of 60 runs reaching `READY_FOR_MERGE`,
  which does not establish universal review convergence or identify the
  primary bottleneck, and successful review of local correctness has not
  on its own kept the codebase changeable (§1.2). Removing the human
  from the merge removes the one point where that is seen. Cognition's
  results do not contradict this: where they report autonomy working, a strong
  oracle existed first.
- **Compete inside the harness** (SDK-level control, memory,
  multi-agent roles). Rejected as the main line: it is the layer where
  vendors who train inside their own harness hold the advantage, no
  local measurement identifies convergence inside an issue as the
  bottleneck, and the harness tricks of a year ago are the ones newer
  models made unnecessary.
- **A new PLAN phase in `LEGAL_EDGES`.** Not preferred for v1: a
  precondition at `run` and a check at `_gate_producer` may give the
  same guarantee without a state-machine change or a protocol bump. If
  #548 finds that durable binding (D4) needs one, binding wins.
- **A separate agent-speed work tracker** (beads and the like).
  Rejected: GitHub is the source of truth, and slices are native
  sub-issues so the scheduler and the human read the same graph.
- **A durable workflow engine or an evidence database** (Temporal, an
  embedded graph store). Rejected: AutoForge is one process on one
  machine with its own crash-safe state and journals, and its records
  are already typed and linked, so the change brief of D6 needs no
  database.
- **A proactive, goal-driven agent** (an always-on agent that creates
  or schedules its own work, or reacts to GitHub events). Rejected:
  AutoForge remains an operator-initiated local controller with its
  existing bounded scheduler (ADR 0008), not an always-on scheduling
  service, and D2 excludes an agent given a goal to optimize.
  Read-only observations and operator-triggered reports, such as D8's
  operational status, are not autonomous execution and grant no
  authority.
- **An LLM judge as the first quality layer.** Rejected: Duolingo's
  pipeline, the closest in shape to AutoForge, puts a deterministic path
  contract first and its judge after it; D4's contract and D6's checks
  take that place here.

## 4. Consequences and risks

- More, smaller PRs mean more context switches for the reviewer. That
  small, clean PRs are faster to review in total is the practitioners'
  experience, not something measured on this repository; D8 measures it.
- Planning adds latency in the Short spec and Full tiers, with
  mandatory human approval for Full and configurable approval for Short
  spec. If most work needs Full-tier treatment, #617's data should show
  whether that reflects the actual distribution of risk or thresholds
  that are needlessly conservative. Mandatory risk obligations stay
  unchanged either way.
- D5's WIP limit lowers throughput whenever the maintainer is slow to
  review. That is its purpose, but it will be felt, and the limit must
  be easy to see and to change.
- **The mechanical layer is a commodity.** A user can have a model build
  a merge queue, CI hooks and a review loop in an afternoon. Such a
  factory will lack crash recovery, credential isolation and read-back
  verification, and most users will not notice until something goes
  wrong. AutoForge competes only if its discipline (D1) is worth more
  than that convenience and costs little to adopt. A 113k-line tool with
  370k words of documentation is at a disadvantage against an afternoon's
  build, which is a further reason for D3, D7 and the freezes of D9.
- Vendors are adding planning to their own factories. What remains
  distinct is model neutrality and owner-controlled evidence; the market
  is narrower and the claim is easier to defend.
- About 30% of the package is in subsystems this record freezes or puts
  in question. Frozen code still costs: agents read it, the protocol
  baseline cut must carry it, and every refactor of the engine has to
  route around it.

## 5. Sequencing (#184 owns the queue)

On 2026-11-30 the maintainer cancelled the Public Alpha planned on the
earlier direction (#255). Work goes straight to this record's direction,
and a release is planned again once that direction has something to
show; until then no Alpha gate holds any item below.

1. Now: this record; D9's freezes applied on #184; #617 at its minimal
   baseline (run outcomes, review and fix churn, `BLOCKED` events, the
   duration and cost available, explicit missingness), with the rest of
   D8 following incrementally; the changed-lines budget in shadow.
   *Superseded in part on 2026-12-07 (§9):* no baseline was recorded
   before #573's remediation began to land. #617 restarts as a small
   first slice measured from the operational baseline `69bafe05`, which
   is not a pre-remediation baseline.
2. Then: #574's audit, which also decides D10 (done; decided in §8,
   A2 and A3); #576 part A; D4's path
   contracts; D6's checks in shadow, starting with `checker-altered` and
   the shared ADR 0006 amendment for the pre-patch failure and named
   promises; the controller-rendered verification section and the change
   brief; D7's pruning rules for this repository's guides, ADRs, prompts
   and checks; D3's workaround register; D8's operational status and D5's
   lifecycle after `READY_FOR_MERGE`.

   **The first pilot is a test backfill.** Characterization tests for
   existing code, on a target repository with low coverage, are the
   work with the strongest oracle and the lowest risk, and each merged
   one strengthens the oracle for later promise-keeping work. Every piece
   of their evidence is deterministic: the *tests only* contract, the
   trusted checks still passing from the base's inputs, the new tests
   passing on both the base and the candidate as supplemental evidence
   (D6, the opposite of a bug fix's expected failure), and a coverage
   delta the controller measures. The pilot exercises D4 to D6 end to
   end before the plan gate is built, and gates on nothing until D6's
   amendments are accepted.
3. Next: D4 (#548 to #551, with #551's decision packet) and D5's slice
   chain v1.
4. Later: D7's rule proposals for the target repository; D8's
   improvement report; a smaller persisted state, once #574's audit says
   what cannot be re-derived from git and GitHub.

## 6. What this record does not change

The safety invariants of `AGENTS.md`, the authority boundary, dry-run,
the merge gate and its default, the providers that exist and their
contracts, and every accepted ADR. Where a later issue under D3 to D10
needs one of those to change, it amends that record, not this one.

## 7. Open questions for the maintainer

The [review on PR #621](https://github.com/iceboundrock/AutoForge/pull/621#issuecomment-7273342087)
records a recommendation for each; they stay recommendations until the
maintainer decides. Two are decided: 1 on 2026-11-30 (§8, A4) and 3
with #632. Questions 2 and 4 to 7 are still open, and §8 decides none
of them.

1. **Issue Working Memory (#317, #333, #324).** It was built to carry
   lessons between the fresh launches of one issue, so an agent would not
   repeat an approach that already failed validation, and as the context
   handoff EPIC #315's roles would need. Under D1 the approved plan and
   D6's evidence are the context a launch is given, and D9 freezes the
   roles. It is also an append-only record of agent-proposed text, the
   pattern §1.1 reports as accumulating without anyone cleaning it up.
   Proposed: Memory is removed by default, with its `state.json` fields
   going in the protocol baseline cut, unless the opt-in real-model
   evaluation of #318's protocol (`docs/evaluation-protocol.md`) ends in
   a go before then. D6's change brief carries what a later launch needs
   to know of earlier ones from controller-observed facts only. The one
   source of §1.1 that runs such a distillation reports that it first
   kept every correction, and that maintaining memory, not recording
   it, is the hard part. **Decided on 2026-11-30, superseding the
   escape clause above (§8, A4):** Memory is removed with no exception
   for an evaluation, and the #318 evaluation is not run. #637
   implemented the removal.
2. **SDK providers (ADR 0007, EPIC #147).** The maintainer's purpose for
   `claude-sdk` is more insight into a Claude run than the CLI gives,
   transparent to the user. As implemented, the helper forwards each SDK
   message as the CLI record it was parsed from, with the same content
   withheld as on the CLI path; what only it adds is a per-tool-call
   `ask` and decision, and counts of hook and host denials. Proposed:
   Claude's SDK path becomes an implementation detail of the Claude
   provider rather than a provider a user selects, and before more is
   built, the fields #617 needs are checked against what `stream-json`
   already reports, so the SDK path is kept for what only it provides.
3. **Pause and continuation (#126).** Proposed: not pursued, since D4
   and D5 place the human's decisions at planned points on GitHub. The
   counter-argument is that launches are getting longer, so a crash or a
   closed laptop loses more work. Smaller slices are the first answer;
   the worktree and #479's acceptance of a delivered result already save
   part of it. #126 is reopened if #617 shows the work lost to
   interrupted launches (count times duration) is material, and only in a
   form that keeps ADR 0015 D14's fresh session for every verifying
   launch. **Accepted with #632** (2026-12-03), recorded by merging its
   pull request: the pause-only scaffolding of ADR 0007 (the `paused`
   lifecycle and its engine branch, `durable_replay` and
   `continuation_recovery`, the session identity a continuation would
   bind, and `interaction_policy: pause`) is removed, and `pause` is
   refused as an unknown value. The reopening condition above stands.
4. **Pi as the model-neutral reference harness.** Pi's harness is small,
   stable over a year, and reaches several model vendors, which fits D1
   and could mean less per-provider workaround code (D3). Nothing has
   been measured. Proposed: #617 records human interventions per
   provider, and a decision waits for that data.
5. **A human's approval as the merge decision.** Duolingo turns on
   auto-merge when the assigned reviewer approves. The equivalent here
   would let the controller merge behind `safety.allow_merge` when a
   human with write access has approved the exact HEAD the review
   certificate binds, verified on GitHub. The human still decides (D2);
   only the click moves. It changes what the merge gate accepts as
   authorization, so it needs `docs/agent-guides/github-safety.md` and an
   amendment of ADR 0004 or 0006, and is not decided here.
6. **A deterministic fix run by the controller.** Running a repository's
   formatter or auto-fixer on a failed candidate and committing the
   result would replace a paid FIX launch for the cheapest failures, as
   Duolingo's pre-commit action does. It would also be the first time the
   controller writes code itself, which is a new authority. Not decided
   here; the alternative inside the current boundary is environment
   parity (D6), which lets the agent run the fixer before it replies.
7. **Disclosure in the PRs AutoForge opens.** Dex Horthy's argument and
   Duolingo's template both state in the PR that an agent wrote it. This
   repository's own convention forbids AI attribution in its commits and
   PRs, which governs how this repository is developed, not what the
   product writes in a user's repository. Whether a controller-opened PR
   says it was agent-produced, and in what words, is the maintainer's
   decision.

## 8. Amendment of 2026-12-04: the decisions taken on #574's audit (#626)

#574's audit (`docs/architecture-audit.md`, of `main` at `fdee87e`)
answered the evidence question D10 left open and raised four further
questions it did not decide. On 2026-11-30 the maintainer decided them
in the
[decision record on PR #625](https://github.com/iceboundrock/AutoForge/pull/625#issuecomment-7295548787),
recorded on #574. This section writes those decisions into this ADR
so that its active text no longer contradicts them. It decides nothing
that record did not, and leaves §7's questions 2 and 4 to 7 open.

Written at `main` `11ae4dd` (2026-12-04). Like the rest of this record,
it changes no code, configuration key, state field, protocol number,
prompt, gate or default. Several decisions were implemented between
the decision and this amendment, by their own issues. So each one
below gives the approved policy and what `main` actually does at
`11ae4dd`, and names the issue that owns the rest. A passage this
section supersedes is kept as written and marked where it stands (§1.2,
D2, D9, D10, §5, §7.1).

| | Decision | Supersedes | On `main` at `11ae4dd` | Owner |
|---|---|---|---|---|
| A1 | §1.2's and D10's coupling figures corrected | §1.2's Tests row; D10's figures | this amendment (documentation) | #626 |
| A2 | D10: incremental decomposition, seam first; no re-implementation | D10's "approves neither" | not started | #579 (R1), #576 part A (R2, then the moves) |
| A3 | Composition, not permanent mixins | D10's "moves of methods into mixins" | not started; `ControllerEngine` has no base class | #576 part A |
| A4 | Issue Working Memory removed unconditionally | §7.1's escape clause; D9's last paragraph for Memory | implemented (#637, PR #639) | #637; ADR 0015 |
| A5 | Protocol 23 as the state baseline | nothing (the choice was open) | implemented (#637, PR #639) | #637; ADR 0009 |
| A6 | The dormant container backend retired | D2's frozen backends, for the container; D9's container bullet | implemented (#628, PR #640) | #628; ADR 0013 |
| A7 | An agent's `failure` routed to `BLOCKED` by controller policy | nothing (F14 was open) | not implemented | #627; ADR 0012 |

### A1. The coupling figures, corrected

§1.2 and D10 read: "6 module-level `autoforge.engine.*` names patched;
24 of 134 test files reference 76 private engine members, 383 times".
The audit re-measured them at `fdee87e`, whose `src/` and `tests/` are
byte-identical to `17c0d54`, where §1.2 was measured (audit §3, F3):

| Measure | §1.2 and D10 | Lexical, §1.2's own regex | AST, the audit's Appendix A |
|---|---|---|---|
| Test files reaching a private engine member | 24 | 42 `tests/test_*.py` | 42, plus `tests/conftest.py` |
| Distinct private members reached | 76 | 76 matched strings, where `engine._x` and `eng._x` count twice | 89 |
| References | 383 | 383 | 448: 217 calls, 154 patches, 77 reads |
| `autoforge.engine` names patched | 6 | 6 dotted `autoforge.engine.X` strings | 16 |

**The two methods.** The lexical count is
`grep -E '(engine|eng|self\.engine)\._[a-z_]+'` over `tests/`, which
§1.2 labelled an order of magnitude. It sees three spellings of a
receiver and nothing else. It misses a string-target patch
(`monkeypatch.setattr(eng, "_x", ...)`), an engine bound to another
name, and a patch made through a module alias
(`monkeypatch.setattr(engine_module, "GitTransport", ...)`). Its
reference total reproduces exactly. Its file count does not: the
command matches 42 test files, and how 24 was arrived at is not known.
76 reproduces only as distinct matched strings, so a member reached
through two receiver spellings counts twice. The AST count is the
script of the audit's Appendix A. A private member is a single-underscore
name `ControllerEngine` defines in its class body or assigns on `self`.
The script recognizes a bounded set of receivers, not every name bound
to a `ControllerEngine`: `engine`, `eng`, `self.engine`, a parameter
annotated `ControllerEngine`, a name assigned from a call to
`ControllerEngine` or to a recognized engine factory (a function the
test files define that is annotated to return one or named `*engine`),
and the class itself, also through a module alias. It does not follow
other aliases, so a reference made through any other receiver name is
missed: 89 members and 448 references are a floor under these rules,
and a later measurement compares with them only under the same rules,
since a new receiver name is unseen until the rule is extended. It also
counts string-target and module-alias patches. It is repeatable, and
#582 diffs against it (audit §8). `_save`, a class-level alias of the
public `save`, accounts for 150 of the 448 references; that is a
rename, not coupling.

**The direct coupling and the fault seams.** A hand reading of each test
found that 45 of the 63 test files that drive the engine reach a private
member or patch an `autoforge.engine` name. The other 18 use only public
entry points and conftest's public fakes. Of the private names tests
patch to crash, spy or race at one point (the audit's F class, 45
names), 38 have no public seam to replace them (162 references). These
include the crash-window tests that are the suite's evidence for ADR
0004's effect ordering and for recovery, such as `_persist_effect`,
`_complete_analyze` and `_complete_fix`.

**What changes in the argument.** D10 leaned on "only 6 module-level
names are patched", which suggested limited patch coupling. The
coupling is not limited. A re-implementation would break 45 files
directly and 51 of 63 through conftest. The part it breaks is the
crash-safety evidence, which would have to be rewritten together with
the code it checks. The 16 module-level patches, including the autouse
offline guard on `GitRemote` and `GitTransport`, would go silent, not
fail, once the code that looks them up moves to another module.

**Limits.** These are measurements at one pin. The 45 of 63 and the 38
unseamed names are one reader's classification, not recorded per name
or file, so a later reading cannot be diffed against them. They are
context for this decision, not a baseline (audit §8, §9). The suite's
coverage, which the audit gives as 93.3% of the engine's statements,
was measured once, on macOS, where Linux-only tests skip. Only §1.2's
Tests row is corrected here.

### A2. D10: incremental decomposition, seam first

`ControllerEngine` is decomposed incrementally. A re-implementation
held to the unchanged suite is not pursued, because A1 shows the
suite would not stay unchanged under it. The order is the audit's
(§7):

1. **R1, #579:** characterization tests at public seams for the gaps
   the audit's §4 found. The first is F20: the check that refuses an
   illegal transition can be deleted at 11 of the engine's 13 apply
   sites with the suite green.
2. **R2, #576 part A's first step:** named public seams for the faults
   the crash tests inject. That means a `git_remote=` constructor
   parameter, the effect journal's persist callback and a named crash
   point, and injected collaborators for the lifecycle journal, the
   candidate source and the clock. Each module patch moves to the
   module that owns the name, with a negative test that fails when the
   path it stands in for no longer reaches the double.
3. **The moves of #576 part A**, the operator and `unblock` cluster
   first. A method leaving `ControllerEngine` takes its fault seam with
   it, so the suite still notices when its crash point disappears.

R1 and R2 change no behaviour. At `11ae4dd` none of them has landed:
`_git_remote` is still a private attribute that conftest sets. This
record sets no condition for reconsidering a re-implementation. Such a
proposal would need new evidence and a new decision.

### A3. Composition, not permanent mixins

D10 described #576 part A as moves of methods into mixins, then explicit
phase handlers. Code that leaves `ControllerEngine` goes into modules
with explicit interfaces and explicit dependencies, which the engine
constructs and calls. That is the shape D3 already asks of a new
capability. A mixin moves code into another file but keeps one object,
shared `self` state and every private-name coupling of A1. A test that
patches `self._x` keeps passing against it, which hides that nothing was
decoupled. A mixin may serve as an intermediate step within one move. It
is never the end state (the audit's F4 non-goals). At `11ae4dd`
`ControllerEngine` has no base class and no mixin exists.

### A4. Issue Working Memory removed, unconditionally

§7.1 proposed removing Memory "unless the opt-in real-model evaluation of
#318's protocol ends in a go". That escape clause is withdrawn. Memory
is removed with no evaluation run, and no evaluation result brings it
back. What a later launch needs from earlier ones comes from
controller-observed facts (D6's change brief), not from agent-proposed
text kept across launches. Reintroducing such a memory would need a new
decision. This record leaves no exception for it.

Implemented: #630 removed the #318 harness and its protocol on
2026-12-02 (to be read at `d367a14`). #637 (PR #639) removed Memory on
2026-12-03: its modules, the `issue_memory` state field, the `memory:`
configuration, its commands and prompt section. ADR 0015's status line
records what left and keeps its text as history, to be read at
`4bcda83`.

### A5. Protocol 23 as the state baseline

The state protocol baseline is 23. A state file reads its own label
alone and migrates nothing, and an older label is refused explicitly,
never coerced into a newer state. The audit (§5.2) left the choice
between 22 and 23 open, and Memory's removal (A4) is what decided it:
one cut carries both.

Implemented by #637 (PR #639): `__protocol_version__` is `"23"`, the
migration chain is gone, and ADR 0009's status line records the
baseline. The operator's procedure is "Upgrading to protocol 23" in
`docs/usage.md`. This amendment makes no protocol change of its own.

### A6. The dormant container backend retired

D2 and D9 kept the container backend frozen. It is retired instead:
no configuration could select it (the audit's F17), and frozen code
still costs, as §4 says. D2's position stands: `bwrap` (ADR 0005) is
the outer sandbox, and AutoForge is not a sandbox platform. A backend
proposed later starts from a new record, and reopening container
execution is #266's decision.

Implemented by #628 (PR #640): the container-exclusive modules, every
adapter's `credential_routes()` and the `sandbox.container`
configuration section, which is now an unknown key, left the package.
The backend-neutral lifecycle seam (`sandbox_backend.py`,
`sandbox_lifecycle.py`), the git input and the candidate source stay,
because every `bwrap` launch runs through them and they write persisted
records. ADR 0013's retired-status line records the rest. #682 removed the seam,
the git input and the candidate source with `bwrap` (§12).

### A7. An agent's `failure` is a claim; the controller owns what follows

The audit's F14: today an agent's `status: "failure"` puts the run in
`FAILED`, which has no outgoing edge. An agent's claim thus decides a
terminal state, the reverse of "agent output is a claim". The approved
policy is that an agent's `failure` lands in `BLOCKED`, with an
`unblock` route, like any other stop whose way on is a human's
decision. The stop is the controller's policy, read from the claim, not
the claim's own verdict.

Not implemented: at `11ae4dd` the engine still maps `failure` to
`FAILED` (`src/autoforge/engine.py:6852`), and `FAILED` has no edge
(`src/autoforge/transitions.py`). #627 owns the change. It amends ADR
0012's stop matrix (the `failed` row and the `agent-failure` route) and
`docs/agent-guides/workflow.md`. If the change touches `LEGAL_EDGES`, it
records D3's justification. This policy relaxes none of the other
refusals F14 lists, which stay ADR 0012's fail-closed choices. It also
gives the agent no new route: `BLOCKED` still has operator edges only.

### What this amendment preserves

The safety invariants of `AGENTS.md` and §6's list are unchanged. That
includes the controller's authority, `bwrap` and Landlock, credential
isolation, exact-candidate binding and FULL evidence, the review
certificate, typed effects with their journal and recovery, the
required CI and the merge gate with its default. Each decision is
carried out by its owning issue, through the ADR amendments it needs.

## 9. Amendment of 2026-12-07: #617's baseline reset (Q13)

§5 step 1 sequenced #617's minimal baseline ahead of step 2's work,
#574's audit and #576 part A among it; D8 names the scorecard's fields
but sets no timing. The requirement that the baseline be taken before
#573's remediation changed the controller, before #575 to #579 landed,
came from #617's own original scope, and #617 natively blocked #627
and #628 as their pre-change baseline. That baseline was never recorded.
#617's two attempts, PR #619 and PR #620, were both built on `17c0d549`
and both closed unmerged. While #617 stayed open, these changes, the
ones the Q13 decision lists, landed:

- #637 (PR #639, `e9310f94`);
- #628 (PR #640, `721cc6b2`), which was natively blocked on #617 as its
  pre-change baseline;
- #632 (PR #642);
- #626 (PR #644, the amendment in §8);
- #505 (PR #645, `148ecf90`);
- #579 (PR #646);
- #575 (PR #648).

The list is not every merge of that window. #621 (this record), #625
(#574's audit), #630, #631 and #633 also landed, and they changed
documents and tests, not the controller. #630 is the one that removed
the #318 harness.

The maintainer's
[Q13 decision](https://github.com/iceboundrock/AutoForge/issues/617#issuecomment-7473260295)
of 2026-12-07, recorded on #617 and #184, decides how to go on. Like the
rest of this record, this section changes no code, configuration key,
state field, protocol number, prompt, gate or default.

**The decision.**

- The operational baseline is `main` at
  `69bafe059201e718e251d3971888f105d626ce52`, state protocol 23. The
  measurements of #576, #577, #578, #627 and #582 compare against it.
- #617 restarts as a small first slice, built fresh from that commit.
  It takes explicit run inputs, parses existing protocol-23 artifacts
  read-only, computes deterministic figures and writes text or JSON. It
  has no run discovery, no dashboard, no older-protocol support and no
  launch-to-round attribution. Its round churn is the one defined on
  #617 on 2026-11-30. It reports the controller's outcome and an
  independently verified task outcome separately.
- #628's stale dependency on #617 is removed. #617 still gates #627 and
  #582. Q11 (how #576 is split) and Q12 (whether #627 gates #582), both
  on #184, stay open, and the order of #575 to #579 is unchanged.

**The facts behind it.**

- A measurement before #637 and #628 can no longer be made on `main`.
  The commits before them still exist; `4bcda839` is the last one
  before both. But they write protocol-22 state, which protocol 23
  refuses.
- #620's recorded baseline ran on the #318 harness, which #630 removed.
- Taking either path back would need the older-protocol compatibility
  or the harness that the first slice rules out.

**Where it applies.** The baseline applies to comparisons from the pin
onward. That covers the remaining #573 work, #627, and #582's readiness
assessment.

**The limits of its evidence.**

- **It is not a pre-remediation baseline.** #637, #628, #632, #626,
  #505, #579 and #575 landed before it. A comparison with this pin
  shows no effect of those changes on run outcomes, churn, stops,
  duration or cost. No measurement taken at or after the pin may be
  described as the pre-remediation baseline, or dated before it was
  made.
- **#579 and #575 are claimed, not measured, to be behaviour-neutral.**
  Their PRs describe #579 as a test and documentation change, and
  #575's production changes as import placement with no change of
  behaviour.
- **The structural baseline is unchanged.** It is still the audit of
  `fdee87e` (§8 A1), and #582's structural comparisons still use it
  under the same rules.
- **#620's figures are evidence, not a baseline.** 4 of 6 verified
  successes on the #318 fixture at `17c0d549` stay as PR evidence. They
  are not a baseline of `main` and cannot be reproduced there.
- **Unknown is never zero.** A figure the artifacts cannot establish is
  reported as unknown.

Like §8, this amendment preserves every invariant and gate that §8's
"What this amendment preserves" lists.

## 10. Amendment of 2026-12-08: inline review comments (#651)

D9's first bullet stops new elaboration of the REVIEW/FIX loop after #452
to #456. On 2026-12-08 the maintainer asked for review findings to be
published as inline review comments, and decided, knowing they fall under
that freeze, to go ahead and record the exception here. #651 holds the
design and the decisions.

**What the exception covers.** How a round is published, and nothing that
decides:

- A finding may name where it sits in the diff (`anchor`). The controller
  checks the anchor against the diff GitHub computes for the bound revision.
- The controller then submits one pull-request review of the round's
  anchored findings as inline comments (effect K14), and at the next
  round resolves the threads of findings a verified `fixed` commit
  addressed and nobody disputed (effect K15).
- Both kinds are advisory (ADR 0004's amendment of the same date). The
  round's comment (K4) stays the record, and the merge gate, FIX, carried
  findings, the loop bounds, stagnation and the certificate read nothing
  of either.

**What it does not cover.** The freeze stands for everything else in the
loop: no new routing, round bound, stagnation rule, verdict input, finding
class or reviewer role comes with it. A thread's state, a reply in it or
its resolution is never evidence, and the controller never answers a reply.

**Why the line holds.** LLM review keeps the role D6 gives it. This
change makes its output cheaper for a human to read on the diff, and
marks on the PR which findings a verified fix addressed. It does not
raise the review's authority, and a human still merges.

## 11. Amendment of 2026-12-13: the PR title beside its description (#643)

D9's first bullet stops new elaboration of the REVIEW/FIX loop after #452
to #456. A FIX could replace the description of the run's own PR (K12,
#423) but not its title, which the controller wrote once, from
ANALYZE_EXECUTE's `pr_title`. A finding that asks for an accurate
description often asks for an accurate title too, so the fixer could only
block and leave a human to retitle the PR and paste the fixer's draft by
hand (Lychee-Technology/ltseq PR #458, run `af-20261203T204532Z-2fc233`).
Letting FIX replace the title is a new FIX capability, so it falls under
that freeze. On 2026-12-13 the maintainer decided to go ahead and record
the exception here, in the form of §10. #643 holds the decisions.

**What the exception covers.** What K12 may replace on the run's own PR,
and nothing that decides:

- The `pr_body_update` object of a FIX resolution carries an optional
  `title` beside the now optional `body`, at least one of them. It is not
  a resolution kind of its own. A title-only update is possible.
- The title is validated as ANALYZE_EXECUTE's `pr_title` is, names no
  target, and is applied to the run's own PR only. The controller holds no
  convention for a title, so it publishes the fixer's as written.
- One effect record and one authorization cover both parts (ADR 0004's
  amendment of the same date). The title shares `safety.pr_body_updates`
  (`off`, `approve`, `auto`); there is no setting of its own, so under the
  default `auto` a retitle is applied without approval, as a description
  replacement is. `status` and the approval show the proposed title next to
  the body.

**What it does not cover.** The freeze stands for everything else in the
loop: no new routing, round bound, stagnation rule, verdict input, finding
class or reviewer role comes with it. A replaced title is the fixer's
text, which the next review reads and judges like the description; the
controller's receipt proves only which bytes the PR held when it read them
back.

**Why the line holds.** The title is part of the same description K12
already lets FIX replace, under the same authorization and the same
read-back. Without it a finding about the description closes only with an
operator copying text the agent already wrote.

## 12. Amendment of 2026-12-29: the outer sandbox removed (#682)

D2 kept `bwrap` (ADR 0005) as the outer sandbox. On 2026-12-29 the
maintainer decided to remove it, on #682
([the decisions](https://github.com/iceboundrock/AutoForge/issues/682#issuecomment-8170641347),
[the plan](https://github.com/iceboundrock/AutoForge/issues/682#issuecomment-8171157041)).
Every launch runs through Claude Code, OpenCode or Pi, and isolating the
operator's machine is left to them. Building that isolation in AutoForge
cost more than it returned: 5,769 lines of sandbox-only source and 11,612
of tests at `74ef889d`, a Linux 6.12 kernel, no macOS, and 25 commits to
`sandbox*.py` since 2026-09-01. That is the layer §1.2 says the model
vendors hold the advantage in.

**What was decided.**

- Nobody runs `sandbox.mode: required`. The outer sandbox protected no
  run in use, so removing it takes away no protection anyone had.
- `sandbox.mode: disabled` is the only mode. A configuration file that
  names `required`, `preferred`, `validation_network`, `premerge_network`
  or `read_only_paths` is refused at load, not read as a no-op.
- A run pinned to `required` or `preferred` is refused by every command
  that would continue it (`step`, `resume`, `unblock`, `rebind-epic`,
  `epic recheck`, a scheduler's worker), `--accept-config-change` or not. The operator abandons
  it with `run --force` or `epic archive`. The pin still loads, so no
  protocol number changes.
- `bwrap` is removed, not frozen. `doctor` loses its outer-sandbox rows,
  and `status --json` loses its `outer_sandbox` key.
- The strict import of an agent's private objects (ADR 0005 D6.5) and the
  candidate read through the git common dir (D6.3) stay, in every mode.

**What it costs.** Under `required` an agent could not write the
controller's own records: `state.json`, the effect journal, the
configuration, the refs of the git common dir. Under `disabled` it can,
and none of them carries a keyed integrity check (`docs/security.md`,
"Agents run as you"). That was already true of every run. #682's first
step, detection of an unexplained change to those records around each
invocation, is wanted on its own merits and does not gate this removal.
*Added 2026-12-30:* that step is implemented (`record_watch.py`, stop code
`record-drift`). It settles #682's open questions so: no write of the
controller's falls between the two readings, so nothing is excluded; the
operator's `gh` and git configuration are not compared, because their own
tools rewrite them in ordinary use; and a change undone before the launch
ends is not seen. Branches are compared only if they existed when the
invocation began: one the agent makes was already refused and corrected.
A launch is never described as sandboxed or `enforced`: AutoForge cannot
observe whether an agent CLI's own sandbox ran.

The planned advisor of EPIC #660 loses its launch class: ADR 0012 D7 and
D13.5 and ADR 0005 §12 required it to run only in an enforced launch. The
maintainer decided its replacement on 2026-12-29
([#660](https://github.com/iceboundrock/AutoForge/issues/660#issuecomment-8174378681)):
a read-only investigation launched like `REVIEW`, in the issue's worktree
under the agent CLI's read-only mode, reading GitHub through a read
context the controller writes, and holding no credential but its model's.
Its safety rests on advice holding no authority, which does not change.
ADR 0012 and ADR 0005 §12 are amended in a change of their own; until
then they describe the old class, and nothing of either is implemented.

**Sequencing.** The change that adds this section makes everything an
operator sees. Two changes after it removed what no configuration reached
any more: the engine's enforced launch path first, then the `bwrap`
backend with its lifecycle seam, CI's `sandbox` job, the seeded-candidate
path left from the retired container backend, and the sandbox errors with
their two stop codes. What stays is what holds without a sandbox:
`SandboxTamperError` and its `sandbox-tamper` code for a refused object
import, the pin a run records, and the evidence loader's reading of
records an enforced launch wrote.
