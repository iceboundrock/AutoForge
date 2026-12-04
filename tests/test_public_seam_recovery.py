"""Characterization tests at public seams for gaps the #574 audit found (#579, R1).

`docs/architecture-audit.md` §4.5 lists the safety and recovery behaviours
that no test held, or that only tests patching private engine members held.
This module holds three of them through ``step`` alone, with conftest's
public fakes and a seeded or journaled state:

- G4: the operator's checkout moving while an agent runs blocks the step in
  every agent phase, not only ANALYZE_EXECUTE, and nothing the agent claimed
  is published.
- G7: a dry run over a journaled plan (a write that did not land, waiting
  for ``resume``) launches nothing and writes nothing: not to GitHub, not to
  the git remote and not to the state file.
- G10: a restart in INITIALIZING after a GitHub outage completes the
  preflight in the next process.

Behaviour is unchanged; these tests pin what the engine already does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from autoforge.errors import GitHubUnavailableError
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    ISSUE,
    PR,
    SHA_A,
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
    _commit,
    _epic_result,
    _finding,
    _in_fix,
    _in_review,
    _in_update_epic,
    _next_process,
)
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
