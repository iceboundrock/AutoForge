"""The ``autoforge epic`` commands through the CLI (ADR 0008 D9.8, D14.4, D16.4, D17; #183).

Offline and deterministic, on #182's harness (``tests/test_scheduler.py``'s
:class:`Bench`): the EPIC's graph is the fake ``gh`` behind the real
read-only client, every worker is a real subprocess running the production
``run_worker`` (``tests/scheduler_worker.py``), and the scheduler runs in
this process, started by :func:`autoforge.cli.main` exactly as an operator
starts it. The crash windows, where a scheduler or ``epic archive`` dies
with SIGKILL, are ``tests/test_epic_recovery.py``'s.
"""

from __future__ import annotations

import json
import os
import pickle
import shlex
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from autoforge import cli, epic_commands, scheduler_stop
from autoforge.claims import render_implementation_marker
from autoforge.engine import ControllerEngine
from autoforge.epic_commands import DRAIN_HELP, EXIT_OPEN_CLAIMS, STATUS_SCHEMA
from autoforge.errors import ExecutionError
from autoforge.executor_supervised import spawn_supervised
from autoforge.locking import ControllerLock, IssueRunLock, repository_lock_path
from autoforge.ownership import MAX_REASON_CHARS
from autoforge.provenance import (
    MAX_PATH_CHARS,
    MAX_REFUSAL_CHARS,
    OLDER_RUNBOOK,
    older_run_advice,
    shown_path,
)
from autoforge.run_namespace import EpicRef, RunBinding, RunKey, write_binding
from autoforge.scheduler import DEFAULT_WORKER_COMMAND, EpicScheduler
from autoforge.scheduler_state import (
    ClaimClassification,
    ClaimKind,
    EndReason,
    load_scheduler_state,
    scheduler_state_path,
)
from autoforge.scheduler_stop import SCHEDULER_CHANGED, stop_request_path
from autoforge.state import AutoForgeState, load_state, save_state, utcnow_iso
from autoforge.transitions import Phase

from .conftest import (
    GIT_IDENT,
    UNLOADABLE_STATES,
    deep_dir,
    git_out,
    needs_long_paths,
    state_tree,
    unloadable_state,
)
from .test_scheduler import (
    BOOTSTRAP,
    EPIC,
    IMPLEMENT,
    REPO_ID,
    REVIEW,
    Bench,
    R,
    _admitted_but_never_spawned,
    _crashed_scheduler_leaving_an_open_claim,
    settled,
    url,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "autoforge"


class Epic:
    """A :class:`Bench` driven through ``autoforge epic``, the scheduler in this process."""

    def __init__(self, b: Bench, monkeypatch, capsys) -> None:
        self.b = b
        self.capsys = capsys
        self.on_tick = None
        self.spawn = None
        self.clock = None
        monkeypatch.setattr(cli, "_epic_graph", lambda cfg: b.graph.client())
        monkeypatch.setattr(cli, "_epic_scheduler_options", self.options)

        class Tracked(EpicScheduler):
            def __init__(self, inputs) -> None:
                super().__init__(inputs)
                b.schedulers.append(self)  # reaped by the fixture: no worker outlives the test

        monkeypatch.setattr(cli, "EpicScheduler", Tracked)
        monkeypatch.chdir(b.repo)

    def options(self) -> dict:
        b = self.b
        found: dict = {
            "worker_command": (sys.executable, "-P", str(BOOTSTRAP), str(b.fixtures)),
            "output": b.lines.append,
            "tick_seconds": 0.02,
        }
        for key in ("on_tick", "spawn", "clock"):
            if getattr(self, key) is not None:
                found[key] = getattr(self, key)
        return found

    def cli(self, *words: str) -> tuple[int, str, str]:
        code = cli.main(["--config", str(self.b.config_path), *words])
        captured = self.capsys.readouterr()
        return code, captured.out, captured.err

    def run(self, *words: str) -> tuple[int, str, str]:
        self.b.lines.clear()
        return self.cli("epic", "run", EPIC, *words)

    def resume(self, *words: str) -> tuple[int, str, str]:
        self.b.lines.clear()
        return self.cli("epic", "resume", EPIC, *words)

    def status(self) -> tuple[int, dict]:
        code, out, _ = self.cli("epic", "status", EPIC, "--json")
        return code, json.loads(out)

    def rows(self) -> dict[int, dict]:
        _, doc = self.status()
        return {row["number"]: row for row in (*doc["children"], *doc["other_namespaces"])}

    def command(self, *words: str) -> str:
        return shlex.join(["autoforge", "--config", str(self.b.config_path), *words])

    @property
    def said(self) -> str:
        return "\n".join(self.b.lines)


@pytest.fixture
def epic(tmp_path, monkeypatch, capsys):
    made: list[Bench] = []

    def make(config: dict | None = None, *, base: Path | None = None) -> Epic:
        # ``base``: a directory to build the checkout and its files in, other than tmp_path.
        b = Bench(tmp_path if base is None else base, config)
        made.append(b)
        return Epic(b, monkeypatch, capsys)

    yield make
    for b in made:
        b.reap()


@pytest.fixture
def signals(monkeypatch):
    """Every signal this process sends; ``epic status`` and ``epic stop`` send none."""
    sent: list[tuple[int, int]] = []
    real_kill, real_killpg = os.kill, os.killpg

    def kill(pid, sig):
        if sig:
            sent.append((pid, sig))
        return real_kill(pid, sig)

    def killpg(pgid, sig):
        if sig:
            sent.append((-pgid, sig))
        return real_killpg(pgid, sig)

    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(os, "killpg", killpg)
    return sent


def world(b: Bench, n: int) -> Path:
    (b.tmp / "worlds").mkdir(exist_ok=True)
    return b.tmp / "worlds" / f"{n}.pickle"


def prs(b: Bench, n: int) -> list:
    with open(world(b, n), "rb") as f:
        return list(pickle.load(f).prs.values())


def standalone_state(path: Path, issue: int, phase: Phase) -> None:
    """A standalone REMOTE run of ``issue`` in ``phase``, as the configured state."""
    state = AutoForgeState(
        repository=R,
        epic_url=EPIC,
        current_issue_url=url(issue),
        phase=phase,
        run_id="standalone",
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    if phase is Phase.REVIEW:
        state.current_pr_url = f"https://github.com/{R}/pull/77"
    path.mkdir(parents=True, exist_ok=True)
    save_state(state, path / "state.json")


def _bind(b: Bench, n: int, epic: EpicRef | None = None, *, issue_id: int = 0) -> None:
    """A binding and nothing else: a namespace of EPIC #1, or of ``epic``."""
    write_binding(
        b.ns(n),
        RunBinding(
            run_key=RunKey(REPO_ID, n),
            issue_id=issue_id or 100_000 + n,
            repository_owner="owner",
            repository_name="repo",
            epic=epic or EpicRef(1, b.graph.issue(1, R).id),
            worktree_path=str(b.tmp / f"wt{n}"),
        ),
    )


def _bind_other_epic(b: Bench, n: int) -> None:
    _bind(b, n, EpicRef(99, 99099))


# -- the command surface -----------------------------------------------------------------


def test_the_epic_commands_and_their_flags(capsys):
    parser = cli.build_parser()
    for words in (["epic", "--help"], ["epic", "stop", "--help"]):
        with pytest.raises(SystemExit):
            parser.parse_args(words)
    out = capsys.readouterr().out
    assert "_worker" not in out
    assert "a drain cannot be escalated" in " ".join(out.split())
    for value in ("0", "5", "x"):
        with pytest.raises(SystemExit):
            parser.parse_args(["epic", "run", EPIC, "--max-parallel", value])
    assert "between 1 and 4" in capsys.readouterr().err
    args = parser.parse_args(["epic", "resume", EPIC, "--max-parallel", "4"])
    assert args.max_parallel == 4 and not args.accept_config_change
    args = parser.parse_args(["epic", "resume", EPIC, "--accept-config-change"])
    assert args.accept_config_change
    # epic resume's only (D9.4), though epic run admits a resumable issue as a resume too (D14.4)
    with pytest.raises(SystemExit):
        parser.parse_args(["epic", "run", EPIC, "--accept-config-change"])
    with pytest.raises(SystemExit):  # there is no --allow-merge
        parser.parse_args(["epic", "run", EPIC, "--allow-merge"])
    with pytest.raises(SystemExit):
        parser.parse_args(["epic", "archive", EPIC, "0"])


@pytest.mark.parametrize(
    "words",
    [
        ["run", EPIC],
        ["run", EPIC, "--dry-run"],
        ["resume", EPIC],
        ["status", EPIC],
        ["stop", EPIC],
        ["archive", EPIC, "2"],
    ],
)
def test_every_epic_command_refuses_state_dir(tmp_path, capsys, words):
    assert cli.main(["--state-dir", str(tmp_path / "sd"), "epic", *words]) == 2
    assert "refuse --state-dir" in capsys.readouterr().err
    assert not (tmp_path / "sd").exists()


OTHER = "other/repo"
OTHER_EPIC = f"https://github.com/{OTHER}/issues/1"  # this checkout's EPIC's number


def _tree(root: Path) -> dict[str, tuple[bytes, int] | None]:
    """Every entry of the scheduler's tree with its bytes and mtime: a refusal changes none."""
    base = root / "autoforge"
    found: dict[str, tuple[bytes, int] | None] = {}
    for path in sorted(base.rglob("*")):
        name = str(path.relative_to(base))
        found[name] = (path.read_bytes(), path.stat().st_mtime_ns) if path.is_file() else None
    return found


def _other_repository_with_an_epic(b: Bench) -> None:
    """EPIC #1 of ``other/repo`` with a ready child #2: one the CLI would otherwise run."""
    b.graph.repository_ids[OTHER] = 5151
    b.graph.add(1, repo=OTHER, parent=None)
    b.graph.add(2, repo=OTHER, parent=(OTHER, 1))


@pytest.mark.parametrize(
    "words",
    [
        ["run", OTHER_EPIC],
        ["run", OTHER_EPIC, "--dry-run"],
        ["resume", OTHER_EPIC],
        ["status", OTHER_EPIC, "--json"],
        ["stop", OTHER_EPIC],
        ["stop", OTHER_EPIC, "--now"],
        ["archive", OTHER_EPIC, "2"],
    ],
)
def test_every_epic_command_refuses_an_epic_of_another_repository(epic, words):
    e = epic()
    b = e.b
    _other_repository_with_an_epic(b)
    assert e.run()[0] == 0  # this checkout's scheduler.json for its own EPIC #1
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    before = _tree(b.root)
    calls: list[str] = []
    b.graph.on_call = calls.append
    code, out, err = e.cli("epic", *words)
    assert code == 2 and out == ""
    assert f"{OTHER_EPIC} is an EPIC of {OTHER}, and this checkout's 'origin' is {R}" in err
    # Nothing written here (no lock, binding, claim, scheduler.json or stop
    # request; this checkout's own EPIC #1 untouched), and nothing read from GitHub.
    assert _tree(b.root) == before and calls == []
    assert b.claims(2).current is not None and b.admitted() == []


def test_an_epic_command_needs_a_github_origin_and_compares_it_case_insensitively(epic):
    e = epic()
    b = e.b
    git_out("-C", str(b.repo), "remote", "remove", "origin")
    code, _, err = e.cli("epic", "run", EPIC, "--dry-run")
    assert code == 2 and "its 'origin' remote cannot be read" in err
    git_out("-C", str(b.repo), "remote", "add", "origin", "https://gitlab.com/owner/repo.git")
    code, _, err = e.cli("epic", "status", EPIC)
    assert code == 2 and "its 'origin' remote does not name one" in err
    assert not (b.root / "autoforge").exists()
    # GitHub's names are case-insensitive: another spelling is the same repository.
    git_out("-C", str(b.repo), "remote", "set-url", "origin", "git@github.com:Owner/Repo.git")
    assert e.run()[0] == 0
    b.graph.repository_ids["OWNER/repo"] = REPO_ID  # GitHub resolves either spelling
    code, out, _ = e.cli("epic", "stop", "https://github.com/OWNER/repo/issues/1")
    assert code == 0 and "which has ended" in out


def test_stop_and_archive_refuse_files_of_another_repository(epic):
    """The origin re-pointed after a scheduler ran: its files still name the repository."""
    e = epic()
    b = e.b
    _other_repository_with_an_epic(b)
    assert e.run()[0] == 0
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    git_out("-C", str(b.repo), "remote", "set-url", "origin", f"https://github.com/{OTHER}.git")
    scheduler_json = scheduler_state_path(b.root, 1).read_bytes()
    claims = b.ns(2).claim_file.read_bytes()
    # Compared by repository id (ADR 0008 D5.1): another id refuses.
    code, _, err = e.cli("epic", "stop", OTHER_EPIC, "--now")
    assert code == 2
    assert (
        f"scheduler.json of EPIC #1 here was written for {R} (repository id {REPO_ID}), and "
        f"{OTHER} is repository id 5151: no stop request was written"
    ) in err
    assert not stop_request_path(b.root, 1).exists()
    code, _, err = e.cli("epic", "archive", OTHER_EPIC, "2")
    assert code == 2
    assert (
        f"issue #2's namespace is bound under {R} (repository id {REPO_ID}), and {OTHER} is "
        "repository id 5151: nothing was archived"
    ) in err
    assert b.ns(2).claim_file.read_bytes() == claims and b.claims(2).current is not None
    assert scheduler_state_path(b.root, 1).read_bytes() == scheduler_json


RENAMED = "owner/renamed"
RENAMED_EPIC = f"https://github.com/{RENAMED}/issues/1"


def test_stop_and_archive_go_on_after_a_rename_and_never_rewrite_the_binding(epic):
    """The repository renamed and ``origin`` updated: the recorded names are the old ones.

    The name is display only (ADR 0008 D5.1): the repository id GitHub gives
    the new name is the recorded one, so stop and archive go on, while no
    answer still refuses with nothing written.
    """
    e = epic()
    b = e.b
    b.issue(2, (IMPLEMENT, {"do": "blocked"}))
    assert e.run()[0] == 0 and b.state(2).phase is Phase.BLOCKED
    b.graph.repository_ids[RENAMED] = REPO_ID  # GitHub's answer for the new name
    git_out("-C", str(b.repo), "remote", "set-url", "origin", f"https://github.com/{RENAMED}.git")
    scheduler_json = scheduler_state_path(b.root, 1).read_bytes()
    binding = b.ns(2).binding_file.read_bytes()
    assert load_scheduler_state(b.root, 1).repository_name == "repo"
    calls: list[str] = []
    b.graph.on_call = calls.append
    # GitHub cannot say whether it is a rename: refused, nothing written.
    b.graph.fail[f"repos/{RENAMED}"] = (1, "gh: Service Unavailable (HTTP 503)")
    code, _, err = e.cli("epic", "stop", RENAMED_EPIC)
    assert code == 2
    assert (
        f"scheduler.json of EPIC #1 here was written for {R}, not {RENAMED}, and the "
        "repository id that tells a rename from another repository cannot be read from GitHub"
    ) in err
    code, _, err = e.cli("epic", "archive", RENAMED_EPIC, "2")
    assert code == 2 and f"issue #2's namespace is bound under {R}, not {RENAMED}" in err
    assert not stop_request_path(b.root, 1).exists() and b.state(2).phase is Phase.BLOCKED
    del b.graph.fail[f"repos/{RENAMED}"]
    calls.clear()
    # The same repository id: the stop is delivered, then the issue archived.
    code, out, err = e.cli("epic", "stop", RENAMED_EPIC, "--now")
    assert code == 0, err
    assert "which has ended" in out and stop_request_path(b.root, 1).exists()
    assert calls == [f"repos/{RENAMED}"]  # the one GitHub read: the repository id
    code, out, err = e.cli("epic", "archive", RENAMED_EPIC, "2")
    assert code == 0, err
    assert "the state was moved aside" in out and not b.ns(2).state_file.exists()
    code, out, err = e.cli("epic", "archive", RENAMED_EPIC, "2")
    assert code == 0 and "nothing left to archive" in out, err
    assert calls == [f"repos/{RENAMED}"] * 3
    # The binding keeps its first admission's name, and scheduler.json is left alone.
    assert b.ns(2).binding_file.read_bytes() == binding
    assert scheduler_state_path(b.root, 1).read_bytes() == scheduler_json


def test_stop_and_archive_refuse_another_repository_that_took_the_name(epic):
    """``owner/repo`` transferred or deleted, and its name taken by another repository.

    ``origin`` and every recorded name are unchanged: only the numeric id
    GitHub now gives the name shows that the files are another
    repository's (ADR 0008 D5.1). Stop and archive refuse, and the stop
    request, the claim, the state and ``scheduler.json`` are left untouched.
    """
    e = epic()
    b = e.b
    _crashed_scheduler_leaving_an_open_claim(b)
    ns = b.ns(2)
    files = (scheduler_state_path(b.root, 1), ns.binding_file, ns.claim_file, ns.state_file)
    before = {path: path.read_bytes() for path in files}
    claim = b.claims(2).current
    b.graph.repository_ids[R] = REPO_ID + 1  # what GitHub's owner/repo is now
    calls: list[str] = []
    b.graph.on_call = calls.append
    code, _, err = e.cli("epic", "stop", EPIC, "--now")
    assert code == 2
    assert (
        f"scheduler.json of EPIC #1 here was written for {R} (repository id {REPO_ID}), and "
        f"{R} is repository id {REPO_ID + 1}: no stop request was written"
    ) in err
    code, _, err = e.cli("epic", "archive", EPIC, "2")
    assert code == 2
    assert (
        f"issue #2's namespace is bound under {R} (repository id {REPO_ID}), and {R} is "
        f"repository id {REPO_ID + 1}: nothing was archived"
    ) in err
    # GitHub cannot say which repository the name is now: refused alike.
    b.graph.fail[f"repos/{R}"] = (1, "gh: Service Unavailable (HTTP 503)")
    code, _, err = e.cli("epic", "stop", EPIC)
    assert code == 2
    assert (
        f"scheduler.json of EPIC #1 here was written for {R} and the repository id that tells "
        "another repository that took the name since cannot be read from GitHub"
    ) in err
    code, _, err = e.cli("epic", "archive", EPIC, "2")
    assert code == 2
    assert (
        f"issue #2's namespace is bound under {R} and the repository id that tells another "
        "repository that took the name since cannot be read from GitHub"
    ) in err
    assert calls == [f"repos/{R}"] * 4  # each command's one GitHub read: the repository id
    assert not stop_request_path(b.root, 1).exists()
    assert {path: path.read_bytes() for path in files} == before
    assert b.claims(2).current == claim


# -- epic status -------------------------------------------------------------------------


STATUS_KEYS = {
    "schema",
    "repository",
    "epic",
    "scheduler",
    "stop_request",
    "snapshot",
    "problems",
    "children",
    "other_namespaces",
    "rejected",
}
ROW_KEYS = {
    "number",
    "category",
    "hold_reason",
    "detail",
    "verdict",
    "blockers",
    "phase",
    "settlement",
    "classification",
    "pr_url",
    "state_dir",
    "live",
    "orphaned",
    "claim",
    "next",
}


def test_status_gives_every_child_exactly_one_category(epic, tmp_path):
    e = epic({"state_dir": str(tmp_path / "standalone")})
    b = e.b
    b.issue(2)
    b.issue(3, ({"do": "blocked"},))
    b.issue(4, ({"do": "garbage"}, {"do": "garbage"}))
    b.issue(5, (IMPLEMENT, REVIEW), 2)
    b.issue(13)
    b.graph.child(6)
    b.graph.close_issue(6)
    b.graph.add(7, repo="other/repo", parent=(R, 1))
    code, _, _ = e.run("--max-parallel", "4")
    assert code == 0 and sorted(b.admitted()) == [2, 3, 4, 13]
    done = b.state(13)
    done.phase = Phase.DONE
    save_state(done, b.ns(13).state_file)
    for n in (8, 9, 10, 11, 12, 14):
        b.graph.child(n)
    _admitted_but_never_spawned(b, 8, b.graph.issue(8, R).id)
    _admitted_but_never_spawned(b, 9, b.graph.issue(9, R).id)
    b.ns(9).state_dir.mkdir()
    b.ns(9).state_file.write_text("{ not json")
    _bind_other_epic(b, 10)
    standalone_state(tmp_path / "standalone", 14, Phase.REVIEW)
    scheduler_json = scheduler_state_path(b.root, 1).read_bytes()
    lock = IssueRunLock(b.ns(12)).acquire()
    try:
        code, doc = e.status()
        text_code, text, _ = e.cli("epic", "status", EPIC)
    finally:
        lock.release()
    assert code == 1 and text_code == 1  # #9's state cannot be read
    rows = {row["number"]: row for row in doc["children"]}
    assert {n: row["category"] for n, row in rows.items()} == {
        2: "ready-for-merge",
        3: "blocked",
        4: "resumable",
        5: "blocked-by-dependency",
        6: "closed",
        7: "unsupported",
        8: "claimed",
        9: "uncertain",
        10: "held",
        11: "ready",
        12: "running",
        13: "settled",
        14: "held",
    }
    assert doc["other_namespaces"] == []
    (problem,) = doc["problems"]
    assert problem.startswith("issue #9: uncertain(state-corrupt): ")
    assert rows[10]["hold_reason"] == "other-epic" and rows[14]["hold_reason"] == "standalone-state"
    assert all(rows[n]["hold_reason"] is None for n in rows if n not in (10, 14))
    resume = e.command("epic", "resume", EPIC)
    # BLOCKED: its reason, the exact unblock on the namespace, then epic resume.
    blocked = rows[3]
    assert "BLOCKED: " in blocked["detail"] and blocked["phase"] == "BLOCKED"
    # #243: the operator-action decisions are named too; a worker never takes them.
    for words in ("status --action X-...", "unblock --bind-evidence X-...", "--decline-action X-"):
        assert words in blocked["detail"]
    unblock = e.command("--state-dir", str(b.ns(3).state_dir), "unblock", "--reason", "<why>")
    assert blocked["next"] == [unblock, resume]
    # READY_FOR_MERGE: a human merges; after a push, epic recheck then epic resume (#447).
    assert rows[2]["pr_url"] and "'epic recheck'" in rows[2]["detail"]
    assert rows[2]["next"] == [e.command("epic", "recheck", EPIC, "2"), resume]
    assert rows[5]["blockers"] == ["#2 (open)"]
    assert rows[9]["classification"] == "uncertain(state-corrupt)"
    assert rows[9]["next"] == [e.command("epic", "archive", EPIC, "9"), resume]
    assert rows[8]["claim"]["generation"] == 1 and rows[8]["next"] == [resume]
    assert rows[13]["next"] == [e.command("epic", "archive", EPIC, "13"), resume]
    assert rows[12]["live"] and rows[12]["claim"] is None
    assert rows[4]["next"] == [resume] and rows[4]["phase"] == "ANALYZE_EXECUTE"
    # The schema is strict: every key, always present.
    assert set(doc) == STATUS_KEYS and doc["schema"] == STATUS_SCHEMA
    assert all(set(row) == ROW_KEYS for row in rows.values())
    assert set(rows[8]["claim"]) == {
        "claim_id",
        "generation",
        "kind",
        "invocation_id",
        "created_at",
        "worker",
    }
    assert doc["scheduler"]["state"] == "readable" and doc["scheduler"]["max_parallel"] == 4
    assert (
        doc["scheduler"]["invocation"]["ended"] and doc["scheduler"]["invocation"]["hint"] is None
    )
    assert doc["stop_request"]["present"] is False and doc["snapshot"]["taken"]
    assert doc["epic"] == {"number": 1, "url": EPIC, "issue_id": b.graph.issue(1, R).id}
    assert "#3 blocked: BLOCKED: " in text and "#12 running: a live process" in text
    assert "problem: issue #9: uncertain(state-corrupt): " in text
    assert "#10 held:other-epic" in text and f"next: {unblock}" in text
    # Lock-free and read-only: nothing changed.
    assert scheduler_state_path(b.root, 1).read_bytes() == scheduler_json
    assert not b.ns(11).directory.exists() and not b.ns(14).directory.exists()


def test_an_entry_of_issues_that_is_not_a_namespace_is_a_status_problem(epic):
    e = epic()
    b = e.b
    b.issue(2)
    issues = b.ns(2).directory.parent
    issues.mkdir(parents=True)
    (issues / "notes.txt").write_text("stray", encoding="utf-8")
    (issues / "7").write_text("not a directory", encoding="utf-8")
    code, doc = e.status()
    assert code == 1
    assert [entry["name"] for entry in doc["rejected"]] == ["7", "notes.txt"]
    rejected = [p for p in doc["problems"] if "is not a namespace" in p]
    assert len(rejected) == 2 and len(doc["problems"]) == 2
    assert rejected[1].startswith(
        "issues/notes.txt is not a namespace (not a decimal issue number) and is never read"
    )
    assert doc["children"][0]["category"] == "ready"  # every child is still shown
    code, out, _ = e.cli("epic", "status", EPIC)
    assert code == 1 and "problem: issues/7 is not a namespace (" in out
    assert out.count("issues/notes.txt") == 1


def _broken_run_lock(b: Bench, n: int) -> None:
    """A ``run.lock`` that is a directory: the D8.3 probe cannot tell whether an owner lives."""
    b.ns(n).directory.mkdir(parents=True)
    (b.ns(n).directory / "run.lock").mkdir()


def test_an_uncertain_namespace_child_or_orphaned_is_a_status_problem(epic):
    e = epic()
    b = e.b
    b.issue(2)
    b.graph.child(3)
    _broken_run_lock(b, 3)  # a child whose run lock cannot be probed
    b.graph.child(4)
    _bind(b, 4, issue_id=b.graph.issue(4, R).id)
    b.ns(4).state_dir.mkdir()
    b.ns(4).state_file.write_text("{ not json")  # a child whose state cannot be read
    _bind(b, 7)  # orphaned: bound under EPIC #1, which no longer lists it
    b.ns(7).state_dir.mkdir()
    b.ns(7).state_file.write_text("{ not json")
    _broken_run_lock(b, 8)  # orphaned, nothing but a run lock that cannot be probed
    code, doc = e.status()
    assert code == 1
    rows = {row["number"]: row for row in (*doc["children"], *doc["other_namespaces"])}
    assert {n: row["category"] for n, row in rows.items()} == {
        2: "ready",
        3: "uncertain",
        4: "uncertain",
        7: "uncertain",
        8: "uncertain",
    }
    assert [row["number"] for row in doc["other_namespaces"]] == [7, 8]
    assert all(rows[n]["orphaned"] for n in (7, 8))
    problems = doc["problems"]
    assert len(problems) == 4
    assert problems[0].startswith("issue #3: its run lock cannot be probed (cannot use ")
    assert problems[1].startswith("issue #4: uncertain(state-corrupt): ")
    assert problems[2].startswith("issue #7: uncertain(state-corrupt): ")
    assert problems[3].startswith("issue #8: its run lock cannot be probed (cannot use ")
    code, out, _ = e.cli("epic", "status", EPIC)
    assert code == 1 and out.count("problem: issue #") == 4
    # Repaired by hand: nothing is uncertain any more, and status exits 0.
    for n in (3, 8):
        (b.ns(n).directory / "run.lock").rmdir()
    for n in (4, 7):
        b.ns(n).state_file.unlink()
    archive, resume = e.command("epic", "archive", EPIC, "3"), e.command("epic", "resume", EPIC)
    assert rows[3]["next"] == [archive, resume]
    code, doc = e.status()
    assert code == 0 and doc["problems"] == [], doc["problems"]


def test_status_while_a_scheduler_runs_shows_the_hung_worker_and_a_spawn_failure(epic, signals):
    e = epic()
    b = e.b
    b.issue(2, ({"do": "hold", "started": b.marker("s2"), "gate": b.marker("g2")},))
    b.issue(3)

    def spawn(argv, **kwargs):
        if argv[argv.index("--issue") + 1] == "3":
            raise ExecutionError("injected: no worker for #3")
        return spawn_supervised(argv, **kwargs)

    seen: dict = {}

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not seen:
            seen["status"] = e.status()
            seen["text"] = e.cli("epic", "status", EPIC)[1]
            seen["signals"] = list(signals)
            b.open_gate("g2")

    e.spawn, e.on_tick = spawn, tick
    code, _, _ = e.run()
    assert code == 0
    status_code, doc = seen["status"]
    assert status_code == 0 and seen["signals"] == []
    rows = {row["number"]: row for row in doc["children"]}
    (child,) = b.schedulers[0].children
    running = rows[2]
    assert running["category"] == "running" and running["live"]
    worker = running["claim"]["worker"]
    assert worker["pid"] == child.pid
    # Read from /proc/<pid>/stat, so None on a host without procfs (macOS, #501).
    assert (worker["process_start_time"] is not None) is os.path.isdir("/proc/self")
    assert worker["log"].endswith("/workers/1.log")
    assert "worker diagnostics (never signalled; a PID may be reused): pid" in seen["text"]
    assert rows[3]["category"] == "held" and rows[3]["hold_reason"] == "spawn-failed"
    assert rows[3]["detail"].startswith("the worker could not be started")
    invocation = doc["scheduler"]["invocation"]
    assert not invocation["ended"] and invocation["hint"] is None  # a worker runs
    assert doc["scheduler"]["admission"] == {"status": "open", "reason": None}
    # Once the invocation has ended, the hold is gone: the next run tries again.
    rows = e.rows()
    assert rows[3]["category"] == "ready" and rows[2]["category"] == "resumable"
    assert [sig for _, sig in signals] == []


def test_a_crashed_scheduler_is_not_ended_and_epic_run_points_to_resume(epic):
    e = epic()
    b = e.b
    _crashed_scheduler_leaving_an_open_claim(b)
    code, doc = e.status()
    invocation = doc["scheduler"]["invocation"]
    resume = e.command("epic", "resume", EPIC)
    assert not invocation["ended"]
    assert invocation["hint"] == (
        "not ended: if no 'autoforge epic' process is running, it ended without finalizing "
        f"(crash or kill); run '{resume}'"
    )
    assert doc["children"][0]["category"] == "claimed"
    assert (
        "not ended: if no 'autoforge epic' process is running" in e.cli("epic", "status", EPIC)[1]
    )
    before = scheduler_state_path(b.root, 1).read_bytes()
    code, _, err = e.run()
    assert code == 2 and "'epic run' refuses: claims of this EPIC are still open: #2" in err
    assert resume in err
    assert scheduler_state_path(b.root, 1).read_bytes() == before  # nothing written
    code, _, err = e.run("--force")  # --force never bypasses the refusal
    assert code == 2 and "still open" in err
    b.issue(2, (IMPLEMENT, REVIEW))
    code, _, _ = e.resume()
    assert code == 0 and b.state(2).phase is Phase.READY_FOR_MERGE
    assert [c.classification for c in b.claims(2).history] == [
        ClaimClassification.SUPERSEDED,
        ClaimClassification.SETTLED,
    ]


# -- exit codes --------------------------------------------------------------------------


def test_an_uncertain_open_claim_is_never_admitted_and_ends_with_exit_3(epic):
    e = epic()
    b = e.b
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    b.ns(2).state_dir.mkdir()
    b.ns(2).state_file.write_text("[]")
    code, _, _ = e.resume()
    assert code == EXIT_OPEN_CLAIMS
    assert "issue #2: claim generation 1 (start)" in e.said and "left open" in e.said
    assert b.claims(2).current is not None and b.admitted() == []
    rows = e.rows()
    assert rows[2]["category"] == "uncertain" and rows[2]["state_dir"] == str(b.ns(2).state_dir)
    # epic archive is the recovery: then the issue is admitted fresh.
    code, out, _ = e.cli("epic", "archive", EPIC, "2")
    assert code == 0 and "closed as archived" in out and "state was moved aside" in out
    code, out, _ = e.cli("epic", "archive", EPIC, "2")
    assert code == 0 and "nothing left to archive" in out
    b.issue(2)
    code, _, _ = e.resume()
    assert code == 0 and b.state(2).phase is Phase.READY_FOR_MERGE
    history = b.claims(2).history
    assert [c.classification for c in history] == [
        ClaimClassification.ARCHIVED,
        ClaimClassification.SETTLED,
    ]
    assert history[1].claim.kind is ClaimKind.START


def test_global_uncertainty_and_a_held_lock_exit_non_zero(epic):
    e = epic()
    b = e.b
    b.graph.child(2)
    with ControllerLock(repository_lock_path(b.repo)):
        assert e.run()[0] == 2
        assert e.cli("epic", "archive", EPIC, "2")[0] == 2
    _admitted_but_never_spawned(b, 5, 9005, repository_id=999)  # another repository's binding
    code, _, _ = e.resume()
    assert code == 1 and "global uncertainty" in e.said and b.admitted() == []
    code, doc = e.status()
    assert code == 1 and any("issue #5" in p for p in doc["problems"])


def test_status_reports_a_scheduler_json_of_another_repository_id(epic):
    """``origin`` re-pointed at another repository with an EPIC of the same number (D14.3).

    No namespace is there to show it: only ``scheduler.json``'s repository
    id differs from the one GitHub gives, which the scheduler refuses as
    global uncertainty, and status reports as a problem. A rename keeps the
    id, and is none.
    """
    e = epic()
    b = e.b
    _other_repository_with_an_epic(b)
    assert e.run()[0] == 0  # scheduler.json of owner/repo's EPIC #1, and no namespace
    git_out("-C", str(b.repo), "remote", "set-url", "origin", f"https://github.com/{OTHER}.git")
    code, out, _ = e.cli("epic", "status", OTHER_EPIC, "--json")
    doc = json.loads(out)
    foreign = (
        f"scheduler.json of EPIC #1 here was written for {R} (repository id {REPO_ID}), and "
        f"{OTHER} is repository id 5151 (global uncertainty: no scheduler admits anything "
        "until it is resolved)"
    )
    assert code == 1 and doc["problems"] == [foreign]
    assert doc["scheduler"]["state"] == "readable" and doc["snapshot"]["taken"]
    assert [(row["number"], row["category"]) for row in doc["children"]] == [(2, "ready")]
    assert doc["other_namespaces"] == []
    code, out, _ = e.cli("epic", "status", OTHER_EPIC)
    assert code == 1 and f"problem: {foreign}" in out
    b.lines.clear()
    assert e.cli("epic", "resume", OTHER_EPIC)[0] == 1
    assert f"scheduler.json names repository id {REPO_ID}" in e.said and b.admitted() == []
    # Renamed, with the same id, and ``origin`` updated: no problem.
    b.graph.repository_ids[RENAMED] = REPO_ID
    b.graph.add(1, repo=RENAMED, parent=None, id=b.graph.issue(1, R).id)
    git_out("-C", str(b.repo), "remote", "set-url", "origin", f"https://github.com/{RENAMED}.git")
    assert load_scheduler_state(b.root, 1).repository_name == "repo"
    code, out, _ = e.cli("epic", "status", RENAMED_EPIC, "--json")
    doc = json.loads(out)
    assert code == 0 and doc["problems"] == [], doc["problems"]
    assert doc["scheduler"]["state"] == "readable"


# -- epic run --dry-run and --force -------------------------------------------------------


def test_a_dry_run_prints_the_plan_and_creates_nothing(epic):
    e = epic()
    b = e.b
    b.issue(2)
    b.issue(3)
    b.issue(4, (IMPLEMENT,), 2)
    b.issue(5)
    worktrees = git_out("-C", str(b.repo), "worktree", "list")
    code, out, _ = e.run("--dry-run")
    assert code == 0
    assert "dry run: nothing is locked, written or started" in out
    assert "#2: ready (1 open children depend on it)" in out and "#4: blocked by #2 (open)" in out
    assert "admitted now: #2 (start), #3 (start)" in out and "queued for a free slot: #5" in out
    assert not (b.root / "autoforge").exists()  # no lock, namespace or scheduler.json
    assert git_out("-C", str(b.repo), "worktree", "list") == worktrees
    assert e.run("--dry-run", "--max-parallel", "1")[1].count("admitted now: #2 (start)") == 1


def test_force_moves_only_a_corrupt_scheduler_json_aside(epic):
    e = epic()
    b = e.b
    b.issue(2)
    path = scheduler_state_path(b.root, 1)
    path.parent.mkdir(parents=True)
    path.write_text("{")
    code, out, _ = e.run("--dry-run")
    assert code == 0 and "'epic run' would admit nothing" in out and "--force" in out
    assert "--force would move it aside" in e.run("--dry-run", "--force")[1]
    code, _, _ = e.run()
    assert code == 1 and "'epic run --force' moves it aside" in e.said
    assert path.read_text() == "{"
    code, _, _ = e.run("--force")
    assert code == 0 and "the unreadable scheduler.json was moved aside to" in e.said
    (moved,) = path.parent.glob("scheduler.json.corrupt-*")
    assert moved.read_text() == "{" and b.state(2).phase is Phase.READY_FOR_MERGE
    code, _, _ = e.run("--force")
    assert code == 0 and "scheduler.json is readable; nothing was moved aside" in e.said


# -- manual changes while the scheduler runs -----------------------------------------------


def _jumping_clock():
    """Every reading 100 s past the last: each free slot takes a new snapshot at once."""
    now = [0.0]

    def clock() -> float:
        now[0] += 100.0
        return now[0]

    return clock


def test_a_blocker_closed_and_another_reopened_mid_run_and_a_child_removed(epic):
    e = epic()
    b = e.b
    b.issue(2, ({**IMPLEMENT, "started": b.marker("s2"), "gate": b.marker("g2")}, REVIEW))
    b.issue(3, (IMPLEMENT, REVIEW), 2)  # ready once #2 is closed as completed
    b.graph.add(4, repo=R, parent=None)  # a blocker outside the EPIC
    b.graph.close_issue(4)
    b.issue(5, (IMPLEMENT, REVIEW), 4)  # ready until #4 is reopened

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not b.has("g2"):
            b.graph.close_issue(2)  # merged by a human while its worker runs
            b.graph.reopen(4, repo=R)
            b.open_gate("g2")

    e.on_tick, e.clock = tick, _jumping_clock()
    code, _, _ = e.run("--max-parallel", "1")
    assert code == 0 and b.admitted() == [2, 3]
    assert b.claims(5) is None
    rows = e.rows()
    assert rows[5]["category"] == "blocked-by-dependency"
    assert rows[5]["blockers"] == ["#4 (open, reopened)"]
    assert rows[2]["category"] == "closed" and rows[3]["category"] == "ready-for-merge"
    # A child removed from the EPIC: its namespace is shown, orphaned, and left alone.
    b.graph.issue(3, R).parent = None
    _, doc = e.status()
    (orphan,) = doc["other_namespaces"]
    assert orphan["number"] == 3 and orphan["orphaned"] and orphan["verdict"] is None
    assert orphan["category"] == "ready-for-merge"
    code, _, _ = e.resume()
    assert code == 0 and b.admitted() == [] and len(b.claims(3).history) == 1


def test_the_epic_closed_mid_run_admits_nothing_more(epic):
    e = epic()
    b = e.b
    b.issue(2, ({**IMPLEMENT, "started": b.marker("s2"), "gate": b.marker("g2")}, REVIEW))
    b.issue(3)

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not b.has("g2"):
            b.graph.close_issue(1)
            b.open_gate("g2")

    e.on_tick, e.clock = tick, _jumping_clock()
    code, _, _ = e.run("--max-parallel", "1")
    assert b.admitted() == [2] and b.claims(3) is None, e.said
    assert settled(b, 2) is ClaimClassification.SETTLED
    _, doc = e.status()
    assert doc["snapshot"]["taken"] is False and "closed" in doc["snapshot"]["problem"]
    assert code == 1 and "refused (epic-not-open)" in e.said and "done (degraded)" in e.said


def test_a_child_re_parented_mid_run_is_never_admitted(epic):
    e = epic()
    b = e.b
    b.issue(2, ({**IMPLEMENT, "started": b.marker("s2"), "gate": b.marker("g2")}, REVIEW))
    b.issue(3)
    b.graph.add(9, repo=R, parent=None)  # another EPIC

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not b.has("g2"):
            b.graph.issue(3, R).parent = (R, 9)
            b.open_gate("g2")

    e.on_tick, e.clock = tick, _jumping_clock()
    code, _, _ = e.run("--max-parallel", "1")
    assert code == 0 and b.admitted() == [2] and b.claims(3) is None, e.said
    assert 3 not in e.rows()


def test_an_issue_completed_and_a_dependency_added_between_snapshot_and_claim(epic):
    e = epic()
    b = e.b
    b.issue(6)
    b.issue(8)
    b.graph.child(7)
    b.graph.close(7, "not_planned", repo=R)

    def on_call(endpoint: str) -> None:
        # The snapshot lists the children; each admission's re-read GETs its issue.
        if endpoint == f"repos/{R}/issues/6":
            b.graph.close_issue(6)
        if endpoint == f"repos/{R}/issues/8" and (R, 7) not in b.graph.issue(8, R).blockers:
            b.graph.blocked(8, 7)

    b.graph.on_call = on_call
    code, _, _ = e.run()
    b.graph.on_call = None
    assert code == 0 and b.admitted() == []
    assert b.claims(6) is None and b.claims(8) is None  # no claim was written
    assert "changed since the snapshot" in e.said
    rows = e.rows()
    assert rows[6]["category"] == "closed"
    assert rows[8]["category"] == "blocked-by-dependency"
    assert rows[8]["blockers"] == ["#7 (closed-unsatisfied: not_planned)"]


def test_a_human_push_to_an_active_pr_is_reviewed_at_the_new_head(epic):
    e = epic()
    b = e.b
    pushed: list[str] = []
    b.issue(
        2,
        (
            IMPLEMENT,
            {**REVIEW, "started": b.marker("s2"), "gate": b.marker("g2")},
            {**REVIEW, "round": 2},
        ),
        world=str(world(b, 2)),
    )

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not pushed:
            branch = load_state(b.ns(2).state_file).current_branch
            human = b.tmp / "human"
            git_out("clone", "-q", "-b", branch, str(b.origin.bare), str(human))
            git_out("-C", str(human), *GIT_IDENT, "commit", "-q", "--allow-empty", "-m", "human")
            git_out("-C", str(human), "push", "-q", "origin", branch)
            pushed.append(git_out("-C", str(human), "rev-parse", "HEAD"))
            b.open_gate("g2")

    e.on_tick = tick
    code, _, _ = e.run()
    assert code == 0 and pushed
    state = b.state(2)
    assert state.phase is Phase.READY_FOR_MERGE and state.reviewed_head_sha == pushed[0]
    assert len(prs(b, 2)) == 1 and settled(b, 2) is ClaimClassification.SETTLED
    assert len(b.claims(2).history) == 1


def test_with_the_merge_gate_open_no_worker_merges_or_writes_the_epic(epic):
    e = epic({"version": 1, "safety": {"allow_merge": True}})
    b = e.b
    b.issue(2, world=str(world(b, 2)))
    code, _, _ = e.run()
    assert code == 0 and b.state(2).phase is Phase.READY_FOR_MERGE
    with open(world(b, 2), "rb") as f:
        gh = pickle.load(f)
    assert gh.merges == [] and gh.edited_issues == []
    assert not any(call[0] in ("merge_pr", "edit_issue_body") for call in gh.calls)
    assert e.rows()[2]["category"] == "ready-for-merge"


# -- epic stop ---------------------------------------------------------------------------


def test_every_stop_outcome(epic, monkeypatch, signals):
    e = epic()
    b = e.b
    # No scheduler.json: refused, nothing created.
    code, _, err = e.cli("epic", "stop", EPIC)
    assert code == 2 and "nothing to stop" in err
    assert not (b.root / "autoforge").exists()
    assert e.run()[0] == 0  # an EPIC with no children: the invocation ends at once
    ended = load_scheduler_state(b.root, 1).invocation.invocation_id
    # Delivered to an ended invocation: survivors drain; --now cannot signal them.
    locks = [IssueRunLock(b.ns(n)).acquire() for n in (4, 5)]
    _bind_other_epic(b, 4)
    _bind(b, 5)
    try:
        code, out, _ = e.cli("epic", "stop", EPIC, "--now")
    finally:
        for lock in locks:
            lock.release()
    assert code == 0 and "which has ended" in out and "'now' cannot signal them" in out
    assert "workers still running (their run locks are held): #5;" in out  # #4: another EPIC
    # A request already there: its mode reported, nothing written.
    request = stop_request_path(b.root, 1).read_bytes()
    code, out, _ = e.cli("epic", "stop", EPIC)
    assert code == 1 and "a now stop request is already there" in out
    assert stop_request_path(b.root, 1).read_bytes() == request
    # A stale request is removed by the next scheduler, which then runs normally.
    b.issue(2)
    code, _, _ = e.run()
    assert code == 0 and "removed the stale stop-request" in e.said
    assert load_scheduler_state(b.root, 1).invocation.end_reason is EndReason.NOTHING_ADMISSIBLE
    assert b.admitted() == [2] and ended != load_scheduler_state(b.root, 1).invocation.invocation_id
    # A request that does not parse: read as a drain, reported, nothing written.
    stop_request_path(b.root, 1).write_text("garbage")
    code, out, _ = e.cli("epic", "stop", EPIC, "--now")
    assert code == 1 and "does not parse" in out and DRAIN_HELP in out
    stop_request_path(b.root, 1).unlink()
    # The scheduler changed under the write: not delivered.
    real = scheduler_stop.load_scheduler_state
    reads: list[int] = []

    def changed(root, number):
        state = real(root, number)
        reads.append(1)
        if len(reads) == 2:
            from dataclasses import replace

            return replace(state, invocation=replace(state.invocation, invocation_id="f" * 32))
        return state

    monkeypatch.setattr(scheduler_stop, "load_scheduler_state", changed)
    code, out, _ = e.cli("epic", "stop", EPIC)
    assert code == 1 and SCHEDULER_CHANGED in out
    assert signals == []


def test_a_drain_and_a_now_stop_of_a_running_scheduler(epic, signals):
    e = epic()
    b = e.b
    gated = {**IMPLEMENT, "started": b.marker("s2"), "gate": b.marker("g2")}
    b.issue(2, (gated, REVIEW), world=str(world(b, 2)))  # resumed below: its PR lives on
    b.issue(3)
    stops: list[tuple[int, str]] = []

    def drain(s: EpicScheduler) -> None:
        if b.has("s2") and not stops:
            code, out, _ = e.cli("epic", "stop", EPIC)
            stops.append((code, out))
            b.open_gate("g2")

    e.on_tick = drain
    code, _, _ = e.run("--max-parallel", "1")
    assert code == 0 and b.schedulers[-1].end_reason is EndReason.DRAINED
    assert stops[0][0] == 0 and DRAIN_HELP in stops[0][1]
    # The invocation is not ended: whether it still runs is never decided from a PID.
    assert (
        "workers holding their run locks: #2. If no 'autoforge epic' process of this EPIC is "
        "running, its invocation ended without finalizing"
    ) in stops[0][1]
    assert b.state(2).phase is Phase.REVIEW and b.admitted() == [2]  # #3 never admitted
    assert signals == []
    # --now: the scheduler behaves as on Ctrl-C (#2, resumed, is admitted first).
    hold = {"do": "hold", "started": b.marker("h2"), "gate": b.marker("never")}
    b.issue(2, (hold,), world=str(world(b, 2)))

    def now(s: EpicScheduler) -> None:
        if b.has("h2") and len(stops) == 1:
            stops.append(e.cli("epic", "stop", EPIC, "--now")[:2])

    e.on_tick = now
    code, _, _ = e.run("--max-parallel", "1")
    assert code == 130 and b.schedulers[-1].end_reason is EndReason.STOPPED, e.said
    assert stops[1][0] == 0 and "removed the stale stop-request" in e.said
    assert settled(b, 2) is ClaimClassification.INTERRUPTED and b.claims(3) is None
    assert [sig for _, sig in signals] == [signal.SIGINT]  # the scheduler's, never SIGKILL


# -- epic archive ------------------------------------------------------------------------


def test_a_blocked_issue_archived_is_admitted_fresh_and_takes_its_pr_over_only_when_handed_it(
    epic, monkeypatch
):
    """ADR 0008 D17.4, amended by #414: the fresh run 'epic archive' admits
    finds the issue's PR and launches no implementer, but the PR's marker
    names the archived run, so it binds nothing and blocks (ADR 0004 D9.4a).
    The operator runs 'unblock --take-over' on the namespace, which plans
    K11 and writes nothing; 'epic resume' writes the new run into the
    marker, binds the PR and reviews it."""
    e = epic()
    b = e.b
    b.issue(2, (IMPLEMENT, {"do": "blocked"}), world=str(world(b, 2)))
    assert e.run()[0] == 0
    first = b.state(2)
    assert first.phase is Phase.BLOCKED and first.current_pr_url
    assert e.rows()[2]["category"] == "blocked"
    code, out, _ = e.cli("epic", "archive", EPIC, "2")
    assert code == 0
    (archived,) = b.ns(2).state_dir.glob("state.json.archived-*")
    assert f"the state was moved aside to {archived}" in out
    assert "kept: the run logs" in out and "the claim history" in out
    assert "loop-bound evidence" in out and "now live only in" in out
    assert "until 'unblock --take-over'" in out
    assert load_state(archived).phase is Phase.BLOCKED
    assert e.rows()[2]["category"] == "ready"
    b.issue(2, (REVIEW,), world=str(world(b, 2)))  # no implementer runs
    assert e.run()[0] == 0
    fresh = b.state(2)
    assert fresh.phase is Phase.BLOCKED and fresh.current_pr_url == ""
    assert fresh.run_id != first.run_id
    assert f"names run {first.run_id} as its owner" in fresh.block_reason
    assert f"unblock --take-over {first.current_pr_url}" in fresh.block_reason
    (pr,) = prs(b, 2)
    issue = url(2)
    assert render_implementation_marker(issue, first.run_id) in pr.body

    # The operator hands the PR to the fresh run: 'unblock --take-over' on
    # the namespace (in this process, on the issue's GitHub) plans K11.
    with open(world(b, 2), "rb") as f:
        gh = pickle.load(f)
    written = list(gh.effect_writes)
    engine_for = cli._engine_for

    def on_the_issues_github(args, cfg=None):
        engine = engine_for(args, cfg)
        engine._github = gh
        return engine

    monkeypatch.setattr(cli, "_engine_for", on_the_issues_github)
    words = ("unblock", "--take-over", pr.url, "--reason", "the archived run is gone")
    code, out, err = e.cli("--state-dir", str(b.ns(2).state_dir), *words)
    assert code == 0, err
    assert "BLOCKED -> ANALYZE_EXECUTE" in out
    taken = b.state(2)
    assert taken.phase is Phase.ANALYZE_EXECUTE and taken.current_pr_url == ""
    assert [r["kind"] for r in taken.effect_records] == ["owner_takeover"]
    assert gh.effect_writes == written

    assert e.resume()[0] == 0
    again = b.state(2)
    assert again.phase is Phase.READY_FOR_MERGE and again.current_pr_url == first.current_pr_url
    assert again.run_id == fresh.run_id and len(prs(b, 2)) == 1
    (taken_pr,) = prs(b, 2)
    assert render_implementation_marker(issue, fresh.run_id) in taken_pr.body
    assert render_implementation_marker(issue, first.run_id) not in taken_pr.body
    assert e.cli("epic", "archive", EPIC, "2")[0] == 0
    assert "nothing left to archive" in e.cli("epic", "archive", EPIC, "2")[1]


def test_archive_moves_an_unusable_claim_file_aside(epic):
    e = epic()
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    b.ns(2).claim_file.write_text("{not json", encoding="utf-8")
    assert e.rows()[2]["category"] == "uncertain"
    code, out, _ = e.cli("epic", "archive", EPIC, "2")
    assert code == 0 and "the claim file could not be used" in out and "moved aside to" in out
    assert not b.ns(2).claim_file.exists()
    assert list(b.ns(2).claim_file.parent.glob(f"{b.ns(2).claim_file.name}.*"))
    assert e.rows()[2]["category"] == "ready"
    assert "nothing left to archive" in e.cli("epic", "archive", EPIC, "2")[1]


def test_archive_is_refused_while_the_issue_has_a_live_owner_or_another_epic(epic):
    e = epic()
    b = e.b
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    lock = IssueRunLock(b.ns(2)).acquire()
    try:
        code, _, err = e.cli("epic", "archive", EPIC, "2")
    finally:
        lock.release()
    assert code == 2 and "has a live owner" in err and b.claims(2).current is not None
    _bind_other_epic(b, 3)
    code, _, err = e.cli("epic", "archive", EPIC, "3")
    assert code == 2 and "bound under EPIC #99" in err
    code, out, _ = e.cli("epic", "archive", EPIC, "6")
    assert code == 0 and "nothing left to archive" in out and not b.ns(6).directory.exists()


# -- epic recheck (#447) ------------------------------------------------------------------


class _WorldEngines:
    """Every engine built while installed reads the issue's GitHub from its world file.

    ``epic recheck`` runs its engine in this process; the issue's GitHub is
    the FakeGitHub its workers pickled (``tests/scheduler_worker.py``), so
    the recheck reads the PR the last worker left, at the head the origin
    branch has now. ``built`` counts the engines: a refusal builds none.
    """

    def __init__(self, b: Bench, n: int, pr_state: str = "") -> None:
        self.built = 0
        self.calls: list[tuple] = []
        real = ControllerEngine.__init__
        engines = self

        def init(engine, *args, **kwargs):
            with open(world(b, n), "rb") as f:
                gh = pickle.load(f)
            for pr in gh.prs.values():  # a state GitHub reports for this read only
                pr.state = pr_state or pr.state
            gh.calls = []  # this engine's reads alone
            engines.built += 1
            engines.calls = gh.calls
            kwargs.setdefault("github", gh)
            real(engine, *args, **kwargs)

        self.init = init
        self._patch = pytest.MonkeyPatch.context()

    def __enter__(self) -> _WorldEngines:
        self._patch.__enter__().setattr(ControllerEngine, "__init__", self.init)
        return self

    def __exit__(self, *exc) -> None:
        self._patch.__exit__(*exc)


def _rebase_and_force_push(b: Bench, n: int) -> str:
    """The reported case: the PR branch rewritten (no file changed) and force-pushed."""
    state = b.state(n)
    first = state.reviewed_head_sha
    pushed = git_out(
        "-C", str(b.repo), *GIT_IDENT, "commit-tree", f"{first}^{{tree}}", "-p", f"{first}^",
        "-m", "Rebased",
    )  # fmt: skip
    b.origin.publish(b.repo, pushed, state.current_branch)
    return pushed


def test_a_push_to_an_issue_settled_at_ready_for_merge_is_rechecked_and_reviewed(epic):
    """R1-F1: a scheduler's issue whose PR moved after READY_FOR_MERGE is reviewed again.

    The scheduler holds the settled namespace (``epic resume`` admits nothing),
    so the operator runs ``epic recheck``: under L0 and the issue's run lock it
    reads the PR (its identity, then the merge base when unmoved), changes
    nothing while the PR is at the reviewed revision, and once it moved takes
    READY_FOR_MERGE -> REVIEW in the same run: no agent, no claim, nothing on
    GitHub. ``epic resume`` then admits the issue as resumable and its worker
    reviews and certifies the pushed head as round 2. Nothing is merged, the
    run and its history are kept, and one PR exists throughout.
    """
    e = epic()
    b = e.b
    b.issue(2, world=str(world(b, 2)))
    assert e.run()[0] == 0
    held = b.state(2)
    first, run_id = held.reviewed_head_sha, held.run_id
    assert held.phase is Phase.READY_FOR_MERGE and settled(b, 2) is ClaimClassification.SETTLED
    recheck = e.command("epic", "recheck", EPIC, "2")
    row = e.rows()[2]
    assert row["category"] == "ready-for-merge" and "'epic recheck'" in row["detail"]
    assert row["next"] == [recheck, e.command("epic", "resume", EPIC)]

    # At the reviewed revision: the identity read and the merge base, nothing written.
    before = b.ns(2).state_file.read_bytes()
    with _WorldEngines(b, 2) as engines:
        code, out, _ = e.cli("epic", "recheck", EPIC, "2")
    assert code == 0 and f"still at the reviewed HEAD {first[:12]}" in out
    assert "the run stays READY_FOR_MERGE and nothing was written" in out
    assert [call[0] for call in engines.calls] == ["get_pr", "get_merge_base_sha"]
    assert b.ns(2).state_file.read_bytes() == before
    # A PR merged by hand (the usual end) is said to be one, never "unmoved".
    with _WorldEngines(b, 2, pr_state="MERGED"):
        code, out, _ = e.cli("epic", "recheck", EPIC, "2")
    assert code == 0 and f"GitHub reports PR {held.current_pr_url} MERGED" in out
    assert "still at the reviewed HEAD" not in out
    assert b.ns(2).state_file.read_bytes() == before
    # An answer that establishes no revision is an error, never a hold (R1-F2).
    with _WorldEngines(b, 2, pr_state="LOCKED") as engines:
        code, out, err = e.cli("epic", "recheck", EPIC, "2")
    assert code == 1 and "reports 'LOCKED', not OPEN, CLOSED or MERGED" in err
    assert "nothing was written" in err and "stays READY_FOR_MERGE and" not in out
    assert [call[0] for call in engines.calls] == ["get_pr"]
    assert b.ns(2).state_file.read_bytes() == before

    pushed = _rebase_and_force_push(b, 2)
    # The scheduler holds a settled namespace: it reads and admits nothing for it.
    assert e.resume()[0] == 0 and b.admitted() == []
    assert b.ns(2).state_file.read_bytes() == before
    # While a scheduler (L0) or a live owner (L2) holds its lock, the recheck refuses.
    with _WorldEngines(b, 2) as engines:
        with ControllerLock(repository_lock_path(b.repo)):
            assert e.cli("epic", "recheck", EPIC, "2")[0] == 2
        lock = IssueRunLock(b.ns(2)).acquire()
        try:
            code, _, err = e.cli("epic", "recheck", EPIC, "2")
        finally:
            lock.release()
    assert code == 2 and "'epic recheck' refuses while it runs" in err
    assert engines.built == 0 and b.ns(2).state_file.read_bytes() == before

    with _WorldEngines(b, 2) as engines:
        code, out, _ = e.cli("epic", "recheck", EPIC, "2")
    assert code == 0, out
    assert "PR HEAD moved after the clean review" in out
    assert "READY_FOR_MERGE -> REVIEW (not merged)" in out
    assert f"continue with: {e.command('epic', 'resume', EPIC)}" in out
    assert [call[0] for call in engines.calls] == ["get_pr"]
    moved = b.state(2)
    assert moved.phase is Phase.REVIEW and moved.last_review_result == "stale"
    assert (moved.current_head_sha, moved.reviewed_head_sha) == (pushed, first)
    assert moved.run_id == run_id and moved.review_round == 1
    assert len(b.claims(2).history) == 1 and b.claims(2).current is None
    assert e.rows()[2]["category"] == "resumable"
    # Not held at READY_FOR_MERGE any more: refused, nothing read.
    with _WorldEngines(b, 2) as engines:
        code, _, err = e.cli("epic", "recheck", EPIC, "2")
    assert code == 2 and "resumable(in-progress)" in err and "not held at READY_FOR_MERGE" in err
    assert engines.built == 0
    # Should the classification ever pass a state that is not READY_FOR_MERGE,
    # the engine's load refuses it: no step (which could launch the review), no read.
    after = b.ns(2).state_file.read_bytes()
    with _WorldEngines(b, 2) as engines, pytest.MonkeyPatch.context() as mp:
        mp.setattr(epic_commands, "_recheck_refusal", lambda issue, classification: "")
        code, _, err = e.cli("epic", "recheck", EPIC, "2")
    assert code == 2 and "in phase REVIEW, not READY_FOR_MERGE" in err
    assert engines.built == 1 and engines.calls == []
    assert b.ns(2).state_file.read_bytes() == after

    # The next admission resumes the same run: its worker reviews the pushed head.
    b.issue(2, ({**REVIEW, "round": 2},), world=str(world(b, 2)))
    assert e.resume()[0] == 0 and b.admitted() == [2]
    again = b.state(2)
    assert again.phase is Phase.READY_FOR_MERGE and again.run_id == run_id
    assert (again.reviewed_head_sha, again.review_round) == (pushed, 2)
    assert [c.claim.generation for c in b.claims(2).history] == [1, 2]
    assert settled(b, 2) is ClaimClassification.SETTLED and len(prs(b, 2)) == 1
    with open(world(b, 2), "rb") as f:
        assert pickle.load(f).merges == []


def _pin_to_removed_mode(b: Bench, n: int) -> bytes:
    """Issue ``n``'s run as one created before #682 under ``required``; its bytes."""
    path = b.ns(n).state_file
    state = b.state(n)
    state.sandbox_pin = {**state.sandbox_pin, "mode": "required"}
    save_state(state, path)
    return path.read_bytes()


def test_a_recheck_of_a_run_pinned_to_a_removed_mode_is_refused_with_nothing_changed(epic):
    """#682 (PR #683): every worker refuses the run, so a recheck that took it to
    REVIEW would leave it where nothing can review it. Its PR moved or not, the
    recheck is refused before the PR is read, the checkpoint byte for byte as it
    was, and both the refusal and 'epic status' name 'epic archive', which
    releases the issue."""
    e = epic()
    b = e.b
    b.issue(2, world=str(world(b, 2)))
    assert e.run()[0] == 0
    assert b.state(2).phase is Phase.READY_FOR_MERGE
    before = _pin_to_removed_mode(b, 2)
    archive, resume = e.command("epic", "archive", EPIC, "2"), e.command("epic", "resume", EPIC)
    for moved in (False, True):
        if moved:
            _rebase_and_force_push(b, 2)
        with _WorldEngines(b, 2) as engines:
            code, out, err = e.cli("epic", "recheck", EPIC, "2")
        assert code == 2, out
        assert "is pinned to sandbox.mode required" in err
        assert "'epic recheck' refuses before any phase executes; nothing was written" in err
        assert f"'{archive}' releases the issue for the scheduler" in err
        assert "continue with:" not in out and "run --force" not in err
        assert engines.calls == [] and b.ns(2).state_file.read_bytes() == before
    row = e.rows()[2]
    assert row["category"] == "ready-for-merge" and row["next"] == [archive, resume]
    assert "a human merges it" in row["detail"]
    assert "a mode removed with the outer sandbox (#682)" in row["detail"]
    assert "sends one that moved back to REVIEW" not in row["detail"]
    code, out, _ = e.cli("epic", "archive", EPIC, "2")
    assert code == 0 and not b.ns(2).state_file.exists(), out


@pytest.mark.parametrize(
    ("phase", "category"),
    [(Phase.REVIEW, "resumable"), (None, "claimed"), (Phase.BLOCKED, "blocked")],
)
def test_epic_status_offers_only_the_archive_of_a_run_pinned_to_a_removed_mode(
    epic, phase, category
):
    """#682 (PR #683): a row whose usual next step continues the run names
    'epic archive' first, never an 'unblock' or a bare 'epic resume'; its
    category is still what the scheduler reads."""
    e = epic()
    b = e.b
    if phase is None:
        _crashed_scheduler_leaving_an_open_claim(b)
    else:
        b.issue(2, world=str(world(b, 2)))
        assert e.run()[0] == 0
        state = b.state(2)
        state.phase = phase
        save_state(state, b.ns(2).state_file)
    usual = e.rows()[2]
    _pin_to_removed_mode(b, 2)
    row = e.rows()[2]
    assert usual["category"] == row["category"] == category
    archive, resume = e.command("epic", "archive", EPIC, "2"), e.command("epic", "resume", EPIC)
    assert archive not in usual["next"] and row["next"] == [archive, resume]
    assert "a mode removed with the outer sandbox (#682)" in row["detail"]
    for promise in ("the next admission resumes it", "'epic resume' classifies it", "re-enters a"):
        assert promise not in row["detail"]


def test_a_recheck_whose_step_blocks_the_run_exits_1_with_its_typed_stop(epic):
    """R2-F1: the step for a moved PR is held to the run's step budget, and a
    recheck that leaves the run BLOCKED is no success.

    With ``workflow.max_total_steps: 3`` the worker settles the issue at
    READY_FOR_MERGE on its third step. An unmoved PR still holds (exit 0,
    nothing written: the budget is never consulted for a hold). After a force
    push, the recheck's step finds the budget spent and persists BLOCKED: the
    command exits 1 and prints the run's reason and its typed stop, as
    ``step`` and ``resume`` end a run they blocked, with the scheduler's
    routes ('epic resume', never a standalone 'resume' or 'run --force').
    Nothing is read past the PR, and nothing merged.
    """
    e = epic({"workflow": {"max_total_steps": 3}})
    b = e.b
    b.issue(2, world=str(world(b, 2)))
    assert e.run()[0] == 0
    held = b.state(2)
    assert held.phase is Phase.READY_FOR_MERGE and held.step_count == 3
    before = b.ns(2).state_file.read_bytes()
    with _WorldEngines(b, 2):
        code, out, _ = e.cli("epic", "recheck", EPIC, "2")
    assert code == 0 and "the run stays READY_FOR_MERGE and nothing was written" in out
    assert b.ns(2).state_file.read_bytes() == before

    _rebase_and_force_push(b, 2)
    with _WorldEngines(b, 2) as engines:
        code, out, err = e.cli("epic", "recheck", EPIC, "2")
    assert code == 1, out
    blocked = b.state(2)
    assert blocked.phase is Phase.BLOCKED and blocked.run_id == held.run_id
    assert "workflow.max_total_steps=3 is reached" in blocked.block_reason
    # #376: the reason words the recheck's own read of the OPEN PR, not a second one.
    assert " as OPEN, so nothing was merged" in blocked.block_reason
    assert "but the step left the run BLOCKED, not back in REVIEW" in out
    assert f"run {held.run_id} is BLOCKED: " in out and "max_total_steps=3" in out
    stop = next(line for line in out.splitlines() if line.startswith("stop: "))
    assert stop.startswith(
        "stop: blocked (reason step-budget, from controller: the controller entered "
        "BLOCKED from READY_FOR_MERGE); next: "
    )
    assert "'epic resume', or 'epic archive' to release the issue" in stop
    assert "run --force" not in stop
    assert "continue with:" not in out and err == ""
    assert [call[0] for call in engines.calls] == ["get_pr"]
    with open(world(b, 2), "rb") as f:
        assert pickle.load(f).merges == []


def test_a_recheck_of_an_issue_whose_pr_another_run_owns_blocks_the_run(epic):
    """#414: 'epic recheck' makes the held run's read, so it checks the owner on
    it too. The run stops with its typed stop and the takeover command, whether
    or not the PR moved; the command exits 1 and reads nothing past the PR."""
    e = epic()
    b = e.b
    b.issue(2, world=str(world(b, 2)))
    assert e.run()[0] == 0
    held = b.state(2)
    assert held.phase is Phase.READY_FOR_MERGE
    other = "af-20261031T040500Z-0a0b0c"
    with open(world(b, 2), "rb") as f:
        gh = pickle.load(f)
    (pr,) = gh.prs.values()
    pr.body = pr.body.replace(held.run_id, other)
    with open(world(b, 2), "wb") as f:
        pickle.dump(gh, f)

    with _WorldEngines(b, 2) as engines:
        code, out, _ = e.cli("epic", "recheck", EPIC, "2")
    assert code == 1, out
    blocked = b.state(2)
    assert blocked.phase is Phase.BLOCKED and blocked.run_id == held.run_id
    assert other in blocked.block_reason and "--take-over" in blocked.block_reason
    assert blocked.last_review_result == "clean"
    stop = next(line for line in out.splitlines() if line.startswith("stop: "))
    assert stop.startswith("stop: blocked (reason pr-owner, from controller")
    assert [call[0] for call in engines.calls] == ["get_pr"]
    with open(world(b, 2), "rb") as f:
        assert pickle.load(f).merges == []


def test_recheck_refuses_an_issue_it_does_not_hold_at_ready_for_merge(epic):
    """No namespace, one bound under another EPIC, and an open claim are refused
    (exit 2) before any engine is built or GitHub is read."""
    e = epic()
    b = e.b
    b.graph.child(2)
    with _WorldEngines(b, 2) as engines:
        code, _, err = e.cli("epic", "recheck", EPIC, "2")
        assert code == 2 and "issue #2 has no scheduler namespace bound under EPIC #1" in err
        _bind_other_epic(b, 3)
        code, _, err = e.cli("epic", "recheck", EPIC, "3")
        assert code == 2 and "bound under EPIC #99, not #1" in err
        _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
        code, _, err = e.cli("epic", "recheck", EPIC, "2")
        assert code == 2 and "is still open" in err and "'epic resume' classifies it" in err
    assert engines.built == 0 and not b.ns(2).state_file.exists()


# -- standalone runs and LOCAL ----------------------------------------------------------


@pytest.mark.parametrize("phase", [Phase.REVIEW, Phase.BLOCKED, Phase.FAILED])
def test_epic_run_holds_the_configured_standalone_state_in_any_phase_but_done(
    epic, tmp_path, phase
):
    e = epic({"state_dir": str(tmp_path / "standalone")})
    b = e.b
    b.issue(2)
    standalone_state(tmp_path / "standalone", 2, phase)
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [] and b.claims(2) is None
    assert "the standalone state" in e.said
    row = e.rows()[2]
    assert row["category"] == "held" and row["hold_reason"] == "standalone-state"
    assert f"phase {phase.value}" in row["detail"]


def test_a_done_standalone_state_holds_nothing_and_a_scheduler_issue_refuses_run(epic, tmp_path):
    e = epic({"state_dir": str(tmp_path / "standalone")})
    b = e.b
    b.issue(2)
    standalone_state(tmp_path / "standalone", 2, Phase.DONE)
    assert e.run()[0] == 0 and b.admitted() == [2]
    # The forward guard: a standalone run of a scheduler-owned issue is refused.
    other = tmp_path / "other"
    code, _, err = e.cli("--state-dir", str(other), "run", "--epic", EPIC, "--issue", url(2))
    assert code == 2 and "epic" in err and "scheduler" in err
    assert not (other / "state.json").exists()


@pytest.mark.parametrize("kind", [k for k in UNLOADABLE_STATES if k != "unknown-label"])
def test_an_unloadable_standalone_state_holds_nothing_is_reported_and_is_left_alone(
    epic, tmp_path, kind
):
    """ADR 0009 D4 (#385): a state at ``config.state_dir`` that does not load
    holds no issue, so the pass admits as it would with none and says why;
    ``epic status`` reports it as a problem. Neither moves, rewrites or
    creates anything there. The file would hold #2 if it loaded.

    A state refused for its protocol label, the fixture's ``unknown-label``
    ('99', a newer one) among them, is the exception and admits nothing at
    all (#265 R1-F1; the test after this one)."""
    standalone = tmp_path / "standalone"
    e = epic({"state_dir": str(standalone)})
    b = e.b
    b.issue(2)
    standalone_state(standalone, 2, Phase.REVIEW)
    state_file = standalone / "state.json"
    raw, reason = unloadable_state(kind, state_file.read_bytes())
    state_file.write_bytes(raw)
    (standalone / "logs" / "standalone").mkdir(parents=True)
    (standalone / "logs" / "standalone" / "run.log").write_text("a run log\n", encoding="utf-8")
    before = state_tree(standalone)
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [2], e.said
    assert f"the standalone state {state_file} cannot be read: " in e.said and reason in e.said
    assert "is held" not in e.said
    assert b.state(2).phase is Phase.READY_FOR_MERGE
    assert state_tree(standalone) == before
    code, doc = e.status()
    assert code == 1
    (problem,) = doc["problems"]
    assert problem.startswith(f"the standalone state {state_file} cannot be read: ")
    assert reason in problem
    assert doc["children"][0]["category"] == "ready-for-merge"
    assert state_tree(standalone) == before


def _a_standalone_state_labelled(standalone: Path, issue: int, label: object) -> Path:
    """A standalone run of ``issue`` in REVIEW, relabelled ``label`` with a phase of its own.

    A newer controller may add phases; a field of the file must never be
    read once its label is refused, so the issue it names is never held by
    it alone. Its logs stay beside it.
    """
    standalone_state(standalone, issue, Phase.REVIEW)
    state_file = standalone / "state.json"
    data = json.loads(state_file.read_text(encoding="utf-8"))
    data.update(protocol_version=label, phase="A_PHASE_OF_PROTOCOL_16")
    state_file.write_text(json.dumps(data), encoding="utf-8")
    (standalone / "logs" / "standalone").mkdir(parents=True)
    (standalone / "logs" / "standalone" / "run.log").write_text("a run log\n", encoding="utf-8")
    return state_file


@pytest.mark.parametrize("label", ["26", "99", "22", "1", "6", "23.0", 23], ids=repr)
def test_a_standalone_state_of_a_protocol_this_controller_does_not_read_admits_nothing(
    epic, tmp_path, label
):
    """#265 R1-F1: the standalone run a newer controller, an older AutoForge
    (#637) or no protocol wrote names #2, but this controller did not load it, so it cannot know
    which issue that run holds and trusts no field of it. ``epic run`` and
    ``epic resume`` admit nothing at all, neither #2 nor the ready #3, as
    global uncertainty (exit 1, ``degraded``): no namespace, binding, claim
    or worker, no PR. ``epic run --dry-run`` says it would admit nothing and
    ``epic status`` reports why (exit 1). Nothing of the standalone state
    changes. Once the state is one this controller reads, as it is when a
    controller that speaks its protocol is the one used, the guard is the
    ordinary one: #2 is held and #3 admitted."""
    import autoforge

    standalone = tmp_path / "standalone"
    e = epic({"state_dir": str(standalone)})
    b = e.b
    b.issue(2)
    b.issue(3)
    state_file = _a_standalone_state_labelled(standalone, 2, label)
    before = state_tree(standalone)
    if label in ("26", "99"):
        hint = (
            f"a controller that speaks protocol {label} reads it and holds only the issue it runs"
        )
    elif label in ("22", "1"):
        # The one advice every report of an older run uses, with its runbook.
        hint = (
            f"an older AutoForge wrote it (protocol {label}) and this controller migrates "
            f"nothing: {older_run_advice()}"
        )
        assert OLDER_RUNBOOK in hint
    else:
        hint = "no AutoForge protocol has its label"
    for go in (e.run, e.resume):
        code, _, _ = go()
        assert code == 1 and b.admitted() == [], e.said
        assert "global uncertainty, nothing is admitted: the standalone state " in e.said
        assert "the issue its run holds is unknown and no issue is admitted" in e.said
        assert hint in e.said
        assert f"imported from {os.path.abspath(autoforge.__file__)}" in e.said
        assert "is held" not in e.said and "done (degraded)" in e.said
        assert all(not s.children for s in b.schedulers)
        for n in (2, 3):
            assert b.claims(n) is None and not b.ns(n).directory.exists()
            assert not world(b, n).exists()
        assert load_scheduler_state(b.root, 1).invocation.end_reason is EndReason.DEGRADED
        assert state_tree(standalone) == before
    code, out, _ = e.cli("epic", "run", EPIC, "--dry-run")
    assert code == 0 and "'epic run' would admit nothing:" in out and hint in out
    assert "admitted now" not in out
    code, doc = e.status()
    assert code == 1
    assert any(
        p.startswith(f"the standalone state {state_file} cannot be read: ") for p in doc["problems"]
    )
    assert any(
        p.startswith("'epic run' and 'epic resume' admit nothing: ") and hint in p
        for p in doc["problems"]
    )
    assert state_tree(standalone) == before

    data = json.loads(state_file.read_text(encoding="utf-8"))
    data.update(protocol_version="25", phase="REVIEW")
    state_file.write_text(json.dumps(data), encoding="utf-8")
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [3], e.said
    assert "issue #2 is held: the standalone state" in e.said
    assert "global uncertainty" not in e.said
    assert b.claims(2) is None


def test_a_credential_in_a_refused_label_is_redacted_before_it_is_cut(epic, tmp_path):
    """#265 R1-F2, the scheduler's rendering: a label holding a credential
    that crosses the refusal's 64-character cut is redacted whole before it
    is cut, in a namespace state's report and its ``epic status`` row and in
    the standalone state's problem, so no part of the key is printed."""
    from .conftest import GOOGLE_API_KEY

    label = "14 " + "a" * 36 + " " + GOOGLE_API_KEY
    start = repr(label).index("AIza")
    assert start < 64 - len(" [... cut]") < start + len(GOOGLE_API_KEY)  # it crosses the cut
    standalone = tmp_path / "standalone"
    e = epic({"state_dir": str(standalone)})
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)
    data = json.loads(b.ns(2).state_file.read_text(encoding="utf-8"))
    data.update(protocol_version=label)
    b.ns(2).state_file.write_text(json.dumps(data), encoding="utf-8")
    _a_standalone_state_labelled(standalone, 3, label)
    code, out, err = e.run()
    assert code == 1 and b.admitted() == []
    assert "issue #2 is uncertain: unsupported protocol_version '14 " in e.said
    assert "the standalone state " in e.said and "unsupported protocol_version '14 " in e.said
    for text in (e.said, out, err):
        assert "AIza" not in text and "SyFAKE" not in text
    code, doc = e.status()
    assert code == 1 and "unsupported protocol_version '14 " in e.rows()[2]["detail"]
    assert "AIza" not in json.dumps(doc) and "SyFAKE" not in json.dumps(doc)


def _an_odd_standalone_dir(tmp_path: Path, odd: str) -> Path:
    """A configured standalone directory a report must never print as it is.

    ``control`` holds a newline that would start a forged line and the
    escapes that would colour the terminal; ``long`` is past
    :data:`~autoforge.provenance.MAX_PATH_CHARS`, in components a file
    system takes.
    """
    if odd == "control":
        return tmp_path / "stand\nautoforge epic: forged\x1b[31m\x1b]0;owned\x07"
    path = tmp_path
    while len(str(path)) <= MAX_PATH_CHARS + 100:
        path = path / ("d" * 200)
    return path


@pytest.mark.parametrize("odd", ["control", pytest.param("long", marks=needs_long_paths)])
@pytest.mark.parametrize("content", ["protocol-14", "invalid-json", "held"])
def test_every_report_names_the_standalone_state_on_one_printable_bounded_line(
    epic, tmp_path, odd, content
):
    """#265 R2-F1: the configured standalone directory is the operator's,
    and holds whatever was configured. Every report naming its state file,
    ``epic run`` and ``epic resume`` (the scheduler's lines), ``epic run
    --dry-run``, ``epic status`` and ``epic status --json``, names it
    redacted, escaped as one printable line and cut past 1024 characters
    (:func:`~autoforge.provenance.shown_path`), whether that state is of a
    protocol this controller does not read (nothing is admitted), cannot be
    read for another reason (the loader's message names the path too), or
    holds #2. No newline forges a line, no escape reaches the terminal, and
    nothing of the standalone state changes.

    #265 R3-F1: a path that long took the refusal and the controller that
    refused it out of the problem's 1,000 characters. Every one of these
    reports of a protocol-14 state now keeps the refusal, this controller's
    protocol and the import path and interpreter it runs from."""
    import autoforge

    standalone = _an_odd_standalone_dir(tmp_path, odd)
    e = epic({"state_dir": str(standalone)})
    b = e.b
    b.issue(2)
    if content == "protocol-14":
        state_file = _a_standalone_state_labelled(standalone, 2, "26")
    else:
        standalone_state(standalone, 2, Phase.REVIEW)
        state_file = standalone / "state.json"
        if content == "invalid-json":
            state_file.write_bytes(b"{not json")
    before = state_tree(standalone)
    shown = shown_path(str(state_file))
    assert shown != str(state_file)
    if odd == "control":
        assert shown == repr(str(state_file))
    else:
        assert shown.endswith(" [... cut]") and len(shown) == MAX_PATH_CHARS
    unreadable = f"the standalone state {shown} cannot be read: "
    held = f"the standalone state {shown} runs it (phase REVIEW)"
    # The refusal and the controller, right after the path the report names.
    refused = (
        f"{unreadable}unsupported protocol_version '26' (controller speaks '25'): a newer "
        "AutoForge wrote it, and this controller, autoforge "
    )
    provenance = (
        f"(protocol 25) imported from {os.path.abspath(autoforge.__file__)}, "
        f"python {sys.executable}, reads protocol 25"
    )

    def keeps_the_provenance(text: str) -> None:
        (line,) = [line for line in text.splitlines() if refused in line]
        assert provenance in line, line

    def one_line_each(text: str) -> None:
        for raw in ("\x1b", "\x07", str(standalone)):
            assert raw not in text
        for line in text.splitlines():
            assert line.isprintable() and not line.startswith("autoforge epic: forged"), line
            assert len(line) <= 2 * MAX_PATH_CHARS + 2 * MAX_REASON_CHARS, len(line)

    for go in (e.run, e.resume):
        code, out, err = go()
        said = e.said
        for text in (said, out, err):
            one_line_each(text)
        for line in b.lines:
            one_line_each(line)
        if content == "protocol-14":
            assert code == 1 and b.admitted() == [], said
            assert unreadable in said
            keeps_the_provenance(said)
            assert f"nothing is admitted: the standalone state {shown} is of a protocol" in said
        elif content == "invalid-json":
            assert code == 0 and unreadable in said, said
        else:
            assert code == 0 and b.admitted() == [], said
            assert f"issue #2 is held: {held}" in said
    code, out, err = e.cli("epic", "run", EPIC, "--dry-run")
    assert code == 0
    for text in (out, err):
        one_line_each(text)
    if content == "held":
        assert "#2" in out and "admitted now" not in out
    else:
        assert unreadable in out
    if content == "protocol-14":
        keeps_the_provenance(out)
    code, out, err = e.cli("epic", "status", EPIC)
    assert code == (0 if content == "held" else 1)
    for text in (out, err):
        one_line_each(text)
    code, doc = e.status()
    texts = [*doc["problems"], *(row["detail"] for row in doc["children"])]
    for text in texts:
        assert "\n" not in text
        one_line_each(text)
    if content == "held":
        assert held in out and held in e.rows()[2]["detail"]
    else:
        assert f"problem: {unreadable}" in out
        assert any(p.startswith(unreadable) for p in doc["problems"])
    if content == "protocol-14":
        refusal = f"'epic run' and 'epic resume' admit nothing: the standalone state {shown} is of"
        assert refusal in out and any(p.startswith(refusal) for p in doc["problems"])
        keeps_the_provenance(out)
        keeps_the_provenance("\n".join(doc["problems"]))
    assert state_tree(standalone) == before


@pytest.mark.parametrize("mode", ["SATELLITE", None, "LOCAL"])
def test_a_namespace_state_whose_mode_is_not_remote_is_held_as_uncertain(epic, mode):
    """ADR 0009 D4 (#385): the scheduler only creates REMOTE states; a
    namespace state of any other mode cannot be read, so the issue is held
    for the operator and never admitted, with no claim opened and its state
    and binding left as they were."""
    e = epic()
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)  # a REMOTE state of #2
    data = json.loads(b.ns(2).state_file.read_text(encoding="utf-8"))
    data["mode"] = mode
    b.ns(2).state_file.write_text(json.dumps(data), encoding="utf-8")
    before = (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes())
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [] and b.claims(2) is None, e.said
    assert f"issue #2 is uncertain: state file has unknown mode {mode!r}" in e.said
    row = e.rows()[2]
    assert row["category"] == "uncertain"
    assert row["classification"] == "uncertain(state-corrupt)"
    assert f"unknown mode {mode!r}" in row["detail"]
    assert (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes()) == before


def test_a_namespace_state_a_newer_controller_wrote_is_held_with_this_controller_named(epic):
    """#265 R3: a namespace state labelled with a newer protocol is held as
    uncertain like any state that does not load, and never admitted. The
    scheduler's report and ``epic status`` name the controller that refused
    it, and the row's advice is a controller that speaks that protocol, not
    ``epic archive`` or a repair by hand. Nothing of the namespace changes."""
    import autoforge

    e = epic()
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)
    data = json.loads(b.ns(2).state_file.read_text(encoding="utf-8"))
    data.update(protocol_version="26", phase="A_PHASE_OF_PROTOCOL_26")
    b.ns(2).state_file.write_text(json.dumps(data), encoding="utf-8")
    before = (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes())
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [] and b.claims(2) is None, e.said
    headline = (
        "unsupported protocol_version '26' (controller speaks '25'): a newer AutoForge wrote it"
    )
    imported = os.path.abspath(autoforge.__file__)
    named = f"; state file {shown_path(str(b.ns(2).state_file))}"
    assert f"issue #2 is uncertain: {headline}" in e.said and named in e.said
    assert f"imported from {imported}" in e.said
    row = e.rows()[2]
    assert row["category"] == "uncertain"
    assert row["classification"] == "uncertain(state-corrupt)"
    assert headline in row["detail"] and f"imported from {imported}" in row["detail"]
    assert "a controller that speaks protocol 26 reads and continues it" in row["detail"]
    assert "epic archive" not in row["detail"] and "by hand" not in row["detail"]
    assert row["next"] == []
    assert (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes()) == before


@pytest.mark.parametrize("label", ["6", "14.0", 14], ids=repr)
def test_a_namespace_state_of_a_label_no_protocol_has_offers_no_repair_or_archive(epic, label):
    """#265 R2-F2: a namespace state labelled with no protocol's label
    (``'6'``, skipped for good; ``'14.0'``; the number 14) is held as
    uncertain like a newer one and never admitted. It is not damage either:
    no controller reads it as it is, and neither an edit nor setting the
    state aside continues its run. So ``epic status``, human and JSON, says
    that, names the controller that refused it, and offers neither a
    repair by hand nor ``epic archive``, as text or as a next step, nor a
    controller of a newer protocol. Nothing of the namespace changes."""
    import autoforge

    e = epic()
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)
    data = json.loads(b.ns(2).state_file.read_text(encoding="utf-8"))
    data.update(protocol_version=label, phase="A_PHASE_OF_PROTOCOL_16")
    b.ns(2).state_file.write_text(json.dumps(data), encoding="utf-8")
    before = (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes())
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [] and b.claims(2) is None, e.said
    headline = (
        f"unsupported protocol_version {label!r} (controller speaks '25'): no AutoForge "
        "protocol has that label"
    )
    imported = f"imported from {os.path.abspath(autoforge.__file__)}"
    named = f"; state file {shown_path(str(b.ns(2).state_file))}"
    assert f"issue #2 is uncertain: {headline}" in e.said and named in e.said
    assert imported in e.said
    diagnosis = (
        "no AutoForge protocol has its label, so no controller reads it as it is and this one "
        "cannot tell which wrote it"
    )
    leave = (
        "Leave the namespace as it is: neither an edit nor setting the state aside continues "
        "the run (see 'A run a newer controller wrote' in docs/usage.md)"
    )
    unsafe = ("epic archive", "by hand", "repair", "a controller that speaks protocol")

    code, doc = e.status()
    assert code == 1
    row = e.rows()[2]
    assert row["category"] == "uncertain"
    assert row["classification"] == "uncertain(state-corrupt)"
    assert headline in row["detail"] and imported in row["detail"]
    assert diagnosis in row["detail"] and leave in row["detail"]
    assert all(advice not in row["detail"] for advice in unsafe)
    assert row["next"] == []
    (problem,) = [p for p in doc["problems"] if p.startswith("issue #2: ")]
    assert problem.startswith("issue #2: uncertain(state-corrupt): ") and headline in problem

    code, out, _ = e.cli("epic", "status", EPIC)
    assert code == 1
    (line,) = [line for line in out.splitlines() if line.startswith("  #2 ")]
    assert line.startswith(f"  #2 uncertain: uncertain(state-corrupt): {headline}")
    assert headline in line and diagnosis in line and leave in line
    assert all(advice not in line for advice in unsafe)
    assert "next:" not in out
    assert (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes()) == before


def _a_namespace_state_labelled(b, n: int, label: str, mode: str = "REMOTE") -> None:
    """A run of ``n`` in REVIEW in its namespace, relabelled ``label``.

    An older label's file carries ``issue_memory`` as protocols 20 to 22
    wrote it: the label alone decides, so the field is never read, nor is
    ``mode``, which a LOCAL run of an older AutoForge wrote as ``"LOCAL"``
    (PR #639 R1-F1).
    """
    standalone_state(b.ns(n).state_dir, n, Phase.REVIEW)
    data = json.loads(b.ns(n).state_file.read_text(encoding="utf-8"))
    data.update(protocol_version=label, mode=mode)
    if label in OLDER_LABELS:
        data["issue_memory"] = {}
    b.ns(n).state_file.write_text(json.dumps(data), encoding="utf-8")


OLDER_LABELS = ("22", "12", "1")


@pytest.mark.parametrize("mode", ["REMOTE", "LOCAL"])
@pytest.mark.parametrize("label", ["22", "1"])
def test_a_namespace_state_an_older_autoforge_wrote_offers_no_archive_and_names_the_runbook(
    epic, label, mode
):
    """#637: protocol 23 migrates nothing, so a namespace state an older
    AutoForge wrote is held as ``uncertain(state-corrupt)`` and never
    admitted. Its ``epic status`` row, human and JSON, names the version
    that wrote it, says that this controller refuses ``epic archive`` for it
    and names the runbook whose reconciliation comes before any archive, and
    it offers no next step: 'epic archive' completes no pending effect.
    Nothing of the namespace changes. A LOCAL run an older AutoForge wrote
    is that older run, never an unknown mode (PR #639 R1-F1)."""
    e = epic()
    b = e.b
    b.issue(2)
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    _a_namespace_state_labelled(b, 2, label, mode)
    before = (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes())
    code, _, _ = e.run()
    assert code == 0 and b.admitted() == [] and b.claims(2) is None, e.said
    headline = (
        f"unsupported protocol_version {label!r} (controller speaks '25'): "
        "an older AutoForge wrote it"
    )
    assert f"issue #2 is uncertain: {headline}" in e.said
    then = (
        f"; an older AutoForge wrote its state (protocol {label}), and this controller reads "
        "nothing of that run: it offers no repair and refuses 'epic archive' for the "
        f"namespace ({OLDER_RUNBOOK}), so leave the namespace as it is"
    )
    code, doc = e.status()
    assert code == 1
    row = e.rows()[2]
    assert row["category"] == "uncertain"
    assert row["classification"] == "uncertain(state-corrupt)"
    assert headline in row["detail"] and row["detail"].endswith(then)
    assert row["detail"].count(older_run_advice()) == 1  # the refusal's own, said once
    assert "unknown mode" not in row["detail"]
    assert row["next"] == []
    code, out, _ = e.cli("epic", "status", EPIC)
    assert code == 1
    (line,) = [line for line in out.splitlines() if line.startswith("  #2 ")]
    assert line.startswith(f"  #2 uncertain: uncertain(state-corrupt): {headline}")
    assert then in line and "next:" not in out
    assert (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes()) == before


@pytest.mark.parametrize("mode", ["REMOTE", "LOCAL"])
@pytest.mark.parametrize("label", ["22", "1", "26"])
def test_epic_archive_refuses_a_namespace_an_older_autoforge_wrote_and_moves_nothing(
    epic, label, mode
):
    """#637: archiving closes the claim and moves the state aside, which
    completes no pending effect of the run; this controller cannot read what
    an older AutoForge's run has in flight, so ``epic archive`` of its
    namespace raises :class:`SchedulerStateError` (exit 2): no claim is
    closed and nothing of the namespace is moved or written, and the
    refusal gives the one advice with its runbook. A newer controller's
    namespace (``'26'``) is archived as before: the claim closed, the state
    moved aside byte for byte. An older AutoForge's LOCAL run is refused
    alike, its claim left open and its state where it is: it is refused by
    its label before its mode is read, so it never reaches archive as a
    corrupt state (PR #639 R1-F1)."""
    from autoforge.epic_commands import archive_issue
    from autoforge.errors import SchedulerStateError

    e = epic()
    b = e.b
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    _a_namespace_state_labelled(b, 2, label, mode)
    raw = b.ns(2).state_file.read_bytes()
    claim = b.claims(2)
    before = state_tree(b.ns(2).directory)
    code, out, err = e.cli("epic", "archive", EPIC, "2")
    if label == "26":
        assert code == 0 and "closed as archived" in out and "state was moved aside" in out
        (archived,) = b.ns(2).state_dir.glob("state.json.archived-*")
        assert archived.read_bytes() == raw and not b.ns(2).state_file.exists()
        assert b.claims(2).current is None
        return
    assert code == 2, (out, err)
    refusal = (
        f"issue #2's state was written by an older AutoForge (protocol {label}), and this "
        "controller cannot read what that run has in flight, so it closes no claim and moves "
        f"no state of it; nothing was archived: {older_run_advice()}"
    )
    assert refusal in err and OLDER_RUNBOOK in err
    assert "closed as archived" not in out and "moved aside" not in out
    assert b.claims(2).current is not None and b.claims(2) == claim
    assert b.ns(2).state_file.read_bytes() == raw
    assert state_tree(b.ns(2).directory) == before
    assert not list(b.ns(2).state_dir.glob("state.json.*"))
    with ControllerLock(repository_lock_path(b.repo)):
        with pytest.raises(SchedulerStateError) as refused:
            archive_issue(b.root, EPIC, 2, lambda name: REPO_ID)
    assert str(refused.value) == refusal
    assert b.claims(2).current is not None
    assert state_tree(b.ns(2).directory) == before


def _no_binding(b, n: int) -> None:
    b.ns(n).binding_file.unlink()


def _a_binding_that_is_not_json(b, n: int) -> None:
    b.ns(n).binding_file.write_bytes(b"{not json")


def _the_binding_of_another_issue(b, n: int) -> None:
    b.graph.child(9)
    _bind(b, 9, issue_id=b.graph.issue(9, R).id)
    b.ns(n).binding_file.write_bytes(b.ns(9).binding_file.read_bytes())


def _a_claim_file_that_is_not_json(b, n: int) -> None:
    (b.ns(n).directory / "claim.json").write_bytes(b"{not json")


def _a_run_lock_that_cannot_be_probed(b, n: int) -> None:
    lock = b.ns(n).directory / "run.lock"
    if lock.exists():
        lock.unlink()
    lock.mkdir()


@pytest.mark.parametrize(
    ("damage", "classified"),
    [
        (_no_binding, "uncertain(unbound)"),
        (_a_binding_that_is_not_json, "uncertain(binding-unreadable)"),
        (_the_binding_of_another_issue, "uncertain(binding-mismatch)"),
        (_a_claim_file_that_is_not_json, "uncertain(state-corrupt)"),
        (_a_run_lock_that_cannot_be_probed, "uncertain(state-corrupt)"),
    ],
    ids=["unbound", "binding-unreadable", "binding-mismatch", "claim-corrupt", "run-lock"],
)
def test_an_older_state_is_never_offered_or_taken_for_archive_whatever_else_is_damaged(
    epic, damage, classified
):
    """#637: the state file is judged on its own. A namespace whose binding,
    claim or run lock is damaged is ``uncertain`` for that damage, and for
    any other state the row offers ``epic archive`` or a repair by hand.
    When an older AutoForge wrote the state, the row offers neither and no
    next step, gives the one advice with its runbook, and ``epic archive``
    itself refuses: no claim is closed and nothing of the namespace is moved
    or written, so the damage is no way around the refusal."""
    from .test_protocol_compat import _archives_only_with_its_condition

    e = epic()
    b = e.b
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    _a_namespace_state_labelled(b, 2, "22")
    damage(b, 2)
    raw = b.ns(2).state_file.read_bytes()
    before = state_tree(b.ns(2).directory)
    code, _ = e.status()
    assert code == 1
    row = e.rows()[2]
    assert row["category"] == "uncertain" and row["classification"] == classified
    assert row["next"] == [], row
    detail = row["detail"]
    assert "an older AutoForge wrote its state (protocol 22)" in detail
    assert detail.count(older_run_advice()) == 1
    assert "moves the claim" not in detail and "by hand" not in detail
    assert "hand or archive it" not in detail
    _archives_only_with_its_condition(detail)
    code, out, err = e.cli("epic", "archive", EPIC, "2")
    assert code == 2, (out, err)
    assert (
        "issue #2's state was written by an older AutoForge (protocol 22), and this controller "
        "cannot read what that run has in flight, so it closes no claim and moves no state of "
        f"it; nothing was archived: {older_run_advice()}"
    ) in err or damage is _a_run_lock_that_cannot_be_probed
    assert "closed as archived" not in out and "moved aside" not in out
    assert b.ns(2).state_file.read_bytes() == raw
    assert not list(b.ns(2).state_dir.glob("state.json.*"))
    assert state_tree(b.ns(2).directory) == before


def test_a_damaged_namespace_with_a_state_that_is_not_an_older_runs_is_still_archived(epic):
    """The refusal is for an older AutoForge's state alone: a state with no
    label to judge beside a binding that is not JSON is damage, and ``epic
    archive`` still moves it aside, as it did before #637."""
    e = epic()
    b = e.b
    b.graph.child(2)
    _admitted_but_never_spawned(b, 2, b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)
    b.ns(2).state_file.write_bytes(b"{torn")
    _a_binding_that_is_not_json(b, 2)
    code, _ = e.status()
    row = e.rows()[2]
    assert row["classification"] == "uncertain(binding-unreadable)"
    assert any("epic archive" in step for step in row["next"]), row
    code, out, err = e.cli("epic", "archive", EPIC, "2")
    assert code == 0, (out, err)
    (archived,) = b.ns(2).state_dir.glob("state.json.archived-*")
    assert archived.read_bytes() == b"{torn" and not b.ns(2).state_file.exists()


@pytest.mark.parametrize(
    "length", [900, pytest.param(1169, marks=needs_long_paths)], ids=["whole", "cut"]
)
def test_every_report_of_a_refused_namespace_state_keeps_the_controller_however_long_its_path(
    epic, tmp_path, length
):
    """#265 R3-F1: a checkout this deep puts the namespace's state file at 900
    characters (shown whole) or 1,169 (shown cut to MAX_PATH_CHARS), and the
    loader's path-first message, cut to the classification's 1,000
    characters, lost the refusal and the controller that refused it. Every
    report of a protocol-14 namespace state, ``epic run`` and ``epic
    resume`` (the scheduler's lines), ``epic run --dry-run`` and ``epic
    status``, human and JSON, now keeps the refusal, this controller's
    protocol and the import path and interpreter it runs from, and names
    the state file last. #2 is never admitted and nothing of its namespace
    changes."""
    import autoforge

    suffix = len("/repo/.git/autoforge/scheduler/issues/2/state/state.json")
    base = deep_dir(tmp_path, length - suffix)
    base.mkdir(parents=True)
    e = epic(base=base)
    b = e.b
    b.issue(2)
    assert len(str(b.ns(2).state_file)) == length
    _bind(b, 2, issue_id=b.graph.issue(2, R).id)
    standalone_state(b.ns(2).state_dir, 2, Phase.REVIEW)
    data = json.loads(b.ns(2).state_file.read_text(encoding="utf-8"))
    data.update(protocol_version="26", phase="A_PHASE_OF_PROTOCOL_26")
    b.ns(2).state_file.write_text(json.dumps(data), encoding="utf-8")
    before = (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes())
    shown = shown_path(str(b.ns(2).state_file))
    assert (shown == str(b.ns(2).state_file)) == (length <= MAX_PATH_CHARS)
    refused = (
        "unsupported protocol_version '26' (controller speaks '25'): a newer AutoForge wrote "
        "it, and this controller, autoforge "
    )
    provenance = (
        f"(protocol 25) imported from {os.path.abspath(autoforge.__file__)}, "
        f"python {sys.executable}, reads protocol 25"
    )
    named = f"; state file {shown}"
    corrupt = "uncertain(state-corrupt): "

    def keeps_the_provenance(text: str, prefix: str) -> str:
        """The one line of ``text`` reporting #2's refusal, after ``prefix``."""
        (line,) = [line for line in text.splitlines() if f"{prefix}{refused}" in line]
        assert provenance in line and named in line, line
        assert line.index(provenance) < line.index(named)
        assert len(line) <= MAX_REFUSAL_CHARS + 1200, len(line)
        return line

    for go in (e.run, e.resume):
        code, _, _ = go()
        assert code == 0 and b.admitted() == [] and b.claims(2) is None, e.said
        line = keeps_the_provenance(e.said, "autoforge epic: issue #2 is uncertain: ")
        assert line.endswith(named), line
    code, out, _ = e.cli("epic", "run", EPIC, "--dry-run")
    assert code == 0 and "admitted now" not in out
    assert keeps_the_provenance(out, f"issue #2 is {corrupt}").endswith(named)
    code, out, _ = e.cli("epic", "status", EPIC)
    assert code == 1
    row = keeps_the_provenance(out, f"  #2 uncertain: {corrupt}")
    assert "a controller that speaks protocol 26 reads and continues it" in row
    keeps_the_provenance(out, f"problem: issue #2: {corrupt}")
    code, doc = e.status()
    assert code == 1
    (child,) = [row for row in doc["children"] if row["number"] == 2]
    assert child["detail"].startswith(f"{corrupt}{refused}")
    keeps_the_provenance(child["detail"], corrupt)
    assert "a controller that speaks protocol 26 reads and continues it" in child["detail"]
    keeps_the_provenance("\n".join(doc["problems"]), f"issue #2: {corrupt}")
    assert (state_tree(b.ns(2).state_dir), b.ns(2).binding_file.read_bytes()) == before


def test_namespace_work_leaves_the_git_dirs_autoforge_state_alone(epic):
    """ADR 0009 D3 and D4 (#385): ``<git dir>/autoforge/state``, where LOCAL
    kept its runs, is no state any ``epic`` command reads. A state there that
    would hold #2 holds nothing: #2 is admitted, run, shown and archived, and
    the directory, its logs included, stays exactly as it was."""
    e = epic()
    b = e.b
    b.issue(2)
    legacy = b.root / "autoforge" / "state"
    standalone_state(legacy, 2, Phase.REVIEW)
    (legacy / "logs" / "standalone").mkdir(parents=True)
    (legacy / "logs" / "standalone" / "run.log").write_text("a run log\n", encoding="utf-8")
    before = state_tree(legacy)
    assert e.run()[0] == 0 and b.admitted() == [2], e.said
    assert str(legacy) not in e.said
    assert b.state(2).phase is Phase.READY_FOR_MERGE
    code, doc = e.status()
    assert code == 0 and doc["problems"] == [] and str(legacy) not in json.dumps(doc)
    assert e.cli("epic", "archive", EPIC, "2")[0] == 0
    assert state_tree(legacy) == before


def test_autoforge_local_during_a_pass_is_an_invalid_choice_and_the_pass_runs_on(epic):
    """ADR 0009 D5 (#387): a ``local run`` that L0 used to exclude while a
    scheduler held it is now refused by argparse, with or without
    ``--dry-run``, before it reads anything or takes a lock; the pass admits
    and finishes as it would without it."""
    e = epic()
    b = e.b
    b.issue(2, ({**IMPLEMENT, "started": b.marker("s2"), "gate": b.marker("g2")}, REVIEW))
    during: list[tuple[object, str]] = []

    def tick(s: EpicScheduler) -> None:
        if b.has("s2") and not during:
            for dry in ((), ("--dry-run",)):
                with pytest.raises(SystemExit) as exc:
                    cli.main(["--config", str(b.config_path), "local", "run", "f.md", *dry])
                during.append((exc.value.code, e.capsys.readouterr().err))
            b.open_gate("g2")

    e.on_tick = tick
    assert e.run()[0] == 0 and b.admitted() == [2], e.said
    assert [code for code, _ in during] == [2, 2]
    assert all("invalid choice: 'local'" in err for _, err in during)
    assert b.state(2).phase is Phase.READY_FOR_MERGE


def test_a_local_block_is_refused_by_every_epic_command_that_loads_the_configuration(epic):
    """ADR 0009 D5 (#387): the ``epic`` commands load the configuration
    through the same strict check, so a ``local:`` block is an unknown
    top-level key there too: exit 2, nothing written under the coordination
    root, the lock file included. ``epic stop`` loads it once it finds a
    scheduler record to compare, which the first pass leaves; ``epic
    archive`` before it takes L0 (see the next test)."""
    e = epic()
    b = e.b
    b.issue(2)
    assert e.run()[0] == 0 and b.admitted() == [2], e.said
    b.config_path.write_text(json.dumps({"local": {"max_fix_rounds": 1}}), encoding="utf-8")
    refusal = f"{b.config_path}: unknown key(s) under 'the top level': local (known: version, "
    before = state_tree(b.root)
    for words in (
        ("run", EPIC),
        ("run", EPIC, "--dry-run"),
        ("run", EPIC, "--force"),
        ("resume", EPIC),
        ("status", EPIC),
        ("status", EPIC, "--json"),
        ("stop", EPIC),
        ("stop", EPIC, "--now"),
        ("archive", EPIC, "2"),
    ):
        code, out, err = e.cli("epic", *words)
        assert code == 2 and refusal in err and out == "", words
        assert "LOCAL" not in err and "removed" not in err, words
        assert state_tree(b.root) == before, words


@pytest.mark.parametrize("first_pass", [False, True], ids=["fresh", "after-a-pass"])
def test_epic_archive_refuses_a_local_block_before_it_takes_the_repository_lock(epic, first_pass):
    """ADR 0009 D5 (#387): ``epic archive`` loads the configuration before
    it takes L0, since taking L0 truncates and rewrites the lock file's
    holder record, whose bytes are another process's PID. In this process
    and in a CLI process of its own, a ``local:`` block is refused (exit 2)
    with the whole checkout, its git directory included, as it was: on a
    fresh checkout no lock file is made, and after a pass with a bound
    namespace the lock file keeps its bytes, inode and modification time."""
    e = epic()
    b = e.b
    b.issue(2)
    if first_pass:
        assert e.run()[0] == 0 and b.admitted() == [2], e.said
    lock = b.root / "autoforge" / "controller.lock"
    assert lock.exists() is first_pass
    b.config_path.write_text(json.dumps({"local": {"max_fix_rounds": 1}}), encoding="utf-8")
    refusal = f"{b.config_path}: unknown key(s) under 'the top level': local (known: version, "
    words = ("--config", str(b.config_path), "epic", "archive", EPIC, "2")
    before = state_tree(b.repo)

    code, out, err = e.cli(*words[2:])
    assert code == 2 and refusal in err and out == "", err
    assert state_tree(b.repo) == before

    done = subprocess.run(
        [*DEFAULT_WORKER_COMMAND, *words],
        cwd=b.repo,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2 and refusal in done.stderr and done.stdout == "", done.stderr
    assert state_tree(b.repo) == before
    assert lock.exists() is first_pass


# -- structure ---------------------------------------------------------------------------


def test_the_epic_commands_signal_nothing_and_write_no_github():
    import ast

    tree = ast.parse((SRC / "epic_commands.py").read_text(encoding="utf-8"))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"kill", "killpg", "signal", "send_signal", "SIGKILL", "SIGINT"}
    imported = {(node.module or "") for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not imported & {"github", "effects", "effect_ops", "result_parser", "providers"}
    assert epic_commands.STATUS_SCHEMA == "autoforge.epic-status/1"
