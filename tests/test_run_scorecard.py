"""The run scorecard's first slice (#617, Q13): ``tests/run_scorecard.py``.

Synthetic runs, each a state directory as the controller leaves one. The
scorecard reads only the directories named, a protocol-25 state only, and
reports what the artifacts cannot show as ``unknown``, ``incomplete``,
``inconsistent``, ``invalid`` or ``unsupported``, with its reasons and the
known part, never as zero or as a pass. It writes nothing, and the same
inputs give the same output.
"""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path

from autoforge.change_brief import SliceFacts, slice_log_record
from autoforge.change_size import ChangedFile, measure
from autoforge.loop_guard import review_record, with_fix_resolutions
from autoforge.path_contract import contract_kind
from autoforge.runlog import ExecutionRecord
from autoforge.state import AutoForgeState, save_state
from autoforge.transitions import Phase
from tests import run_scorecard
from tests.conftest import (
    EPIC,
    ISSUE,
    MERGE_BASE,
    SHA_A,
    SHA_B,
    FakeGitHub,
    certify_review,
    comment_url,
    implement,
    make_engine,
    review_comment_body,
    state_tree,
)
from tests.conftest import PR as CERT_PR

RUN = "af-20261207T000000Z-abc123"
PR = "https://github.com/owner/repo/pull/7"
OTHER_PR = "https://github.com/owner/repo/pull/5"


def _state(phase: Phase = Phase.REVIEW, **kw) -> AutoForgeState:
    fields: dict = {
        "run_id": RUN,
        "repository": "owner/repo",
        "epic_url": EPIC,
        "current_issue_url": ISSUE,
        "phase": phase,
        "created_at": "2026-12-07T00:00:00Z",
        "updated_at": "2026-12-07T00:00:00Z",
    }
    fields.update(kw)
    return AutoForgeState(**fields)


def _history(*results: str, fixed: tuple[int, ...] = ()) -> list[dict]:
    history = [
        review_record(n, "a" * 40, result, [] if result != "needs_fix" else [_finding(n)])
        for n, result in enumerate(results, start=1)
    ]
    for n in fixed:
        history = with_fix_resolutions(
            history, n, [{"finding_id": f"R{n}-F1", "resolution": "fixed", "summary": "done"}]
        )
    return history


def _finding(n: int) -> dict:
    return {
        "id": f"R{n}-F1",
        "classification": "must_fix",
        "required_resolution": f"fix the thing of round {n}",
    }


def _agent(seq: int, phase: str = "REVIEW", **kw) -> dict:
    record = ExecutionRecord(
        run_id=RUN,
        seq=seq,
        phase=phase,
        profile="review",
        provider="claude",
        started_at="2026-12-07T00:00:00+00:00",
        finished_at="2026-12-07T00:01:40+00:00",
        **kw,
    )
    return asdict(record)


def _command(seq: int) -> dict:
    return asdict(
        ExecutionRecord(
            run_id=RUN,
            seq=seq,
            phase="REVIEW-candidate-validation",
            profile="(controller candidate validation command)",
            timeout_seconds=60,
        )
    )


def _bookkeeping(seq: int, phase: str, profile: str, **kw) -> dict:
    return asdict(ExecutionRecord(run_id=RUN, seq=seq, phase=phase, profile=profile, **kw))


def _run(tmp_path: Path, state: AutoForgeState, records: list | None, tail: bytes = b"") -> Path:
    state_dir = tmp_path / "run" / ".autoforge"
    state_dir.mkdir(parents=True)
    save_state(state, state_dir / "state.json")
    if records is not None:
        logs = state_dir / "logs" / state.run_id
        logs.mkdir(parents=True)
        lines = b"".join(json.dumps(r, sort_keys=True).encode() + b"\n" for r in records)
        (logs / "events.jsonl").write_bytes(lines + tail)
    return state_dir


def _card(state_dir: Path) -> dict:
    document = run_scorecard.scorecard([state_dir])
    assert document["schema"] == run_scorecard.SCHEMA
    (card,) = document["runs"]
    return card


def test_a_complete_run_is_scored_from_its_state_and_run_log(tmp_path):
    state = _state(
        current_pr_url=PR,
        review_round=3,
        review_history=_history("needs_fix", "needs_fix", "clean", fixed=(1, 2)),
        launch_seq=6,
        unblock_history=[
            {
                "at": "2026-12-07T00:00:00Z",
                "reason": "r",
                "block_reason": "b",
                "phase": "REVIEW",
                "detail": "d",
            }
        ],
    )
    records = [
        _agent(1, "ANALYZE_EXECUTE", provider_summary={"cost_micro_usd": 1_000}),
        _agent(2, "REVIEW", provider_summary={"cost_micro_usd": 2_000}),
        _agent(3, "FIX", timed_out=True, timeout_limit="idle", exit_code=-9, ended_by="idle"),
        _agent(4, "FIX", attempt=2),
        _agent(5, "REVIEW", attempt=2, correction=True, error="no CONTROL_RESULT"),
        _agent(6, "REVIEW", attempt=1),
        _command(7),
        _bookkeeping(8, "FIX-auto-recovery", "(automatic recovery; no agent)"),
        _bookkeeping(
            9, "REVIEW-delivered-result", "(the reply a failed launch delivered; no agent)"
        ),
        _bookkeeping(
            10, "REVIEW-unblock", "(operator unblock; no agent)", metadata={"applied": True}
        ),
    ]
    card = _card(_run(tmp_path, state, records))

    assert card["state"] == {"status": "read", "protocol": "25"}
    assert card["run_id"] == RUN
    assert card["controller_outcome"] == {
        "phase": "REVIEW",
        "outcome": "in_progress",
        "stop_code": "",
        "reasons": [],
    }
    assert card["verified_outcome"] == {
        "value": "unverified",
        "evidence": [],
        "earlier_merged": [],
        "reasons": ["no review certificate is held"],
    }
    assert card["rounds"] == {
        "current_pr": PR,
        "review_rounds": 3,
        "needs_fix_rounds": 2,
        "fix_rounds": 2,
        "run_review_rounds": 3,
        "reasons": [],
    }
    assert card["stops"] == {"blocked_now": False, "stop_code": "", "operator_unblocks": 1}
    launches = card["launches"]
    assert launches["status"] == "complete", launches["reasons"]
    assert launches["agent"] == 6
    assert launches["agent_by_phase"] == {"ANALYZE_EXECUTE": 1, "FIX": 2, "REVIEW": 3}
    assert (launches["relaunches"], launches["corrections"]) == (1, 1)
    assert (launches["failed"], launches["timeouts"]) == (2, 1)
    assert launches["auto_recovery_decisions"] == 1
    assert launches["commands"] == 1
    assert launches["operator_lines"] == {"unblock-applied": 1}
    assert card["duration"] == {
        "status": "complete",
        "agent_seconds": 600,
        "reported_by": 6,
        "of": 6,
    }
    # Two of six launches reported a cost: the sum is theirs, never a whole.
    assert card["cost"] == {"status": "partial", "micro_usd": 3_000, "reported_by": 2, "of": 6}


def test_the_verified_outcome_is_never_the_phase():
    # DONE with nothing recorded as verified is unverified.
    outcome = run_scorecard.verified_outcome(_state(Phase.DONE))
    assert (outcome["value"], outcome["reasons"]) == (
        "unverified",
        ["no review certificate is held"],
    )
    merged = run_scorecard.verified_outcome(
        _state(Phase.UPDATE_EPIC, current_pr_url=PR, counted_merged_prs=[OTHER_PR, PR])
    )
    assert merged == {
        "value": "merged",
        "evidence": [f"merge read back from GitHub: {PR}"],
        "earlier_merged": [OTHER_PR],
    }


def test_an_earlier_issues_merge_is_not_the_current_prs():
    """PR #650 review: counted_merged_prs is the run's, kept across issues."""
    outcome = run_scorecard.verified_outcome(
        _state(Phase.BLOCKED, current_pr_url=PR, counted_merged_prs=[OTHER_PR])
    )
    assert outcome["value"] == "unverified"
    assert outcome["earlier_merged"] == [OTHER_PR]
    # Between issues no PR is held: an earlier merge still verifies nothing of it.
    between = run_scorecard.verified_outcome(_state(counted_merged_prs=[OTHER_PR]))
    assert between["value"] == "unverified"


def _certified(tmp_state_dir, fake_github):
    """A state saved with the certificate a clean round 2 at SHA_A issues, as the engine does."""
    eng = make_engine(tmp_state_dir, [], github=fake_github)
    s = eng.state
    s.phase = Phase.READY_FOR_MERGE
    s.current_pr_url = s.reviewed_pr_url = CERT_PR
    s.current_head_sha = s.reviewed_head_sha = SHA_A
    s.current_base_ref = s.reviewed_base_ref = "main"
    s.current_merge_base_sha = s.reviewed_merge_base_sha = MERGE_BASE
    s.last_review_result = "clean"
    s.review_round = 2
    s.review_history = _history("needs_fix", "clean", fixed=(1,))
    fake_github.add_comment(CERT_PR, 100, review_comment_body(2, SHA_A, False))
    s.last_review_comment_url = comment_url(CERT_PR, 100)
    certify_review(eng)
    return eng


def test_a_certificate_of_the_current_round_and_revision_certifies(tmp_state_dir, fake_github):
    _certified(tmp_state_dir, fake_github)
    outcome = _card(tmp_state_dir)["verified_outcome"]
    assert outcome["value"] == "certified", outcome
    assert outcome["evidence"] == [
        f"review certificate of {CERT_PR} at {SHA_A[:12]}, review round 2"
    ]


def test_a_certificate_the_run_moved_past_is_not_certified(tmp_state_dir, fake_github):
    """PR #650 review: the certificate stays in state.json until the next issue.

    Each case is a state the engine saves after a certified round, loaded
    from disk: the round went stale, a later round asked for a fix, a FIX
    ran, or the controller observed the PR at another HEAD or base.
    """
    eng = _certified(tmp_state_dir, fake_github)
    cases = {
        "stale": (
            {"last_review_result": "stale"},
            "the last review result is 'stale', not the clean round the certificate is of",
        ),
        "later round": (
            {"review_round": 3, "last_review_result": "needs_fix", "phase": Phase.FIX},
            "the certificate is of review round 2, not of the completed round 3",
        ),
        "fix ran": (
            {"last_review_result": "fixed", "phase": Phase.REVIEW},
            "the last review result is 'fixed', not the clean round the certificate is of",
        ),
        "new head": (
            {"current_head_sha": SHA_B},
            f"the controller observed the PR at head_sha {SHA_B!r} after the certified round, "
            f"not the certified {SHA_A!r}",
        ),
        "retargeted": (
            {"current_base_ref": "release"},
            "the controller observed the PR at base_ref 'release' after the certified round, "
            "not the certified 'main'",
        ),
        "rebound": (
            {"reviewed_head_sha": SHA_B},
            "the certificate's binding is not the state's: its reviewed_head_sha",
        ),
    }
    saved = {name: getattr(eng.state, name) for change, _ in cases.values() for name in change}
    for label, (change, reason) in cases.items():
        for name, value in saved.items():
            setattr(eng.state, name, value)
        for name, value in change.items():
            setattr(eng.state, name, value)
        eng._save()
        outcome = _card(tmp_state_dir)["verified_outcome"]
        assert outcome["value"] == "unverified", label
        assert outcome["reasons"][0].startswith(reason), (label, outcome["reasons"])


def test_rounds_a_history_does_not_cover_are_unknown_with_the_known_part():
    state = _state(current_pr_url=PR, review_round=3, review_history=_history("needs_fix"))
    rounds = run_scorecard.rounds(state)
    assert rounds["needs_fix_rounds"] == "unknown"
    assert rounds["fix_rounds"] == "unknown"
    assert (rounds["known_needs_fix_rounds"], rounds["known_fix_rounds"]) == (1, 0)
    assert rounds["reasons"] == [
        "review_history holds 1 entr(ies) for rounds [1], not one for each of rounds 1 to 3"
    ]


def test_two_entries_of_one_round_do_not_cover_the_rounds():
    """PR #650 review: the loader keeps a second entry of a round, which a set would hide."""
    history = _history("needs_fix") + _history("needs_fix")
    rounds = run_scorecard.rounds(_state(current_pr_url=PR, review_round=1, review_history=history))
    assert (rounds["needs_fix_rounds"], rounds["known_needs_fix_rounds"]) == ("unknown", 2)


def test_the_run_total_is_unknown_when_the_run_held_another_pr():
    superseded = {"pr_url": OTHER_PR, "branch": "b", "head_sha": "c" * 40}
    state = _state(
        current_pr_url=PR,
        review_round=1,
        review_history=_history("clean"),
        superseded_prs=[superseded],
    )
    rounds = run_scorecard.rounds(state)
    assert (rounds["review_rounds"], rounds["run_review_rounds"]) == (1, "unknown")
    assert rounds["reasons"] == [
        f"the run held 1 other PR(s) whose rounds were cleared: {OTHER_PR}"
    ]


def test_a_missing_run_log_is_unknown_never_zero(tmp_path):
    card = _card(_run(tmp_path, _state(launch_seq=2), None))
    assert card["launches"]["status"] == "unknown"
    assert card["launches"]["log"] == "absent"
    assert "agent" not in card["launches"]
    assert card["duration"]["status"] == card["cost"]["status"] == "unknown"
    # The state still says what it records.
    assert card["controller_outcome"]["phase"] == "REVIEW"


def test_a_run_log_with_no_cost_reports_unknown_not_zero(tmp_path):
    card = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1)]))
    assert card["cost"] == {"status": "unknown", "micro_usd": "unknown", "reported_by": 0, "of": 1}


def test_a_truncated_run_log_is_incomplete_with_the_known_part(tmp_path):
    torn = json.dumps(_agent(3), sort_keys=True).encode()[:40]
    state_dir = _run(tmp_path, _state(launch_seq=3), [_agent(1), _agent(2)], tail=torn)
    launches = _card(state_dir)["launches"]
    assert launches["status"] == "incomplete"
    assert launches["agent"] == 2
    assert launches["reasons"] == [
        "the run log's last line is not terminated: it was cut",
        "1 line(s) that do not parse, not counted",
        "the state saved 3 agent launch intent(s) and the run log has 2 agent line(s): "
        "1 launch(es) left no line",
    ]
    assert _card(state_dir)["duration"]["status"] == "partial"


def test_more_logged_launches_than_intents_is_inconsistent(tmp_path):
    launches = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1), _agent(2)]))["launches"]
    assert launches["status"] == "inconsistent"


def test_another_runs_line_is_reported_and_not_counted(tmp_path):
    foreign = {**_agent(9), "run_id": "af-20261207T000000Z-other0"}
    launches = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1), foreign]))["launches"]
    assert (launches["status"], launches["agent"]) == ("complete", 1)
    assert launches["reasons"] == ["1 line(s) of another run, not counted"]


def test_a_line_that_names_no_run_leaves_the_log_incomplete(tmp_path):
    """PR #650 review 6234758203: a line without a run id may be this run's.

    ``RunLogger`` writes its run id on every line, so only a line naming
    another valid run id is foreign; a missing, empty or invalid one is
    counted apart and leaves the log, its duration and its cost incomplete.
    """
    unnamed = _agent(2)
    del unnamed["run_id"]
    lines = [unnamed, {**_agent(3), "run_id": ""}, {**_agent(4), "run_id": "../x"}]
    card = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1), *lines]))
    launches = card["launches"]
    assert (launches["status"], launches["agent"]) == ("incomplete", 1)
    assert launches["reasons"] == ["3 line(s) that name no run, not counted"]
    assert card["duration"]["status"] == "partial"


def test_a_corrupt_state_is_invalid_and_nothing_is_scored(tmp_path):
    state_dir = _run(tmp_path, _state(launch_seq=1), [_agent(1)])
    path = state_dir / "state.json"
    path.write_bytes(path.read_bytes().rstrip()[:-1])
    card = _card(state_dir)
    assert card["state"]["status"] == "invalid"
    assert "invalid JSON" in card["state"]["reasons"][0]
    assert card["run_id"] == "unknown"
    for key in ("controller_outcome", "verified_outcome", "rounds", "stops"):
        assert card[key]["value"] == "unknown"
    for key in ("launches", "duration", "cost"):
        assert card[key]["status"] == "unknown"


def test_an_older_protocol_is_unsupported_and_not_read(tmp_path):
    state_dir = _run(tmp_path, _state(launch_seq=1), [_agent(1)])
    path = state_dir / "state.json"
    data = json.loads(path.read_bytes())
    data["protocol_version"] = "22"
    path.write_text(json.dumps(data))
    card = _card(state_dir)
    assert card["state"]["status"] == "unsupported"
    assert card["state"]["support"] == "unsupported-older"
    assert card["state"]["protocol"] == "'22'"
    assert card["run_id"] == RUN
    assert card["launches"]["status"] == "unknown"
    assert "agent" not in card["launches"]


def test_a_directory_with_no_state_is_absent(tmp_path):
    (tmp_path / "empty").mkdir()
    card = _card(tmp_path / "empty")
    assert card["state"]["status"] == "absent"
    assert _card(tmp_path / "missing")["state"]["status"] == "absent"


def test_it_writes_nothing_and_the_same_inputs_give_the_same_output(tmp_path, capsys):
    state_dir = _run(
        tmp_path, _state(launch_seq=1), [_agent(1, provider_summary={"cost_micro_usd": 5})]
    )
    before = state_tree(tmp_path)
    assert run_scorecard.main(["--json", str(state_dir), str(state_dir)]) == 0
    first = capsys.readouterr().out
    assert run_scorecard.main(["--json", str(state_dir), str(state_dir)]) == 0
    assert capsys.readouterr().out == first
    assert state_tree(tmp_path) == before
    document = json.loads(first)
    assert document["protocol"] == "25"
    assert document["baseline"]["commit"] == "69bafe059201e718e251d3971888f105d626ce52"
    assert document["baseline"]["kind"] == "operational"
    assert len(document["runs"]) == 2
    assert run_scorecard.main([str(state_dir)]) == 0
    text = capsys.readouterr().out
    assert "not a pre-remediation baseline" in text
    assert f"run {RUN}" in text
    assert state_tree(tmp_path) == before


def test_a_run_log_that_is_a_link_is_not_followed(tmp_path):
    state_dir = _run(tmp_path, _state(launch_seq=1), None)
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps(_agent(1)) + "\n")
    logs = state_dir / "logs" / RUN
    logs.mkdir(parents=True)
    (logs / "events.jsonl").symlink_to(elsewhere)
    launches = _card(state_dir)["launches"]
    assert (launches["status"], launches["log"]) == ("unknown", "not-regular")


def test_a_line_of_no_established_producer_leaves_the_log_incomplete(tmp_path):
    """PR #650 review: it may be a launch that is in no count, duration or cost."""
    unknown = {"run_id": RUN, "phase": "REVIEW", "seq": 2}
    card = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1), unknown]))
    launches = card["launches"]
    assert (launches["status"], launches["unknown_producer"]) == ("incomplete", 1)
    assert launches["reasons"] == [
        "1 line(s) of this run whose producer is not established, not counted"
    ]
    assert card["duration"]["status"] == "partial"


def test_a_repeated_line_cannot_stand_in_for_a_lost_one(tmp_path):
    """PR #650 review: a copy of launch 1 in place of lost launch 2 kept the count equal.

    Each run log line is one step of the controller's sequence, so the copy
    is counted apart and the gap it hid shows; a command's line shares that
    sequence, so the agent lines' numbers need not be contiguous.
    """
    copy = _agent(1, provider_summary={"cost_micro_usd": 100})
    records = [copy, _command(2), dict(copy)]
    card = _card(_run(tmp_path, _state(launch_seq=2), records))
    launches = card["launches"]
    assert (launches["status"], launches["agent"], launches["repeated_seq"]) == (
        "inconsistent",
        1,
        1,
    )
    assert launches["reasons"] == [
        "1 line(s) repeat the step sequence number of an earlier line, not counted: "
        "the run log contradicts itself",
        "the state saved 2 agent launch intent(s) and the run log has 1 agent line(s): "
        "1 launch(es) left no line",
    ]
    assert card["cost"] == {"status": "partial", "micro_usd": 100, "reported_by": 1, "of": 1}
    # Agent lines 1 and 3, a command's line between them: complete, nothing repeated.
    clean = _card(
        _run(tmp_path / "clean", _state(launch_seq=2), [_agent(1), _command(2), _agent(3)])
    )
    assert (clean["launches"]["status"], clean["launches"]["repeated_seq"]) == ("complete", 0)


def test_a_line_without_a_step_number_cannot_stand_in_for_a_lost_one(tmp_path):
    """PR #650 review 6234107206: two unnumbered copies of launch 1 hid lost launch 2.

    Every line the controller writes carries ``seq``, so one without it is
    malformed: counted apart, never as a launch, a duration or a cost.
    """
    copy = _agent(1, provider_summary={"cost_micro_usd": 100})
    del copy["seq"]
    card = _card(_run(tmp_path, _state(launch_seq=2), [copy, dict(copy)]))
    launches = card["launches"]
    assert (launches["status"], launches["agent"]) == ("incomplete", 0)
    assert launches["reasons"] == [
        "2 line(s) with a field of an unexpected type or no step number, not counted",
        "the state saved 2 agent launch intent(s) and the run log has 0 agent line(s): "
        "2 launch(es) left no line",
    ]
    assert card["cost"]["status"] == "unknown"


def test_a_link_then_dotdot_names_the_directory_the_kernel_does(tmp_path, monkeypatch):
    """PR #650 review: ``link/../state`` is the link target's sibling, not ``link``'s.

    Collapsing ``..`` before following ``link`` read the other run.
    """
    other = _state(launch_seq=0, run_id="af-20261207T000000Z-000001")
    named = _state(launch_seq=0, run_id="af-20261207T000000Z-000002")
    for where, state in ((tmp_path / "state", other), (tmp_path / "actual" / "state", named)):
        where.mkdir(parents=True)
        save_state(state, where / "state.json")
    (tmp_path / "actual" / "child").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "actual" / "child")
    assert _card(tmp_path / "link" / ".." / "state")["run_id"] == named.run_id
    monkeypatch.chdir(tmp_path)
    assert _card(Path("link/../state"))["run_id"] == named.run_id
    # A link at the last component is still refused, through a resolved parent too.
    (tmp_path / "actual" / "lastlink").symlink_to(tmp_path / "actual" / "state")
    assert _card(Path("link/../lastlink"))["state"]["status"] == "invalid"


def test_a_missing_component_before_dotdot_names_no_directory(tmp_path, monkeypatch):
    """PR #650 review 6234107206: ``dangling/../state`` is no path to ``state``.

    The kernel cannot walk through a missing component or a file, so the
    scorecard does not collapse the ``..`` to the existing sibling either.
    """
    (tmp_path / "state").mkdir()
    save_state(_state(launch_seq=0), tmp_path / "state" / "state.json")
    (tmp_path / "dangling").symlink_to(tmp_path / "missing")
    (tmp_path / "file").write_text("")
    monkeypatch.chdir(tmp_path)
    assert _card(Path("state"))["run_id"] == RUN
    for given, status in (
        ("dangling/../state", "absent"),
        ("missing/../state", "absent"),
        ("file/../state", "invalid"),
    ):
        card = _card(Path(given))
        assert (card["state"]["status"], card["run_id"]) == (status, "unknown"), given


def test_a_relative_state_dir_is_read_and_named_as_given(tmp_path, monkeypatch):
    """PR #650 review: '.' has no name to open unless it is made absolute first."""
    state_dir = _run(tmp_path, _state(launch_seq=1), [_agent(1)])
    monkeypatch.chdir(state_dir)
    card = _card(Path("."))
    assert (card["state_dir"], card["state"]["status"]) == (".", "read")
    monkeypatch.chdir(state_dir.parent)
    assert _card(Path(".autoforge"))["state"]["status"] == "read"


def _namespace_state(tmp_path: Path, phase: Phase) -> Path:
    """A namespace's state directory: <common dir>/autoforge/scheduler/issues/7/state."""
    common = tmp_path / "repo" / ".git"
    state_dir = common / "autoforge" / "scheduler" / "issues" / "7" / "state"
    state_dir.mkdir(parents=True)
    save_state(_state(phase), state_dir / "state.json")
    return state_dir


def test_a_relative_path_to_a_namespace_is_seen_in_the_schedulers_view(tmp_path, monkeypatch):
    """PR #650 review: a short relative path has too few parents for the view."""
    state_dir = _namespace_state(tmp_path, Phase.UPDATE_EPIC)
    monkeypatch.chdir(state_dir.parents[2])
    outcome = _card(Path("issues/7/state"))["controller_outcome"]
    assert (outcome["outcome"], outcome["reasons"]) == ("handoff", [])


def test_a_hand_off_phase_in_an_unknown_view_is_unknown(tmp_path):
    """PR #650 review: a namespace copied elsewhere is either view; neither is guessed."""
    copied = tmp_path / "copy" / "state"
    copied.mkdir(parents=True)
    save_state(_state(Phase.UPDATE_EPIC), copied / "state.json")
    outcome = _card(copied)["controller_outcome"]
    assert outcome["outcome"] == "unknown"
    assert outcome["reasons"] == [
        "the directory may be a scheduler namespace's or a standalone run's, and the two views "
        "classify this phase apart: standalone in_progress, scheduler handoff"
    ]
    # A phase both views agree on keeps its outcome.
    save_state(_state(Phase.REVIEW), copied / "state.json")
    assert _card(copied)["controller_outcome"]["outcome"] == "in_progress"


# -- slices: the producer gates' slice facts (#624) -----------------------------------------


def _slice(
    seq: int,
    phase: str = "ANALYZE_EXECUTE",
    *,
    lines: int | None = 12,
    facts: dict | None = None,
    **meta,
) -> dict:
    """A ``<phase>-slice-facts`` line as the controller writes one (``slice_log_record``).

    ``facts`` replaces fields of the :class:`SliceFacts` the line is written
    from; ``meta`` overwrites the written metadata (a line the controller
    would not write).
    """
    files = [ChangedFile("src/app.py", "", "M", lines, 0, False)] if lines is not None else None
    read = SliceFacts(
        base=SHA_A,
        commit=SHA_B,
        labels_problem="",
        kind="",
        kind_problem="",
        size=measure(files) if files is not None else None,
        diff_problem="" if files is not None else "the diff could not be read",
        changed_paths=1 if files is not None else 0,
        violations=(),
    )
    read = replace(read, **(facts or {}))
    record = asdict(slice_log_record(read, _state(), phase, "2026-12-07T00:00:00+00:00"))
    record["seq"] = seq
    record["metadata"].update(meta)
    return record


def test_a_runs_slices_report_the_last_gate_and_the_largest_measure(tmp_path):
    records = [
        _agent(1, "ANALYZE_EXECUTE"),
        _slice(2, lines=40),
        _agent(3, "FIX"),
        _slice(4, "FIX", lines=12, contract="tests-only", paths_outside_contract=1),
    ]
    card = _card(_run(tmp_path, _state(launch_seq=2), records))
    # A slice line is the controller's own: no launch, so the log is whole.
    assert card["launches"]["status"] == "complete", card["launches"]["reasons"]
    assert card["launches"]["agent"] == 2
    found = card["slices"]
    assert (found["status"], found["reasons"]) == ("complete", [])
    assert found["budget"] == "shadow: reported, never enforced"
    assert (found["gates"], found["measured"], found["malformed"]) == (2, 2, 0)
    assert (found["max_budget_lines"], found["outside_contract"]) == (40, 1)
    last = found["last"]
    assert (last["phase"], last["base"], last["candidate"]) == ("FIX", SHA_A, SHA_B)
    assert (last["contract"], last["paths_outside_contract"]) == ("tests-only", 1)
    assert last["size"]["budget_lines"] == 12 and last["size"]["authored_added"] == 12
    assert "slices: " in run_scorecard.render(run_scorecard.scorecard([tmp_path / "run"]))


def test_a_run_with_no_slice_line_has_no_size_and_never_a_zero(tmp_path):
    card = _card(_run(tmp_path, _state(launch_seq=1), [_agent(1)]))
    found = card["slices"]
    assert (found["status"], found["gates"]) == ("unknown", 0)
    assert found["max_budget_lines"] == "unknown" and found["last"] == "unknown"
    assert "no slice line that reads" in found["reasons"][0]
    # And with no run log at all, the section says why, like the others.
    absent = _card(_run(tmp_path / "absent", _state(), None))["slices"]
    assert absent["status"] == "unknown" and "absent" in absent["reasons"][0]


def test_a_gate_that_could_not_read_its_diff_has_an_unknown_size(tmp_path):
    records = [_agent(1, "ANALYZE_EXECUTE"), _slice(2, lines=None), _slice(3, lines=7)]
    found = _card(_run(tmp_path, _state(launch_seq=1), records))["slices"]
    assert (found["status"], found["gates"], found["measured"]) == ("partial", 2, 1)
    assert found["max_budget_lines"] == 7
    assert "1 producer gate(s) could not read the candidate's diff" in found["reasons"][0]
    unread = _card(
        _run(tmp_path / "one", _state(launch_seq=1), [_agent(1), _slice(2, lines=None)])
    )["slices"]
    assert unread["max_budget_lines"] == "unknown"
    assert (unread["last"]["size"], unread["last"]["paths_outside_contract"]) == (
        "unknown",
        "unknown",
    )
    assert unread["last"]["size_problem"] == "the diff could not be read"


def test_a_slice_line_that_is_not_the_controllers_is_malformed_and_not_counted(tmp_path):
    whole = _slice(2)["metadata"]["size"]
    malformed = [
        _slice(2, candidate="not-a-commit"),
        _slice(3, budget="enforced"),
        _slice(4, contract="feature"),
        _slice(5, paths_outside_contract=-1),
        _slice(6, changed_paths=True),
        _slice(7, size={**whole, "budget_lines": "12"}),
        _slice(8, size={"budget_lines": 0}),
        _slice(9, size_problem=None),
        _slice(10, base="main"),
    ]
    records = [_agent(1, "ANALYZE_EXECUTE"), *malformed, _slice(11, lines=3)]
    found = _card(_run(tmp_path, _state(launch_seq=1), records))["slices"]
    assert (found["status"], found["gates"], found["malformed"]) == ("partial", 1, len(malformed))
    assert found["max_budget_lines"] == 3
    assert (
        f"{len(malformed)} slice line(s) whose metadata is not what the controller"
        in (found["reasons"][0])
    )


def test_a_contract_the_gate_could_not_decide_is_unknown_never_none(tmp_path):
    """Unread or conflicting labels: the contract and the paths outside it are unknown (R2-F1)."""
    kind, conflict = contract_kind(["autoforge:tests-only", "autoforge:docs-only"])
    assert (kind, bool(conflict)) == ("", True)
    undecided = {
        "unread": {"labels_problem": "HTTP 404: Not Found"},
        "conflicting": {"kind_problem": conflict},
    }
    for name, fields in undecided.items():
        records = [_agent(1, "ANALYZE_EXECUTE"), _slice(2, lines=9, facts=fields)]
        state_dir = _run(tmp_path / name, _state(launch_seq=1), records)
        found = _card(state_dir)["slices"]
        last = found["last"]
        assert (last["contract"], last["paths_outside_contract"]) == ("unknown", "unknown"), name
        assert last["contract_problem"] == next(iter(fields.values()))
        # The diff was read: its size and changed paths are known all the same.
        assert (last["size"]["budget_lines"], last["changed_paths"]) == (9, 1)
        assert found["max_budget_lines"] == 9
        # The summary says the contract was not assessed: never complete, never 0 outside.
        assert found["status"] == "partial", name
        assert (found["contract_unknown"], found["outside_contract"]) == (1, 0)
        assert found["reasons"] == [
            "1 producer gate(s) could not decide the issue's path contract (its labels were "
            "not read, or name two kinds): their contract and paths outside it are unknown"
        ]
        assert "contract_unknown=1" in run_scorecard.render(run_scorecard.scorecard([state_dir]))
    # A decided contract keeps its outcome, and no gate is counted unknown.
    decided = _card(
        _run(
            tmp_path / "decided",
            _state(launch_seq=1),
            [_agent(1), _slice(2, facts={"kind": "refactor"})],
        )
    )["slices"]
    assert (decided["status"], decided["contract_unknown"]) == ("complete", 0)
    assert (decided["last"]["contract"], decided["last"]["paths_outside_contract"]) == (
        "refactor",
        0,
    )


def test_a_contract_line_the_controller_would_not_write_is_malformed(tmp_path):
    """A kind beside a contract problem, or paths outside no contract, is not the controller's."""
    malformed = [
        _slice(2, facts={"labels_problem": "HTTP 404"}, contract="tests-only"),
        _slice(3, facts={"kind_problem": "two kinds"}, paths_outside_contract=1),
        _slice(4, paths_outside_contract=2),
    ]
    records = [_agent(1, "ANALYZE_EXECUTE"), *malformed, _slice(5)]
    found = _card(_run(tmp_path, _state(launch_seq=1), records))["slices"]
    assert (found["gates"], found["malformed"], found["contract_unknown"]) == (1, 3, 0)
    assert found["last"]["contract"] == "none"


def test_slices_of_an_incomplete_run_log_are_partial(tmp_path):
    records = [_agent(1, "ANALYZE_EXECUTE"), _slice(2)]
    found = _card(_run(tmp_path, _state(launch_seq=3), records))["slices"]
    assert found["status"] == "partial" and found["max_budget_lines"] == 12
    assert found["reasons"] == ["the run log is incomplete: a producer gate's line may be missing"]


def test_the_scorecard_reads_the_line_a_real_producer_gate_writes(tmp_state_dir):
    """End to end: the engine's own gate writes the line the scorecard reads."""
    gh = FakeGitHub()
    eng = make_engine(tmp_state_dir, implement, github=gh, origin=True)
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    assert eng.step().next_phase == "REVIEW"
    card = _card(tmp_state_dir)
    assert card["launches"]["status"] == "complete", card["launches"]["reasons"]
    found = card["slices"]
    assert (found["status"], found["gates"], found["malformed"]) == ("complete", 1, 0)
    last = found["last"]
    assert (last["phase"], last["contract"]) == ("ANALYZE_EXECUTE", "none")
    assert last["candidate"] == eng.origin.head("autoforge/2")
    assert last["base"] == eng.origin.head("main")
    # The scripted implementer's commit is empty: a size of no file is a read size.
    assert last["size"]["files"] == 0 and found["max_budget_lines"] == 0
