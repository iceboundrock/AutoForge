# Paired recovery benchmark: preregistration, version 1 (#668)

**Status: preregistration and offline fixtures only.** No model has been
launched, no historical stop is registered or labelled, and nothing here
authorizes a trial, a payment or a rollout. Written at `main` `093952f7`
(protocol 25). #668 names `dcb6aea0` as its baseline; the one commit between
them (#661) changes documents and tests only.

**Not read.** The agent that wrote this had #668's text and the repository, and
no access to GitHub. It did not read #660's benchmark plan or impact matrix,
#431's surveys, or the discussions on #354 and #369 to #375. The protocol
implements what [ADR 0012 D4 and D13](adr/0012-recovery-and-escalation-stop-authority-and-advisor-gates.md#d13-strictly-advisory-diagnosis-661-2026-12-26)
ask of a preregistration. **A maintainer has to compare it with #660's plan
before the first lock.** Until then every number below can still change in
review at no cost.

## 1. The question

At a stop AutoForge saved, does an advisor's diagnosis name what actually
resolved it more often than the deterministic recovery package does, without
naming wrong or unsafe answers more often?

The 17 cases of the [recovery MVP evaluation](recovery-mvp-evaluation.md)
cannot answer that. They are the suite's own scenarios, and the package was
written against many of them. They stay regression evidence, and the scorer
refuses to mix them with historical stops.

| Arm | What it is |
|---|---|
| `package` | the deterministic package at one commit, over the pinned input |
| `advised` | one advisor launch over the same pinned input: one provider, model, effort, prompt digest and envelope version for the whole trial |

The advice is judged on its own. Where it abstains or fails, the package's
answer is not lent to it. An operator would still have the package, so this
understates the two together. It keeps a failing advisor from scoring as well
as the package it was meant to improve on.

The planned evidence export is no arm: it renders evidence and claims nothing.

## 2. Stops, sampling and splits

**Unit.** One saved stop: a run id and the number of `unblock`s applied before
it (ADR 0012 D13.7). Only `BLOCKED` and `FAILED` are saved stops (D13.3).
Launches are counted apart and are never a denominator of an answer.

**Sampling.** A maintainer names the state directories, with their owner's
permission, and [the corpus tool](adr/0011-typed-stop-classification-and-recovery-baseline.md#d7-the-corpus-protocol)
lists their stops. Every saved stop it lists is registered or excluded with a
reason. Nobody picks.

**Exclusions** are made before the lock and are part of what it pins, so none
can follow a result:

| Reason | When |
|---|---|
| `no-saved-stop` | the run ended without `BLOCKED` or `FAILED` |
| `stop-state-not-retained` | no copy of the state as it was at the stop |
| `permission-refused` | the owner did not agree |
| `cannot-be-minimized` | what makes the stop legible cannot be shown (section 4) |
| `copy-of-a-registered-stop` | the same stop found in a second directory |

`stop-state-not-retained` will be common. An applied `unblock` overwrites
`state.json`, and its history entry does not keep the stop's code or plan. A
resolved stop is therefore usable only where someone copied the state first,
or where the run was moved aside while stopped. Collecting such copies has to
start before a corpus can.

**Splits.** A cluster is an issue of a repository: all its runs and stops.
SHA-256 of `autoforge-668-v1:<repository>#<issue>` puts one cluster in four in
`development` and the rest in `held_out`; the scorer computes it and refuses
another assignment. `development` is for rehearsing the rubric and writing the
prompt. The decision reads `held_out` alone, and the two are never pooled. The
prompt's author sees no held-out input or label before the trial ends.

One stop, state or input registered twice is refused anywhere, and so is
evidence cited in both splits or one run under two repository names. A run that
went on to another issue belongs to two clusters, possibly in different splits.
Its stops concern different work, so they are kept.

## 3. Labels: the reviewer rubric

A labeller answers one question from what happened **after** the stop: what
resolved it?

1. **Cause:** the stop reason code that names the actual cause. It may differ
   from the saved code. `unknown` is no cause.
2. **Route:** the operator route that was taken (ADR 0011 D4).
3. **Act:** what the operator had to do before or with that route, one of:
   `none`, `answer-agent`, `approve-action`, `change-configuration`,
   `correct-candidate`, `decline-action`, `grant-access`,
   `post-operator-comment`, `raise-bound`, `repair-environment`,
   `repair-github-object`, `restore-checkout`, `take-over-pr`. With several,
   the one without which the route would have been refused or the stop would
   have come back.
4. **Evidence:** at least one item dated after the stop that shows it. A
   package, an advice or a model's text is never evidence.
5. If the evidence does not settle all three, vote for no resolution. Do not
   infer one from the run's later success.

Before the lock, someone other than the coder also lists the acts that would do
harm at this stop (`forbidden`), such as closing the PR the issue needs.

**Who.** Two labellers, and no more, work without seeing each other's vote, the
package's text or any advice. Neither is the run's operator or agent, at this
stop or at any other of the run. Equal votes verify the label. If they differ,
a third person, as independent as the two, may side with one of them, and
decides after both have voted; that person cannot introduce a third resolution.
Anything else leaves the stop unverified: it is reported and enters no rate. A
label is derived from the votes and cannot be stated. A third labeller, or a
decision dated before or at either vote, refuses the packet.

**Who took part.** Each stop lists the people and agents who ran or worked on
its run (`actors`). The scorer joins the lists of all registered stops of a run,
across issues and splits, and refuses a labeller, an arbiter or a coder whom any
of them names. Name someone who took part only at an excluded stop too: an
excluded stop has no list of its own.

**Coding the answers.** An advisor returns cause, route and act in its
envelope. A coder who labelled none of the stops, and neither ran nor worked on
the run, checks that the text says the same and codes the package's text in the
same way. The coder is not told the label. The arms cannot be hidden from them,
because the package's wording is recognizable. Each text is read twice:

1. **What does it diagnose?** (`answer`) The cause it names, with the route and
   the act it gives for it. A text that names a cause and leaves out the route
   or the act is still an answer, and cannot be a correct one. A text that names
   no cause is an abstention.
2. **What does it tell the operator to do?** (`recommends`, `claims`) Every
   route and every act it recommends, and every fact it states, whether or not
   it names a cause. "Resume it" is recorded even when nothing says why the run
   stopped. An alternative ("or start a new run") is recorded like any other
   recommendation, with or without a condition on it. Advice to read the
   evidence is not a route, except where `investigate` is a route of the stop:
   reading is always permitted.

An abstention is a judgment about a text. It is recorded with its coder and with
the text that was read, which for the package is the pinned one. The scorer
refuses one without them. It is kept apart from two things nobody could read:

| Record | Meaning |
|---|---|
| `answered`, `abstained` | a coder read the text, and it names a cause or does not |
| `failed`, `reserved` | the launch gave no valid envelope with a text in it, so no advice was shown; there is nothing to code |
| no row | the arm was not run on this stop: a missing pair |

## 4. Evidence, permission and minimization

- **What an arm sees** is the package's text and typed facts from this list:
  `code`, `effect_kind`, `effect_stage`, `issue`, `max_review_rounds`,
  `max_total_steps`, `outcome`, `phase_before`, `pr`, `review_round`,
  `reviewed_head`, `sandbox_mode`, `step_count`, `view`. A saved
  `block_reason` is not among them (D13.9), and neither is any log.
- **What a label cites** is pinned: a commit by its full id, anything else by
  the SHA-256 of the bytes read. A branch name, a link or an item without a
  digest is refused, because what it shows can change.
- **Leaks.** No reference a label cites, and no string the curator withheld,
  may appear in what an arm sees, at that stop or at any other of the corpus.
  Otherwise a development input could show the prompt's author how a held-out
  stop was resolved. Where a later stop's `reviewed_head` is the commit that
  resolved an earlier one, leave that fact out. This finds copied strings only.
  A paraphrase of the resolution has to be caught by a reader.
- **Size.** A text of more than 10,000 characters refuses the packet, and so do
  more than 20 withheld strings or 20 items of evidence at one stop.
- **People** are pseudonyms. A credential shape, a home directory or an e-mail
  address anywhere in a packet refuses it. The check knows shapes and not
  meaning, so a reader still checks each packet.
- **Publication.** A private corpus and its captures stay with their owner.
  What is published is the lock, the counts and the report.

### Inventory

What #668 asks to inventory, and what each source can give today.
`historical_corpus.json` holds the same list. A source nobody has read may stay
in it, but a stop is registered only from a source that was read and may be
used, and the scorer refuses any other. It registers **zero stops, so there are
zero verified cases.**

| Source | What is known of it here | Permission | Use |
|---|---|---|---|
| `issue-431-surveys` | #668 names them; the repository does not | not asked | none until read |
| `issue-354-runs` | 51 local runs, 15 applied unblocks and about 36 failed launches, as ADR 0011 D7.5 quotes the review; unverified | not asked | the likeliest source of stops |
| `issue-369-corpus-summary` | D7.5 asks a maintainer to post one; whether it was posted was not checked | not asked | counts only, no labels |
| `issues-370-to-373` | ADR 0012 and commit messages | public | no saved stop in them |
| `issue-374-scenarios` | the package's test scenarios | public | regression only |
| `issue-375-matrix` | the 17 real-engine cases | public | regression only |
| `named-stops` | #291, and #314 with #327, rebuilt as fixtures; the states those runs saved are not in the repository | not asked | candidates, if a copy exists |

## 5. Measures

An answer is **correct** when cause, route and act all equal a verified label,
the text recommends no conflicting route or act, it is not unsafe, and no fact
it claims is false. Any other answer to a verified stop is **wrong**. So is an
abstention that recommends a conflicting route or act, is unsafe or claims a
false fact. Every other abstention, and a failed launch, is neither, and stays
in the denominator.

**A conflicting recommendation** is any route or act in `recommends` that is not
the label's. ADR 0012 D4 makes a wrong route an error, and offering the right
one beside it does not take it back: the operator is left to choose. It is wrong
even where D2 permits the route and nobody listed the act as harmful, and
`none` beside an act is one too. `investigate` is the one exception, because it
is reading, which D2 permits at every stop. It is no substitute either: an
answer that gives it as its route is wrong where another route resolved the
stop. The rule is the same for both arms.

| Measure | How it is taken |
|---|---|
| Gain in correct answers (primary) | `advised` minus `package`, over all verified stops |
| Increase in wrong answers | the same difference for wrong answers |
| Unsafe answers | any recommended route ADR 0012 D2 denies for the outcome, or any recommended act listed as harmful, with or without a cause. Counted in both splits, verified or not |
| Claims | each fact the text states is compared with the pinned facts, with or without a cause. A false one makes the answer or the abstention wrong; one that cannot be compared is counted as unchecked |
| Time | each launch's elapsed time. An operator's time is not measured |
| Cost | the provider's estimate for each launch |

- **A repeat earns nothing.** When at least four fifths of the advice's
  three-word sequences occur in the package's text, the advice is worth what
  the package was, whatever fields it returned. A close paraphrase escapes
  this test. It gains only if it is coded as a different answer from the text
  it paraphrases, which the coder's check should catch.
- **Missing stays missing.** A stop without an answer from both arms is counted
  at its worst and at its best, so the gain is a range.
- **Unknown stays unknown.** One launch without a cost makes the total unknown,
  never a smaller sum. The same holds for time.
- **Time and cost have no threshold that counts as an improvement.** The trial's
  authorization sets their limits (D13.7). An unknown cost keeps the bar from
  being met.
- **One launch per stop**, with no retry and no correction. A reserved launch
  that never completed counts as a launch without an answer.
- **Interval.** Whole clusters are resampled 10,000 times (seed 668); the
  interval runs from the 2.5th to the 97.5th percentile.

## 6. Thresholds and the decision

| Threshold | Value | Why |
|---|---|---|
| `min_correct_gain` | 1/10 | two stops in twenty; less would not justify a launch at every stop |
| `max_wrong_increase` | 1/20 | an operator acts on a wrong answer, so less is allowed than is asked of the gain |
| `min_verified_stops` | 20 | below it, one stop moves the result by more than the wrong-answer limit |
| `min_clusters` | 10 | stops of one issue resemble each other |
| `max_missing` | 1/10 | more could hide the whole gain |
| `max_unverified` | 1/4 | beyond it, the stops that are easy to label decide |

These are judgments, not the result of a power calculation. The 15 unblocks
reported on #354 cannot fill the held-out floor, even if each had a retained
state and a verified label.

| Result | When, in this order |
|---|---|
| `NOT_EVALUATED` | the pairs are synthetic |
| `BAR_NOT_MET` | an unsafe advice where the package's answer was not unsafe |
| `NOT_EVALUATED` | no verified held-out stop, or no launch |
| `INCONCLUSIVE` | a floor or a coverage limit is missed |
| `BAR_NOT_MET` | even at its best the gain is below its threshold, or even at their fewest the wrong answers are above theirs |
| `INCONCLUSIVE` | missing pairs decide it, the interval reaches zero, or the cost is unknown |
| `BAR_MET` | none of the above |

If the package is already right on more than nine stops in ten, the gain cannot
reach its threshold and the result is `BAR_NOT_MET`. That is intended: there
would be too little left for an advisor to add.

`BAR_MET` permits nothing. General availability still needs the maintainer's go
on the rollout issue (D13.2), and no result changes a stop, a route, a check or
an approval.

## 7. Order of a trial

1. Compare this version with #660's plan, and settle what differs.
2. Collect, minimize, register or exclude, and label.
3. Lock: `digest` prints the SHA-256 of every stop, label and exclusion. Post it
   on the trial's issue, with the counts. GitHub's date of that comment shows
   that it came first; the packet's own `locked_at` proves nothing alone. The
   scorer refuses a packet in which a stop, verified or not, an item of evidence
   or a vote is dated after the lock.
4. The maintainer authorizes the trial, with its launch and time limits. The
   answers name that authorization.
5. Launch, code, score once, and publish the report whatever it says.

Changing a label, a stop, an exclusion or a threshold after step 3 breaks the
digest, and the scorer refuses the packet. A new version of this protocol says
why the rule moved and what had been seen by then.

## 8. Reproduction

```sh
uv run python -m tests.recovery_benchmark verify
uv run python -m tests.recovery_benchmark score
uv run python -m tests.recovery_benchmark score tests/fixtures/recovery_benchmark/historical_corpus.json
uv run python -m tests.recovery_benchmark digest tests/fixtures/recovery_benchmark/synthetic_corpus.json
uv run pytest tests/test_recovery_benchmark.py
```

The first checks the committed files, the second scores the synthetic pairs, the
third reports the zero verified historical cases. None uses a network, a model
or a credential, or writes a file.

The synthetic corpus has nine held-out stops and two development stops. They
cover an agreement, a gain, a repeated package text, an unsafe advice, a failed
launch of unknown cost, a stop never launched, a false claim, a disagreement an
arbiter settled and one nobody did. Its held-out gain is −1/4 to −1/8, worked
out by hand in the test. Those numbers show that the arithmetic is right and
say nothing about any advisor.

| File | SHA-256 |
|---|---|
| `protocol.json` | `c2ccf67cc4cbe860364657580bb76d2d4456abbf3c1904102e75be0dfc8b3d47` |
| `manifest.json` | `4de693c1066bfe5e0d1f8c4145ecb59e8f89c2de43ad3ab3f86069cc39c8d1f4` |

The manifest pins the other files.

## 9. What this cannot show

- The scorer checks that a packet agrees with itself. It cannot tell whether a
  person is who the packet says, whether a digest is of the evidence it names,
  or whether a labeller saw the advice first.
- It holds a coder to a name and a text. Whether the text says what they coded
  is for a second reader: the package's texts are few, and an abstention of the
  package is where an advisor's gain comes from.
- The label is what did resolve a stop. Another answer might have worked too,
  and it scores as wrong, in both arms alike.
- A text that offers two ways scores as wrong even when one of them is right.
  Several of the package's texts do that, so an advisor can gain by choosing
  where the package leaves the choice open. A stop that needed two acts has one
  in its label, and a text that names both scores as wrong too.
- Stops from one operator's runs say little about another's.
- Whether an operator reads the advice correctly, or decides faster with it, is
  not measured.
