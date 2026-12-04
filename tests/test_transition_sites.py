"""The illegal-transition check at every engine site that applies a phase (#579, F20).

``validate_transition`` is called wherever the engine applies a next phase.
`tests/test_integration.py` holds the call in the step that applies an
agent's verified result and `tests/test_unblock.py` the one in ``unblock``;
the audit (`docs/architecture-audit.md` §4.6, mutation M1) found that the
other eleven calls could be deleted with the suite green. Each test here
drives one of those completion paths through ``step`` alone and swaps the
module-level ``decide_next_phase`` (the one decision function, the seam
`tests/test_integration.py` already uses) for one that returns an edge the
topology does not declare, once. The step must raise
``StateTransitionError`` naming that edge, and the persisted phase must be
the one the step started from: the refused decision is never saved.

Where the path completes a journaled plan, the test goes on to a new
controller process with the real decision function and checks that the
phase completes from the journal with each write sent once: a refused edge
leaves a state ``resume`` can finish, not a duplicated effect.

The crash points use public seams only: ``FakeGitHub.write_failures`` for a
write that does not land, and a seeded state or journal for a restart.
"""

from __future__ import annotations

import pytest

import autoforge.engine as engine_mod
from autoforge.errors import GitHubUnavailableError, StateTransitionError
from autoforge.replan_txn import ReplanStage
from autoforge.state import load_state
from autoforge.transitions import LEGAL_EDGES, Phase, decide_next_phase
from tests.conftest import (
    BRANCH,
    PR,
    SHA_A,
    SHA_B,
    FakeGitHub,
    block,
    fixed,
    fixer,
    implement,
    make_engine,
    new_follow_up,
    review_result,
)
from tests.test_engine import (
    _epic_result,
    _finding,
    _in_fix,
    _in_merge,
    _in_ready,
    _in_review,
    _in_update_epic,
    _next_process,
)
from tests.test_replan import REPLACEMENT_PR, _seeded_engine


def _undeclared(current: Phase) -> Phase:
    """An edge out of ``current`` that the topology does not declare.

    Never BLOCKED or FAILED: the engine names those itself, outside the
    topology, and the completion paths route them to ``_block`` before the
    check.
    """
    for candidate in (Phase.DONE, Phase.FIX):
        if candidate not in LEGAL_EDGES[current]:
            return candidate
    raise AssertionError(f"no undeclared edge out of {current.value}")


class RogueDecision:
    """``decide_next_phase``, except that it answers one undeclared edge once.

    It fires the first time it is asked about ``current`` (and, when
    ``decision`` is given, about exactly that decision) and delegates every
    other call to the real function. ``fired`` records the edges it handed
    out, so a test also proves that the phase applied came from the
    decision function and not from elsewhere.
    """

    def __init__(self, current: Phase, decision: dict | None = None) -> None:
        self.current = current
        self.decision = decision
        self.target = _undeclared(current)
        self.fired: list[tuple[Phase, Phase]] = []

    def __call__(self, current: Phase, decision: dict) -> Phase:
        matches = current is self.current and (self.decision is None or decision == self.decision)
        if matches and not self.fired:
            self.fired.append((current, self.target))
            return self.target
        return decide_next_phase(current, decision)

    def install(self, monkeypatch) -> RogueDecision:
        monkeypatch.setattr(engine_mod, "decide_next_phase", self)
        return self

    @property
    def edge(self) -> str:
        return f"{self.current.value} -> {self.target.value}"


def _refused(eng, rogue: RogueDecision, **step) -> None:
    """The step raises on the rogue edge and the persisted phase stays ``rogue.current``."""
    with pytest.raises(StateTransitionError, match=rogue.edge):
        eng.step(**step)
    assert rogue.fired == [(rogue.current, rogue.target)]
    assert load_state(eng.paths.state_file).phase is rogue.current


def _writes(gh: FakeGitHub) -> list[str]:
    return [write[0] for write in gh.effect_writes]


def test_every_undeclared_edge_used_here_is_refused_by_the_topology():
    """The edges these tests inject are refused by ``validate_transition``
    itself, so a test that passes is evidence of the check, not of an edge
    the topology happens to allow."""
    for phase in LEGAL_EDGES:
        if LEGAL_EDGES[phase] and phase is not Phase.BLOCKED:
            target = _undeclared(phase)
            with pytest.raises(StateTransitionError):
                engine_mod.validate_transition(phase, target)


# -- INITIALIZING -------------------------------------------------------------------------------
def test_initializing_refuses_an_undeclared_edge(tmp_state_dir, fake_github, monkeypatch):
    """``_initialize``: the preflight's decision is applied only if it is legal."""
    eng = make_engine(tmp_state_dir, [], github=fake_github)
    eng.save()
    rogue = RogueDecision(Phase.INITIALIZING).install(monkeypatch)
    _refused(eng, rogue)
    assert eng.provider.calls == []
    assert eng.step().next_phase == "ANALYZE_EXECUTE"


# -- ANALYZE_EXECUTE ----------------------------------------------------------------------------
def test_recovering_the_persisted_pr_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch
):
    """``_recover_pr``: the entry binds the PR this state persisted, then
    applies ANALYZE_EXECUTE's edge; an undeclared one is refused and no agent
    is launched."""
    fake_github.add_pr(head_sha=SHA_A, branch="feature/x")
    eng = make_engine(tmp_state_dir, ["never"], github=fake_github)
    eng.state.phase = Phase.ANALYZE_EXECUTE
    eng.state.current_pr_url = PR
    eng.save()
    rogue = RogueDecision(Phase.ANALYZE_EXECUTE).install(monkeypatch)
    _refused(eng, rogue)
    assert eng.provider.calls == [] and fake_github.effect_writes == []
    again = _next_process(eng, fake_github)
    assert again.step().next_phase == "REVIEW"


def test_completing_analyze_from_its_journal_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch
):
    """``_finish_analyze_entry``: the PR create did not land, so the plan is
    completed by the next process; the edge it applies is checked there too.
    After the refusal the journal still completes the phase with one PR."""
    fake_github.write_failures.append(
        ("create_pull_request", GitHubUnavailableError("gh: HTTP 502"), False)
    )
    eng = make_engine(tmp_state_dir, implement, github=fake_github, origin=True)
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    resumed = _next_process(eng, fake_github)
    rogue = RogueDecision(Phase.ANALYZE_EXECUTE).install(monkeypatch)
    _refused(resumed, rogue)
    assert _writes(fake_github) == ["create_pull_request"] * 2

    monkeypatch.undo()
    final = _next_process(resumed, fake_github)
    out = final.step()
    assert out.next_phase == "REVIEW", out.message
    assert final.provider.calls == []
    assert _writes(fake_github) == ["create_pull_request"] * 2
    assert [p.url for p in fake_github.prs.values()] == [PR]


# -- REVIEW -------------------------------------------------------------------------------------
def test_completing_review_from_its_journal_refuses_an_undeclared_edge(tmp_state_dir, monkeypatch):
    """``_finish_review_entry``: the round comment did not land; the next
    process posts it from the journal and applies REVIEW's edge, which is
    checked. The round is then completed with the one comment."""
    gh = FakeGitHub()
    gh.write_failures.append(("create_pr_comment", GitHubUnavailableError("gh: HTTP 502"), False))
    eng = _in_review(tmp_state_dir, gh, [block(review_result(1, SHA_A))])
    eng.save()
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    resumed = _next_process(eng, gh)
    rogue = RogueDecision(Phase.REVIEW).install(monkeypatch)
    _refused(resumed, rogue)
    assert resumed.provider.calls == []

    monkeypatch.undo()
    final = _next_process(resumed, gh)
    out = final.step()
    assert out.next_phase == "READY_FOR_MERGE", out.message
    assert final.provider.calls == []
    assert _writes(gh) == ["create_pr_comment"] * 2 and len(gh.comments[PR]) == 1


# -- FIX ----------------------------------------------------------------------------------------
def test_completing_fix_from_its_journal_refuses_an_undeclared_edge(tmp_state_dir, monkeypatch):
    """``_finish_fix_entry``: the follow-up issue create did not land; the
    next process completes the plan without the fixer and applies FIX's edge,
    which is checked. The fix then completes with one issue and one push."""
    gh = FakeGitHub()
    gh.write_failures.append(("create_issue", GitHubUnavailableError("gh: HTTP 502"), False))
    script = fixer(fixed("R1-F1"), new_follow_up("R1-F2"))
    eng = _in_fix(tmp_state_dir, gh, script, findings=[_finding(1), _finding(1, 2)], origin=True)
    eng.save()
    reviewed = eng.origin.head(BRANCH)
    issues_before = set(gh.issues)
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    resumed = _next_process(eng, gh)
    rogue = RogueDecision(Phase.FIX).install(monkeypatch)
    _refused(resumed, rogue)
    assert resumed.provider.calls == []
    pushed = eng.origin.head(BRANCH)
    assert pushed != reviewed and gh.prs[PR].head_sha == pushed, "the fix was pushed"

    monkeypatch.undo()
    final = _next_process(resumed, gh)
    out = final.step()
    assert out.next_phase == "REVIEW", out.message
    assert final.provider.calls == []
    assert _writes(gh).count("create_issue") == 2
    assert len(set(gh.issues) - issues_before) == 1, "one follow-up issue, not two"
    assert eng.origin.head(BRANCH) == pushed


# -- REPLAN_REEXECUTE ---------------------------------------------------------------------------
def test_activating_a_replacement_refuses_an_undeclared_edge(tmp_state_dir, monkeypatch):
    """``_activate_replacement``: a transaction whose source is superseded is
    activated, and REPLAN_REEXECUTE's edge is checked before it is applied;
    nothing is closed again."""
    gh = FakeGitHub()
    eng, _ = _seeded_engine(
        tmp_state_dir, gh, ReplanStage.SUPERSEDED, superseded_at="2026-01-01T00:00:00+00:00"
    )
    gh.prs[PR].state = "CLOSED"
    eng.save()
    rogue = RogueDecision(Phase.REPLAN_REEXECUTE).install(monkeypatch)
    _refused(eng, rogue)
    persisted = load_state(eng.paths.state_file)
    assert persisted.current_pr_url == PR and persisted.replan_transaction
    assert gh.closed_prs == [] and eng.provider.calls == []

    monkeypatch.undo()
    final = _next_process(eng, gh)
    assert final.step().next_phase == "REVIEW"
    assert final.state.current_pr_url == REPLACEMENT_PR and gh.closed_prs == []


# -- READY_FOR_MERGE ----------------------------------------------------------------------------
def test_ready_for_merge_refuses_an_undeclared_edge(tmp_state_dir, fake_github, monkeypatch):
    """``_ready_for_merge_step``: the PR is verified at the reviewed revision
    and the gate is open; the edge toward MERGE is checked."""
    fake_github.add_pr(head_sha=SHA_A)
    eng = _in_ready(tmp_state_dir, fake_github)
    rogue = RogueDecision(Phase.READY_FOR_MERGE, {"head_changed_after_review": False})
    _refused(eng, rogue.install(monkeypatch), allow_merge=True)
    assert fake_github.merges == []


def test_ready_for_merge_of_an_already_merged_pr_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch
):
    """``_verify_pr_for_merge``: someone merged the PR while the run held it;
    the hand-over to MERGE's reconciliation is checked, and nothing is
    counted."""
    fake_github.add_pr(head_sha=SHA_A, state="MERGED")
    eng = _in_ready(tmp_state_dir, fake_github)
    rogue = RogueDecision(Phase.READY_FOR_MERGE, {"head_changed_after_review": False})
    _refused(eng, rogue.install(monkeypatch), allow_merge=True)
    assert load_state(eng.paths.state_file).counted_merged_prs == []
    assert fake_github.merges == []


@pytest.mark.parametrize("phase", [Phase.READY_FOR_MERGE, Phase.MERGE], ids=lambda p: p.value)
def test_a_moved_revision_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch, phase
):
    """``_revision_drift_to_review``: the PR's HEAD is no longer the reviewed
    one; the route back to REVIEW is checked, and nothing is merged."""
    fake_github.add_pr(head_sha=SHA_B)
    eng = _in_merge(tmp_state_dir, fake_github, reviewed=SHA_A, phase=phase)
    rogue = RogueDecision(phase, {"head_changed_after_review": True})
    _refused(eng, rogue.install(monkeypatch), allow_merge=True)
    persisted = load_state(eng.paths.state_file)
    assert persisted.last_review_result == "clean" and persisted.current_head_sha == SHA_A
    assert fake_github.merges == []


# -- MERGE --------------------------------------------------------------------------------------
@pytest.mark.parametrize("already_merged", [False, True], ids=["merged-now", "recovered"])
def test_completing_a_merge_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch, already_merged
):
    """``_complete_merge``: the merge is verified (sent by this step, or found
    on GitHub after a crash) and MERGE's edge is checked before it is
    applied. The next process reconciles the merge and counts it once,
    without merging again."""
    fake_github.add_pr(head_sha=SHA_A, state="MERGED" if already_merged else "OPEN")
    eng = _in_merge(tmp_state_dir, fake_github)
    rogue = RogueDecision(Phase.MERGE, {"head_changed_after_review": False})
    _refused(eng, rogue.install(monkeypatch), allow_merge=True)
    merges = [] if already_merged else [(PR, "squash", SHA_A)]
    assert fake_github.merges == merges

    monkeypatch.undo()
    final = _next_process(eng, fake_github)
    final.config.safety.allow_merge = True
    out = final.step(allow_merge=True)
    assert out.next_phase == "UPDATE_EPIC", out.message
    assert fake_github.merges == merges
    assert final.state.counted_merged_prs == [PR] and final.state.merged_since_epic_update == 1


# -- UPDATE_EPIC --------------------------------------------------------------------------------
def test_completing_update_epic_from_its_context_refuses_an_undeclared_edge(
    tmp_state_dir, fake_github, monkeypatch
):
    """``_finish_update_epic_entry``: the progress comment did not land; the
    next process posts it from the persisted context and checks UPDATE_EPIC's
    edge. The phase then completes with the one comment."""
    fake_github.write_failures.append(
        ("create_issue_comment", GitHubUnavailableError("gh: HTTP 502"), False)
    )
    eng = _in_update_epic(tmp_state_dir, fake_github, [_epic_result(None)])
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    resumed = _next_process(eng, fake_github)
    rogue = RogueDecision(Phase.UPDATE_EPIC).install(monkeypatch)
    _refused(resumed, rogue)
    assert resumed.provider.calls == []

    monkeypatch.undo()
    final = _next_process(resumed, fake_github)
    out = final.step()
    assert out.next_phase == "DONE", out.message
    assert final.provider.calls == []
    assert _writes(fake_github) == ["create_issue_comment"] * 2
    assert len(fake_github.comments[eng.state.epic_url]) == 1
