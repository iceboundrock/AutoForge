"""What the engine keeps of ADR 0005 without the outer sandbox (#168, #682).

With scripted agents: no launch is sandboxed, the issue's controller-owned
directories are made or the launch is refused (D8.4), and the git hardening
that needs no sandbox holds (binding, candidate addressing, strict import;
D6.3 to D6.5).
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path

import pytest

from autoforge import locking
from autoforge.errors import (
    ConfigurationError,
    ControlResultValidationError,
    LaunchPreparationError,
    VerificationError,
)
from autoforge.locking import SharedGitLock, shared_git_lock_path
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests.conftest import (
    GIT_IDENT,
    analyze_payload,
    block,
    commit_in,
    git_out,
    implement,
    make_engine,
    scripted,
    watched_fifo,
)


def _keeping_state(eng):
    """``eng`` with a provider that keeps state of its own per issue (#151)."""
    eng.provider.state_directories = lambda profile: ("sdk",)
    return eng


def _analyzed(eng):
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    return eng.step()


def _executions(eng, phase: str) -> list[dict]:
    """Each launch of ``phase``: its ``request.json`` with ``execution.json`` under "execution"."""
    run_dir = eng.paths.logs_dir / eng.state.run_id
    found = []
    for step in sorted(p for p in run_dir.iterdir() if (p / "request.json").exists()):
        request = json.loads((step / "request.json").read_text(encoding="utf-8"))
        if request["phase"] == phase:
            execution = json.loads((step / "execution.json").read_text(encoding="utf-8"))
            found.append({**request, "execution": execution})
    return found


def test_disabled_mode_launches_without_a_sandbox(tmp_state_dir, fake_github):
    eng = make_engine(tmp_state_dir, implement, github=fake_github, origin=True)
    assert _analyzed(eng).next_phase == "REVIEW"
    (req,) = eng.provider.calls
    (record,) = _executions(eng, "ANALYZE_EXECUTE")
    assert record["metadata"]["sandbox_mode"] == "disabled"


def test_a_refused_launch_is_recorded_and_nothing_runs(tmp_state_dir, fake_github):
    eng = _keeping_state(make_engine(tmp_state_dir, None, github=fake_github, origin=True))
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    # A dangling link where the issue's controller-owned directories go: D8.4.
    sandbox = Path(os.path.realpath(tmp_state_dir.parent)) / ".git" / "autoforge" / "sandbox"
    sandbox.parent.mkdir(parents=True, exist_ok=True)
    sandbox.symlink_to(tmp_state_dir.parent / "elsewhere")
    with pytest.raises(LaunchPreparationError, match="its directory .* cannot be prepared"):
        eng.step()
    assert eng.provider.calls == []
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE
    (record,) = _executions(eng, "ANALYZE_EXECUTE")
    assert "LaunchPreparationError" in record["execution"]["error"]
    assert not (tmp_state_dir.parent / "elsewhere").exists()


def test_a_shared_git_lock_not_obtained_refuses_the_launch_and_a_retry_proceeds(
    tmp_state_dir, fake_github, monkeypatch
):
    """The issue's controller-owned directories are created under L1 (ADR 0008
    D12.1): while another controller process holds it past the bound, the
    launch is refused as when they cannot be prepared, nothing runs or is
    created, and the next step, once L1 is free, launches."""
    eng = _keeping_state(make_engine(tmp_state_dir, implement, github=fake_github, origin=True))
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    root = eng.coordination_root()
    sandbox = Path(os.path.realpath(root)) / "autoforge" / "sandbox"
    real = eng._shared_git_lock
    other: list[int] = []

    def busy(operation: str) -> SharedGitLock:
        if operation != "prepare the issue's controller-owned directories":
            return real(operation)
        # Another controller's descriptor of the same lock file holds L1.
        fd = os.open(shared_git_lock_path(root), os.O_RDWR | os.O_CLOEXEC)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        other.append(fd)
        return SharedGitLock(root, operation=operation, wait_seconds=0)

    monkeypatch.setattr(eng, "_shared_git_lock", busy)
    try:
        with pytest.raises(
            LaunchPreparationError,
            match=r"GitLockTimeout: waited 0s for the shared-Git lock \(L1\) .* to prepare "
            "the issue's controller-owned directories",
        ):
            eng.step()
    finally:
        for fd in other:
            os.close(fd)
    assert len(other) == 1
    assert eng.provider.calls == [] and not sandbox.exists()
    assert locking._shared_git_holder == ""
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE
    (record,) = _executions(eng, "ANALYZE_EXECUTE")
    assert "LaunchPreparationError" in record["execution"]["error"]
    monkeypatch.setattr(eng, "_shared_git_lock", real)
    assert eng.step().next_phase == "REVIEW"
    assert len(eng.provider.calls) == 1
    assert [p.name for p in (sandbox / "2").iterdir()] == ["sdk"]


def test_an_alternates_file_in_the_private_store_blocks_the_run(tmp_state_dir, fake_github):
    def tampers(req) -> str:
        head = commit_in(req.cwd)
        private = Path(os.path.realpath(req.cwd)).parents[1] / "sandbox" / "2" / "objects"
        (private / "info").mkdir(parents=True)
        (private / "info" / "alternates").write_text("/elsewhere/objects\n")
        return block(analyze_payload(head))

    eng = make_engine(tmp_state_dir, tampers, github=fake_github, origin=True)
    out = _analyzed(eng)
    assert out.next_phase == "BLOCKED"
    assert "info/alternates" in out.message and "tampered" in out.message
    assert fake_github.effect_writes == []
    assert eng.origin.head("autoforge/2") is None


def test_a_private_store_replaced_by_a_link_blocks_the_run(tmp_state_dir, fake_github, tmp_path):
    """In every mode: a link where the issue's private object directory goes
    is never read through, nor taken for an empty store (D6.5)."""
    decoy = tmp_path / "decoy"
    git_out("init", "-q", "-b", "main", str(decoy))

    def links(req) -> str:
        head = commit_in(req.cwd)
        private = Path(os.path.realpath(req.cwd)).parents[1] / "sandbox" / "2" / "objects"
        private.parent.mkdir(parents=True)
        private.symlink_to(decoy / ".git" / "objects")
        return block(analyze_payload(head))

    eng = make_engine(tmp_state_dir, links, github=fake_github, origin=True)
    out = _analyzed(eng)
    assert out.next_phase == "BLOCKED"
    assert "objects is a link" in out.message and "tampered" in out.message
    assert fake_github.effect_writes == []
    assert eng.origin.head("autoforge/2") is None


def test_the_candidate_is_read_through_the_registry_not_the_worktrees_git_file(
    tmp_state_dir, fake_github, tmp_path
):
    """D6.3, D6.4: an agent that points its ``.git`` at another repository
    and reports that repository's HEAD gets a candidate refusal; the decoy's
    commit is never what the controller reads or pushes, and the next launch
    refuses the unbound worktree, naming the repair."""
    decoy = tmp_path / "decoy"
    git_out("init", "-q", "-b", "main", str(decoy))
    git_out("-C", str(decoy), *GIT_IDENT, "commit", "-q", "--allow-empty", "-m", "decoy")
    decoy_head = git_out("-C", str(decoy), "rev-parse", "HEAD")
    heads: list[str] = []

    def redirects(req) -> str:
        heads.append(commit_in(req.cwd))
        Path(req.cwd, ".git").write_text(f"gitdir: {decoy / '.git'}\n")
        return block(analyze_payload(decoy_head))

    eng = make_engine(
        tmp_state_dir, scripted(redirects, redirects), github=fake_github, origin=True
    )
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    with pytest.raises(ControlResultValidationError) as caught:
        eng.step()
    # Both launches: the HEAD read through the common dir is the agent's
    # first commit in the real worktree, never the decoy's.
    assert f"is {decoy_head}, but the worktree's HEAD is {heads[0]}" in str(caught.value)
    assert eng.provider.calls[1].correction
    assert eng.origin.head("autoforge/2") is None and fake_github.effect_writes == []
    with pytest.raises(VerificationError, match="git worktree repair"):
        eng.step()
    assert len(eng.provider.calls) == 2


@pytest.mark.parametrize("planted", ["HEAD link", "linked reference"])
def test_a_planted_link_to_a_fifo_stalls_no_controller_read(
    tmp_state_dir, fake_github, tmp_path, planted
):
    """#223, in every mode: the agent commits, then makes its ``HEAD`` a link
    to a FIFO outside the store, or leaves a regular ``HEAD`` naming a
    reference of its own admin dir that is such a link. No controller read
    opens the FIFO, where a reader would block until its git timeout, and
    every 'resume' with it: the candidate is refused, naming why; the
    worktree is still found in the registry and bound, and the relaunch is
    refused at once by the launch preflight, whose git no longer accepts the
    worktree. Once the operator repairs ``HEAD`` the run goes on."""
    admin = Path(os.path.realpath(tmp_state_dir.parent)) / ".git" / "worktrees" / "2"
    outside = tmp_path / "outside-fifo"
    heads: list[str] = []

    def plants(req) -> str:
        heads.append(commit_in(req.cwd))
        if planted == "HEAD link":
            (admin / "HEAD").unlink()
            (admin / "HEAD").symlink_to(outside)
        else:
            (admin / "refs" / "worktree").mkdir(parents=True)
            (admin / "refs" / "worktree" / "redirect").symlink_to(outside)
            (admin / "HEAD").write_text("ref: worktrees/2/refs/worktree/redirect\n")
        return block(analyze_payload(heads[0]))

    eng = make_engine(
        tmp_state_dir,
        scripted(plants, lambda req: block(analyze_payload(heads[0]))),
        github=fake_github,
        origin=True,
    )
    with watched_fifo(outside) as opened:
        assert eng.step().next_phase == "ANALYZE_EXECUTE"
        # The candidate refusal's correction, then a 'resume': both relaunches
        # stop at the preflight, after the registry listing and the binding.
        for _ in range(2):
            with pytest.raises(ConfigurationError, match="cannot read the git configuration"):
                eng.step()
        candidate = eng._read_candidate(eng.provider.calls[0].cwd)
        assert len(eng.provider.calls) == 1
        (admin / "HEAD").unlink()
        (admin / "HEAD").write_text(heads[0] + "\n")
        out = eng.step()
    assert opened == []
    if planted == "HEAD link":
        assert candidate.head == "" and "is not a regular file" in candidate.problem
    else:
        assert candidate.attached and candidate.head == ""
    assert out.next_phase == "REVIEW", out.message
    assert len(eng.provider.calls) == 2
    assert eng.origin.head("autoforge/2") == heads[0]


def test_a_registry_replaced_by_a_link_is_refused_until_the_operator_repairs_it(
    tmp_state_dir, fake_github, tmp_path_factory
):
    """#223, ``sandbox.mode: disabled``: the agent commits, then moves the
    repository's registry ``<common>/worktrees`` outside and leaves a link
    to it in its place. The launch's records changed (#682), so the step
    blocks, naming the link, before the candidate is read. A run that went
    on regardless is refused before a launch: the registry listing does not
    read through the link. Once the operator puts the directory back the
    run goes on with the agent's commit."""
    registry = Path(os.path.realpath(tmp_state_dir.parent)) / ".git" / "worktrees"
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "worktrees"
    heads: list[str] = []

    def replaces(req) -> str:
        heads.append(commit_in(req.cwd))
        registry.rename(elsewhere)
        registry.symlink_to(elsewhere)
        return block(analyze_payload(heads[0]))

    eng = make_engine(
        tmp_state_dir,
        scripted(replaces, lambda req: block(analyze_payload(heads[0]))),
        github=fake_github,
        origin=True,
    )
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    assert eng.step().next_phase == "BLOCKED"
    assert f"{registry} is a link" in eng.state.block_reason
    assert eng.state.stop_code == "record-drift"
    # As 'unblock' would leave it, with the registry not repaired.
    eng.state.phase, eng.state.block_reason, eng.state.stop_code = Phase.ANALYZE_EXECUTE, "", ""
    eng.save()
    for _ in range(2):
        with pytest.raises(VerificationError, match=re.escape(f"{registry} is a link")):
            eng.step()
    assert len(eng.provider.calls) == 1
    candidate = eng._read_candidate(eng.provider.calls[0].cwd)
    assert candidate.head == "" and f"{registry} is a link" in candidate.problem
    assert eng.origin.head("autoforge/2") is None and fake_github.effect_writes == []
    registry.unlink()
    elsewhere.rename(registry)
    out = eng.step()
    assert out.next_phase == "REVIEW", out.message
    assert len(eng.provider.calls) == 2
    assert eng.origin.head("autoforge/2") == heads[0]


def test_the_dry_run_plan_names_the_sandbox_mode(tmp_state_dir, fake_github):
    eng = make_engine(tmp_state_dir, None, github=fake_github)
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    (plan,) = [o.plan for o in eng.run(max_steps=1, dry_run=True)]
    assert any(n.startswith("outer sandbox: disabled (sandbox.mode)") for n in plan.notes)
