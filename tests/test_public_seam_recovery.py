"""Characterization tests at public seams for gaps the #574 audit found (#579, R1).

`docs/architecture-audit.md` §4.5 lists the safety and recovery behaviours
that no test held, or that only tests patching private engine members held.
This module holds them through ``step`` alone, with conftest's public
fakes, a seeded or journaled state and, for a crash, a wrapper of the
module-level ``save_state`` keyed on what the save would persist:

- G2: the crash windows the FIX matrix (K1, K5, K6), K3, K4, K8, K10 and
  K12 held only through ``_persist_effect``: the next process completes each
  plan from the journal with one write per effect and no agent.
- G3: #479's kept reply across a restart, at the save that keeps it, and
  the window before it, where the reply is lost and the agent runs again.

- G4: the operator's checkout moving while an agent runs blocks the step in
  every agent phase, not only ANALYZE_EXECUTE, and nothing the agent claimed
  is published.
- G7: a dry run over a journaled plan (a write that did not land, waiting
  for ``resume``) launches nothing and writes nothing: not to GitHub, not to
  the git remote and not to the state file.
- G10: a restart in INITIALIZING after a GitHub outage completes the
  preflight in the next process.
- G5: FIX dying on the save of its plan relaunches the fixer and sends
  each effect once.
- G6: the acceptance comment (K9) that landed with its save lost, or its
  reply lost, is adopted and never posted again.

G8 (a crash around ``disable_auto_merge``, harmless to repeat) and G9 (the
default-branch refusal at the engine level) are the remaining gaps, the
two the audit ranks lowest after G10; ``docs/agent-guides/testing.md``
records them.

Behaviour is unchanged; these tests pin what the engine already does.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from autoforge import engine as engine_module
from autoforge.claims import render_follow_up_marker
from autoforge.delivered_result import KeptReply
from autoforge.effects import EffectKind, Stage, compose_append
from autoforge.errors import GitHubUnavailableError
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    EPIC,
    ISSUE,
    ISSUE3,
    PR,
    SHA_A,
    FakeGitHub,
    acceptance,
    block,
    controller_review_comment,
    deferred_to,
    fixed,
    fixer,
    implement,
    make_engine,
    new_follow_up,
    pr_body_update,
    review_result,
    scripted,
)
from tests.test_delivered_result import IDLE, _analyzing, _Ends, _no_agent, _settled
from tests.test_engine import (
    ISSUE43,
    _accepting,
    _adopted_once,
    _adopting,
    _commit,
    _controller_progress_body,
    _epic_result,
    _finding,
    _in_fix,
    _in_review,
    _in_update_epic,
    _k4_body,
    _k9,
    _marked,
    _next_process,
    _progress_posts,
    _resumed,
    _review_posts,
    _worktree_head,
)
from tests.test_integration import T16, T158, _notes_run, _operator_records, _restarted
from tests.test_integration import _marked as _operator_marked
from tests.test_pr_body_update import _base as _body_base
from tests.test_pr_body_update import _body_writes, _updating
from tests.test_pr_body_update import _payload as _body_payload
from tests.test_replan import _park_at_hard_threshold, _replan_agent

# -- G4: the operator's checkout moving during a launch, in every agent phase -----------------


def _drifting(checkout: Path, answer):
    """An agent that commits to the operator's checkout, then answers as ``answer`` would."""

    def agent(req):
        _commit(checkout, "sneaky.txt", "x", "a commit to the operator's checkout")
        return answer(req)

    return agent


def _github_writes(gh: FakeGitHub) -> tuple:
    """Everything the fake records as written to GitHub."""
    return (
        list(gh.effect_writes),
        list(gh.merges),
        list(gh.closed_prs),
        list(gh.edited_issues),
        {url: list(comments) for url, comments in gh.comments.items()},
    )


def _drift_in_review(tmp_state_dir, gh):
    checkout = tmp_state_dir.parent
    answer = _drifting(checkout, lambda req: block(review_result(1, SHA_A)))
    return _in_review(tmp_state_dir, gh, answer)


def _drift_in_fix(tmp_state_dir, gh):
    checkout = tmp_state_dir.parent
    answer = _drifting(checkout, fixer(fixed("R1-F1")))
    return _in_fix(tmp_state_dir, gh, answer, origin=True)


def _drift_in_update_epic(tmp_state_dir, gh):
    checkout = tmp_state_dir.parent
    answer = _drifting(checkout, lambda req: _epic_result(None))
    return _in_update_epic(tmp_state_dir, gh, answer)


def _drift_in_replan(tmp_state_dir, gh):
    checkout = tmp_state_dir.parent

    def during(req):
        _commit(checkout, "sneaky.txt", "x", "a commit to the operator's checkout")

    eng = _park_at_hard_threshold(tmp_state_dir, gh, _replan_agent(gh, during=during))
    assert eng.step().next_phase == "REPLAN_REEXECUTE"
    return eng


@pytest.mark.parametrize(
    "phase, arrange",
    [
        (Phase.REVIEW, _drift_in_review),
        (Phase.FIX, _drift_in_fix),
        (Phase.REPLAN_REEXECUTE, _drift_in_replan),
        (Phase.UPDATE_EPIC, _drift_in_update_epic),
    ],
    ids=["REVIEW", "FIX", "REPLAN_REEXECUTE", "UPDATE_EPIC"],
)
def test_a_commit_to_the_operators_checkout_during_any_agent_phase_blocks(
    tmp_state_dir, phase, arrange
):
    """G4: every agent phase goes through the checkout check, not only
    ANALYZE_EXECUTE (`tests/test_engine.py` holds that one). The step
    blocks naming the phase, applies none of the agent's claims and
    publishes nothing; the commit in the operator's checkout is not undone."""
    gh = FakeGitHub()
    eng = arrange(tmp_state_dir, gh)
    eng.save()
    writes = _github_writes(gh)
    pr_head = gh.prs[PR].head_sha
    out = eng.step()
    assert out.next_phase == "BLOCKED", out.message
    reason = eng.state.block_reason
    assert f"moved while {phase.value} ran" in reason and "HEAD moved from" in reason
    assert "claims were not verified and nothing was applied" in reason
    persisted = load_state(eng.paths.state_file)
    assert persisted.phase is Phase.BLOCKED and persisted.effect_records == []
    assert _github_writes(gh) == writes and gh.prs[PR].head_sha == pr_head
    assert (tmp_state_dir.parent / "sneaky.txt").exists()  # nothing is rolled back


# -- G7: a dry run over a journaled plan ------------------------------------------------------


def _journaled_analyze(tmp_state_dir, gh):
    gh.write_failures.append(("create_pull_request", GitHubUnavailableError("gh: 502"), False))
    eng = make_engine(tmp_state_dir, implement, github=gh, origin=True)
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    return eng


def _journaled_review(tmp_state_dir, gh):
    gh.write_failures.append(("create_pr_comment", GitHubUnavailableError("gh: 502"), False))
    eng = _in_review(tmp_state_dir, gh, [block(review_result(1, SHA_A))])
    eng.save()
    return eng


def _journaled_fix(tmp_state_dir, gh):
    gh.write_failures.append(("create_issue", GitHubUnavailableError("gh: 502"), False))
    script = fixer(fixed("R1-F1"), new_follow_up("R1-F2"))
    eng = _in_fix(tmp_state_dir, gh, script, findings=[_finding(1), _finding(1, 2)], origin=True)
    eng.save()
    return eng


def _journaled_update_epic(tmp_state_dir, gh):
    gh.write_failures.append(("create_issue_comment", GitHubUnavailableError("gh: 502"), False))
    return _in_update_epic(tmp_state_dir, gh, [_epic_result(None)])


def _origin_refs(eng) -> dict[str, str | None]:
    origin = getattr(eng, "origin", None)
    if origin is None:
        return {}
    return {name: origin.head(name) for name in ("main", BRANCH, "autoforge/2")}


@pytest.mark.parametrize(
    "phase, arrange",
    [
        (Phase.ANALYZE_EXECUTE, _journaled_analyze),
        (Phase.REVIEW, _journaled_review),
        (Phase.FIX, _journaled_fix),
        (Phase.UPDATE_EPIC, _journaled_update_epic),
    ],
    ids=["ANALYZE_EXECUTE", "REVIEW", "FIX", "UPDATE_EPIC"],
)
def test_a_dry_run_over_a_journaled_plan_launches_and_writes_nothing(tmp_state_dir, phase, arrange):
    """G7: the step stopped after its plan was saved, a write not landed.
    A dry run in the next process reads the plan and shows the phase, and
    launches no agent, writes nothing to GitHub or the git remote and leaves
    the state file byte for byte; the real resume then completes the plan
    without a launch."""
    gh = FakeGitHub()
    eng = arrange(tmp_state_dir, gh)
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    assert load_state(eng.paths.state_file).effect_records, "the plan is journaled"
    resumed = _next_process(eng, gh)
    state_bytes = resumed.paths.state_file.read_bytes()
    writes = _github_writes(gh)
    refs = _origin_refs(resumed)

    out = resumed.step(dry_run=True)
    assert out.plan is not None and out.plan.phase == phase.value
    assert resumed.provider.calls == []
    assert _github_writes(gh) == writes
    assert _origin_refs(resumed) == refs
    assert resumed.paths.state_file.read_bytes() == state_bytes
    assert resumed.state.phase is phase

    done = resumed.step()
    assert done.next_phase != "BLOCKED", done.message
    assert resumed.provider.calls == []


# -- G10: a restart in INITIALIZING -----------------------------------------------------------


def test_a_restart_in_initializing_completes_the_preflight_in_the_next_process(
    tmp_state_dir, fake_github
):
    """G10: INITIALIZING only reads, so a process stopped there by an outage
    leaves the state as it was and the next process advances it, launching
    nothing and writing nothing."""
    fake_github.get_issue_error = GitHubUnavailableError("`gh issue view` failed: HTTP 502")
    eng = make_engine(tmp_state_dir, ["never"], github=fake_github)
    eng.save()
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    assert load_state(eng.paths.state_file).phase is Phase.INITIALIZING

    fake_github.get_issue_error = None
    again = _next_process(eng, fake_github)
    out = again.step()
    assert out.next_phase == "ANALYZE_EXECUTE", out.message
    assert again.provider.calls == [] and fake_github.effect_writes == []
    persisted = load_state(again.paths.state_file)
    assert persisted.phase is Phase.ANALYZE_EXECUTE and persisted.current_issue_url == ISSUE


# -- The process dying at a save: a crash keyed on what the state file would hold --------------
#
# G2, G3, G5 and G6 were held only by tests that replace a private engine
# member (``_persist_effect``, ``_verify_and_apply``, ``_complete_fix``) to
# stop the process. The wrapper below stops it at the one public write every
# path goes through, the module-level ``save_state``, and chooses the save by
# what it would persist, never by the method that asked for it. The audit's
# §4.5 names this seam. It holds no engine internals, so a rewrite of the
# engine that keeps the state file's contract keeps these tests meaningful.


class _ProcessDied(BaseException):
    """The controller process ending at a save (a kill, a closed laptop, a power loss)."""


def _records(state) -> list[tuple[str, str]]:
    return [(r["kind"], r["stage"]) for r in state.effect_records]


def _holds(kind: EffectKind, stage: Stage):
    """The first save whose effect records hold a ``kind`` record at ``stage``."""
    return lambda state: (kind.value, stage.value) in _records(state)


def _plan_saved(state) -> bool:
    """The first save of a phase's plan: records, none of them issued yet."""
    return bool(state.effect_records) and {s for _, s in _records(state)} == {"intended"}


def _reply_kept(state) -> bool:
    """The first save holding a delivered reply (#479)."""
    return bool(state.delivered_reply)


@contextmanager
def _dies_at_save(when, *, saved: bool, must_fire: bool = True):
    """End the process at the first save for which ``when(state)`` holds.

    ``saved``: the save reaches the disk and the process ends right after it;
    otherwise the save is lost with the process. Every save after that one
    is lost as well (the process is gone), so no handler on the way out can
    write the state file. Only the module-level ``save_state`` the engine
    calls is replaced, and only inside the block: conftest's own patches
    (the offline git remote among them) stay in force. ``must_fire``: the
    block fails if the step never reached that save.
    """
    real = engine_module.save_state
    dead: list[bool] = []

    def dying(state, path, **kwargs):
        if dead:
            raise _ProcessDied("the process already ended")
        if when(state):
            dead.append(True)
            if saved:
                real(state, path, **kwargs)
            raise _ProcessDied("the process ended at this save")
        real(state, path, **kwargs)

    engine_module.save_state = dying
    try:
        yield
    finally:
        engine_module.save_state = real
    assert dead or not must_fire, "the step never reached the save the test chose"


def _killed(eng, when, *, saved: bool) -> None:
    """One step of ``eng`` ended by :func:`_dies_at_save`; the next process saves normally."""
    with _dies_at_save(when, saved=saved), pytest.raises(_ProcessDied):
        eng.step()


# -- G2: the FIX matrix (K1, K5, K6) ----------------------------------------------------------


def _fix_with_every_effect(tmp_state_dir, gh):
    """FIX whose plan creates a follow-up (K5), appends to a handed-over one (K6), pushes (K1)."""
    earlier = _marked("R1-F5")
    gh.add_issue(ISSUE3, "deferred in round 1", body=earlier)
    eng = _in_fix(
        tmp_state_dir,
        gh,
        fixer(fixed("R1-F1"), new_follow_up("R1-F2"), deferred_to("R1-F3", ISSUE3)),
        [_finding(1, 1), _finding(1, 2), _finding(1, 3)],
        origin=True,
    )
    return eng, earlier


@pytest.mark.parametrize(
    ("kind", "stage", "saved"),
    [
        (EffectKind.FOLLOW_UP_ISSUE, Stage.INTENDED, True),
        (EffectKind.FOLLOW_UP_ISSUE, Stage.ATTEMPTED, False),
        (EffectKind.FOLLOW_UP_ISSUE, Stage.ATTEMPTED, True),
        (EffectKind.FOLLOW_UP_ISSUE, Stage.OBSERVED, False),
        (EffectKind.FOLLOW_UP_ISSUE, Stage.OBSERVED, True),
        (EffectKind.FOLLOW_UP_APPEND, Stage.ATTEMPTED, True),
        (EffectKind.FOLLOW_UP_APPEND, Stage.OBSERVED, False),
        (EffectKind.FOLLOW_UP_APPEND, Stage.OBSERVED, True),
        (EffectKind.PUSH, Stage.ATTEMPTED, True),
        (EffectKind.PUSH, Stage.OBSERVED, False),
        (EffectKind.PUSH, Stage.OBSERVED, True),
    ],
    ids=[
        "plan-saved",
        "create-attempt-lost",
        "create-intent-saved",
        "create-landed-save-lost",
        "create-observed",
        "append-intent-saved",
        "append-landed-save-lost",
        "append-observed",
        "push-not-issued",
        "push-landed-save-lost",
        "push-observed",
    ],
)
def test_fix_dying_at_any_save_of_its_plan_completes_once_from_the_journal(
    tmp_state_dir, kind, stage, saved
):
    """G2 (the FIX matrix): the process ends at the first save holding a
    ``kind`` record at ``stage``, either right after that save or with it
    lost. The next process completes FIX from the journal without the
    fixer: one follow-up issue, one append, one push, and the branch at the
    fixer's commit."""
    gh = FakeGitHub()
    eng, earlier = _fix_with_every_effect(tmp_state_dir, gh)
    reviewed = eng.state.reviewed_head_sha
    _killed(eng, _holds(kind, stage), saved=saved)
    candidate = _worktree_head(eng.provider.calls[0])
    persisted = load_state(eng.paths.state_file)
    assert persisted.phase is Phase.FIX and persisted.effect_records, "the plan is on disk"
    pushed = kind is EffectKind.PUSH and stage is Stage.OBSERVED
    assert eng.origin.head(BRANCH) == (candidate if pushed else reviewed)

    eng2 = _resumed(eng, tmp_state_dir, gh, "never")
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert "completed from the persisted FIX plan; no fixer launched" in out.message
    assert eng2.provider.calls == []
    assert [w[0] for w in gh.effect_writes] == ["create_issue", "write_issue_body"]
    assert [i for i in gh.issues if i == ISSUE43] == [ISSUE43] and len(gh.issues) == 4
    assert gh.issues[ISSUE3].body == compose_append(earlier, render_follow_up_marker(PR, "R1-F3"))
    assert eng.origin.head(BRANCH) == candidate == gh.prs[PR].head_sha
    s = load_state(eng2.paths.state_file)
    assert s.phase is Phase.REVIEW and s.current_head_sha == candidate
    assert s.effect_records == []


# -- G5: FIX dying after the fixer returned and before its plan was saved ---------------------


def test_fix_dying_before_its_plan_is_saved_relaunches_the_fixer_and_sends_nothing_twice(
    tmp_state_dir,
):
    """G5: the fixer committed and returned, the controller checked its
    result, and the process ended on the save that would have journaled the
    plan. Nothing was sent and nothing of the plan is on disk, so the next
    process launches the fixer again (the one safe way on), and its plan is
    sent once: one follow-up issue, one append, one push, of the second
    fixer's commit."""
    gh = FakeGitHub()
    eng, earlier = _fix_with_every_effect(tmp_state_dir, gh)
    reviewed = eng.state.reviewed_head_sha
    _killed(eng, _plan_saved, saved=False)
    persisted = load_state(eng.paths.state_file)
    assert persisted.phase is Phase.FIX and persisted.effect_records == []
    assert gh.effect_writes == [] and eng.origin.head(BRANCH) == reviewed
    assert len(gh.issues) == 3

    script = fixer(fixed("R1-F1"), new_follow_up("R1-F2"), deferred_to("R1-F3", ISSUE3))
    eng2 = _resumed(eng, tmp_state_dir, gh, script)
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert len(eng2.provider.calls) == 1, "the fixer runs again, once"
    second = _worktree_head(eng2.provider.calls[0])
    assert [w[0] for w in gh.effect_writes] == ["create_issue", "write_issue_body"]
    assert len(gh.issues) == 4
    assert gh.issues[ISSUE3].body == compose_append(earlier, render_follow_up_marker(PR, "R1-F3"))
    assert eng.origin.head(BRANCH) == second == gh.prs[PR].head_sha
    assert load_state(eng2.paths.state_file).current_head_sha == second


# -- G6: K9, the acceptance comment, landed and its save lost ---------------------------------


def _acceptance_fix(tmp_state_dir, gh):
    return _accepting(tmp_state_dir, gh, fixer(acceptance("R1-F1")), policy="auto")


def test_an_acceptance_comment_that_landed_before_its_save_was_lost_is_never_posted_again(
    tmp_state_dir,
):
    """G6: the acceptance comment (K9) reached the issue and the process
    ended on the save that would have recorded it observed. The next
    process finds the comment by its marker, adopts it and completes FIX
    without the fixer: the comment is on the issue once, the resolution
    names it, and the fixer's commit is pushed once."""
    gh = FakeGitHub()
    eng = _acceptance_fix(tmp_state_dir, gh)
    _killed(eng, _holds(EffectKind.ACCEPTANCE_COMMENT, Stage.OBSERVED), saved=False)
    assert len(gh.comments[ISSUE]) == 1, "the comment landed"
    assert _k9(eng).stage is Stage.ATTEMPTED, "its observation was not saved"
    candidate = _worktree_head(eng.provider.calls[0])
    assert eng.origin.head(BRANCH) != candidate, "nothing after the comment was sent"

    eng2 = _resumed(eng, tmp_state_dir, gh, "never")
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert eng2.provider.calls == []
    assert [w[0] for w in gh.effect_writes] == ["create_issue_comment"]
    [comment] = gh.comments[ISSUE]
    s = load_state(eng2.paths.state_file)
    assert s.phase is Phase.REVIEW and s.effect_records == []
    assert s.last_fix_resolutions[0]["acceptance_comment_url"] == comment.url
    assert eng.origin.head(BRANCH) == candidate == gh.prs[PR].head_sha


def test_an_acceptance_comment_whose_reply_was_lost_is_read_back_not_posted_again(
    tmp_state_dir,
):
    """G6, the other way a landed comment goes unrecorded: GitHub took the
    write and the reply was lost (an ambiguous outcome). The same step reads
    the issue back before anything is sent again, finds the comment and goes
    on: one comment, one push, no second write."""
    gh = FakeGitHub()
    eng = _acceptance_fix(tmp_state_dir, gh)
    gh.write_failures.append(("create_issue_comment", GitHubUnavailableError("gh: HTTP 502"), True))
    out = eng.step()
    assert out.next_phase == "REVIEW", out.message
    assert [w[0] for w in gh.effect_writes] == ["create_issue_comment"]
    [comment] = gh.comments[ISSUE]
    s = load_state(eng.paths.state_file)
    assert s.last_fix_resolutions[0]["acceptance_comment_url"] == comment.url
    assert eng.origin.head(BRANCH) == _worktree_head(eng.provider.calls[0])


# -- G2: the other journaled windows held only by private patches (K3, K4, K8, K10, K12) -------


@pytest.mark.parametrize(
    ("stage", "saved"),
    [(Stage.INTENDED, True), (Stage.ATTEMPTED, True), (Stage.OBSERVED, False)],
    ids=["plan-saved", "intent-saved", "landed-save-lost"],
)
def test_an_adoption_dying_at_a_save_of_its_plan_edits_the_pr_once(
    tmp_state_dir, fake_github, stage, saved
):
    """G2 (K3): ANALYZE_EXECUTE adopts an open PR on its branch (push, then
    a body edit). Whichever save of the adoption the process ends on, the
    next process completes from the journal: one push, one body edit, no
    agent."""
    eng, _ = _adopting(tmp_state_dir, fake_github)
    _killed(eng, _holds(EffectKind.ADOPT_PR, stage), saved=saved)
    candidate = _worktree_head(eng.provider.calls[0])
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE
    eng2 = _resumed(eng, tmp_state_dir, fake_github, "never")
    _adopted_once(eng2, eng2.step(), fake_github, candidate)


@pytest.mark.parametrize(
    ("stage", "saved"),
    [(Stage.INTENDED, True), (Stage.ATTEMPTED, True), (Stage.OBSERVED, False)],
    ids=["intent-saved", "attempt-saved", "landed-save-lost"],
)
def test_a_review_dying_at_a_save_of_its_comment_posts_it_once_without_the_reviewer(
    tmp_state_dir, fake_github, stage, saved
):
    """G2 (K4): the round's verdict is journaled with its comment. The next
    process posts the comment (or finds the one that landed) and routes the
    round to FIX without asking the reviewer again."""
    eng = _in_review(tmp_state_dir, fake_github, [block(review_result(1, SHA_A, [_finding(1)]))])
    eng.save()
    _killed(eng, _holds(EffectKind.REVIEW_COMMENT, stage), saved=saved)
    s = load_state(eng.paths.state_file)
    assert s.phase is Phase.REVIEW and s.review_round == 0 and s.effect_records
    eng2 = _next_process(eng, fake_github)
    out = eng2.step()
    assert out.next_phase == "FIX", out.message
    assert eng2.provider.calls == []
    assert _review_posts(fake_github) == [("create_pr_comment", PR, _k4_body(1, [_finding(1)]))]
    s = load_state(eng2.paths.state_file)
    assert [f["id"] for f in s.open_findings] == ["R1-F1"] and s.effect_records == []
    assert s.last_review_comment_url == controller_review_comment(eng2, 1).url


@pytest.mark.parametrize(
    ("stage", "saved"),
    [(Stage.INTENDED, True), (Stage.ATTEMPTED, True), (Stage.OBSERVED, False)],
    ids=["intent-saved", "attempt-saved", "landed-save-lost"],
)
def test_an_epic_update_dying_at_a_save_of_its_comment_posts_it_once_without_the_agent(
    tmp_state_dir, fake_github, stage, saved
):
    """G2 (K8): UPDATE_EPIC's progress comment is journaled. The next
    process posts it (or finds the one that landed) and finishes the run
    without launching the agent again."""
    eng = _in_update_epic(tmp_state_dir, fake_github, [_epic_result(None)])
    _killed(eng, _holds(EffectKind.PROGRESS_COMMENT, stage), saved=saved)
    assert load_state(eng.paths.state_file).phase is Phase.UPDATE_EPIC
    eng2 = _next_process(eng, fake_github)
    out = eng2.step()
    assert out.next_phase == "DONE", out.message
    assert eng2.provider.calls == []
    assert _progress_posts(fake_github) == [
        ("create_issue_comment", EPIC, _controller_progress_body())
    ]


@pytest.mark.parametrize(
    ("observed", "saved"),
    [(1, True), (1, False), (2, True), (2, False)],
    ids=["first-observed", "first-observation-lost", "both-observed", "second-observation-lost"],
)
def test_operator_notes_dying_at_a_save_of_their_observations_complete_once(
    tmp_state_dir, observed, saved
):
    """G2 (K10): the operator posted both notes and the controller verifies
    them, never posting one itself. Whichever observation save the process
    ends on, the next process completes FIX from the journal: two verified
    outcomes, one marked note per target, the fixer launched once, nothing
    pushed and no comment written by the controller."""
    eng, gh, fix_prompts, run = _notes_run(tmp_state_dir, [])
    reviewed = gh.prs[eng.state.current_pr_url].head_sha
    for target, record in _operator_records(eng).items():
        gh.add_comment(target, 9000 + int(target.rsplit("/", 1)[1]), record.body)
    assert eng.unblock("posted both notes").phase == "FIX"

    def nth_observed(state) -> bool:
        stages = [s for k, s in _records(state) if k == EffectKind.OPERATOR_COMMENT.value]
        return stages.count(Stage.OBSERVED.value) >= observed

    _killed(eng, nth_observed, saved=saved)
    assert load_state(eng.paths.state_file).phase is Phase.FIX
    eng = _restarted(eng, tmp_state_dir, gh, run)
    out = eng.step()
    assert out.next_phase == "REVIEW", out.message
    state = load_state(eng.paths.state_file)
    outcomes = [(o["outcome"], o["evidence"]) for o in state.operator_comment_outcomes]
    assert outcomes == [("verified", "exact"), ("verified", "exact")]
    assert [len(_operator_marked(gh, t)) for t in (T16, T158)] == [1, 1]
    assert len(fix_prompts) == 1 and gh.prs[eng.state.current_pr_url].head_sha == reviewed
    assert "create_issue_comment" not in [w[0] for w in gh.effect_writes]


@pytest.mark.parametrize(
    ("stage", "saved"),
    [
        (Stage.INTENDED, True),
        (Stage.ATTEMPTED, False),
        (Stage.ATTEMPTED, True),
        (Stage.OBSERVED, False),
        (Stage.OBSERVED, True),
    ],
    ids=["plan-saved", "attempt-lost", "attempt-saved", "landed-save-lost", "observed"],
)
def test_a_description_update_dying_at_a_save_of_its_plan_writes_it_once(
    tmp_state_dir, stage, saved
):
    """G2 (K12): FIX replaces its PR's description. Whichever save of the
    record the process ends on, the next process completes FIX from the
    journal with one description write and no fixer."""
    gh = FakeGitHub()
    eng = _updating(tmp_state_dir, gh, scripted(fixer(pr_body_update("R1-F1"), commit=False)))
    run = eng.state.run_id
    _killed(eng, _holds(EffectKind.PR_BODY_UPDATE, stage), saved=saved)
    landed = stage is Stage.OBSERVED
    assert gh.prs[PR].body == (_body_payload(run) if landed else _body_base(run))
    eng2 = _resumed(eng, tmp_state_dir, gh)
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert "completed from the persisted FIX plan; no fixer launched" in out.message
    assert eng2.provider.calls == []
    assert len(_body_writes(gh)) == 1 and gh.prs[PR].body == _body_payload(run)
    assert load_state(eng2.paths.state_file).effect_records == []


# -- G3: #479's kept reply across a restart, at the state file ---------------------------------


def test_an_analysis_kept_before_the_process_died_opens_the_pr_once_without_the_agent(
    tmp_state_dir, fake_github
):
    """G3: the agent's reply arrived before its launch ended badly (an idle
    kill), passed the checks and was kept; the process ended on the save
    that kept it. The next process goes on from the kept reply: no agent,
    the PR opened once, the reply recorded as accepted across the restart."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    _killed(eng, _reply_kept, saved=True)
    on_disk = load_state(eng.paths.state_file)
    kept = KeptReply.from_dict(on_disk.delivered_reply)
    assert on_disk.phase is Phase.ANALYZE_EXECUTE and on_disk.effect_records == []
    assert fake_github.effect_writes == [] and len(provider.calls) == 1

    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert later.calls == [], "the kept reply was not run again"
    assert "kept in the run's state across an interruption" in out.message
    assert eng2.state.current_head_sha == kept.candidate
    assert [w[0] for w in fake_github.effect_writes] == ["create_pull_request"]
    assert _settled(eng2)["kept_across_restart"] is True
    assert load_state(eng2.paths.state_file).delivered_reply == {}


def test_an_analysis_whose_keeping_save_was_lost_is_run_again_and_opens_the_pr_once(
    tmp_state_dir, fake_github
):
    """G3, the window before it: the process ended on the save that would
    have kept the reply, so nothing of it is on disk and nothing was sent.
    The next process cannot go on from a reply it does not hold: it launches
    the agent again, and the PR is opened once, from the second reply."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    _killed(eng, _reply_kept, saved=False)
    on_disk = load_state(eng.paths.state_file)
    assert on_disk.phase is Phase.ANALYZE_EXECUTE and on_disk.delivered_reply == {}
    assert on_disk.effect_records == [] and fake_github.effect_writes == []

    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    again = _Ends((implement, {}))
    eng2.providers._overrides = {"claude": again, "opencode": again}
    eng2.provider = again
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert len(provider.calls) == 1 and len(again.calls) == 1
    assert [w[0] for w in fake_github.effect_writes] == ["create_pull_request"]
    assert eng2.state.current_head_sha == _worktree_head(again.calls[0])


def test_a_review_kept_before_the_process_died_is_posted_once_without_the_reviewer(
    tmp_state_dir, fake_github
):
    """G3, REVIEW: the kept review is checked again by the next process
    against the HEAD and round it binds, and its comment is posted once."""
    eng = _in_review(tmp_state_dir, fake_github, [])
    provider = _Ends((block(review_result(1, SHA_A, [])), IDLE))
    eng.providers._overrides = {"claude": provider, "opencode": provider}
    eng.provider = provider
    eng.save()
    _killed(eng, _reply_kept, saved=True)
    assert load_state(eng.paths.state_file).delivered_reply
    eng2 = _next_process(eng, fake_github)
    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "READY_FOR_MERGE", out.message
    assert later.calls == [] and len(provider.calls) == 1
    assert controller_review_comment(eng2, 1) is not None
    assert [w[0] for w in fake_github.effect_writes] == ["create_pr_comment"]
