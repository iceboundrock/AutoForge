"""#454: a REVIEW/FIX loop whose findings keep recurring as one failure class stops.

``loop_guard.class_recurrence_reason`` reads the reviewers' root-cause links
(``same_root_cause_as``, #452) and the FIX resolutions kept per round (#453).
A chain of blocking findings with a member in each of the last
``workflow.stagnation_class_rounds`` consecutive rounds with findings, whose
earlier members FIX resolved ``fixed``, one of them in class mode (#455),
stops the loop: BLOCKED (``review-failure-class-recurring``) below
``review.replan.soft_threshold``, a replan trigger at or after it.

The pure fixtures are shaped like the two PRs the issue cites:
Lychee-Technology/forma#801 (one SQL-scanner class raised again every
round, the links its reviewers wrote in prose made explicit) and
Lychee-Technology/forma#719 (new, unlinked findings each round, converging
clean at round 6).
"""

from __future__ import annotations

import re

import pytest

from autoforge.config import load_config_file
from autoforge.errors import ConfigurationError, StateError
from autoforge.loop_guard import (
    RESULT_CLEAN,
    RESULT_NEEDS_FIX,
    RESULT_STALE,
    class_recurrence_reason,
    review_record,
    with_fix_resolutions,
)
from autoforge.result_parser import MIN_RATIONALE_CHARS
from autoforge.state import load_state
from autoforge.stop_classification import StopReasonCode
from autoforge.transitions import Phase
from tests.conftest import (
    PR,
    FakeGitHub,
    block,
    fix_commit,
    fix_payload,
    fixed,
    implement,
    make_engine,
    reviewed_head_in,
)
from tests.test_engine import review_payload

SPELLINGS = {
    1: "the scanner misses a lower-case `select`",
    2: "the scanner misses `SELECT` split across a line break",
    3: "the scanner misses a quoted identifier before `FROM`",
    4: "the scanner misses a CTE (`WITH ... SELECT`)",
    5: "the scanner misses a comment between `SELECT` and its column list",
    6: "the scanner misses `select` inside a string-built query",
}
MECHANISM = (
    "Replaced the token list with a parse of the statement through the SQL grammar, so every "
    "spelling the database accepts reaches the same check."
)
assert len(MECHANISM) >= MIN_RATIONALE_CHARS


def commit(rnd: int) -> str:
    return f"{rnd:x}" * 40


def finding(fid: str, text: str, *links: str, cls: str = "blocked") -> dict:
    out = {
        "id": fid,
        "classification": cls,
        "title": "SQL text the scanner does not recognise",
        "location": "internal/sqlscan/scan.go:40",
        "required_resolution": text,
    }
    if links:
        out["same_root_cause_as"] = list(links)
    return out


def scanner_finding(rnd: int, *links: str, cls: str = "blocked") -> dict:
    return finding(f"R{rnd}-F1", f"{SPELLINGS[rnd]}: cover it.", *links, cls=cls)


def history_of(rounds: list[tuple[str, list[dict], list[dict] | None]]) -> list[dict]:
    """``review_history`` from ``(result, findings, fix resolutions or None)`` per round."""
    history: list[dict] = []
    for rnd, (result, findings, resolutions) in enumerate(rounds, start=1):
        history.append(review_record(rnd, commit(rnd - 1 or 15), result, findings))
        if resolutions is not None:
            history = with_fix_resolutions(history, rnd, resolutions)
    return history


def fixed_in(rnd: int, *ids: str, rationale: str = "") -> list[dict]:
    extra = {"rationale": rationale} if rationale else {}
    return [
        {"finding_id": fid, "resolution": "fixed", "commit_sha": commit(rnd), **extra}
        for fid in ids
    ]


def forma_801(rounds: int = 3) -> list[dict]:
    """Each round's scanner finding linked to the previous round's, every one fixed.

    The FIX of round 2 runs in class mode (R2-F1 links R1-F1, resolved
    ``fixed``); the latest round's FIX has not run.
    """
    spec: list[tuple[str, list[dict], list[dict] | None]] = []
    for rnd in range(1, rounds + 1):
        links = (f"R{rnd - 1}-F1",) if rnd > 1 else ()
        resolutions = (
            fixed_in(rnd, f"R{rnd}-F1", rationale=MECHANISM if rnd > 1 else "")
            if rnd < rounds
            else None
        )
        spec.append((RESULT_NEEDS_FIX, [scanner_finding(rnd, *links)], resolutions))
    return history_of(spec)


# -- the rule ------------------------------------------------------------------------


def test_the_forma_801_history_stops_after_round_3_naming_the_chain():
    assert class_recurrence_reason(forma_801(2), 3) == ""
    reason = class_recurrence_reason(forma_801(3), 3)
    assert reason.startswith("review rounds 1, 2, 3 each raised a blocking finding of one failure")
    assert "R3-F1 is linked (same_root_cause_as) to R1-F1, R2-F1" in reason
    assert f"R1-F1 in {commit(1)[:12]}; R2-F1 in {commit(2)[:12]}" in reason
    assert "the FIX of round 2 (R2-F1) was asked to change the mechanism" in reason
    assert "workflow.stagnation_class_rounds=3" in reason


def test_no_window_fires_before_a_class_mode_fix_was_reviewed():
    """Round 2's FIX is the first in class mode, so even a window of 2 waits
    for round 3; 0 disables the rule."""
    assert class_recurrence_reason(forma_801(2), 2) == ""
    assert class_recurrence_reason(forma_801(3), 2).startswith("review rounds 2, 3 ")
    assert class_recurrence_reason(forma_801(3), 0) == ""
    assert class_recurrence_reason(forma_801(3), 4) == ""


def test_the_forma_719_shape_never_fires():
    """New findings every round, no links, clean at round 6."""
    spec: list[tuple[str, list[dict], list[dict] | None]] = []
    for rnd in range(1, 6):
        findings = [finding(f"R{rnd}-F{n}", f"round {rnd} demand {n}") for n in (1, 2)]
        spec.append((RESULT_NEEDS_FIX, findings, fixed_in(rnd, f"R{rnd}-F1", f"R{rnd}-F2")))
    spec.append((RESULT_CLEAN, [], None))
    history = history_of(spec)
    for upto in range(1, len(history) + 1):
        for window in (2, 3):
            assert class_recurrence_reason(history[:upto], window) == ""


def test_a_clean_round_breaks_the_chain_and_the_streak_starts_again():
    """Rounds 1-2 linked, round 3 clean, rounds 4-6 linked back to round 2."""
    spec: list[tuple[str, list[dict], list[dict] | None]] = [
        (RESULT_NEEDS_FIX, [scanner_finding(1)], fixed_in(1, "R1-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(2, "R1-F1")], fixed_in(2, "R2-F1")),
        (RESULT_CLEAN, [], None),
        (RESULT_NEEDS_FIX, [scanner_finding(4, "R2-F1")], fixed_in(4, "R4-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(5, "R4-F1")], fixed_in(5, "R5-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(6, "R5-F1")], None),
    ]
    history = history_of(spec)
    for upto in range(1, 6):
        assert class_recurrence_reason(history[:upto], 3) == "", upto
    reason = class_recurrence_reason(history, 3)
    assert reason.startswith("review rounds 4, 5, 6")
    assert "the FIX of round 4 (R4-F1)" in reason


def test_a_stale_round_breaks_the_streak():
    history = forma_801(3)
    history[1] = review_record(2, commit(1), RESULT_STALE, [scanner_finding(2, "R1-F1")])
    assert class_recurrence_reason(history, 3) == ""
    assert class_recurrence_reason(history, 2) == ""


@pytest.mark.parametrize("cls", ["non-blocked", "nit"])
def test_a_link_whose_finding_is_not_blocking_does_not_count(cls):
    """Neither as the round's member nor as a step of the chain to an older one."""
    history = forma_801(3)
    history[1] = with_fix_resolutions(
        [
            *history[:1],
            review_record(2, commit(1), RESULT_NEEDS_FIX, [scanner_finding(2, "R1-F1", cls=cls)]),
        ],
        2,
        fixed_in(2, "R2-F1", rationale=MECHANISM),
    )[1]
    assert class_recurrence_reason(history, 3) == ""
    # The latest round's own finding must be blocking too.
    latest = forma_801(3)
    latest[2] = review_record(
        3, commit(2), RESULT_NEEDS_FIX, [scanner_finding(3, "R2-F1", cls=cls)]
    )
    assert class_recurrence_reason(latest, 3) == ""


@pytest.mark.parametrize(
    "resolution",
    [
        {
            "finding_id": "R2-F1",
            "resolution": "follow_up_created",
            "follow_up_issue_url": "https://github.com/o/r/issues/9",
        },
        {"finding_id": "R2-F1", "resolution": "no_change_with_rationale"},
    ],
)
def test_a_chain_whose_earlier_finding_was_not_fixed_does_not_count(resolution):
    history = forma_801(3)
    history[1] = with_fix_resolutions(history[:2], 2, [resolution])[1]
    assert class_recurrence_reason(history, 3) == ""


def test_a_round_whose_fix_is_not_recorded_never_counts_as_fixed():
    history = forma_801(3)
    history[1] = {k: v for k, v in history[1].items() if not k.startswith("fix_resolutions")}
    assert class_recurrence_reason(history, 3) == ""
    # Protocol 22's mark for a round whose FIX was unknown is refused under
    # protocol 23 (#637), never read as "not fixed".
    history[1]["fix_resolutions_unknown"] = True
    with pytest.raises(StateError, match="fix_resolutions_unknown"):
        class_recurrence_reason(history, 3)


def test_no_fix_in_the_window_ran_in_class_mode_so_the_rule_waits():
    """R3-F1 links R1-F1 and R2-F1 directly, but neither earlier finding was
    linked to a fixed one when its FIX ran: no fixer was asked to change the
    mechanism yet."""
    spec: list[tuple[str, list[dict], list[dict] | None]] = [
        (RESULT_NEEDS_FIX, [scanner_finding(1)], fixed_in(1, "R1-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(2)], fixed_in(2, "R2-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(3, "R1-F1", "R2-F1")], None),
    ]
    assert class_recurrence_reason(history_of(spec), 3) == ""


def test_the_chain_needs_a_member_in_every_round_of_the_window():
    """R3-F1 links R1-F1 only: round 2 raised something unrelated."""
    spec: list[tuple[str, list[dict], list[dict] | None]] = [
        (RESULT_NEEDS_FIX, [scanner_finding(1)], fixed_in(1, "R1-F1")),
        (RESULT_NEEDS_FIX, [finding("R2-F1", "rename a test")], fixed_in(2, "R2-F1")),
        (RESULT_NEEDS_FIX, [scanner_finding(3, "R1-F1")], None),
    ]
    assert class_recurrence_reason(history_of(spec), 3) == ""


def test_a_history_without_links_behaves_as_before():
    history = forma_801(4)
    for entry in history:
        for f in entry["findings"]:
            f.pop("same_root_cause_as", None)
    assert class_recurrence_reason(history, 3) == ""


# -- the configuration ---------------------------------------------------------------


def _load(tmp_path, body: str):
    path = tmp_path / "autoforge.yaml"
    path.write_text(body)
    return load_config_file(path)


def test_the_default_is_3(tmp_path):
    assert _load(tmp_path, "version: 1\n").workflow.stagnation_class_rounds == 3


@pytest.mark.parametrize("value", [0, 2, 5])
def test_the_configuration_accepts_0_and_2_or_more(tmp_path, value):
    cfg = _load(tmp_path, f"version: 1\nworkflow:\n  stagnation_class_rounds: {value}\n")
    assert cfg.workflow.stagnation_class_rounds == value


@pytest.mark.parametrize("value", [1, -1])
def test_the_configuration_rejects_1_and_negatives(tmp_path, value):
    with pytest.raises(
        ConfigurationError, match=r"stagnation_class_rounds.*0 .rule disabled. or >= 2"
    ):
        _load(tmp_path, f"version: 1\nworkflow:\n  stagnation_class_rounds: {value}\n")


# -- the engine: routing below and at the replan threshold ---------------------------


def _class_loop_agent(gh: FakeGitHub, findings_for_round, seen: list[str], pushed: list[str]):
    """ANALYZE_EXECUTE / REVIEW / FIX over FakeGitHub, every finding fixed with its commit.

    The fixer names the change of mechanism in each rationale, so a FIX in
    class mode is accepted on its first reply.
    """
    rounds = {"n": 0}

    def agent(req):
        seen.append(req.phase)
        if req.phase == "ANALYZE_EXECUTE":
            return implement(req)
        if req.phase == "REVIEW":
            rounds["n"] += 1
            return block(
                review_payload(rounds["n"], gh.prs[PR].head_sha, findings_for_round(rounds["n"]))
            )
        if req.phase == "FIX":
            ids = re.findall(r"^- (R\d+-F\d+) \[", req.prompt, re.M)
            new = fix_commit(req, f"Fix round {rounds['n']} (#2)")
            pushed.append(new)
            resolutions = [fixed(i, commit_sha=new, rationale=MECHANISM) for i in ids]
            return block(fix_payload(reviewed_head_in(req.prompt), new, resolutions))
        raise AssertionError(f"unexpected call {req.phase}")

    return agent


def _linked_scanner_rounds(rnd: int) -> list[dict]:
    links = (f"R{rnd - 1}-F1",) if rnd > 1 else ()
    return [scanner_finding(rnd, *links)]


def _engine(tmp_state_dir, findings_for_round):
    gh = FakeGitHub()
    seen: list[str] = []
    pushed: list[str] = []
    eng = make_engine(
        tmp_state_dir,
        _class_loop_agent(gh, findings_for_round, seen, pushed),
        github=gh,
        origin=True,
    )
    return eng, gh, seen, pushed


def test_below_the_soft_threshold_forma_801_blocks_after_round_3(tmp_state_dir):
    eng, gh, seen, pushed = _engine(tmp_state_dir, _linked_scanner_rounds)
    assert eng.config.review.replan.soft_threshold > 3
    outcomes = eng.run(max_steps=50)
    assert [o.next_phase for o in outcomes] == [
        "ANALYZE_EXECUTE",
        "REVIEW",
        "FIX",
        "REVIEW",
        "FIX",
        "REVIEW",
        "BLOCKED",
    ]
    # No third FIX: the loop stops for a human instead.
    assert seen.count("FIX") == 2
    s = load_state(eng.paths.state_file)
    assert s.phase == Phase.BLOCKED and s.review_round == 3
    assert s.stop_code == StopReasonCode.REVIEW_FAILURE_CLASS_RECURRING.value
    assert outcomes[-1].stop is not None
    assert outcomes[-1].stop.code is StopReasonCode.REVIEW_FAILURE_CLASS_RECURRING
    assert "review rounds 1, 2, 3 each raised a blocking finding" in s.block_reason
    assert "R3-F1 is linked (same_root_cause_as) to R1-F1, R2-F1" in s.block_reason
    assert f"R1-F1 in {pushed[0][:12]}; R2-F1 in {pushed[1][:12]}" in s.block_reason
    assert s.open_findings[0]["id"] == "R3-F1"
    assert gh.prs[PR].state == "OPEN" and gh.closed_prs == [] and gh.merges == []
    assert s.replan_transaction == {}


def test_at_the_soft_threshold_the_verdict_is_a_replan_trigger(tmp_state_dir):
    eng, gh, seen, _ = _engine(tmp_state_dir, _linked_scanner_rounds)
    eng.config.review.replan.soft_threshold = 3
    eng._save()
    outcomes = eng.run(max_steps=7)
    assert seen.count("FIX") == 2
    assert outcomes[-1].next_phase == "REPLAN_REEXECUTE"
    s = load_state(eng.paths.state_file)
    escalation = s.replan_transaction["escalation"]
    assert escalation["trigger"] == "workflow_stagnation"
    assert "R3-F1 is linked (same_root_cause_as)" in escalation["workflow_stagnation_reason"]
    assert s.phase == Phase.REPLAN_REEXECUTE and gh.prs[PR].state == "OPEN"


def test_at_the_soft_threshold_with_replan_disabled_the_loop_still_blocks(tmp_state_dir):
    eng, _, _, _ = _engine(tmp_state_dir, _linked_scanner_rounds)
    eng.config.review.replan.soft_threshold = 3
    eng.config.review.replan.enabled = False
    eng._save()
    eng.run(max_steps=50)
    s = load_state(eng.paths.state_file)
    assert s.phase == Phase.BLOCKED
    assert s.stop_code == StopReasonCode.REVIEW_FAILURE_CLASS_RECURRING.value


def test_the_recurring_resolution_rules_come_first(tmp_state_dir):
    """Identical demands every round, linked as well: still review-stagnation."""
    eng, _, _, _ = _engine(
        tmp_state_dir,
        lambda rnd: [
            finding(f"R{rnd}-F1", "cover every spelling", *((f"R{rnd - 1}-F1",) if rnd > 1 else ()))
        ],
    )
    eng.run(max_steps=50)
    s = load_state(eng.paths.state_file)
    assert s.review_round == 2 and s.stop_code == StopReasonCode.REVIEW_STAGNATION.value


def test_disabled_the_rule_leaves_the_linked_loop_to_the_cap(tmp_state_dir):
    eng, _, _, _ = _engine(tmp_state_dir, _linked_scanner_rounds)
    eng.config.workflow.stagnation_class_rounds = 0
    eng.config.workflow.max_review_rounds = 4
    eng.config.review.replan.hard_threshold = 4
    eng.config.review.replan.soft_threshold = 4
    eng.config.review.replan.enabled = False
    eng._save()
    eng.run(max_steps=50)
    s = load_state(eng.paths.state_file)
    assert s.review_round == 4 and s.stop_code == StopReasonCode.REVIEW_ROUND_CAP.value


def test_the_forma_719_shape_converges_clean_at_round_6(tmp_state_dir):
    def rounds(rnd: int) -> list[dict]:
        return [] if rnd == 6 else [finding(f"R{rnd}-F1", f"round {rnd} demand")]

    eng, _, seen, _ = _engine(tmp_state_dir, rounds)
    outcomes = eng.run(max_steps=50)
    assert outcomes[-1].next_phase == "READY_FOR_MERGE"
    assert seen.count("FIX") == 5
