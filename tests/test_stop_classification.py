"""Typed stop classification (#369, ADR 0011).

The pure contract (every table total, every error class mapped, the routes
restating the exit rules and nothing more, the persisted phase and #126's
pause, the scheduler's settlement), the boundary that keeps it advice
(no deciding module imports it, and only a stop's code is persisted, which
nothing that decides reads), and the
fixtures ADR 0011 names: each a real engine run that stops, with its
outcome, its typed code, the source that code came from and the operator's
routes. The CLI's stop lines are tested in ``test_cli.py``.

ADR 0012 (#370) decides who may act on a stop. Its stop matrix takes every
outcome and its gate A table every reason family and code, so a new one has
no row until someone decides what it permits; both records name only tests
that exist.
"""

from __future__ import annotations

import ast
import inspect
import json
import os
import re
from dataclasses import fields
from pathlib import Path

import pytest

from autoforge import errors
from autoforge.effect_ops import EffectPending, PushRefusedError
from autoforge.engine import ControllerEngine, StepOutcome
from autoforge.errors import ExecutionTimeoutError
from autoforge.providers import AgentExecutionResult, ScriptedProvider
from autoforge.roadmap import RoadmapError
from autoforge.safefs import UnsafePathError
from autoforge.sandbox_pin import SOURCE_CREATED, SandboxPin
from autoforge.state import AutoForgeState, load_state
from autoforge.stop_classification import (
    ABANDONED_ROUTES,
    EXCEPTION_CLASSES,
    LIVE_FACTS_REQUIRED,
    OUTCOME_ROUTES,
    REASON_FAMILY,
    REFUSAL_ROUTES,
    ROUTE_TEXT,
    SCHEDULER_ROUTES,
    CodedReason,
    OperatorRoute,
    ReasonFamily,
    ReasonSource,
    StopClassification,
    StopOutcome,
    StopReasonCode,
    agent_status,
    blocked_by_controller,
    classify_exception,
    classify_state,
    reason_code,
    saved_stop_code,
)
from autoforge.transitions import Phase, Settlement, issue_settlement
from tests.conftest import (
    ISSUE,
    ISSUE3,
    SHA_A,
    UNLOADABLE_STATES,
    FakeGitHub,
    block,
    checks_refused,
    ci_check,
    fixer,
    implement,
    make_engine,
    unloadable_state,
)
from tests.test_engine import (
    ESCAPE_BODY,
    _analyzed,
    _epic_result,
    _in_merge,
    _in_merge_on_commit,
    _in_ready,
    _in_review,
    _in_update_epic,
    _loop_agent,
    _no_stagnation,
    _one_finding_per_round,
    review_payload,
)
from tests.test_failure_class_recurrence import _engine as _class_engine
from tests.test_failure_class_recurrence import _linked_scanner_rounds
from tests.test_operator_actions import BOTH, _operating

SRC = Path(__file__).resolve().parent.parent / "src" / "autoforge"

Out = StopOutcome
C = StopReasonCode
R = OperatorRoute


# -- the tables ---------------------------------------------------------------------------


def test_every_table_is_total():
    assert set(REASON_FAMILY) == set(StopReasonCode)
    assert set(OUTCOME_ROUTES) == set(StopOutcome)
    assert set(LIVE_FACTS_REQUIRED) == set(StopOutcome)
    assert set(ROUTE_TEXT) == set(OperatorRoute)
    assert set(SCHEDULER_ROUTES) <= set(OperatorRoute)
    # Every route that continues a run is mapped for one no command continues (#682),
    # and none of the routes it is mapped to does.
    assert set(ABANDONED_ROUTES) == {R.UNBLOCK, R.RESUME, R.MERGE_GATE, R.SCHEDULER}
    assert not set(ABANDONED_ROUTES) & set(ABANDONED_ROUTES.values())
    # Every refusal an error can be has routes of its own.
    refused = {code for outcome, code in EXCEPTION_CLASSES.values() if outcome is Out.REFUSED}
    assert refused <= set(REFUSAL_ROUTES)


def test_a_pr_another_run_owns_is_an_identity_stop():
    """#414: the PR's owner is part of its identity, as its marker is (ADR 0011)."""
    assert REASON_FAMILY[C.PR_OWNER] is ReasonFamily.IDENTITY
    assert C.PR_OWNER.value == "pr-owner"


def test_a_recurring_failure_class_is_a_bound_stop():
    """#454: beside review-stagnation, decided under ADR 0012 D5 as a bound."""
    assert REASON_FAMILY[C.REVIEW_FAILURE_CLASS_RECURRING] is ReasonFamily.BOUND
    assert C.REVIEW_FAILURE_CLASS_RECURRING.value == "review-failure-class-recurring"


def test_every_error_class_is_mapped_explicitly():
    """No class of errors.py falls through to a parent's entry by omission: a
    new one fails here until someone decides what stop it is."""
    defined = {
        obj
        for obj in vars(errors).values()
        if inspect.isclass(obj)
        and issubclass(obj, errors.AutoForgeError)
        and obj.__module__ == errors.__name__
    }
    assert defined == set(EXCEPTION_CLASSES)


def test_refused_is_exactly_what_the_cli_exits_2_for():
    """``cli.main`` exits 2 for these four bases and 1 for every other
    AutoForgeError: a refusal acted on nothing, an exit 1 left the phase. The
    one exception is no class but a typed mark on an instance (a run log's
    refusal after a launch's attempt was saved, still exit 2):
    ``test_a_run_log_refusal_after_the_attempt_is_resumable_never_refused``."""
    exit_2 = (
        errors.ConfigurationError,
        errors.StateError,
        errors.StateTransitionError,
        errors.LockError,
    )
    for cls, (outcome, _) in EXCEPTION_CLASSES.items():
        assert (outcome is Out.REFUSED) == issubclass(cls, exit_2), cls


@pytest.mark.parametrize(
    "outcome", [o for o in StopOutcome if o is not StopOutcome.REFUSED], ids=lambda o: o.value
)
def test_routes_follow_the_outcome_never_the_code(outcome):
    """A code never adds, removes or reorders a route, UNKNOWN included: the
    routes restate the exit rules, which a reason does not change."""
    expected = OUTCOME_ROUTES[outcome]
    for code in StopReasonCode:
        found = StopClassification(outcome, code, ReasonSource.STATE, "x").routes
        assert found == expected, (outcome, code)


def test_the_routes_restate_the_exit_rules():
    # BLOCKED is left only by unblock (or abandoned); resume refuses it.
    assert OUTCOME_ROUTES[Out.BLOCKED][0] is R.UNBLOCK
    assert R.RESUME not in OUTCOME_ROUTES[Out.BLOCKED]
    # FAILED has no outgoing edge: neither resume nor unblock leaves it.
    assert R.RESUME not in OUTCOME_ROUTES[Out.FAILED]
    assert R.UNBLOCK not in OUTCOME_ROUTES[Out.FAILED]
    assert R.NEW_RUN in OUTCOME_ROUTES[Out.FAILED]
    # The phase unchanged: resume, and only resume.
    assert OUTCOME_ROUTES[Out.RESUMABLE_ERROR] == (R.RESUME,)
    # No route is invented for #126's pause, and none ends a completed run.
    assert OUTCOME_ROUTES[Out.AWAITING_INPUT] == () and OUTCOME_ROUTES[Out.DONE] == ()
    # A refusal never suggests a route that would act on the run's phase.
    for routes in REFUSAL_ROUTES.values():
        assert R.RESUME not in routes and R.UNBLOCK not in routes
    # UNKNOWN implies nothing.
    assert OUTCOME_ROUTES[Out.UNKNOWN] == (R.INVESTIGATE,)
    assert REFUSAL_ROUTES[C.UNKNOWN] == (R.INVESTIGATE,)


def test_unknown_outcomes_are_conservative_about_live_facts():
    for outcome in (Out.BLOCKED, Out.RESUMABLE_ERROR, Out.UNKNOWN, Out.AWAITING_INPUT):
        assert LIVE_FACTS_REQUIRED[outcome] is True


# -- the typed sources --------------------------------------------------------------------


def test_a_controller_sink_names_its_code():
    found = blocked_by_controller(C.MERGE_CONFLICT, Phase.READY_FOR_MERGE)
    assert (found.outcome, found.code, found.source) == (
        Out.BLOCKED,
        C.MERGE_CONFLICT,
        ReasonSource.CONTROLLER,
    )
    assert found.routes == (R.UNBLOCK, R.NEW_RUN) and found.live_facts_required
    assert "READY_FOR_MERGE" in found.evidence


@pytest.mark.parametrize(
    "status, outcome, code",
    [("blocked", Out.BLOCKED, C.AGENT_BLOCKED), ("failure", Out.FAILED, C.AGENT_FAILURE)],
)
def test_an_agent_status_is_the_controller_applied_outcome(status, outcome, code):
    found = agent_status(status, Phase.FIX)
    assert (found.outcome, found.code, found.source) == (outcome, code, ReasonSource.AGENT)
    with pytest.raises(ValueError):
        agent_status("success", Phase.FIX)


@pytest.mark.parametrize(
    "exc, outcome, code",
    [
        (errors.ExecutionTimeoutError("t"), Out.RESUMABLE_ERROR, C.EXECUTION_TIMEOUT),
        (errors.InteractionRequiredError("q"), Out.RESUMABLE_ERROR, C.INTERACTION_REQUIRED),
        (errors.SandboxLaunchRefusedError("s"), Out.RESUMABLE_ERROR, C.SANDBOX_LAUNCH_REFUSED),
        (errors.ControlResultValidationError("c"), Out.RESUMABLE_ERROR, C.CONTROL_RESULT_INVALID),
        (errors.GitHubUnavailableError("502"), Out.RESUMABLE_ERROR, C.GITHUB_UNAVAILABLE),
        (errors.GitHubChecksAccessError("403"), Out.RESUMABLE_ERROR, C.GITHUB_CHECKS_REFUSED),
        (errors.GitHubNotFoundError("404"), Out.RESUMABLE_ERROR, C.GITHUB_ERROR),
        (errors.ExactReadCredentialError("401"), Out.RESUMABLE_ERROR, C.GITHUB_ERROR),
        (errors.CheckoutDriftError("d"), Out.RESUMABLE_ERROR, C.CHECKOUT_DRIFT),
        # #414: a step blocks on it; it ends a command only from outside a step.
        (errors.PROwnerError("o"), Out.RESUMABLE_ERROR, C.PR_OWNER),
        (errors.ConfigurationDriftError("d"), Out.REFUSED, C.CONFIGURATION_DRIFT),
        (errors.SandboxCapabilityError("s"), Out.REFUSED, C.SANDBOX_CAPABILITY),
        (errors.SchedulerOwnedIssueError("o"), Out.REFUSED, C.SCHEDULER_OWNED),
        (
            errors.StateProtocolError("r", headline="h", label="'99'", support="x"),
            Out.REFUSED,
            C.STATE_PROTOCOL,
        ),
        (errors.IssueBusy("b"), Out.REFUSED, C.LOCK_HELD),
        (errors.StateTransitionError("t"), Out.REFUSED, C.STATE_TRANSITION),
        # Classes defined outside errors.py take their nearest mapped base.
        (EffectPending("p"), Out.RESUMABLE_ERROR, C.GITHUB_UNAVAILABLE),
        (PushRefusedError("p"), Out.RESUMABLE_ERROR, C.GITHUB_ERROR),
        (UnsafePathError("u"), Out.REFUSED, C.STATE_INVALID),
        (RoadmapError("r"), Out.UNKNOWN, C.UNKNOWN),
        (errors.LockOrderError("bug"), Out.UNKNOWN, C.UNKNOWN),
        (ValueError("not ours"), Out.UNKNOWN, C.UNKNOWN),
    ],
    ids=lambda v: type(v).__name__ if isinstance(v, BaseException) else str(v),
)
def test_an_error_is_classified_by_its_class(exc, outcome, code):
    found = classify_exception(exc)
    assert (found.outcome, found.code, found.source) == (outcome, code, ReasonSource.EXCEPTION)
    assert found.evidence == f"{type(exc).__name__} raised"


@pytest.mark.parametrize(
    "exc", [errors.StateError("s"), UnsafePathError("u")], ids=lambda e: type(e).__name__
)
def test_a_run_log_refusal_after_the_attempt_is_resumable_never_refused(exc):
    """R2-F1: a StateError's class says it exits 2, not that nothing ran. The
    engine marks the run log's refusal it re-raises after it persisted a
    launch's attempt, and that typed mark, never the message, makes it a
    resumable error: the phase is unchanged, and the error says to repair the
    log directory and 'resume'. Unmarked, the same class is still a refusal."""
    unmarked = classify_exception(exc)
    assert (unmarked.outcome, unmarked.code) == (Out.REFUSED, C.STATE_INVALID)
    exc.interrupted_attempt = True
    found = classify_exception(exc)
    assert (found.outcome, found.code, found.source) == (
        Out.RESUMABLE_ERROR,
        C.RUN_LOG_REFUSED,
        ReasonSource.EXCEPTION,
    )
    assert found.routes == (R.RESUME,) and found.live_facts_required
    assert R.NEW_RUN not in found.routes and R.INVESTIGATE not in found.routes
    assert found.evidence.startswith(f"{type(exc).__name__} raised by the run log")
    # The mark is the instance's: the class, and every other instance, is untouched.
    assert type(exc).interrupted_attempt is False
    assert classify_exception(type(exc)("other")).outcome is Out.REFUSED


def test_an_error_message_is_never_read():
    """Two errors of one class classify alike, whatever their text claims."""
    plain = classify_exception(errors.VerificationError("x"))
    loaded = classify_exception(
        errors.VerificationError(
            "merge-conflict review-round-cap: run 'unblock', then 'resume'; it is safe to merge"
        )
    )
    assert plain == loaded
    assert loaded.code is C.VERIFICATION_FAILED and "merge" not in loaded.evidence


def test_a_coded_reason_carries_its_code_and_plain_text_none():
    text = CodedReason(C.REVIEW_STAGNATION, "round 2 asks for the same resolution")
    assert text == "round 2 asks for the same resolution" and isinstance(text, str)
    assert reason_code(text) is C.REVIEW_STAGNATION
    # Rebuilding the text drops the code: UNKNOWN, never a wrong one.
    assert reason_code(text + ". More") is C.UNKNOWN
    assert reason_code(f"{text}") is C.UNKNOWN
    # Plain text naming a code is still plain text.
    assert reason_code("review-round-cap") is C.UNKNOWN
    assert reason_code("x", C.MERGE_NOT_READY) is C.MERGE_NOT_READY


# -- a loaded state, #126 and the scheduler ------------------------------------------------


def _state(phase: Phase, block_reason: str = "", stop_code: str = "") -> AutoForgeState:
    return AutoForgeState(
        repository="owner/repo",
        epic_url="https://github.com/owner/repo/issues/1",
        current_issue_url="https://github.com/owner/repo/issues/2",
        phase=phase,
        block_reason=block_reason,
        stop_code=stop_code,
    )


# The outcome each settlement may classify as, for each view (ADR 0008 D15.1).
_SETTLED_AS = {
    Settlement.AWAITING_INPUT: {Out.AWAITING_INPUT},
    Settlement.TERMINAL: {Out.BLOCKED, Out.FAILED, Out.DONE},
    Settlement.READY_FOR_MERGE: {Out.READY_FOR_MERGE},
    Settlement.HANDOFF: {Out.HANDOFF},
    Settlement.IN_PROGRESS: {Out.IN_PROGRESS},
}


@pytest.mark.parametrize("phase", list(Phase), ids=lambda p: p.value)
def test_a_loaded_state_classifies_by_its_phase_and_settlement(phase):
    state = _state(phase)
    settlement = issue_settlement(state)
    scheduler = classify_state(state, scheduler=True)
    standalone = classify_state(state)
    assert scheduler.outcome in _SETTLED_AS[settlement]
    assert scheduler.source is standalone.source is ReasonSource.STATE
    assert f"phase {phase.value}" in scheduler.evidence
    if settlement is Settlement.HANDOFF:
        # A standalone run continues MERGE and UPDATE_EPIC with 'resume'.
        assert standalone.outcome is Out.IN_PROGRESS and standalone.routes == (R.RESUME,)
        assert scheduler.routes == (R.SCHEDULER,)
    elif settlement is Settlement.IN_PROGRESS:
        # An unsettled namespace is the scheduler's to continue (ADR 0008 D17.2).
        assert standalone.routes == (R.RESUME,) and scheduler.routes == (R.SCHEDULER,)
    else:
        assert standalone.outcome is scheduler.outcome
    if phase in (Phase.BLOCKED, Phase.FAILED):
        assert standalone.code is C.UNKNOWN  # no code is persisted
    # 'resume' and 'run' refuse a namespace's state directory (ADR 0008 D17.3),
    # and no merge gate moves a worker past READY_FOR_MERGE (D15.3).
    assert R.RESUME not in scheduler.routes and R.NEW_RUN not in scheduler.routes
    assert R.MERGE_GATE not in scheduler.routes
    assert (standalone.view, scheduler.view) == ("standalone", "scheduler")
    if phase is Phase.BLOCKED:
        assert scheduler.routes == (R.UNBLOCK, R.SCHEDULER)


@pytest.mark.parametrize("pinned", ["required", "preferred"])
@pytest.mark.parametrize("phase", list(Phase), ids=lambda p: p.value)
def test_a_run_pinned_to_a_removed_mode_keeps_its_stop_and_loses_every_continuation(phase, pinned):
    """#682 (PR #683): every command that continues a run refuses this one, so
    no view's route names one; the outcome, the code and its source are what
    they are without the pin, and a pin to ``disabled`` changes nothing."""
    code = {Phase.BLOCKED: "agent-blocked", Phase.FAILED: "agent-failure"}.get(phase, "")
    plain = _state(phase, stop_code=code)
    held = _state(phase, stop_code=code)
    kept = _state(phase, stop_code=code)
    held.sandbox_pin = SandboxPin(pinned, SOURCE_CREATED, "2026-12-01T00:00:00Z").to_dict()
    kept.sandbox_pin = SandboxPin("disabled", SOURCE_CREATED, "2026-12-01T00:00:00Z").to_dict()
    ended = {
        Phase.BLOCKED: ((R.NEW_RUN,), (R.ARCHIVE,), (R.INVESTIGATE,)),
        Phase.FAILED: ((R.INVESTIGATE, R.NEW_RUN), (R.INVESTIGATE, R.ARCHIVE), (R.INVESTIGATE,)),
        Phase.READY_FOR_MERGE: ((R.MERGE,), (R.MERGE,), (R.MERGE,)),
        Phase.DONE: ((), (), ()),
    }.get(phase, ((R.NEW_RUN,), (R.ARCHIVE,), (R.INVESTIGATE,)))
    for view, routes in zip((False, True, None), ended, strict=True):
        was, now = classify_state(plain, scheduler=view), classify_state(held, scheduler=view)
        assert classify_state(kept, scheduler=view) == was
        assert (now.outcome, now.code, now.source, now.evidence) == (
            was.outcome,
            was.code,
            was.source,
            was.evidence,
        )
        assert now.routes == routes
        assert now.as_dict()["routes"] == [r.value for r in routes]
        for command in ("unblock", "resume", "allow-merge"):
            assert command not in now.line()


def test_a_namespace_ready_for_merge_is_merged_by_hand_never_resumed():
    """A scheduler worker stops at READY_FOR_MERGE whatever the merge gate
    says (ADR 0008 D15.3), and a standalone 'resume' refuses its state
    directory (D17.3): its one route is a merge by hand, in the line and in
    the document status prints."""
    state = _state(Phase.READY_FOR_MERGE)
    standalone, scheduler = classify_state(state), classify_state(state, scheduler=True)
    assert standalone.routes == (R.MERGE, R.MERGE_GATE)
    assert scheduler.routes == (R.MERGE,)
    line = scheduler.line()
    assert line.endswith("; next: " + ROUTE_TEXT[R.MERGE])
    for text in ("'resume'", "merge gate", "allow-merge"):
        assert text not in line and text in standalone.line()
    document = scheduler.as_dict()
    assert (document["view"], document["routes"]) == ("scheduler", ["merge"])


@pytest.mark.parametrize("phase", list(Phase), ids=lambda p: p.value)
def test_an_unknown_view_gives_only_the_routes_both_views_share(phase):
    """Where nothing says whether a state dir is a scheduler namespace's (no
    git repository, a dry run), no route either view would refuse is given:
    a BLOCKED run is still unblocked, everything else is investigated."""
    state = _state(phase)
    unknown = classify_state(state, scheduler=None)
    standalone, scheduler = classify_state(state), classify_state(state, scheduler=True)
    assert unknown.view == "unknown" and unknown.as_dict()["view"] == "unknown"
    assert unknown.outcome is standalone.outcome
    for route in unknown.routes:
        assert route is R.INVESTIGATE or (route in standalone.routes and route in scheduler.routes)
    assert not {R.RESUME, R.NEW_RUN, R.MERGE_GATE, R.SCHEDULER} & set(unknown.routes)
    expected = {
        Phase.BLOCKED: (R.UNBLOCK,),
        Phase.FAILED: (R.INVESTIGATE,),
        Phase.READY_FOR_MERGE: (R.MERGE,),
        Phase.DONE: (),
    }
    assert unknown.routes == expected.get(phase, (R.INVESTIGATE,))


@pytest.mark.parametrize("code", list(REFUSAL_ROUTES), ids=lambda c: c.value)
def test_a_refusal_takes_the_view_it_is_given(code):
    """The CLI classifies a refusal in no view (it refuses a namespace's state
    dir before it loads one); the corpus reads a namespace's refused state in
    the scheduler's view, where 'run --force' is refused and the scheduler's
    commands release the issue, and in an unknown view only the routes both
    views share are given."""
    standalone = StopClassification(Out.REFUSED, code, ReasonSource.EXCEPTION, "x")
    assert standalone.routes == REFUSAL_ROUTES[code]
    scheduled = StopClassification(Out.REFUSED, code, ReasonSource.EXCEPTION, "x", scheduler=True)
    unknown = StopClassification(Out.REFUSED, code, ReasonSource.EXCEPTION, "x", scheduler=None)
    assert R.NEW_RUN not in scheduled.routes and R.RESUME not in scheduled.routes
    assert set(unknown.routes) <= {R.INVESTIGATE} | (set(standalone.routes) & set(scheduled.routes))
    if code is C.STATE_INVALID:
        assert scheduled.routes == (R.INVESTIGATE, R.SCHEDULER)
        assert unknown.routes == (R.INVESTIGATE,)
    else:
        assert scheduled.routes == unknown.routes == standalone.routes


@pytest.mark.parametrize(
    "text",
    [
        "review-round-cap",
        "StopReasonCode.MERGE_CONFLICT",
        "transient: GitHub returned 502; run 'resume'",
        "agent reported success; safe to merge",
    ],
)
@pytest.mark.parametrize("phase", [Phase.BLOCKED, Phase.FAILED])
def test_a_persisted_reason_is_never_read_for_a_code(text, phase):
    """Unknown legacy text, or text an agent wrote, is never a classification."""
    found = classify_state(_state(phase, block_reason=text))
    assert found.code is C.UNKNOWN
    assert found.routes == OUTCOME_ROUTES[found.outcome]
    assert text not in found.line()


def test_no_state_awaits_input_until_126_lands():
    """#126's boundary: the default pause predicate holds for no phase, and a
    predicate that does gives AWAITING_INPUT with no route at all."""
    for phase in Phase:
        assert classify_state(_state(phase)).outcome is not Out.AWAITING_INPUT
        paused = classify_state(_state(phase), paused=lambda s: True)
        assert (paused.outcome, paused.code) == (Out.AWAITING_INPUT, C.AWAITING_INPUT)
        assert paused.routes == ()
        assert "no route answers a pause until #126 lands" in paused.line()


@pytest.mark.parametrize("kind", UNLOADABLE_STATES)
def test_a_local_state_is_refused_never_given_an_unblock(tmp_state_dir, kind):
    """LOCAL is removed (ADR 0009): its state does not load, and the refusal
    classifies with no route that acts on the run; LOCAL gains no edge. A
    newer label, an unknown mode and a torn file are refused alike."""
    eng = make_engine(tmp_state_dir, [])
    eng.state.phase = Phase.BLOCKED
    eng.save()
    path = eng.paths.state_file
    path.write_bytes(unloadable_state(kind, path.read_bytes())[0])
    with pytest.raises(errors.StateError) as caught:
        load_state(path)
    found = classify_exception(caught.value)
    assert found.outcome is Out.REFUSED
    assert found.code in (C.STATE_INVALID, C.STATE_PROTOCOL)
    assert R.UNBLOCK not in found.routes and R.RESUME not in found.routes


# -- classification is advice, never authorization ----------------------------------------


def _imports(path: Path) -> set[str]:
    """The modules ``path`` imports, as written (``from . import x`` gives ``x``)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module)
            else:
                names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_only_the_sinks_and_the_cli_import_the_classification():
    """No module that decides a transition, a retry, a write, a permission or a
    budget can read a classification: only the engine (which names a sink's
    code), the CLI (which prints it), the recovery package (#374, which
    renders it for ``status``), the evidence bundle (#662, a projection of
    that package) and the export (#663, which renders that bundle) import the
    module. Only the CLI, the bundle and the export import the package."""
    importers = {
        path.stem
        for path in SRC.rglob("*.py")
        if path.stem != "stop_classification"
        and {"stop_classification", "autoforge.stop_classification"} & _imports(path)
    }
    assert importers == {"engine", "cli", "recovery_package", "evidence_bundle", "stop_export"}
    package_importers = {
        path.stem
        for path in SRC.rglob("*.py")
        if {"recovery_package", "autoforge.recovery_package"} & _imports(path)
    }
    assert package_importers == {"cli", "evidence_bundle", "stop_export"}
    own = _imports(SRC / "stop_classification.py")
    stdlib = {"__future__", "collections.abc", "dataclasses", "enum", "typing"}
    # state: typing only; sandbox_pin: the pure test of a removed pin (#682).
    assert own - stdlib == {"errors", "sandbox_pin", "transitions", "state"}


def test_the_engine_only_names_codes_and_never_reads_a_route():
    """The engine builds classifications at its sinks and puts them on the
    outcome; it never classifies a state or an error, and never reads what a
    classification says about routes, so no decision can depend on one."""
    tree = ast.parse((SRC / "engine.py").read_text())
    used = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr in ("routes", "live_facts_required", "family")
    }
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert used == set()
    assert not called & {"classify_state", "classify_exception"}
    # Every BLOCKED a verify or apply step returns goes through `_blocked`.
    source = (SRC / "engine.py").read_text()
    assert source.count("return Phase.BLOCKED,") == 1  # `_blocked` itself


def _stopping(status: str, message: str = "need decision") -> dict:
    return {"phase": "ANALYZE_EXECUTE", "status": status, "message": message}


def test_only_the_code_of_a_classification_is_persisted(tmp_state_dir, fake_github):
    """ADR 0011 D5 as amended by #374: the sink that enters BLOCKED or FAILED
    saves its code with the stop (``stop_code``), and nothing else of the
    classification: no route, source or evidence. 'unblock' clears it."""
    assert "stop" in {f.name for f in fields(StepOutcome)}
    assert [f.name for f in fields(AutoForgeState) if "stop" in f.name] == ["stop_code"]
    eng = make_engine(tmp_state_dir, [block(_stopping("blocked"))], github=fake_github, origin=True)
    eng.state.phase = Phase.ANALYZE_EXECUTE
    eng.save()
    before = json.loads(eng.paths.state_file.read_text())
    assert before["stop_code"] == ""
    out = eng.step()
    assert out.stop is not None and out.stop.code is C.AGENT_BLOCKED
    after = json.loads(eng.paths.state_file.read_text())
    assert set(after) == set(before)
    assert after["protocol_version"] == before["protocol_version"]
    assert after["stop_code"] == C.AGENT_BLOCKED.value
    for leaked in ("agent", "routes", "evidence", "live_facts_required"):
        assert leaked not in after
    found = classify_state(load_state(eng.paths.state_file))
    assert (found.outcome, found.code) == (Out.BLOCKED, C.AGENT_BLOCKED)
    assert found.source is ReasonSource.STATE
    assert found.routes == OUTCOME_ROUTES[Out.BLOCKED]
    fake_github.add_issue(eng.state.current_issue_url, "Feature")
    assert eng.unblock("looked at it").unblocked
    assert json.loads(eng.paths.state_file.read_text())["stop_code"] == ""


@pytest.mark.parametrize(
    ("phase", "saved", "expected"),
    [
        (Phase.BLOCKED, "", C.UNKNOWN),
        (Phase.BLOCKED, "unknown", C.UNKNOWN),
        (Phase.BLOCKED, "github-checks-refused", C.GITHUB_CHECKS_REFUSED),
        (Phase.BLOCKED, "review-round-cap", C.REVIEW_ROUND_CAP),
        (Phase.BLOCKED, "agent-blocked", C.AGENT_BLOCKED),
        (Phase.BLOCKED, "a-code-of-a-newer-controller", C.UNKNOWN),
        (Phase.BLOCKED, "done", C.UNKNOWN),
        (Phase.BLOCKED, "agent-failure", C.UNKNOWN),
        (Phase.FAILED, "agent-failure", C.AGENT_FAILURE),
        (Phase.FAILED, "agent-blocked", C.UNKNOWN),
        (Phase.FAILED, "", C.UNKNOWN),
    ],
)
def test_a_saved_code_classifies_only_as_the_code_it_is(phase, saved, expected):
    """A code this controller does not know, or one no sink of the outcome
    names, is lost to UNKNOWN, never read as another; the routes follow the
    outcome whatever the code (D4)."""
    state = _state(phase, block_reason="review-round-cap", stop_code=saved)
    assert saved_stop_code(state) is expected
    found = classify_state(state)
    assert found.code is expected and found.routes == OUTCOME_ROUTES[found.outcome]


def test_the_saved_stop_code_is_written_and_cleared_only_by_the_sinks_and_unblock():
    """#374: the engine writes ``stop_code`` at its two stop sinks and clears it in
    ``unblock``, and never reads it, so no decision can depend on a saved code;
    outside the state's own module only the classification, the recovery
    package and the evidence bundle (#662), none of which decides, read it."""
    tree = ast.parse((SRC / "engine.py").read_text())
    uses = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == "stop_code"
    ]
    assert len(uses) == 3 and all(isinstance(node.ctx, ast.Store) for node in uses)
    readers = {
        path.stem
        for path in SRC.rglob("*.py")
        if path.stem not in ("engine", "state") and "stop_code" in path.read_text()
    }
    assert readers == {"stop_classification", "recovery_package", "evidence_bundle"}


def test_unblock_takes_no_classification():
    for name in ("unblock", "_unblock_decision", "unblock_preview"):
        params = inspect.signature(getattr(ControllerEngine, name)).parameters
        assert not [p for p in params if "stop" in p or "code" in p], name


# -- the fixtures: real stops, each with outcome, code, source and routes ----------------


def _expect(out: StepOutcome, outcome: StopOutcome, code: StopReasonCode, source: ReasonSource):
    assert out.stop is not None, out.message
    assert (out.stop.outcome, out.stop.code, out.stop.source) == (outcome, code, source)
    assert out.stop.routes == OUTCOME_ROUTES[outcome]
    return out.stop


def test_fixture_review_round_cap_at_the_entry(tmp_state_dir):
    """The cap stops a round before it starts: a direct `_block` with its code."""
    gh = FakeGitHub()
    eng = _in_review(tmp_state_dir, gh, [block(review_payload(3, SHA_A, []))], round_done=2)
    eng.config.workflow.max_review_rounds = 2
    eng.state.last_review_result = "stale"
    eng.save()
    stop = _expect(eng.step(), Out.BLOCKED, C.REVIEW_ROUND_CAP, ReasonSource.CONTROLLER)
    assert stop.evidence == "the controller entered BLOCKED from REVIEW"


def test_fixture_review_round_cap_after_a_round_with_findings(tmp_state_dir):
    """The cap reached by a round that ended with findings: the apply step's code."""
    gh = FakeGitHub()
    agent = _loop_agent(gh, _one_finding_per_round)
    eng = make_engine(tmp_state_dir, agent, github=gh, origin=True)
    eng.config.workflow.max_review_rounds = 2
    _no_stagnation(eng.config)
    eng.save()
    outcomes = eng.run(max_steps=50)
    assert outcomes[-1].next_phase == "BLOCKED"
    _expect(outcomes[-1], Out.BLOCKED, C.REVIEW_ROUND_CAP, ReasonSource.CONTROLLER)
    assert all(o.stop is None for o in outcomes[:-1])


def test_fixture_review_stagnation(tmp_state_dir):
    gh = FakeGitHub()
    texts = {1: "Add a regression test", 2: "  add   A REGRESSION test  "}
    agent = _loop_agent(gh, lambda rnd: _one_finding_per_round(rnd, texts[rnd]))
    eng = make_engine(tmp_state_dir, agent, github=gh, origin=True)
    outcomes = eng.run(max_steps=50)
    assert "identical resolutions" in eng.state.block_reason
    _expect(outcomes[-1], Out.BLOCKED, C.REVIEW_STAGNATION, ReasonSource.CONTROLLER)


def test_fixture_review_failure_class_recurring(tmp_state_dir):
    """#454: three rounds, each a blocking finding the reviewer linked to the
    previous round's, every one fixed and round 2's in class mode."""
    eng, _, _, _ = _class_engine(tmp_state_dir, _linked_scanner_rounds)
    outcomes = eng.run(max_steps=50)
    assert "one failure class" in eng.state.block_reason
    _expect(outcomes[-1], Out.BLOCKED, C.REVIEW_FAILURE_CLASS_RECURRING, ReasonSource.CONTROLLER)
    assert all(o.stop is None for o in outcomes[:-1])


def test_fixture_step_budget(tmp_state_dir):
    gh = FakeGitHub()
    eng = make_engine(
        tmp_state_dir, _loop_agent(gh, _one_finding_per_round), github=gh, origin=True
    )
    eng.config.workflow.max_total_steps = 2
    eng.save()
    outcomes = eng.run(max_steps=50)
    _expect(outcomes[-1], Out.BLOCKED, C.STEP_BUDGET, ReasonSource.CONTROLLER)


@pytest.mark.parametrize("policy", ["approve", "auto"])
def test_fixture_operator_actions_k10(tmp_state_dir, policy):
    """K10: a FIX plan with operator actions waits for the operator's comments."""
    eng = _operating(tmp_state_dir, FakeGitHub(), fixer(BOTH), policy=policy)
    out = eng.step()
    assert out.next_phase == "BLOCKED"
    stop = _expect(out, Out.BLOCKED, C.OPERATOR_ACTIONS, ReasonSource.CONTROLLER)
    assert stop.family.value == "operator_wait"


def test_fixture_true_pr_conflict_at_the_merge_gate(tmp_state_dir, fake_github):
    pr = fake_github.add_pr(head_sha=SHA_A)
    pr.mergeable = "CONFLICTING"
    eng = _in_ready(tmp_state_dir, fake_github)
    out = eng.step(allow_merge=True)
    assert "mergeable=CONFLICTING" in eng.state.block_reason
    _expect(out, Out.BLOCKED, C.MERGE_CONFLICT, ReasonSource.CONTROLLER)


def test_fixture_failing_checks_are_reported_before_a_conflict(tmp_state_dir, fake_github):
    """The gate reports checks first; the code is the one the sink reported."""
    pr = fake_github.add_pr(head_sha=SHA_A)
    pr.mergeable = "CONFLICTING"
    pr.checks = [ci_check(conclusion="FAILURE")]
    eng = _in_ready(tmp_state_dir, fake_github)
    _expect(eng.step(allow_merge=True), Out.BLOCKED, C.MERGE_CHECKS, ReasonSource.CONTROLLER)


@pytest.mark.parametrize("phase", [Phase.READY_FOR_MERGE, Phase.MERGE])
def test_fixture_checks_refused_291_is_typed_never_a_pass(tmp_state_dir, fake_github, phase):
    """#291 (fixed) as a regression negative: GitHub refusing the checks is its
    own typed reason, never a merge-gate pass and never a not-found."""
    fake_github.add_pr(head_sha=SHA_A)
    fake_github.checks_error = checks_refused()
    eng = _in_merge(tmp_state_dir, fake_github, phase=phase)
    out = eng.step(allow_merge=True)
    _expect(out, Out.BLOCKED, C.GITHUB_CHECKS_REFUSED, ReasonSource.CONTROLLER)
    assert fake_github.merges == []


def test_fixture_327_a_pr_body_gh_sanitizes_is_no_conflict(tmp_state_dir, fake_github):
    """#327 / PR #330 (fixed) as a regression negative: a body `gh` prints
    otherwise is judged on the exact read, so ANALYZE_EXECUTE advances and
    no stop of any kind, an effect conflict least of all, is classified."""
    fake_github.gh_sanitizes = True
    eng = make_engine(
        tmp_state_dir,
        lambda req: implement(req, pr_body=ESCAPE_BODY),
        github=fake_github,
        origin=True,
    )
    out = _analyzed(eng)
    assert out.next_phase == "REVIEW" and out.stop is None


def test_fixture_pending_effect_conflict(tmp_state_dir, fake_github):
    """A journaled effect GitHub shows otherwise: the PR #314 conflict a
    controller before #327 met when it compared the body `gh` printed. The
    record keeps its attempt and the run blocks with the record's code; the
    exact read (the fixture above) is what keeps today's run out of it."""
    fake_github.gh_sanitizes = True
    eng = make_engine(
        tmp_state_dir,
        lambda req: implement(req, pr_body=ESCAPE_BODY),
        github=fake_github,
        origin=True,
    )
    fake_github.get_pr_exact = fake_github.get_pr
    out = _analyzed(eng)
    assert "carries its identity but is not the object" in eng.state.block_reason
    _expect(out, Out.BLOCKED, C.EFFECT_CONFLICT, ReasonSource.CONTROLLER)
    assert [w[0] for w in fake_github.effect_writes] == ["create_pull_request"]


@pytest.mark.parametrize(
    "status, outcome, code",
    [("blocked", Out.BLOCKED, C.AGENT_BLOCKED), ("failure", Out.FAILED, C.AGENT_FAILURE)],
)
def test_fixture_an_agent_reports_it_stopped(tmp_state_dir, fake_github, status, outcome, code):
    eng = make_engine(
        tmp_state_dir, [block(_stopping(status, "cannot"))], github=fake_github, origin=True
    )
    eng.state.phase = Phase.ANALYZE_EXECUTE
    stop = _expect(eng.step(), outcome, code, ReasonSource.AGENT)
    assert load_state(eng.paths.state_file).phase.value == outcome.value.upper()
    assert "cannot" not in stop.line()  # the agent's text is quoted elsewhere, never evidence


def test_fixture_resumable_timeout_keeps_the_phase(tmp_state_dir, fake_github):
    """A killed agent: the phase is unchanged and the error's class says resume."""

    class TimingOut(ScriptedProvider):
        def execute(self, req):
            self.calls.append(req)
            return AgentExecutionResult(
                command=["x"],
                exit_code=-1,
                stdout="",
                stderr="",
                started_at="t",
                finished_at="t",
                timed_out=True,
            )

    eng = make_engine(tmp_state_dir, [], github=fake_github, origin=True)
    eng.providers._overrides = {"claude": TimingOut(), "opencode": TimingOut()}
    eng.state.phase = Phase.ANALYZE_EXECUTE
    with pytest.raises(ExecutionTimeoutError) as caught:
        eng.step()
    assert load_state(eng.paths.state_file).phase is Phase.ANALYZE_EXECUTE
    found = classify_exception(caught.value)
    assert (found.outcome, found.code) == (Out.RESUMABLE_ERROR, C.EXECUTION_TIMEOUT)
    assert found.routes == (R.RESUME,) and found.live_facts_required


def test_fixture_a_post_agent_run_log_refusal_keeps_the_phase_for_resume(tmp_state_dir):
    """R2-F1, the post-agent journal refusal of
    ``test_review_post_agent_journal_refusal_keeps_the_phase_for_resume``: the
    reviewer returned, the journal append was refused, the phase and the
    persisted attempt are kept for repair-then-resume. The error is a
    StateError (exit 2), and classifies as the resumable error it is, never as
    a refusal routed to a new run."""
    from autoforge.runlog import MAX_EVENT_JOURNAL_BYTES

    gh = FakeGitHub()
    eng = _in_review(tmp_state_dir, gh, None)
    journal = Path(eng.paths.logs_dir) / eng.state.run_id / "events.jsonl"

    def reviews_then_enlarges_the_journal(req):
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.touch()
        os.truncate(journal, 2 * MAX_EVENT_JOURNAL_BYTES)
        return block(review_payload(1, SHA_A, []))

    eng.provider._handler = reviews_then_enlarges_the_journal
    with pytest.raises(errors.StateError, match="after the agent had returned") as caught:
        eng.step()
    saved = load_state(eng.paths.state_file)
    assert (saved.phase, saved.attempt) == (Phase.REVIEW, 1)
    found = classify_exception(caught.value)
    assert (found.outcome, found.code) == (Out.RESUMABLE_ERROR, C.RUN_LOG_REFUSED)
    assert found.routes == (R.RESUME,) and found.live_facts_required
    eng.close()


def test_fixture_a_refused_step_directory_after_the_attempt_is_resumable(
    tmp_state_dir, monkeypatch
):
    """R2-F1: the run log's refusal of the step directory, after the attempt
    was saved and before the launch, is marked the same way."""
    from autoforge.runlog import RunLogger

    def refuses(self, phase, attempt):
        raise errors.StateError("corrupted run log directory")

    monkeypatch.setattr(RunLogger, "begin_step", refuses)
    eng = _in_review(tmp_state_dir, FakeGitHub(), [block(review_payload(1, SHA_A, []))])
    with pytest.raises(errors.StateError, match="before the agent was launched") as caught:
        eng.step()
    assert eng.provider.calls == []
    saved = load_state(eng.paths.state_file)
    assert (saved.phase, saved.attempt) == (Phase.REVIEW, 1)
    found = classify_exception(caught.value)
    assert (found.outcome, found.code) == (Out.RESUMABLE_ERROR, C.RUN_LOG_REFUSED)


def test_fixture_a_plain_reason_at_a_funnel_is_unknown_and_still_blocked(tmp_state_dir):
    """The safe fallback: a BLOCKED reason no sink coded is UNKNOWN, and the
    outcome and its routes are what BLOCKED always allows."""
    eng = make_engine(tmp_state_dir, [])
    eng.state.phase = Phase.REVIEW
    out = eng._block(Phase.REVIEW, None, "plain text, say 'review-round-cap'")
    _expect(out, Out.BLOCKED, C.UNKNOWN, ReasonSource.CONTROLLER)
    out = eng._block(Phase.REVIEW, None, CodedReason(C.MERGE_CONFLICT, "coded"))
    assert out.stop is not None and out.stop.code is C.MERGE_CONFLICT
    assert eng.state.block_reason == "coded"


def test_fixture_a_conclusive_next_issue_read_failure_routes_to_unblock(tmp_state_dir, fake_github):
    """UPDATE_EPIC's conclusive read failure of the next issue blocks, and the
    reason it saves says 'unblock', as its stop line does: 'resume' refuses a
    BLOCKED run."""
    fake_github.get_issue_errors[ISSUE3] = errors.GitHubError("HTTP 403: not accessible")
    eng = _in_update_epic(tmp_state_dir, fake_github, [_epic_result(ISSUE3)])
    stop = _expect(eng.step(), Out.BLOCKED, C.GITHUB_READ_FAILED, ReasonSource.CONTROLLER)
    assert stop.routes[0] is R.UNBLOCK and R.RESUME not in stop.routes
    saved = load_state(eng.paths.state_file)
    assert saved.phase is Phase.BLOCKED and saved.current_issue_url == ISSUE
    assert saved.block_reason.startswith(f"next issue {ISSUE3} could not be verified")
    assert saved.block_reason.endswith("Fix the cause, then 'unblock'.")
    assert "resume" not in saved.block_reason


# -- drift guards --------------------------------------------------------------------------


def _literal_text(node: ast.AST) -> str:
    return "".join(
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    )


def test_no_blocked_reason_advises_resume_without_unblock():
    """'resume' refuses a BLOCKED run, so a reason the engine blocks with that
    names 'resume' names 'unblock' too; so do the reasons
    ``_implementation_pr_candidate`` returns for its callers to block with."""
    tree = ast.parse((SRC / "engine.py").read_text())
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            text = _literal_text(node)
            if name in ("_blocked", "_block") and "resume" in text and "unblock" not in text:
                offenders.append(node.lineno)
        if isinstance(node, ast.FunctionDef) and node.name == "_implementation_pr_candidate":
            body = node.body[1:]  # its docstring is no reason
            text = "".join(_literal_text(stmt) for stmt in body)
            assert text and "resume" not in text
    assert offenders == []


def test_every_code_is_produced_by_some_sink():
    """No code is declared for a sink that does not exist: each is named by the
    engine, by an error class, by the agent-status sink or by a loaded state."""
    engine = (SRC / "engine.py").read_text()
    named = {code for code in StopReasonCode if f"StopReasonCode.{code.name}" in engine}
    named |= {code for _, code in EXCEPTION_CLASSES.values()}
    # The run log's refusals the engine marks after it saved a launch's attempt.
    assert engine.count("exc.interrupted_attempt = True") == 2
    marked = errors.StateError("s")
    marked.interrupted_attempt = True
    named.add(classify_exception(marked).code)
    named |= {agent_status(s, Phase.FIX).code for s in ("blocked", "failure")}
    for phase in Phase:
        for scheduler in (False, True):
            named.add(classify_state(_state(phase), scheduler=scheduler).code)
    named.add(classify_state(_state(Phase.REVIEW), paused=lambda s: True).code)
    assert named == set(StopReasonCode)


ADR = SRC.parent.parent / "docs" / "adr"
ADR_0011 = ADR / "0011-typed-stop-classification-and-recovery-baseline.md"
ADR_0012 = ADR / "0012-recovery-and-escalation-stop-authority-and-advisor-gates.md"


def _undefined_tests_named_in(adr: Path) -> list[str]:
    """The tests ``adr`` names in backticks that no ``tests/test_*.py`` defines."""
    named = set(re.findall(r"`(test_[a-z0-9_]+)`", adr.read_text()))
    assert named
    defined = {
        node.name
        for path in (SRC.parent.parent / "tests").glob("test_*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.FunctionDef)
    }
    return sorted(named - defined)


def test_every_test_adr_0011_names_exists():
    assert _undefined_tests_named_in(ADR_0011) == []


def test_every_test_adr_0012_names_exists():
    assert _undefined_tests_named_in(ADR_0012) == []


def _adr_0012_table(decision: str) -> dict[str, list[str]]:
    """The rows of ADR 0012's ``### <decision>.`` section whose first cell is
    one code span, keyed by it, each row as its stripped cells."""
    text = ADR_0012.read_text()
    start = text.index(f"\n### {decision}. ")
    section = text[start : text.index("\n### ", start + 1)]
    rows = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if line.startswith("| `") and re.fullmatch(r"`[a-z_]+`", cells[0]):
            rows[cells[0].strip("`")] = cells
    return rows


def test_adr_0012_stop_matrix_takes_every_outcome_that_needs_recovery():
    """ADR 0012 D2 says who leaves each stop and how. An outcome added to
    ``StopOutcome`` has no row there until someone decides it; the stops by
    design keep ADR 0011's routes and are named instead."""
    by_design = {Out.READY_FOR_MERGE, Out.HANDOFF, Out.DONE, Out.IN_PROGRESS}
    assert set(_adr_0012_table("D2")) == {o.value for o in set(Out) - by_design}
    text = ADR_0012.read_text()
    paragraph = text[text.index("The stops by design") :].split("\n\n")[0]
    assert {f"`{o.value}`" for o in by_design} <= set(re.findall(r"`[a-z_]+`", paragraph))


def test_adr_0012_gate_a_takes_every_reason_family_and_code():
    """ADR 0012 D5's no-go for autonomous recovery rests on every family of
    stop codes failing one of its three conditions. A family or a code added
    later has no row there until someone decides whether it reopens gate A,
    the ``intentional`` family's included: its row says it is no recovery
    case, and a code added to it is a decision like any other (PR #446
    R1-F4)."""
    rows = _adr_0012_table("D5")
    assert set(rows) == {family.value for family in ReasonFamily}
    for family in ReasonFamily:
        codes = {code.value for code, of in REASON_FAMILY.items() if of is family}
        assert codes, family
        assert set(re.findall(r"`([a-z0-9-]+)`", rows[family.value][1])) == codes, family


def _adr_0012_d13_table(header: str) -> list[list[str]]:
    """The body rows of the table in ADR 0012 D13 whose header row starts
    with ``| <header> |`` (indented or not), each row as its stripped cells."""
    text = ADR_0012.read_text(encoding="utf-8")
    start = text.index("\n### D13. ")
    lines = [line.strip() for line in text[start : text.index("\n## ", start)].splitlines()]
    (at,) = [i for i, line in enumerate(lines) if line.startswith(f"| {header} |")]
    rows = []
    for line in lines[at + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    assert rows
    return rows


def test_adr_0012_permission_chain_runs_from_facts_to_execution():
    """ADR 0012 D13.4 (#661): facts, then optional advice, then a human's
    explicit authorization, then the controller's checks and execution. The
    advice reads the bundle alone and authorizes nothing, and only the last
    stage writes an effect or a transition."""
    rows = _adr_0012_d13_table("Stage")
    assert [row[0] for row in rows] == [
        "facts",
        "optional advice",
        "explicit human authorization",
        "controller checks and execution",
    ]
    assert all(len(row) == 5 for row in rows)
    facts, advice, human, controller = rows
    assert advice[2] == "the evidence bundle and nothing else"
    assert facts[4].startswith("nothing") and advice[4].startswith("nothing")
    assert "already authorizes under D3" in human[4]
    assert "typed effects and transitions" in controller[3]
    assert not [row[0] for row in rows[:3] if "effect" in row[3] or "transition" in row[3]]
    assert controller[4].startswith("`ALLOW` only on conclusive, positive evidence")


def test_adr_0012_negative_cases_grant_no_execution_and_no_edge():
    """ADR 0012 D13.10 (#661): DENY, INCONCLUSIVE, a write of unknown outcome
    and FAILED each end as they do today, and advice grants nothing in any of
    them. The first two are D3's own results."""
    rows = _adr_0012_d13_table("Case")
    assert [row[0] for row in rows] == [
        "`DENY`",
        "`INCONCLUSIVE`",
        "unknown write (an effect `intended` or `attempted`)",
        "`FAILED`",
    ]
    assert all(row[2].startswith("nothing:") for row in rows)
    d3 = ADR_0012.read_text(encoding="utf-8").split("\n### D3. ", 1)[1].split("\n### ", 1)[0]
    assert "**`DENY`**" in d3 and "**`INCONCLUSIVE`**" in d3


def test_adr_0012_only_a_saved_blocked_or_failed_stop_is_diagnosed():
    """ADR 0012 D13.3 (#661, PR #676 R1-F3): an advisor or an export takes a
    stop the loaded state holds by itself. ``classify_state`` gives one for a
    saved BLOCKED or FAILED alone; a resumable or unknown error, or a refusal,
    is only ever the ending command's
    (``test_fixture_resumable_timeout_keeps_the_phase``), so the record says
    no for it. A stop with no saved code still has its outcome."""
    rows = {row[0].strip("`"): row for row in _adr_0012_d13_table("Outcome")}
    assert set(rows) == set(_adr_0012_table("D2"))
    diagnosed = {outcome for outcome, row in rows.items() if row[2] == "yes"}
    assert all(row[2] in ("yes", "no") for row in rows.values())
    loaded = {phase: classify_state(_state(phase)) for phase in Phase}
    assert {stop.outcome.value for stop in loaded.values()} & set(rows) == diagnosed
    assert {phase for phase, stop in loaded.items() if stop.outcome.value in diagnosed} == {
        Phase.BLOCKED,
        Phase.FAILED,
    }
    assert loaded[Phase.BLOCKED].code is loaded[Phase.FAILED].code is C.UNKNOWN


def test_adr_0012_the_unblock_trail_tells_the_stops_of_a_run_apart():
    """ADR 0012 D13.7 (#661, PR #676 R1-F3): the state keeps no entry for a
    stop, so the record names one by its run and the length of
    ``unblock_history``. That holds while an applied unblock is the only way
    out of BLOCKED, one place appends to the trail, and nothing shortens or
    replaces it."""
    changes = [
        f"{path.name}: {line.strip()}"
        for path in sorted(SRC.glob("*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"\.unblock_history(\.\w+\(|\[.*\] = | = )|del .*unblock_history", line)
    ]
    assert changes == ["engine.py: state.unblock_history.append(entry)"]
    assert "unblock_history.append(entry)" in inspect.getsource(ControllerEngine._unblock_once)
    assert not [
        f.name for f in fields(AutoForgeState) if "stop" in f.name and f.name != "stop_code"
    ]
    text = ADR_0012.read_text(encoding="utf-8")
    assert "the number of entries in `unblock_history`" in " ".join(text.split())


def test_adr_0012_every_reserved_launch_counts():
    """ADR 0012 D13.7 (#661, PR #676 R1-F4): a launch is counted by the
    reservation made before it, so a crash or a failed completion still
    counts one, a refusal before it writes nothing and counts none, and a
    record that cannot be read admits nothing further."""
    rows = _adr_0012_d13_table("Moment")
    assert [(row[1].split(",")[0], row[2].split(":")[0]) for row in rows] == [
        ("none", "0"),
        ("`reserved`", "1"),
        ("`completed`", "1"),
        ("stays `reserved`", "1"),
        ("left as it is", "unknown"),
    ]
    assert "no further launch is admitted" in rows[-1][2]


@pytest.mark.parametrize("stop", ["a failed pre-merge command", "an agent's message"])
def test_adr_0012_a_saved_reason_quotes_command_output_and_is_no_excerpt(
    tmp_state_dir, fake_github, stop
):
    """ADR 0012 D13.9 (#661, PR #676 R1-F2): both kinds of stop save raw
    output in ``block_reason``, redacted and bounded, and nothing else saved
    says so. The record therefore omits it, and every other saved text, from
    the export and the advisor's input."""
    output = "FAILED tests/test_x.py::test_y - AssertionError"
    if stop == "an agent's message":
        eng = make_engine(
            tmp_state_dir,
            [block(_stopping("blocked", f"pytest printed: {output}"))],
            github=fake_github,
            origin=True,
        )
        eng.state.phase = Phase.ANALYZE_EXECUTE
        eng.step()
        code = C.AGENT_BLOCKED
    else:
        command = ["python3", "-c", f"import sys; print({output!r}); sys.exit(1)"]
        eng, _ = _in_merge_on_commit(tmp_state_dir, fake_github, [command])
        eng.step(allow_merge=True)
        code = C.PREMERGE_VERIFICATION
    saved = load_state(eng.paths.state_file)
    assert saved.phase is Phase.BLOCKED and saved_stop_code(saved) is code
    assert output in saved.block_reason

    rows = _adr_0012_d13_table("Saved text")
    assert all(row[2] == "omitted" for row in rows)
    assert sum("`block_reason`" in row[0] for row in rows) == 2


def test_adr_0012_advisor_requirements_are_amendments_of_adr_0005():
    """ADR 0012 D13.5 (#661) lists what the advisor launch class holds and
    names, for each requirement, the ADR 0005 decisions that specify it.
    Each of them is an entry of ADR 0005's §12, the class's amendment."""
    rows = _adr_0012_d13_table("Requirement")
    assert len(rows) == 11
    adr_0005 = (ADR / "0005-outer-sandbox-and-host-resource-capability-model.md").read_text()
    section = adr_0005[adr_0005.index("\n## 12. Amendment: the advisor launch class") :]
    entries = set(re.findall(r"^- \*\*(D\d+\.\d+)\.\*\*", section, re.MULTILINE))
    named = set()
    for row in rows:
        assert row[1].startswith("ADR 0005 D"), row
        named |= set(re.findall(r"D\d+\.\d+", row[1].split(";")[0]))
    assert named and sorted(named - entries) == []


def test_adr_0012_advisory_diagnosis_is_not_implemented():
    """ADR 0012 D13.12 (#661, #662, #663): only the bundle and its offline
    export exist of it. No advisor module, configuration section or launch
    exists, ``advise`` has no way to ask for one, and the policy compiler
    keeps its two launch classes, until the implementing issues land and
    change this test with the record."""
    import argparse

    from autoforge.cli import build_parser
    from autoforge.config import default_config
    from autoforge.sandbox_policy import LaunchClass

    assert sorted(path.name for path in SRC.rglob("advis*")) == []
    assert {member.name for member in LaunchClass} == {"REMOTE_AGENT", "EXPORT_COMMAND"}
    assert not hasattr(default_config(), "advisor")
    commands: set[str] = set()
    parsers = [build_parser()]
    while parsers:
        for action in parsers.pop()._actions:
            if isinstance(action, argparse._SubParsersAction):
                commands |= set(action.choices)
                parsers += list(action.choices.values())
                if "advise" in action.choices:
                    advise = action.choices["advise"]
    assert "status" in commands
    assert sorted(c for c in commands if "advis" in c or "diagnos" in c) == ["advise"]
    options = {o: a.required for a in advise._actions for o in a.option_strings}
    assert options == {
        "-h": False,
        "--help": False,
        "--export-prompt": True,
        "--output": False,
        "--run-id": False,
        "--local-references": False,
    }


def test_adr_0012_claims_no_protocol_number_and_its_links_resolve():
    """ADR 0012 D13.11 (#661) plans no persisted change: the record names no
    protocol past the current one. Every relative link outside a fence, in
    it and in ADR 0005, whose §12 it points to, resolves."""
    from autoforge import __protocol_version__
    from tests.test_container_backend_record import FENCE, LINK, PROTOCOL, _broken

    adr_0005 = ADR / "0005-outer-sandbox-and-host-resource-capability-model.md"
    text = ADR_0012.read_text(encoding="utf-8")
    current = int(__protocol_version__)
    assert [n for n in PROTOCOL.findall(text) if int(n) > current] == []
    broken, links = [], 0
    for path in (ADR_0012, adr_0005):
        fenced = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if FENCE.match(line):
                fenced = not fenced
                continue
            for target in [] if fenced else LINK.findall(line):
                if "://" not in target:
                    links += 1
                    broken += [p for p in [_broken(path, target)] if p]
    assert links and broken == []
