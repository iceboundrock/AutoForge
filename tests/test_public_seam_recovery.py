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
  the window before it, where the reply is lost and the agent runs again;
  every kept-reply window the suite holds by patching ``_verify_and_apply``
  (a moved base, merge base or candidate, another launch binding, an
  applied reply, the last launch ordinal) has its twin here, and a test
  reading the suite's sources fails for one that has none.

- G4: the operator's checkout moving while an agent runs blocks the step in
  every agent phase, not only ANALYZE_EXECUTE, and nothing the agent claimed
  is published.
- G7: a dry run over a journaled plan (a write that did not land, waiting
  for ``resume``) launches nothing and writes nothing: not to GitHub, not to
  the git remote and not to the state file. The same per effect kind, every
  member of :class:`EffectKind` (a journaled K11 takeover and a pending K13
  recovery audit included), checked against the enum.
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

import ast
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from autoforge import engine as engine_module
from autoforge.auto_recovery import RecoveryJournal
from autoforge.claims import render_follow_up_marker
from autoforge.delivered_result import KeptReply
from autoforge.effects import EffectKind, Stage, compose_append
from autoforge.errors import GitHubUnavailableError, StateError
from autoforge.github import DiffPatch
from autoforge.inline_review import comment_body
from autoforge.loop_guard import review_record, with_fix_resolutions
from autoforge.result_parser import Finding
from autoforge.state import MAX_LAUNCH_SEQ, load_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    EPIC,
    ISSUE,
    ISSUE3,
    MERGE_BASE,
    MERGE_BASE_B,
    PR,
    SHA_A,
    SHA_B,
    FakeGitHub,
    acceptance,
    block,
    commit_in,
    controller_review_comment,
    deferred_to,
    fixed,
    fixer,
    implement,
    implementation_pr_body,
    make_engine,
    new_follow_up,
    pr_body_update,
    review_result,
    scripted,
)
from tests.test_auto_recovery import IDLE as RECOVERY_IDLE
from tests.test_auto_recovery import _Launches
from tests.test_delivered_result import (
    IDLE,
    _analyzing,
    _Ends,
    _no_agent,
    _settled,
    _settlements,
)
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
from tests.test_inline_review import PATCH as INLINE_PATCH
from tests.test_inline_review import _finding as _inline_finding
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


def _reviewing_kept(tmp_state_dir, gh):
    """REVIEW whose reviewer answers and is then idle-killed, the review kept."""
    eng = _in_review(tmp_state_dir, gh, [])
    provider = _Ends((block(review_result(1, SHA_A, [])), IDLE))
    eng.providers._overrides = {"claude": provider, "opencode": provider}
    eng.provider = provider
    eng.save()
    return eng, provider


@pytest.mark.parametrize("moved", ["base", "merge-base"])
def test_a_kept_review_whose_diff_moved_before_the_restart_stops_without_posting(
    tmp_state_dir, fake_github, moved
):
    """G3 (R2-F1 of PR #481), at the state file: the review was kept with the
    revision it decided on and the process ended on that save. Before the
    restart the PR's base was retargeted, or its merge base moved, with its
    HEAD unchanged. The restart binds the PR again as it is, so the kept
    verdict would certify another diff: BLOCKED, no comment, no round
    recorded, no reviewer launched, and the reply dropped."""
    eng, provider = _reviewing_kept(tmp_state_dir, fake_github)
    _killed(eng, _reply_kept, saved=True)
    kept = KeptReply.from_dict(load_state(eng.paths.state_file).delivered_reply)
    assert kept.revision() == (SHA_A, "main", MERGE_BASE)
    if moved == "base":
        fake_github.prs[PR] = replace(fake_github.prs[PR], base_ref="release")
    else:
        fake_github.merge_base = MERGE_BASE_B

    eng2 = _next_process(eng, fake_github)
    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "BLOCKED", out.message
    assert later.calls == [] and len(provider.calls) == 1
    assert fake_github.effect_writes == [] and fake_github.comments.get(PR, []) == []
    s = load_state(eng2.paths.state_file)
    assert s.phase is Phase.BLOCKED and s.effect_records == []
    assert s.stop_code == "control-result-invalid" and s.delivered_reply == {}
    assert s.review_round == 0 and s.review_history == []
    assert "it was kept while the run was bound to HEAD aaaaaaaaaaaa on base main" in (
        s.block_reason
    )
    now = "on base release from merge base dddd" if moved == "base" else "on base main from"
    assert now in s.block_reason


def test_a_kept_analysis_whose_candidate_moved_before_the_restart_stops_without_publishing(
    tmp_state_dir, fake_github
):
    """G3 (candidate revalidation), at the state file: after the save that
    kept the reply, and before the restart, the worktree gained a commit,
    so the reply names a HEAD the worktree no longer has. The restart
    refuses it: BLOCKED, nothing pushed or opened, no agent launched, the
    reply dropped, and 'unblock' named as the way on."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    _killed(eng, _reply_kept, saved=True)
    kept = KeptReply.from_dict(load_state(eng.paths.state_file).delivered_reply)
    commit_in(provider.calls[0].cwd, "a commit after the reply")

    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "BLOCKED", out.message
    assert later.calls == [] and len(provider.calls) == 1
    assert fake_github.effect_writes == [] and fake_github.prs == {}
    assert eng2.origin.head(BRANCH) != kept.candidate
    s = load_state(eng2.paths.state_file)
    assert s.phase is Phase.BLOCKED and s.effect_records == []
    assert s.delivered_reply == {} and s.stop_code == "control-result-invalid"
    assert "no longer passes the checks of a clean exit's reply" in s.block_reason
    assert "'unblock'" in s.block_reason


def test_a_kept_reply_bound_to_another_launch_stops_and_is_recorded_not_accepted(
    tmp_state_dir, fake_github
):
    """G3 (the launch binding), at the state file: the reply was kept and the
    process ended on that save; the state on disk then names another
    review round than the reply's binding (a hand edit). The restart never
    goes on from it: BLOCKED naming the binding, nothing sent, no agent,
    and the reply settled as not accepted with the stop's code."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    _killed(eng, _reply_kept, saved=True)
    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    eng2.state.delivered_reply = {**eng2.state.delivered_reply, "review_round": 4}
    eng2.save()

    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "BLOCKED", out.message
    assert later.calls == [] and len(provider.calls) == 1
    assert fake_github.effect_writes == [] and fake_github.prs == {}
    assert "review round 4" in eng2.state.block_reason
    assert "this step ended without going on from it, so it was not accepted" in out.message
    (settled,) = _settlements(eng2)
    assert (settled["outcome"], settled["reason"]) == ("not-accepted", "control-result-invalid")
    assert settled["kept_across_restart"] is True and settled["applied_before_restart"] is False
    s = load_state(eng2.paths.state_file)
    assert s.phase is Phase.BLOCKED and s.delivered_reply == {} and s.effect_records == []


def test_an_applied_kept_reply_whose_plan_is_gone_is_settled_and_the_agent_launched_afresh(
    tmp_state_dir, fake_github
):
    """G3 (R3-F2 of PR #481), at the state file: a kept reply marked applied
    is provenance, never a reply to go on from. With its plan gone and the
    phase asking again (marked by hand here, as in the private-patch test),
    the restart records it accepted and launches the agent afresh; the PR is
    opened once, from the new launch's reply."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    _killed(eng, _reply_kept, saved=True)
    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    old = KeptReply.from_dict(eng2.state.delivered_reply)
    eng2.state.delivered_reply = replace(old, applied=True).to_dict()
    eng2.save()
    fresh = _Ends((implement, {}))
    eng2.providers._overrides = {"claude": fresh, "opencode": fresh}
    eng2.provider = fresh

    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert len(provider.calls) == 1 and len(fresh.calls) == 1
    assert [w[0] for w in fake_github.effect_writes] == ["create_pull_request"]
    assert eng2.state.current_head_sha == _worktree_head(fresh.calls[0])
    (settled,) = _settlements(eng2)
    assert settled["outcome"] == "accepted" and settled["applied_before_restart"] is True
    assert settled["launch_step"] == old.run_log
    assert load_state(eng2.paths.state_file).delivered_reply == {}


def test_a_reply_kept_at_the_last_launch_ordinal_is_settled_after_a_restart_without_a_launch(
    tmp_state_dir, fake_github
):
    """G3 (R6-F2 of PR #526), at the state file: the launch spent the run's
    last launch ordinal and its reply was kept on the save the process
    ended on. Going on from it spends no ordinal, so the restart settles it
    and opens the PR once, launching nothing; the review's launch that
    would follow is refused with nothing of it written."""
    eng, provider = _analyzing(tmp_state_dir, fake_github, (implement, IDLE))
    eng.state.launch_seq = MAX_LAUNCH_SEQ - 1
    _killed(eng, _reply_kept, saved=True)
    on_disk = load_state(eng.paths.state_file)
    assert on_disk.launch_seq == MAX_LAUNCH_SEQ and len(provider.calls) == 1
    kept = KeptReply.from_dict(on_disk.delivered_reply)

    eng2 = _resumed(eng, tmp_state_dir, fake_github)
    later = _no_agent(eng2)
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert later.calls == []
    assert eng2.state.current_head_sha == kept.candidate
    assert [w[0] for w in fake_github.effect_writes] == ["create_pull_request"]
    assert _settled(eng2)["outcome"] == "accepted"
    settled = load_state(eng2.paths.state_file)
    assert settled.delivered_reply == {} and settled.launch_seq == MAX_LAUNCH_SEQ
    with pytest.raises(StateError, match="spent its last launch ordinal"):
        eng2.step()
    assert later.calls == [] and [w[0] for w in fake_github.effect_writes] == [
        "create_pull_request"
    ]


# -- G3, as a class: no kept-reply restart window is held only by a private patch --------------
#
# #479's restart windows were first written against ``_verify_and_apply``
# patched to raise. Each such test in the suite has its twin above, at the
# state file. The check below finds the private-patch tests by reading the
# test sources, not from a list, so a new window written that way fails it
# until its public-seam twin exists.

_G3_TWINS = {
    "test_a_provisional_reply_is_kept_in_the_state_before_the_step_goes_on_from_it": (
        "test_an_analysis_kept_before_the_process_died_opens_the_pr_once_without_the_agent"
    ),
    "test_a_reply_kept_at_the_last_launch_ordinal_is_settled_after_a_restart": (
        "test_a_reply_kept_at_the_last_launch_ordinal_is_settled_after_a_restart_without_a_launch"
    ),
    "test_a_kept_review_is_posted_once_after_a_restart_and_the_reviewer_not_run_again": (
        "test_a_review_kept_before_the_process_died_is_posted_once_without_the_reviewer"
    ),
    "test_a_kept_review_whose_diff_moved_before_the_restart_stops_safely": (
        "test_a_kept_review_whose_diff_moved_before_the_restart_stops_without_posting"
    ),
    "test_a_kept_reply_whose_candidate_moved_before_the_restart_stops_safely": (
        "test_a_kept_analysis_whose_candidate_moved_before_the_restart_stops_without_publishing"
    ),
    "test_a_kept_reply_bound_to_another_launch_is_never_gone_on_from": (
        "test_a_kept_reply_bound_to_another_launch_stops_and_is_recorded_not_accepted"
    ),
    "test_an_applied_reply_whose_plan_is_gone_is_settled_and_never_gone_on_from": (
        "test_an_applied_kept_reply_whose_plan_is_gone_is_settled_and_the_agent_launched_afresh"
    ),
    "test_a_kept_reply_the_restart_refuses_is_recorded_not_accepted": (
        "test_a_kept_reply_bound_to_another_launch_stops_and_is_recorded_not_accepted"
    ),
}

_TESTS = Path(__file__).resolve().parent


def _patches_verify_and_apply(source: str) -> set[str]:
    """The test functions of ``source`` that stop the process by patching
    ``_verify_and_apply``: directly, or through a helper of the same module
    that does."""
    tree = ast.parse(source)
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}

    def names_it(node: ast.AST) -> bool:
        return any(
            isinstance(c, ast.Constant) and c.value == "_verify_and_apply" for c in ast.walk(node)
        )

    patching = {name for name, fn in functions.items() if names_it(fn)}
    grown = True
    while grown:
        callers = {
            name
            for name, fn in functions.items()
            if any(
                isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in patching
                for c in ast.walk(fn)
            )
        }
        grown = not callers <= patching
        patching |= callers
    return {name for name in patching if name.startswith("test_")}


def test_every_kept_reply_window_held_by_a_private_patch_has_a_twin_at_the_state_file():
    """G3 as a class: every test in the suite that stops the process by
    patching ``_verify_and_apply`` is mapped to a test of this module that
    stops it at the save keeping the reply (``_reply_kept``). A new
    private-patch window fails here until its twin is written."""
    found: set[str] = set()
    for path in sorted(_TESTS.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        found |= _patches_verify_and_apply(path.read_text(encoding="utf-8"))
    assert found, "the scan found none of the known private-patch windows"
    assert found == set(_G3_TWINS), (
        f"without a twin: {sorted(found - set(_G3_TWINS))}; gone: {sorted(set(_G3_TWINS) - found)}"
    )
    here = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    tests = {n.name: n for n in here.body if isinstance(n, ast.FunctionDef)}
    for twin in set(_G3_TWINS.values()):
        assert twin in tests, twin
        used = {n.id for n in ast.walk(tests[twin]) if isinstance(n, ast.Name)}
        assert {"_killed", "_reply_kept"} <= used, f"{twin} does not stop at the keeping save"


# -- G7, as a class: a dry run over a journaled record of every effect kind --------------------
#
# The dry run's guarantee holds by structure only (the audit's G7): ``step``
# returns the plan before anything else. Each case below ends a real step
# at the save that journals a record of one kind, before that record's
# write (for the operator's notes, which the controller never writes: one
# verified, one not yet), and runs a dry run in the next process. The cases
# are keyed by :class:`EffectKind` and checked against it, so a kind added
# to the closed set fails here until it has a case: K11's takeover and K13's
# recovery audit included, which live outside a phase's plan.


def _audit_at(stage: Stage):
    """The first save whose recovery journal holds a K13 audit at ``stage``."""

    def when(state) -> bool:
        if not state.auto_recovery:
            return False
        journal = RecoveryJournal.from_dict(state.auto_recovery, state.run_id)
        return any(d.audit.stage is stage for d in journal.decisions)

    return when


def _dry_fix(tmp_state_dir, gh):
    eng, _ = _fix_with_every_effect(tmp_state_dir, gh)
    return eng, lambda e: _next_process(e, gh)


def _dry_analyze(tmp_state_dir, gh):
    eng = make_engine(tmp_state_dir, implement, github=gh, origin=True)
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    return eng, lambda e: _next_process(e, gh)


def _dry_adopt(tmp_state_dir, gh):
    eng, _ = _adopting(tmp_state_dir, gh)
    return eng, lambda e: _next_process(e, gh)


def _dry_review(tmp_state_dir, gh):
    eng = _in_review(tmp_state_dir, gh, [block(review_result(1, SHA_A, [_finding(1)]))])
    eng.save()
    return eng, lambda e: _next_process(e, gh)


def _dry_review_inline(tmp_state_dir, gh):
    """#651: a round with an anchored finding plans K14 after K4."""
    anchored = _inline_finding(1, anchor={"path": "src/x.py", "line": 3})
    eng = _in_review(tmp_state_dir, gh, [block(review_result(1, SHA_A, [anchored]))])
    gh.compare_patches[(MERGE_BASE, SHA_A)] = [DiffPatch("src/x.py", INLINE_PATCH)]
    eng.save()
    return eng, lambda e: _next_process(e, gh)


def _dry_thread_resolve(tmp_state_dir, gh):
    """#651: round 2 resolves the thread of round 1's finding a verified FIX fixed."""
    eng = _in_review(
        tmp_state_dir,
        gh,
        [block(review_result(2, SHA_A, [_inline_finding(1, 2, required_resolution="rename x")]))],
        round_done=1,
    )
    old = Finding.from_payload(_inline_finding(1), 1, 0)
    eng.state.review_history = with_fix_resolutions(
        [review_record(1, SHA_B, "needs_fix", [old.to_dict()], inline_review_id=70)],
        1,
        [{"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": SHA_A}],
    )
    gh.review_threads[PR] = [
        {"id": "T1", "resolved": False, "comments": [comment_body(old, 1, SHA_B)],
         "review_id": 70}
    ]  # fmt: skip
    eng.save()
    return eng, lambda e: _next_process(e, gh)


def _dry_replan(tmp_state_dir, gh):
    eng = _park_at_hard_threshold(tmp_state_dir, gh, _replan_agent(gh))
    assert eng.step().next_phase == "REPLAN_REEXECUTE"
    return eng, lambda e: _next_process(e, gh)


def _dry_update_epic(tmp_state_dir, gh):
    eng = _in_update_epic(tmp_state_dir, gh, [_epic_result(None)])
    return eng, lambda e: _next_process(e, gh)


def _dry_acceptance(tmp_state_dir, gh):
    eng = _acceptance_fix(tmp_state_dir, gh)
    return eng, lambda e: _next_process(e, gh)


def _dry_operator_notes(tmp_state_dir, _):
    # ``_notes_run`` builds its own GitHub (the issue body names the targets).
    eng, gh2, _, run = _notes_run(tmp_state_dir, [])
    for target, record in _operator_records(eng).items():
        gh2.add_comment(target, 9000 + int(target.rsplit("/", 1)[1]), record.body)
    assert eng.unblock("posted both notes").phase == "FIX"
    return eng, lambda e: _restarted(e, tmp_state_dir, gh2, run)


TAKEN_FROM = "af-20261103T000000Z-0a1b2c"  # the run the takeover takes the PR from


def _dry_takeover(tmp_state_dir, gh):
    gh.add_pr(head_sha=SHA_A, body=implementation_pr_body(owner_run_id=TAKEN_FROM))
    eng = make_engine(tmp_state_dir, [], github=gh)
    eng.state.phase = Phase.BLOCKED
    eng.state.block_reason = "stuck"
    eng.save()
    assert eng.unblock("the operator takes the PR over", take_over=PR).unblocked
    return eng, lambda e: _next_process(e, gh)


def _dry_pr_body(tmp_state_dir, gh):
    eng = _updating(tmp_state_dir, gh, scripted(fixer(pr_body_update("R1-F1"), commit=False)))
    return eng, lambda e: _resumed(e, tmp_state_dir, gh)


def _dry_recovery_audit(tmp_state_dir, gh):
    eng = make_engine(tmp_state_dir, [], github=gh, origin=True)
    provider = _Launches(RECOVERY_IDLE, implement)
    eng.providers._overrides = {"claude": provider, "opencode": provider}
    eng.provider = provider
    eng.state.phase = Phase.ANALYZE_EXECUTE

    def restart(e):
        again = _resumed(e, tmp_state_dir, gh)
        relaunch = _Launches(implement)
        again.providers._overrides = {"claude": relaunch, "opencode": relaunch}
        again.provider = relaunch
        return again

    return eng, restart


def _operator_note_observed(state) -> bool:
    """The first save holding a verified operator note (K10, never issued by the controller)."""
    return (EffectKind.OPERATOR_COMMENT.value, Stage.OBSERVED.value) in _records(state)


# kind: (arrange, the save the process ends on, whether the resume relaunches an agent)
_DRY_RUN_CASES = {
    EffectKind.PUSH: (_dry_fix, _holds(EffectKind.PUSH, Stage.ATTEMPTED), False),
    EffectKind.IMPLEMENTATION_PR: (
        _dry_analyze,
        _holds(EffectKind.IMPLEMENTATION_PR, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.ADOPT_PR: (_dry_adopt, _holds(EffectKind.ADOPT_PR, Stage.ATTEMPTED), False),
    EffectKind.REVIEW_COMMENT: (
        _dry_review,
        _holds(EffectKind.REVIEW_COMMENT, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.REVIEW_INLINE: (
        _dry_review_inline,
        _holds(EffectKind.REVIEW_INLINE, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.REVIEW_THREAD_RESOLVE: (
        _dry_thread_resolve,
        _holds(EffectKind.REVIEW_THREAD_RESOLVE, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.FOLLOW_UP_ISSUE: (
        _dry_fix,
        _holds(EffectKind.FOLLOW_UP_ISSUE, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.FOLLOW_UP_APPEND: (
        _dry_fix,
        _holds(EffectKind.FOLLOW_UP_APPEND, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.REPLACEMENT_PR: (
        _dry_replan,
        _holds(EffectKind.REPLACEMENT_PR, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.PROGRESS_COMMENT: (
        _dry_update_epic,
        _holds(EffectKind.PROGRESS_COMMENT, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.ACCEPTANCE_COMMENT: (
        _dry_acceptance,
        _holds(EffectKind.ACCEPTANCE_COMMENT, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.OPERATOR_COMMENT: (_dry_operator_notes, _operator_note_observed, False),
    EffectKind.OWNER_TAKEOVER: (
        _dry_takeover,
        _holds(EffectKind.OWNER_TAKEOVER, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.PR_BODY_UPDATE: (
        _dry_pr_body,
        _holds(EffectKind.PR_BODY_UPDATE, Stage.ATTEMPTED),
        False,
    ),
    EffectKind.RECOVERY_AUDIT_COMMENT: (_dry_recovery_audit, _audit_at(Stage.ATTEMPTED), True),
}


def test_every_effect_kind_has_a_dry_run_case():
    """G7 as a class: the dry-run cases are exactly the closed effect-kind set."""
    assert set(_DRY_RUN_CASES) == set(EffectKind)


def _recovery_journal(eng) -> RecoveryJournal:
    state = load_state(eng.paths.state_file)
    return RecoveryJournal.from_dict(state.auto_recovery, state.run_id)


def _github_of(eng) -> FakeGitHub:
    gh = eng.github
    assert isinstance(gh, FakeGitHub)
    return gh


@pytest.mark.parametrize("kind", list(EffectKind), ids=[k.value for k in EffectKind])
def test_a_dry_run_over_a_journaled_record_of_any_kind_launches_and_writes_nothing(
    tmp_state_dir, kind
):
    """G7, per effect kind: the process ended at the save journaling a
    ``kind`` record whose write was not yet sent (K11's takeover after
    'unblock --take-over', K13's audit after the recovery decision). A dry
    run in the next process (``step`` and ``run`` alike) launches no agent,
    writes nothing to GitHub or the git remote, settles no recovery decision
    and leaves the state file byte for byte. The real resume
    then sends every write once and, except where the recovery decision
    itself relaunches the agent, launches nothing."""
    arrange, when, relaunches = _DRY_RUN_CASES[kind]
    eng, restart = arrange(tmp_state_dir, FakeGitHub())
    gh = _github_of(eng)
    with _dies_at_save(when, saved=True), pytest.raises(_ProcessDied):
        # K13's decision is ``run``'s, whose loop has a next step to give it.
        eng.run(max_steps=5) if kind is EffectKind.RECOVERY_AUDIT_COMMENT else eng.step()
    before = load_state(eng.paths.state_file)
    if kind is EffectKind.RECOVERY_AUDIT_COMMENT:
        (decision,) = RecoveryJournal.from_dict(before.auto_recovery, before.run_id).decisions
        assert decision.audit.pending
    else:
        assert kind.value in {k for k, _ in _records(before)}, "the record is journaled"

    resumed = restart(eng)
    state_bytes = resumed.paths.state_file.read_bytes()
    writes = _github_writes(gh)
    refs = _origin_refs(resumed)
    out = resumed.step(dry_run=True)
    assert out.plan is not None and out.plan.phase == before.phase.value
    (looped,) = resumed.run(max_steps=1, dry_run=True)
    assert looped.plan is not None and looped.plan.phase == before.phase.value
    assert resumed.provider.calls == []
    assert _github_writes(gh) == writes
    assert _origin_refs(resumed) == refs
    assert resumed.paths.state_file.read_bytes() == state_bytes
    assert resumed.state.phase is before.phase

    done = resumed.step()
    assert done.next_phase != "BLOCKED", done.message
    assert len(resumed.provider.calls) == (1 if relaunches else 0)
    sent = [(w[0], w[1]) for w in gh.effect_writes]
    assert len(sent) == len(set(sent)), f"a write was sent twice: {sent}"
    if kind is EffectKind.RECOVERY_AUDIT_COMMENT:
        (decision,) = _recovery_journal(resumed).decisions
        assert decision.audit.stage is Stage.OBSERVED
        assert len([w for w in gh.effect_writes if w[0] == "create_issue_comment"]) == 1
    else:
        assert load_state(resumed.paths.state_file).effect_records == []
