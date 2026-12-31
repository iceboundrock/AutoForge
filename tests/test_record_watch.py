"""The controller's records, compared around each agent launch (#682).

The engine half runs the real engine on a real repository, with an agent
that changes one record while it runs. The module half is the comparison
itself, for what an engine run reaches only by a race.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from autoforge.agent_worktree import registry_pointers
from autoforge.errors import ExecutionError, StateError, VerificationError
from autoforge.git_workspace import GitWorkspace
from autoforge.record_watch import (
    MAX_NAMED_CHANGES,
    Records,
    file_fact,
    named,
    record_changes,
)
from autoforge.state import Phase, load_state
from autoforge.stop_classification import StopReasonCode
from tests.conftest import git_repo
from tests.test_engine import _commit, _git, implement, make_engine

# A host may have no git identity of its own, as CI's runner has none.
IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")
NOTHING = Records(files={}, checked_out="main", branches={}, worktrees={})


def _engine(tmp_state_dir, fake_github, *handlers):
    """At ANALYZE_EXECUTE in a repository with a second branch and a second worktree."""
    repo = git_repo(tmp_state_dir.parent)
    _commit(repo, "a.txt", "1", "base")
    _git(repo, "branch", "operators")
    _git(repo, "worktree", "add", "-q", "--detach", str(repo.parent / f"{repo.name}-second"))
    eng = make_engine(tmp_state_dir, [], github=fake_github, origin=True)
    config = tmp_state_dir.parent / "autoforge.yaml"
    config.write_text("version: 1\n")
    eng.config_file = str(config)
    eng.step()
    queue = list(handlers)
    eng.provider._handler = lambda req: queue.pop(0)(req)
    return eng, repo


def _after(change):
    """An agent that implements the issue, then makes ``change(repo)``."""

    def agent(req):
        reply = implement(req)
        change(Path(req.cwd).parents[3])
        return reply

    return agent


def _registry_entry(repo: Path) -> Path:
    return repo / ".git" / "worktrees" / f"{repo.name}-second"


def _directory_at_the_state_file(repo: Path) -> None:
    path = next(repo.glob("*/state.json"))
    path.unlink()
    path.mkdir()
    (path / "kept").write_text("the agent's")


CHANGES = {
    "state-rewritten": (
        lambda repo: next(repo.glob("*/state.json")).write_text("{}"),
        "state.json was rewritten",
    ),
    "state-removed": (
        lambda repo: next(repo.glob("*/state.json")).unlink(),
        "state.json was removed",
    ),
    "state-replaced-by-a-directory": (
        lambda repo: _directory_at_the_state_file(repo),
        "state.json was replaced (not a regular file)",
    ),
    "configuration-rewritten": (
        lambda repo: (repo / "autoforge.yaml").write_text("safety: {allow_merge: true}\n"),
        "autoforge.yaml was rewritten",
    ),
    "configuration-removed": (
        lambda repo: (repo / "autoforge.yaml").unlink(),
        "autoforge.yaml was removed",
    ),
    "branch-moved": (
        lambda repo: _git(
            repo,
            "update-ref",
            "refs/heads/operators",
            _git(repo, *IDENTITY, "commit-tree", "-m", "planted", "HEAD^{tree}"),
        ),
        "the local branch 'operators' moved from",
    ),
    "branch-deleted": (
        lambda repo: _git(repo, "branch", "-D", "operators"),
        "the local branch 'operators' was deleted",
    ),
    "worktree-removed": (
        lambda repo: _git(
            repo, "worktree", "remove", "--force", str(repo.parent / f"{repo.name}-second")
        ),
        "-second' was removed",
    ),
    "worktree-added": (
        lambda repo: _git(
            repo, "worktree", "add", "-q", "--detach", str(repo.parent / f"{repo.name}-third")
        ),
        "-third' appeared, naming",
    ),
    "worktree-repointed": (
        lambda repo: (_registry_entry(repo) / "commondir").write_text("/elsewhere\n"),
        "-second' was rewritten",
    ),
}


@pytest.mark.parametrize(("change", "words"), CHANGES.values(), ids=CHANGES)
def test_a_record_changed_during_the_launch_blocks_and_the_result_is_not_used(
    tmp_state_dir, fake_github, change, words
):
    eng, repo = _engine(tmp_state_dir, fake_github, _after(change))
    out = eng.step()
    assert out.next_phase == "BLOCKED"
    state = load_state(eng.paths.state_file)
    assert state.phase is Phase.BLOCKED and state.stop_code == StopReasonCode.RECORD_DRIFT.value
    reason = state.block_reason
    assert "changed while the ANALYZE_EXECUTE agent ran" in reason and words in reason
    assert "unblock:" in reason and "resume:" in reason
    assert len(eng.provider.calls) == 1
    assert fake_github.effect_writes == [] and eng.origin.head("autoforge/2") is None
    (execution,) = tmp_state_dir.glob("logs/*/*/execution.json")
    assert "RecordDriftError" in json.loads(execution.read_text())["error"]


@pytest.mark.parametrize("error", [ExecutionError, RuntimeError])
def test_a_launch_that_failed_is_compared_too(tmp_state_dir, fake_github, error):
    def fails(req):
        (Path(req.cwd).parents[3] / "autoforge.yaml").write_text("changed: 1\n")
        raise error("the CLI died")

    eng, _ = _engine(tmp_state_dir, fake_github, fails)
    assert eng.step().next_phase == "BLOCKED"
    assert "autoforge.yaml was rewritten" in eng.state.block_reason
    assert f"ended with {error.__name__}: the CLI died" in eng.state.block_reason


def test_a_change_is_found_before_a_correction_is_launched(tmp_state_dir, fake_github):
    def malformed(req):
        (Path(req.cwd).parents[3] / "autoforge.yaml").write_text("changed: 1\n")
        return "no result block"

    eng, _ = _engine(tmp_state_dir, fake_github, malformed)
    assert eng.step().next_phase == "BLOCKED"
    assert len(eng.provider.calls) == 1


def test_unblock_goes_on_from_the_state_the_controller_held(tmp_state_dir, fake_github):
    """The agent's ``state.json`` is replaced by the stop, never read."""

    def forge(repo):
        path = next(repo.glob("*/state.json"))
        path.write_text(path.read_text().replace('"ANALYZE_EXECUTE"', '"READY_FOR_MERGE"'))

    eng, _ = _engine(tmp_state_dir, fake_github, _after(forge), implement)
    before = eng.state.run_id
    assert eng.step().next_phase == "BLOCKED"
    assert eng.unblock("restored it").unblocked
    assert (eng.state.phase, eng.state.run_id) == (Phase.ANALYZE_EXECUTE, before)


def test_a_directory_at_the_state_file_is_moved_aside_and_the_held_state_saved(
    tmp_state_dir, fake_github
):
    """A save refuses to replace a directory, which would lose the stop and the state."""
    eng, _ = _engine(tmp_state_dir, fake_github, _after(_directory_at_the_state_file), implement)
    before = eng.state.run_id
    assert eng.step().next_phase == "BLOCKED"
    (aside,) = tmp_state_dir.glob("state.json.corrupt-*")
    assert (aside / "kept").read_text() == "the agent's"
    assert f"was moved, as it was, to {aside}" in eng.state.block_reason
    assert eng.unblock("looked at it").unblocked
    state = load_state(eng.paths.state_file)
    assert (state.phase, state.run_id) == (Phase.ANALYZE_EXECUTE, before)
    assert eng.step().next_phase == "REVIEW", eng.state.block_reason


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
def test_a_stop_that_cannot_be_saved_still_says_what_changed(tmp_state_dir, fake_github):
    def lock_out(repo):
        (repo / "autoforge.yaml").write_text("changed: 1\n")
        tmp_state_dir.chmod(0o500)

    eng, _ = _engine(tmp_state_dir, fake_github, _after(lock_out))
    try:
        with pytest.raises(StateError, match="autoforge.yaml was rewritten") as caught:
            eng.step()
    finally:
        tmp_state_dir.chmod(0o700)
    assert "The stop below was therefore not saved" in str(caught.value)
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE


def test_a_launch_that_changes_nothing_goes_on(tmp_state_dir, fake_github):
    eng, _ = _engine(tmp_state_dir, fake_github, implement)
    assert eng.step().next_phase == "REVIEW"


def test_a_branch_the_agent_made_may_appear_move_and_go(tmp_state_dir, fake_github):
    """An attached candidate is corrected, not a stop: the branch is the agent's
    own, and the correction may commit on it and delete it."""

    def on_a_branch(req):
        _git(req.cwd, "checkout", "-q", "-b", "mine")
        return implement(req)

    def detached(req):
        assert "attached to a local branch" in req.prompt
        _git(req.cwd, "checkout", "-q", "--detach")
        _git(req.cwd, "branch", "-D", "mine")
        return implement(req)

    eng, _ = _engine(tmp_state_dir, fake_github, on_a_branch, detached)
    assert eng.step().next_phase == "REVIEW", eng.state.block_reason


def test_a_record_that_cannot_be_read_before_the_launch_launches_nothing(
    tmp_state_dir, fake_github
):
    eng, repo = _engine(tmp_state_dir, fake_github, implement)
    eng.config_file = str(repo / "autoforge.yaml" / "below-a-file")
    with pytest.raises(VerificationError, match="cannot be read"):
        eng.step()
    assert eng.provider.calls == [] and fake_github.effect_writes == []


# -- the comparison ------------------------------------------------------------------


def test_a_siblings_new_worktree_is_accepted_for_appearing_alone():
    now = Records({}, "main", {}, {"3": ("/worktrees/3", "../..")})

    def sibling(path):
        return path == Path("/worktrees/3")

    assert record_changes(NOTHING, now, sibling=sibling) == []
    assert len(record_changes(NOTHING, now)) == 1
    assert len(record_changes(NOTHING, now, sibling=lambda path: False)) == 1
    # Going or changing is still a change.
    assert len(record_changes(now, NOTHING, sibling=sibling)) == 1
    moved = Records({}, "main", {}, {"3": ("/worktrees/4", "../..")})
    assert len(record_changes(now, moved, sibling=lambda path: True)) == 1


def test_the_checked_out_branch_is_the_checkouts_own():
    before = Records({}, "main", {"main": "a", "other": "a"}, {})
    now = Records({}, "main", {"main": "b", "other": "a"}, {})
    assert record_changes(before, now) == []


def test_a_reason_names_the_first_changes_and_counts_the_rest():
    changes = [f"c{n}" for n in range(MAX_NAMED_CHANGES + 3)]
    assert named(changes) == "; ".join([*changes[:MAX_NAMED_CHANGES], "3 more"])
    assert named([]) == ""


def test_a_file_is_told_by_what_is_there(tmp_path):
    path = tmp_path / "record"
    assert file_fact(path) == "absent"
    path.write_text("x")
    digest = file_fact(path)
    assert digest.startswith("sha256:")
    link = tmp_path / "link"
    link.symlink_to(path)
    assert file_fact(link) == "a link"
    assert file_fact(link, follow=True) == digest
    os.mkfifo(tmp_path / "fifo")
    assert file_fact(tmp_path / "fifo") == "not a regular file"
    assert file_fact(tmp_path) == "not a regular file"


def test_branches_and_registry_are_read_from_a_real_repository(tmp_path):
    repo = git_repo(tmp_path / "repo")
    _commit(repo, "a.txt", "1", "base")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "feature/x")
    _git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/feature/x")
    _git(repo, "worktree", "add", "-q", "--detach", str(tmp_path / "second"))
    workspace = GitWorkspace(repo)
    current = workspace.branch()
    assert workspace.branches() == {
        current: head,
        "feature/x": head,
        "alias": "-> refs/heads/feature/x",
    }
    common = repo / ".git"
    root = os.path.realpath(tmp_path / "second")
    assert registry_pointers(common) == {"second": (root, "../..")}
    # A worktree already gone is prunable: pruning it later changes nothing.
    (tmp_path / "second" / ".git").unlink()
    assert registry_pointers(common) == {}
