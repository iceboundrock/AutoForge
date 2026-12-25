"""The engine's test seams reach what they stand for (#576; audit F1 and F2, R2).

A crash test is evidence only while the place it names is where the step
passes. Two kinds of seam can lose that place silently when code moves out of
``ControllerEngine``:

- a **crash point** (``autoforge.crash_points``), when a moved step stops
  announcing it. One scripted run here reaches every member, and each arrival
  is held to what it promises about the state on disk;
- a **module patch** of ``autoforge.engine``, which reaches only code that reads
  the name from that module. Real steps are driven here with a recording double
  in each patched name, and each double must be called from every function
  :data:`LOOKUPS` lists. A lookup that moves to another module misses its double,
  whatever other mention of the name stays behind in ``engine.py``.

:data:`PRIVATE_PATCHES` is what still replaces a private member of the engine:
it may only shrink. A new crash test uses ``conftest``'s ``at_crash_point``.
"""

from __future__ import annotations

import ast
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path

import pytest

from autoforge import engine as engine_module
from autoforge.config import default_config
from autoforge.crash_points import CrashPoint, no_crash
from autoforge.effects import EffectRecord, Stage
from autoforge.engine import ControllerEngine
from autoforge.errors import ExecutionError
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests import module_boundaries as mb
from tests.conftest import (
    PR,
    FakeGitHub,
    connect_origin,
    controller_review_comment,
    die_at,
    effect_moves,
    fixer,
    git_out,
    make_engine,
)
from tests.test_engine import SHA_A, _FailsInItsWorktree, _install
from tests.test_integration import _full_lifecycle_agent
from tests.test_pr_body_update import _updating, pr_body_update, scripted
from tests.test_replan import _park_at_hard_threshold, _replan_agent
from tests.test_validation_gates import PASSES

TESTS = Path(__file__).resolve().parent

COMPLETIONS = {
    CrashPoint.ANALYZE_COMPLETION: Phase.ANALYZE_EXECUTE,
    CrashPoint.REVIEW_COMPLETION: Phase.REVIEW,
    CrashPoint.FIX_COMPLETION: Phase.FIX,
}


def _lifecycle(state_dir, gh: FakeGitHub) -> ControllerEngine:
    """One implementation, a review with a finding, a fix, a clean review, a merge, the EPIC."""
    cfg = default_config()
    cfg.validation.commands = [list(PASSES)]
    cfg.safety.allow_merge = True
    return make_engine(state_dir, _full_lifecycle_agent(gh), github=gh, cfg=cfg, origin=True)


# -- the crash points ----------------------------------------------------------------


def test_a_run_reaches_every_crash_point_where_it_says_it_is(tmp_state_dir):
    """Each point is reached, in its phase, with exactly what it promises on disk:
    the stage before the move, the move itself, or a whole plan not yet begun."""
    gh = FakeGitHub()
    eng = _lifecycle(tmp_state_dir, gh)
    seen: Counter[CrashPoint] = Counter()

    def watching(point: CrashPoint, record: EffectRecord | None) -> None:
        seen[point] += 1
        disk = load_state(eng.paths.state_file)
        if point in COMPLETIONS:
            assert record is None and disk.phase is COMPLETIONS[point]
            assert disk.completion_context, "the plan is saved"
            assert {r["stage"] for r in disk.effect_records} == {Stage.INTENDED.value}
            return
        assert record is not None
        saved = disk.effect_records[record.position]
        if point is CrashPoint.EFFECT_SAVED:
            assert saved == record.to_dict()
        else:
            assert saved["stage"] != record.stage.value
            assert eng.state.effect_records[record.position] == saved, "memory agrees with disk"

    eng.crash_point = watching
    eng.run(max_steps=50, allow_merge=True)
    assert eng.state.phase is Phase.DONE
    assert set(seen) == set(CrashPoint)
    assert seen[CrashPoint.EFFECT_SAVED] == seen[CrashPoint.EFFECT_UNSAVED]


# What the completion each point precedes sends, as (kind, GitHub write), and the phase
# it ends in. The push goes to the origin, so GitHub's writes do not list it.
COMPLETED_BY: dict[CrashPoint, tuple[list[tuple[str, str | None]], Phase]] = {
    CrashPoint.ANALYZE_COMPLETION: (
        [("push", None), ("implementation_pr", "create_pull_request")],
        Phase.REVIEW,
    ),
    CrashPoint.REVIEW_COMPLETION: ([("review_comment", "create_pr_comment")], Phase.FIX),
    CrashPoint.FIX_COMPLETION: ([("push", None)], Phase.REVIEW),
}


@pytest.mark.parametrize("point", COMPLETIONS, ids=lambda p: p.value)
def test_a_death_at_a_completion_is_completed_by_the_next_process(tmp_state_dir, point):
    """What the point is for: the plan alone carries the step. Nothing was sent before
    the death; the next process sends each effect once, launches no agent, and leaves
    the phase completed on disk."""
    gh = FakeGitHub()
    eng = _lifecycle(tmp_state_dir, gh)
    phase = COMPLETIONS[point]
    while eng.state.phase is not phase:
        eng.step()
    branch = "autoforge/2"
    written, pushed = list(gh.effect_writes), eng.origin.head(branch)
    die_at(eng, point)
    with pytest.raises(KeyboardInterrupt):
        eng.step()
    assert gh.effect_writes == written and eng.origin.head(branch) == pushed
    # The commit the dead process's agent made (ANALYZE_EXECUTE, FIX) or reviewed.
    candidate = git_out("-C", str(eng.provider.calls[-1].cwd), "rev-parse", "HEAD")
    assert (candidate == pushed) is (point is CrashPoint.REVIEW_COMPLETION)
    eng.close()

    later = make_engine(tmp_state_dir, "never", github=gh, cfg=eng.config)
    connect_origin(later, eng.origin)
    later.load()
    moves = effect_moves(later)
    out = later.step()
    effects, successor = COMPLETED_BY[point]
    assert (out.previous_phase, out.next_phase) == (phase.value, successor.value), out.message
    assert later.provider.calls == []
    assert moves == [(kind, stage) for kind, _ in effects for stage in ("attempted", "observed")]
    assert gh.effect_writes[: len(written)] == written
    sent = [name for name, *_ in gh.effect_writes[len(written) :]]
    assert sent == [name for _, name in effects if name]

    disk = load_state(later.paths.state_file)
    assert disk.phase is successor
    assert disk.effect_records == [] and disk.completion_context == {}, "the plan is spent"
    assert eng.origin.head(branch) == gh.prs[PR].head_sha == disk.current_head_sha == candidate
    assert list(gh.prs) == [disk.current_pr_url] == [PR]
    findings = [f["id"] for f in disk.open_findings]
    if point is CrashPoint.ANALYZE_COMPLETION:
        assert disk.review_round == 0 and gh.prs[PR].head_ref == branch
        return
    assert disk.review_round == 1  # consumed by the review, not again by the fix
    assert controller_review_comment(later, 1).url == disk.last_review_comment_url
    if point is CrashPoint.REVIEW_COMPLETION:
        assert disk.reviewed_head_sha == candidate and findings == ["R1-F1"]
    else:
        assert disk.reviewed_head_sha == pushed and findings == []
        (fix,) = disk.last_fix_resolutions
        assert (fix["finding_id"], fix["commit_sha"]) == ("R1-F1", candidate)


def test_a_hook_cannot_stand_in_for_the_save_beside_it(tmp_state_dir):
    """Its answer is not used: a replaced ``_persist_effect`` could lose a stage
    and let the write go out unjournaled, which a hook has no way to ask for."""
    gh = FakeGitHub()
    eng = _lifecycle(tmp_state_dir, gh)
    stages: list[str] = []

    def swallowing(point, record):
        if point is CrashPoint.EFFECT_SAVED:
            disk = load_state(eng.paths.state_file)
            stages.append(disk.effect_records[record.position]["stage"])
        return "skip"

    eng.crash_point = swallowing
    eng.step()
    assert eng.step().next_phase == "REVIEW"
    assert stages == ["attempted", "observed"] * 2  # the push, then the PR


def test_only_a_test_passes_the_engine_a_seam(tmp_path):
    """No module of the package sets one, so the controller runs with the defaults:
    GitHub itself, no lifecycle journal, its own candidate source, no hook."""
    seams = {"git_remote", "lifecycle_journal", "candidate_source", "crash_point"}
    found = []
    for module in mb.Package():
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("ControllerEngine"):
                found += [module.at(node.lineno) for k in node.keywords if k.arg in seams | {None}]
            elif isinstance(node, ast.Attribute) and node.attr in seams:
                if isinstance(node.ctx, ast.Store) and module.name != "engine":
                    found.append(module.at(node.lineno))
    assert found == []
    eng = ControllerEngine(default_config(), state_dir=tmp_path / "state", workdir=tmp_path)
    assert eng.git_remote is None and eng.crash_point is no_crash
    assert eng.lifecycle_journal is engine_module.NO_JOURNAL
    assert eng.candidate_source == eng._artifact_source


def test_every_effect_is_driven_through_the_one_persist_that_announces_it():
    """``drive`` and ``verify`` take any callback; in the engine it is always
    ``_persist_effect``, so no effect moves past the two effect points. The
    recovery audit's K-record is the one exception: it lives in its own journal,
    not in the plan, and is passed that journal's save."""
    engine = next(m for m in mb.Package() if m.name == "engine")
    persists = Counter()
    for node in ast.walk(engine.tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) in {"drive", "verify"}:
            persists[ast.unparse(node.args[2])] += 1
    assert persists.pop("persist") == 1  # RecoveryAuditCommentOp
    assert set(persists) == {"self._persist_effect"} and persists.total() >= 8


# -- the module patches --------------------------------------------------------------

# Each name of ``autoforge.engine`` a test replaces, and the functions that must
# read it from there on the runs below (methods of ``ControllerEngine``): the
# paths those patches stand in for. A lookup that leaves the engine takes its
# patches to the module that then owns the name, and its entry here with them.
# conftest's GitRemote and GitTransport are held by tests/test_offline_guards.py.
LOOKUPS: dict[str, set[str]] = {
    "candidate_text": {"_apply_analyze", "_apply_replan"},
    "certificate_problem": {"_issue_review_certificate", "review_certificate_problem"},
    "decide_next_phase": {"_next_phase"},
    "drive": {
        "_complete_analyze",
        "_complete_fix_plan",
        "_complete_replan",
        "_complete_review",
        "_drive_progress_records",
    },
    "execute": {
        "_checkout_repository",
        "_ensure_agent_worktree_unlocked",
        "_launch_validator",
        "_worktree_identity",
    },
    "launch_backend": {"_launch_seeds", "_sandbox_entry", "_through_lifecycle"},
    "materialize": {"_validate_in_export"},
    "probe_sandbox": {"sandbox_capability"},
    "read_candidate": {"_candidate_read.<locals>.read_head"},
    "repository_lock_path": {"lock_path"},
    "reviewed_text": {"_pr_description_plan"},
    "save_state": {"save"},
    "uncommitted_paths": {"_uncommitted_note"},
    "validate_transition": {
        "_activate_replacement",
        "_complete_merge",
        "_initialize",
        "_ready_for_merge_step",
        "_step_phase",
        "_unblock_once",
    },
}


def _doubles(monkeypatch) -> dict[str, set[str]]:
    """A recording double in every name of :data:`LOOKUPS`: who called it, by name."""
    callers: dict[str, set[str]] = defaultdict(set)

    def double(name, real):
        def call(*args, **kwargs):
            caller = sys._getframe(1).f_code.co_qualname
            callers[name].add(caller.removeprefix("ControllerEngine."))
            return real(*args, **kwargs)

        return call

    for name in LOOKUPS:
        monkeypatch.setattr(engine_module, name, double(name, getattr(engine_module, name)))
    return callers


def test_a_double_of_each_patched_name_is_reached(tmp_path, monkeypatch):
    """F2's negative test: move a lookup out of ``engine.py`` and its double goes
    uncalled there, so this fails, where the patch itself would only fall silent."""
    callers = _doubles(monkeypatch)

    eng = _lifecycle(tmp_path / "run" / "state", FakeGitHub())
    with eng.locked():
        eng.run(max_steps=50, allow_merge=True)
    assert eng.state.phase is Phase.DONE

    # A K12 plan: the one text ``reviewed_text`` composes.
    gh = FakeGitHub()
    eng = _updating(tmp_path / "k12" / "state", gh, scripted(fixer(pr_body_update("R1-F1"))))
    assert eng.step().next_phase == "REVIEW" and gh.prs[PR].body

    # A replan, from the review that triggers it to the replacement it activates:
    # one of the lifecycles tests/test_pr_owner_sweep.py patches ``drive`` for.
    gh = FakeGitHub()
    eng = _park_at_hard_threshold(tmp_path / "replan" / "state", gh, _replan_agent(gh))
    assert eng.step().next_phase == "REPLAN_REEXECUTE"
    assert eng.step().next_phase == "REVIEW" and eng.state.current_pr_url != PR

    # An unblock, whose edge tests/test_unblock.py has ``validate_transition`` refuse.
    gh = FakeGitHub()
    gh.add_pr(head_sha=SHA_A)
    eng = make_engine(tmp_path / "blocked" / "state", [], github=gh)
    eng.state.phase, eng.state.block_reason = Phase.BLOCKED, "stuck"
    eng.state.current_pr_url, eng.state.current_head_sha = PR, SHA_A
    eng.save()
    assert eng.unblock("looked at it").unblocked and eng.state.phase is Phase.REVIEW

    # An enforced launch, whose agent then fails with work left uncommitted.
    cfg = default_config()
    cfg.sandbox.mode = "required"
    eng = make_engine(tmp_path / "failed" / "state", [], cfg=cfg, origin=True)
    _install(eng, _FailsInItsWorktree("exit"))
    eng.state.phase = Phase.ANALYZE_EXECUTE
    with pytest.raises(ExecutionError):
        eng.step()

    missed = {name: sites - callers[name] for name, sites in LOOKUPS.items()}
    assert not any(missed.values()), {name: sites for name, sites in missed.items() if sites}


# -- what tests still replace --------------------------------------------------------

# A private member of ``ControllerEngine`` some test sets or patches, and how
# often. An entry leaves with its last patch, and none is added: a new crash,
# spy or race takes a named point, a constructor argument or a public fake.
PRIVATE_PATCHES: dict[str, int] = {
    "_apply_review": 1,
    "_audit_awaits_takeover": 1,
    "_checkout_anchor": 1,
    "_collect_read_context": 1,
    "_command_sandbox": 2,
    "_existing_follow_ups": 1,
    "_export_dir": 1,
    "_export_verified": 1,
    "_gate_producer": 3,
    "_github": 7,
    "_import_after_launch": 1,
    "_keep_reply": 1,
    "_launch_seeded": 1,
    "_log_delivered_settlement": 1,
    "_log_rebind": 1,
    "_log_recovery_decision": 3,
    "_operator_targets_at_entry": 1,
    "_producer_bound_text": 1,
    "_published_progress_comment_url": 1,
    "_reconcile_analyze_entry": 1,
    "_record_invocation": 1,
    "_record_operator_outcomes": 1,
    "_reject_replan": 2,
    "_remote_entry": 3,
    "_replan_entry": 2,
    "_review_comments": 1,
    "_runner": 11,
    "_save_replan_txn": 2,
    "_save_update_epic_context": 1,
    "_shared_git_lock": 2,
    "_sleep": 1,
    "_verify_and_apply": 1,
    "_worktree_state": 3,
    "_write_read_context": 1,
}


def _engine_private_names() -> set[str]:
    engine = next(m for m in mb.Package() if m.name == "engine")
    cls = next(
        n for n in engine.tree.body if isinstance(n, ast.ClassDef) and n.name == "ControllerEngine"
    )
    names = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            if ast.unparse(node.value) == "self":
                names.add(node.attr)
    return {name for name in names if name.startswith("_") and not name.startswith("__")}


def _patches(tree: ast.AST) -> Iterator[tuple[str, str]]:
    """Each attribute ``tree`` sets or patches by name, as (target, attribute).

    A dotted string target (``"autoforge.engine.X.y"``) is its module and first name.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            yield ast.unparse(node.value), node.attr
        elif isinstance(node, ast.Call) and node.args:
            called = (
                node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
            )
            if called not in {"setattr", "object", "patch"}:
                continue
            target, *rest = node.args
            prefix = "autoforge.engine."
            if isinstance(target, ast.Constant) and str(target.value).startswith(prefix):
                yield "autoforge.engine", str(target.value).removeprefix(prefix).split(".")[0]
            elif rest and isinstance(rest[0], ast.Constant) and isinstance(rest[0].value, str):
                yield ast.unparse(target), rest[0].value


def _test_modules() -> list[tuple[Path, ast.Module]]:
    return [
        (path, ast.parse(path.read_text(encoding="utf-8"))) for path in sorted(TESTS.glob("*.py"))
    ]


def _engine_aliases(tree: ast.Module) -> set[str]:
    """The names a test module binds to ``autoforge.engine``."""
    names = {"autoforge.engine"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.asname for a in node.names if a.name == "autoforge.engine" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "autoforge":
            names |= {a.asname or a.name for a in node.names if a.name == "engine"}
    return names


def test_no_new_test_replaces_a_private_member_of_the_engine():
    """Whatever the receiver is called: a private name of the engine set on anything
    counts, so an alias (``b``, ``eng2``) hides nothing."""
    private = _engine_private_names()
    found = Counter(
        name for _, tree in _test_modules() for _, name in _patches(tree) if name in private
    )
    grown = {n: c for n, c in found.items() if c > PRIVATE_PATCHES.get(n, 0)}
    assert not grown, (
        f"{grown} patches of a private engine member, over {PRIVATE_PATCHES}. A patched method "
        "says nothing once its caller moves (audit F1): use conftest's at_crash_point, a "
        "constructor argument of ControllerEngine or a public fake."
    )
    assert dict(found) == PRIVATE_PATCHES, "fewer patches: lower PRIVATE_PATCHES in this change"


def test_every_patched_engine_name_is_listed():
    """A patch of a name nobody listed has no proof that it is reached."""
    guarded = {g.name for g in mb.GUARDS if g.patched == "engine"}
    patched: set[str] = set()
    for _, tree in _test_modules():
        aliases = _engine_aliases(tree)  # once a module: it walks the whole tree
        patched |= {name for target, name in _patches(tree) if target in aliases}
    assert patched == set(LOOKUPS) | guarded
