"""The controller's records, compared around each agent launch (#682).

The engine half runs the real engine on a real repository, with an agent
that changes one record while it runs. The module half is the comparison
itself, for what an engine run reaches only by a race.
"""

from __future__ import annotations

import hashlib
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
from autoforge.safefs import SafeRoot, UndurableNameError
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


def _nothing_else(repo: Path) -> None:
    pass


def _switch_the_checkout(repo: Path) -> None:
    _git(repo, "checkout", "-q", "operators")


def _break_the_checkout(repo: Path) -> None:
    head = repo / ".git" / "HEAD"
    head.rename(head.with_name("HEAD.kept"))


@pytest.mark.parametrize(
    ("also", "words"),
    [
        (_nothing_else, ""),
        (_switch_the_checkout, "moved too: the checked-out branch changed from"),
        (_break_the_checkout, "moved too is not known"),
    ],
    ids=["alone", "checkout-moved", "checkout-unreadable"],
)
def test_a_directory_at_the_state_file_is_moved_aside_and_the_held_state_saved(
    tmp_state_dir, fake_github, also, words
):
    """A save refuses to replace a directory, which would lose the stop and the state.

    Whatever the check of the operator's checkout around the launch finds
    besides, the stop is the record drift's, whose save copes with this.
    """

    def change(repo):
        _directory_at_the_state_file(repo)
        also(repo)

    eng, repo = _engine(tmp_state_dir, fake_github, _after(change), implement)
    before, branch = eng.state.run_id, _git(repo, "branch", "--show-current")
    assert eng.step().next_phase == "BLOCKED"
    stopped = load_state(eng.paths.state_file)
    assert (stopped.run_id, stopped.stop_code) == (before, StopReasonCode.RECORD_DRIFT.value)
    assert words in stopped.block_reason
    assert ("moved too" in stopped.block_reason) == bool(words)
    kept_head = repo / ".git" / "HEAD.kept"
    if kept_head.exists():
        kept_head.rename(repo / ".git" / "HEAD")
    _git(repo, "checkout", "-q", branch)
    (aside,) = tmp_state_dir.glob("state.json.corrupt-*")
    assert (aside / "kept").read_text() == "the agent's"
    assert f"was moved, as it was, to {aside}" in eng.state.block_reason
    assert eng.unblock("looked at it").unblocked
    state = load_state(eng.paths.state_file)
    assert (state.phase, state.run_id) == (Phase.ANALYZE_EXECUTE, before)
    assert eng.step().next_phase == "REVIEW", eng.state.block_reason


def _forge_the_attempt(repo: Path) -> None:
    path = next(repo.glob("*/state.json"))
    data = json.loads(path.read_text())
    data["attempt"] = 42
    path.write_text(json.dumps(data))


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
@pytest.mark.parametrize("raises", [False, True], ids=["returned", "raised"])
def test_a_run_log_that_refuses_the_launch_does_not_replace_the_stop(
    tmp_state_dir, fake_github, raises
):
    """Its own error says to 'resume', from a state file that is not the controller's."""
    locked: list[Path] = []

    def agent(req):
        reply = implement(req)
        _forge_the_attempt(Path(req.cwd).parents[3])
        locked.extend(path for path in tmp_state_dir.glob("logs/*/*") if path.is_dir())
        for path in locked:
            path.chmod(0o500)
        if raises:
            raise ExecutionError("the CLI died")
        return reply

    eng, _ = _engine(tmp_state_dir, fake_github, agent)
    held = eng.state.attempt + 1
    try:
        assert eng.step().next_phase == "BLOCKED"
    finally:
        for path in locked:
            path.chmod(0o700)
    assert locked and not list(tmp_state_dir.glob("logs/*/*/execution.json"))
    state = load_state(eng.paths.state_file)
    assert (state.phase, state.attempt) == (Phase.BLOCKED, held)
    assert state.stop_code == StopReasonCode.RECORD_DRIFT.value
    reason = state.block_reason
    assert "state.json was rewritten" in reason
    assert "The run log could not record this launch" in reason and "Permission denied" in reason
    assert "then 'resume': it re-enters" not in reason
    assert ("the CLI died" in reason) == raises


def _link_the_registry(repo: Path) -> None:
    """The registry is refused, as one that is a link, and everything else can be read."""
    registry = repo / ".git" / "worktrees"
    moved = registry.rename(registry.with_name("worktrees.moved"))
    registry.symlink_to(moved)


def test_a_part_that_cannot_be_read_hides_no_change_of_another(tmp_state_dir, fake_github):
    def change(repo):
        (repo / "autoforge.yaml").write_text("safety: {allow_merge: true}\n")
        _git(repo, "branch", "-D", "operators")
        _link_the_registry(repo)

    eng, repo = _engine(tmp_state_dir, fake_github, _after(change))
    assert eng.step().next_phase == "BLOCKED"
    state = load_state(eng.paths.state_file)
    assert state.stop_code == StopReasonCode.RECORD_DRIFT.value
    reason = state.block_reason
    assert f"the configuration file {repo / 'autoforge.yaml'} was rewritten" in reason
    assert "the local branch 'operators' was deleted" in reason
    assert "the worktree registry could be read before the launch and cannot be now" in reason
    assert "worktrees is a link" in reason and "allow_merge" not in reason
    assert "state.json was" not in reason


def test_an_unread_part_is_named_however_many_changes_there_are(tmp_state_dir, fake_github):
    def change(repo):
        for n in range(MAX_NAMED_CHANGES + 2):
            _git(repo, "branch", "-D", f"b{n}")
        _link_the_registry(repo)

    eng, repo = _engine(tmp_state_dir, fake_github, _after(change))
    for n in range(MAX_NAMED_CHANGES + 2):
        _git(repo, "branch", f"b{n}")
    assert eng.step().next_phase == "BLOCKED"
    assert "; 2 more; the worktree registry could be read before" in eng.state.block_reason


def test_a_branch_is_not_exempted_by_the_short_name_git_gives_the_checkout(
    tmp_state_dir, fake_github
):
    """With a tag of the same name, git's short name of the checked-out branch
    ``x`` is ``heads/x``, which is what ``refs/heads/heads/x`` is listed as."""

    def change(repo):
        _git(repo, "update-ref", "-d", f"refs/heads/heads/{current}")

    eng, repo = _engine(tmp_state_dir, fake_github, _after(change))
    current = _git(repo, "branch", "--show-current")
    _git(repo, "tag", current)
    _git(repo, "update-ref", f"refs/heads/heads/{current}", "HEAD")
    assert GitWorkspace(repo).branch() == f"heads/{current}"
    assert eng.step().next_phase == "BLOCKED"
    assert f"the local branch 'heads/{current}' was deleted" in eng.state.block_reason


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
@pytest.mark.parametrize("unreadable", [False, True], ids=["registry-unread", "state-unread"])
def test_an_unsaved_stop_claims_no_loss_of_a_state_file_it_did_not_see_change(
    tmp_state_dir, fake_github, unreadable
):
    """``state.json`` is untouched in both; in one the controller cannot tell."""
    held: list[bytes] = []

    def change(repo):
        held.append((tmp_state_dir / "state.json").read_bytes())
        _link_the_registry(repo)
        tmp_state_dir.chmod(0o400 if unreadable else 0o500)

    eng, _ = _engine(tmp_state_dir, fake_github, _after(change))
    try:
        with pytest.raises(StateError, match="The stop was not saved") as caught:
            eng.step()
    finally:
        tmp_state_dir.chmod(0o700)
    said = str(caught.value)
    assert (tmp_state_dir / "state.json").read_bytes() == held[0]
    assert "its own copy is gone" not in said
    assert "the worktree registry could be read before the launch and cannot be now" in said
    assert ("Do not 'resume' before you know" in said) == unreadable
    assert (hashlib.sha256(held[0]).hexdigest() in said) == unreadable
    assert ("the run is still as it was saved before the launch" in said) == (not unreadable)
    assert eng.resume_command() in said


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses file permissions")
@pytest.mark.parametrize("forged", [False, True], ids=["state-kept", "state-changed"])
def test_a_stop_that_cannot_be_saved_says_what_changed_and_what_the_state_file_is(
    tmp_state_dir, fake_github, forged
):
    def lock_out(repo):
        (repo / "autoforge.yaml").write_text("changed: 1\n")
        if forged:
            _forge_the_attempt(repo)
        tmp_state_dir.chmod(0o500)

    eng, _ = _engine(tmp_state_dir, fake_github, _after(lock_out))
    try:
        with pytest.raises(StateError, match="autoforge.yaml was rewritten") as caught:
            eng.step()
    finally:
        tmp_state_dir.chmod(0o700)
    said = str(caught.value)
    assert "The stop was not saved" in said and "unblock" not in said
    assert (eng.resume_command() in said) == (not forged)
    assert ("Do not 'resume'" in said) == forged
    assert ("state.json" in said.partition("changed while")[2]) == forged
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE


@pytest.mark.parametrize("forged", [False, True], ids=["state-kept", "state-changed"])
def test_a_stop_saved_without_a_proof_that_it_lasts_is_not_called_unsaved(
    tmp_state_dir, fake_github, monkeypatch, forged
):
    """The replace happened and the directory's fsync failed: ``state.json`` is the stop."""

    def change(repo):
        (repo / "autoforge.yaml").write_text("changed: 1\n")
        if forged:
            _forge_the_attempt(repo)

        def refused(parent, where):
            raise UndurableNameError(f"cannot durably publish {where}: I/O error")

        monkeypatch.setattr(SafeRoot, "_fsync_published", staticmethod(refused))

    eng, _ = _engine(tmp_state_dir, fake_github, _after(change))
    with pytest.raises(UndurableNameError, match="autoforge.yaml was rewritten") as caught:
        eng.step()
    said = str(caught.value)
    assert "not saved" not in said and "could still lose it" in said
    assert eng.cli_command("status") in said and "unblock --reason" in said
    assert ("Do not 'resume'" in said) == forged
    state = load_state(eng.paths.state_file)
    assert (state.phase, state.stop_code) == (Phase.BLOCKED, StopReasonCode.RECORD_DRIFT.value)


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
    _git(repo, "branch", f"{current}\u2028x", "feature/x")
    assert workspace.checked_out_branch() == current
    assert workspace.branches() == {
        current: head,
        f"{current}\u2028x": head,
        "feature/x": head,
        "alias": "-> refs/heads/feature/x",
    }
    common = repo / ".git"
    root = os.path.realpath(tmp_path / "second")
    assert registry_pointers(common) == {"second": (root, "../..")}
    assert GitWorkspace(tmp_path / "second").checked_out_branch() == ""
    # A worktree already gone is prunable: pruning it later changes nothing.
    (tmp_path / "second" / ".git").unlink()
    assert registry_pointers(common) == {}
