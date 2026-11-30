"""The run scorecard and the pre-remediation baseline (#617): ``tests/run_scorecard.py``.

Synthetic runs, each a state directory as the controller leaves one (a state
file, a run log, its step directories), and the recorded fixture baseline of
``docs/inner-loop-baseline.md``. The scorecard reads only typed fields, keeps
#318's provenance (a figure a launch did not report, or a line the run log
lost, is ``unknown`` with its known part apart, never zero), counts each run
once, and writes nothing but the HTML file it is told to, outside what it
reads.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path

import pytest

from autoforge.loop_guard import RESULT_CLEAN, RESULT_NEEDS_FIX, review_record, with_fix_resolutions
from autoforge.runlog import ExecutionRecord
from autoforge.state import AutoForgeState, save_state
from autoforge.transitions import Phase
from tests import run_scorecard
from tests.conftest import EPIC, ISSUE, state_tree

PR = "https://github.com/owner/repo/pull/7"
OTHER_PR = "https://github.com/owner/repo/pull/8"
DOC = run_scorecard.REPO / "docs" / "inner-loop-baseline.md"
HEAD = "a" * 40
FINDING = {
    "id": "R1-F1",
    "classification": "blocked",
    "title": "t",
    "location": "x.py:1",
    "required_resolution": "r",
}
FIXED = [{"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": "b" * 40}]


def _history(*, fixed: list[dict] | None = None, clean_round_2: bool = False) -> list[dict]:
    """The ``review_history`` the controller records: round 1 asked for a fix, recorded
    with that FIX's resolutions once the controller completed it (``fixed``)."""
    history = [review_record(1, HEAD, RESULT_NEEDS_FIX, [FINDING])]
    if fixed is not None:
        history = with_fix_resolutions(history, 1, fixed)
    if clean_round_2:
        history.append(review_record(2, "b" * 40, RESULT_CLEAN, []))
    return history


def _id(name: str) -> str:
    return f"af-20261130T000000Z-{name}"


def _stamp(second: int) -> str:
    return f"2026-11-30T00:{second // 60:02d}:{second % 60:02d}+00:00"


class Run:
    """One state directory: a state file and a run log whose lines have their step dirs."""

    def __init__(self, root: Path, name: str, phase: Phase, **kw) -> None:
        self.run_id = _id(name)
        self.state_dir = root / name / ".autoforge"
        self.state_dir.mkdir(parents=True)
        self.logs = self.state_dir / "logs" / self.run_id
        self.logs.mkdir(parents=True)
        self.seq = 0
        self.lines: list[dict] = []
        state = AutoForgeState(
            run_id=self.run_id,
            repository="owner/repo",
            epic_url=EPIC,
            current_issue_url=ISSUE,
            phase=phase,
            created_at=_stamp(0),
            updated_at=_stamp(0),
            **kw,
        )
        save_state(state, self.state_dir / "state.json")

    def add(self, phase: str, began: int | None, ended: int | None, **kw) -> dict:
        self.seq += 1
        attempt = kw.get("attempt", 1)
        step = self.logs / f"{self.seq:03d}-{phase.lower()}-{attempt}"
        step.mkdir()
        record = asdict(
            ExecutionRecord(
                run_id=self.run_id,
                seq=self.seq,
                phase=phase,
                issue_url=ISSUE,
                started_at=_stamp(began) if began is not None else "",
                finished_at=_stamp(ended) if ended is not None else "",
                log_dir=str(step),
                **kw,
            )
        )
        self.lines.append(record)
        self.write()
        return record

    def agent(self, phase: str, began: int, ended: int, *, cost: int | None = 1000, **kw):
        summary = {} if cost is None else {"cost_micro_usd": cost}
        return self.add(
            phase, began, ended, profile="p", provider="claude", provider_summary=summary, **kw
        )

    def command(self, phase: str, began: int, ended: int) -> dict:
        return self.add(
            phase,
            began,
            ended,
            profile="(controller candidate validation command)",
            timeout_seconds=60,
            command=["make", "check"],
        )

    def unblock(self, at: int, applied: bool = True) -> dict:
        return self.add(
            "BLOCKED-unblock",
            at,
            at,
            profile="(operator unblock; no agent)",
            metadata={"applied": applied},
        )

    def settle(self, phase: str, at: int, launch: dict, outcome: str) -> dict:
        """The step's own record of what became of the reply ``launch`` delivered (#479)."""
        return self.add(
            f"{phase}-delivered-result",
            at,
            at,
            profile="(the reply a failed launch delivered; no agent)",
            delivered_result={
                "outcome": outcome,
                "launch_step": Path(launch["log_dir"]).name,
                "kept_across_restart": False,
                "applied_before_restart": False,
            },
        )

    def write(self) -> None:
        data = "".join(json.dumps(line, sort_keys=True) + "\n" for line in self.lines)
        (self.logs / "events.jsonl").write_text(data)


def _score(*paths: Path) -> dict:
    cards, corpus = run_scorecard.read_scorecards(paths)
    return run_scorecard.summarize(cards, corpus)


def _loop_run(tmp_path: Path) -> Run:
    """ANALYZE_EXECUTE, a REVIEW that asks for a fix, a failed FIX and its relaunch, a
    clean REVIEW, two validation commands and an unblock, ending READY_FOR_MERGE."""
    unblocked = {
        "at": _stamp(170),
        "reason": "retry",
        "block_reason": "FIX failed",
        "phase": "FIX",
        "detail": "",
    }
    # The state's history holds the unblock the run log records, as the engine's does.
    # The state's history holds the rounds the controller recorded: round 1 with the FIX
    # it applied, and the clean round 2.
    run = Run(
        tmp_path,
        "loop",
        Phase.READY_FOR_MERGE,
        unblock_history=[unblocked],
        current_pr_url=PR,
        review_round=2,
        review_history=_history(fixed=FIXED, clean_round_2=True),
    )
    run.agent("ANALYZE_EXECUTE", 0, 100, parsed_result={"status": "success"})
    run.command("ANALYZE_EXECUTE-candidate-validation", 100, 110)
    run.agent(
        "REVIEW",
        110,
        150,
        pr_url=PR,
        review_round=0,
        parsed_result={"status": "success", "needs_fix_round": True},
    )
    run.agent("FIX", 150, 160, pr_url=PR, review_round=1, exit_code=1, error="exited 1")
    run.unblock(170)
    run.agent(
        "FIX",
        180,
        200,
        pr_url=PR,
        review_round=1,
        attempt=2,
        parsed_result={"status": "success", "resolutions": FIXED},
    )
    run.command("FIX-candidate-validation", 200, 215)
    run.agent(
        "REVIEW",
        215,
        245,
        pr_url=PR,
        review_round=1,
        parsed_result={"status": "success", "needs_fix_round": False},
    )
    return run


def test_a_run_is_scored_from_its_typed_fields(tmp_path):
    run = _loop_run(tmp_path)
    summary = _score(tmp_path)
    (card,) = summary["run_cards"]
    assert card["run_id"] == run.run_id
    assert (card["outcome"], card["verdict"], card["issues"]) == (
        "ready_for_merge",
        "succeeded",
        1,
    )

    def measured(value: int) -> dict:
        return {"value": value, "provenance": "measured"}

    assert card["churn"] == {
        "review_rounds": measured(2),
        "review_rounds_needing_fix": measured(1),
        "fix_rounds": measured(1),
        "launches": measured(5),
        "relaunches": measured(1),
        "corrections": measured(0),
        "failed_launches": measured(1),
        "timeouts": measured(0),
        "launches_by_phase": {
            "ANALYZE_EXECUTE": measured(1),
            "FIX": measured(2),
            "REVIEW": measured(2),
        },
    }
    # The unblock is an operator's action, no launch: a block ended by a human.
    assert card["blocks"] == {
        "unblocks_applied": measured(1),
        "ends_blocked": False,
        "blocked_stops": measured(1),
        "stop_code": "",
    }
    agent, feedback = card["latency"]["agent_seconds"], card["latency"]["feedback_seconds"]
    assert agent == {
        "launches": 5,
        "timed": 5,
        "value": 100 + 40 + 10 + 20 + 30,
        "provenance": "measured",
        "median": 30,
        "max": 100,
    }
    assert (feedback["value"], feedback["launches"], feedback["max"]) == (25, 2, 15)
    # From the state's creation to the last thing on record: the last launch's end, or
    # the state's last save (save_state stamps it now) when that is later.
    wall = card["latency"]["wall_clock_seconds"]
    assert wall["provenance"] == "measured" and wall["value"] >= 245
    assert card["cost"]["cost_usd"] == {
        "value": pytest.approx(0.005),
        "provenance": "measured",
        "reported": 5,
        "launches": 5,
    }
    # No provider reports context tokens: unknown, never zero.
    assert card["cost"]["context_tokens"]["value"] is None
    assert card["cost"]["context_tokens"]["reported"] == 0
    assert card["log"] == {"complete": True, "problems": []} and not card["incomplete"]
    assert summary["success"]["rate"] == 1.0
    assert summary["blocks"]["blocked_stops"]["total_measured"] == 1
    assert summary["blocks"]["runs_with_a_block"] == 1
    assert summary["blocks"]["runs_with_a_block_unknown"] == 0
    text = run_scorecard.render(summary)
    assert re.search(
        r"rework +relaunches: 1; corrections: 0; failed launches: 1; timeouts: 0", text
    )
    assert re.search(r"manual BLOCKED stops +1 \(ended by unblock: 1; still blocked: 0\)", text)


def _known(measure: dict) -> int | tuple[str, int]:
    """A count measure's value, or ``("unknown", known part)``."""
    if measure["value"] is not None:
        return measure["value"]
    return ("unknown", measure["known_part"])


def _rounds(card: dict) -> dict:
    """Each round measure's value, or ``("unknown", known part)``."""
    return {key: _known(card["churn"][key]) for key in run_scorecard.ROUND_MEASURES}


def _launches(card: dict) -> dict:
    """Each launch count's value, or ``("unknown", known part)``, by phase included."""
    return {key: _known(card["churn"][key]) for key in run_scorecard.LAUNCH_MEASURES} | {
        phase: _known(m) for phase, m in card["churn"]["launches_by_phase"].items()
    }


def _noisy_launches(run: Run, pr: str = PR) -> None:
    """REVIEW and FIX launches of every shape a launch ends in: a blocked and a failure
    status, a partial FIX, a reply a failed launch delivered and its settlements (#479),
    a refused reply, a relaunch, a clean exit. None of them is a round (#617)."""
    needs_fix = {"status": "success", "needs_fix_round": True}
    fixed = {"status": "success", "resolutions": FIXED}
    provisional = {"outcome": "provisional", "process_end": "killed", "limit": "idle"}
    run.agent("REVIEW", 0, 10, pr_url=pr, review_round=0, parsed_result=needs_fix)
    run.agent("REVIEW", 10, 20, pr_url=pr, review_round=0, attempt=2, parsed_result=needs_fix)
    run.agent(
        "REVIEW",
        20,
        30,
        pr_url=pr,
        review_round=0,
        parsed_result={"status": "blocked", "needs_fix_round": True},
    )
    run.agent(
        "FIX", 30, 40, pr_url=pr, review_round=1, parsed_result={"status": "failure", "m": "m"}
    )
    run.agent(
        "FIX",
        40,
        50,
        pr_url=pr,
        review_round=1,
        parsed_result={"status": "blocked", "message": "m", "unresolved": []},
    )
    delivered = run.agent(
        "FIX",
        50,
        60,
        pr_url=pr,
        review_round=1,
        timed_out=True,
        parsed_result=fixed,
        delivered_result=provisional,
    )
    run.settle("FIX", 61, delivered, "accepted")
    run.agent(
        "FIX",
        70,
        80,
        pr_url=pr,
        review_round=1,
        exit_code=1,
        parsed_result=fixed,
        delivered_result={"outcome": "refused", "reason": "checks"},
    )
    run.agent("FIX", 80, 90, pr_url=pr, review_round=1, attempt=2, parsed_result=fixed)


def test_a_round_is_what_the_final_state_recorded_never_a_launch(tmp_path):
    """#617, restated after R1-F2, R2-F1 and R3-F1 of PR #619: the rounds are the ones the
    controller recorded as completed; however many REVIEW and FIX launches there were,
    and however each ended, none adds a round or takes one away."""
    run = Run(
        tmp_path,
        "recorded",
        Phase.READY_FOR_MERGE,
        current_pr_url=PR,
        review_round=2,
        review_history=_history(fixed=FIXED, clean_round_2=True),
    )
    _noisy_launches(run)
    summary = _score(tmp_path)
    (card,) = summary["run_cards"]
    assert _rounds(card) == {"review_rounds": 2, "review_rounds_needing_fix": 1, "fix_rounds": 1}
    assert card["churn"]["review_rounds"]["provenance"] == "measured"
    # The settlement line is the controller's bookkeeping, never a launch.
    assert {k: _known(v) for k, v in card["churn"]["launches_by_phase"].items()} == {
        "FIX": 5,
        "REVIEW": 3,
    }
    text = run_scorecard.render(summary)
    assert re.search(
        r"REVIEW / FIX launches +3 / 5 \(launches, never rounds; all launches: 8\)", text
    )


@pytest.mark.parametrize("stopped", ["review not recorded", "fix not recorded"])
def test_a_result_the_controller_never_recorded_is_no_round(tmp_path, stopped):
    """R2-F1 and R3-F1 of PR #619: a parsed success, a clean exit and an accepted
    delivered-result settlement all precede checks that can still stop the step before
    the round is recorded. The state then holds no such round, and none is counted: an
    established zero, since the state holds every round of its one PR."""
    if stopped == "review not recorded":
        state = {"review_round": 0, "review_history": []}
    else:
        state = {"review_round": 1, "review_history": _history()}
    run = Run(tmp_path, "unrecorded", Phase.BLOCKED, block_reason="x", current_pr_url=PR, **state)
    _noisy_launches(run)
    (card,) = _score(tmp_path)["run_cards"]
    if stopped == "review not recorded":
        expected = {"review_rounds": 0, "review_rounds_needing_fix": 0, "fix_rounds": 0}
    else:
        expected = {"review_rounds": 1, "review_rounds_needing_fix": 1, "fix_rounds": 0}
    assert _rounds(card) == expected


def test_a_partial_fix_recorded_before_a_later_fix_is_one_round(tmp_path):
    """R3-F1 of PR #619: an earlier partial FIX the controller recorded and a later FIX
    with the same resolutions that it refused are one recorded FIX round, whichever
    launch it came from: no launch is attributed."""
    partial = [{"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": "b" * 40}]
    run = Run(
        tmp_path,
        "partial",
        Phase.BLOCKED,
        block_reason="x",
        current_pr_url=PR,
        review_round=1,
        review_history=_history(fixed=partial),
    )
    blocked = {"status": "blocked", "message": "m", "unresolved": [], "resolutions": partial}
    run.agent("FIX", 0, 10, pr_url=PR, review_round=1, parsed_result=blocked)
    run.agent(
        "FIX",
        10,
        20,
        pr_url=PR,
        review_round=1,
        attempt=2,
        parsed_result={"status": "success", "resolutions": partial},
    )
    (card,) = _score(tmp_path)["run_cards"]
    assert _rounds(card)["fix_rounds"] == 1


def test_a_run_whose_launches_name_another_pr_has_its_rounds_unknown(tmp_path):
    """The state holds the rounds of its current PR only (a replan or an adopted PR
    clears them), so an earlier PR's rounds are unknown, never zero, and the current
    PR's are the known part."""
    run = Run(
        tmp_path,
        "replanned",
        Phase.READY_FOR_MERGE,
        current_pr_url=OTHER_PR,
        review_round=1,
        review_history=[review_record(1, HEAD, RESULT_CLEAN, [])],
    )
    _noisy_launches(run, PR)
    run.agent(
        "REVIEW",
        100,
        110,
        pr_url=OTHER_PR,
        parsed_result={"status": "success", "needs_fix_round": False},
    )
    summary = _score(tmp_path)
    (card,) = summary["run_cards"]
    assert _rounds(card) == {
        "review_rounds": ("unknown", 1),
        "review_rounds_needing_fix": ("unknown", 0),
        "fix_rounds": ("unknown", 0),
    }
    assert summary["churn"]["review_rounds"]["max_per_run"] is None
    text = run_scorecard.render(summary)
    assert "REVIEW rounds" in text and "unknown for 1 run(s) (known part 1)" in text
    assert run_scorecard._run_row(card)[3] == "unknown (1 known)"


def test_a_history_that_does_not_cover_its_rounds_leaves_what_it_holds_unknown(tmp_path):
    """A state whose rounds were reviewed before review_history existed: the consumed
    rounds are established, the rounds needing a fix and the FIX rounds are not. A round
    the migration marked fix_resolutions_unknown leaves the FIX rounds unknown alone."""
    run = Run(
        tmp_path / "older",
        "older",
        Phase.READY_FOR_MERGE,
        current_pr_url=PR,
        review_round=2,
        review_history=[review_record(2, HEAD, RESULT_CLEAN, [])],
    )
    run.agent("REVIEW", 0, 10, pr_url=PR, parsed_result={"status": "success"})
    (card,) = _score(tmp_path / "older")["run_cards"]
    assert _rounds(card) == {
        "review_rounds": 2,
        "review_rounds_needing_fix": ("unknown", 0),
        "fix_rounds": ("unknown", 0),
    }
    marked = dict(review_record(1, HEAD, RESULT_NEEDS_FIX, [FINDING]), fix_resolutions_unknown=True)
    run = Run(
        tmp_path / "migrated",
        "migrated",
        Phase.READY_FOR_MERGE,
        current_pr_url=PR,
        review_round=2,
        review_history=[marked, review_record(2, HEAD, RESULT_CLEAN, [])],
    )
    run.agent("REVIEW", 0, 10, pr_url=PR, parsed_result={"status": "success"})
    (card,) = _score(tmp_path / "migrated")["run_cards"]
    assert _rounds(card) == {
        "review_rounds": 2,
        "review_rounds_needing_fix": 1,
        "fix_rounds": ("unknown", 0),
    }


def test_a_clean_exit_the_real_engine_refused_after_parsing_is_no_round(tmp_path, monkeypatch):
    """R2-F1 of PR #619, through the unchanged engine: a REVIEW exits cleanly with a valid
    result, and its launch moved the operator's checkout, so the step blocks after the
    parse without recording the round (``src/autoforge/engine.py``, checkout drift). Its
    line holds the parsed result; the scorecard counts no round."""
    from tests import evaluation_fixture

    fixtures = evaluation_fixture.load_fixture_tasks()
    scenario = {
        **fixtures["baseline"][0],
        "seed": 9,
        "steps": [{"do": "implement", "source": "slug_correct"}, {"do": "review"}],
    }
    monkeypatch.setattr(
        evaluation_fixture, "load_fixture_tasks", lambda: {**fixtures, "baseline": [scenario]}
    )
    checkout = tmp_path / "fx-slugify-9" / "checkout"
    original = evaluation_fixture.review_result

    def moving_the_checkout(*args, **kw):
        evaluation_fixture._fixed_git(
            fixtures, checkout, "commit", "-q", "--allow-empty", "-m", "the agent's commit"
        )
        return original(*args, **kw)

    monkeypatch.setattr(evaluation_fixture, "review_result", moving_the_checkout)
    evaluation_fixture.run_all(tmp_path, groups=("baseline",))
    cards, _ = run_scorecard.read_scorecards([tmp_path / "fx-slugify-9"])
    (card,) = cards
    assert (card["outcome"], card["code"]) == ("blocked", "checkout-drift")
    assert card["churn"]["launches_by_phase"]["REVIEW"]["value"] == 1
    assert _rounds(card) == {"review_rounds": 0, "review_rounds_needing_fix": 0, "fix_rounds": 0}
    # The parse happened: the run log's line holds the result the step then refused.
    (line,) = [
        json.loads(text)
        for log in (tmp_path / "fx-slugify-9" / "state" / "logs").rglob("events.jsonl")
        for text in log.read_text().splitlines()
        if json.loads(text)["phase"] == "REVIEW"
    ]
    assert line["parsed_result"]["status"] == "success" and line["exit_code"] == 0


def test_the_baselines_completed_rounds_are_rounds(fresh_play):
    """The rounds the unchanged engine completed in the fixture (a REVIEW that asks for a
    fix, the FIX it applied, the clean REVIEW after it) are the ones its state recorded,
    and every run's are established."""
    churn = fresh_play[0]["runs"]["fx-slugify seed 2"]["scorecard"]["churn"]
    assert (
        churn["review_rounds"]["value"],
        churn["review_rounds_needing_fix"]["value"],
        churn["fix_rounds"]["value"],
    ) == (2, 1, 1)
    total = fresh_play[0]["scorecard"]["churn"]
    for key in run_scorecard.ROUND_MEASURES:
        assert total[key]["runs_unknown"] == 0, key


def test_a_launch_that_reported_no_cost_leaves_the_total_unknown_never_zero(tmp_path):
    run = Run(tmp_path, "cost", Phase.READY_FOR_MERGE)
    run.agent("ANALYZE_EXECUTE", 0, 10, cost=2500, parsed_result={})
    run.agent(
        "REVIEW", 10, 20, cost=None, parsed_result={"status": "success", "needs_fix_round": False}
    )
    (card,) = _score(tmp_path)["run_cards"]
    assert card["cost"]["cost_usd"] == {
        "value": None,
        "provenance": "unknown",
        "known_part": pytest.approx(0.0025),
        "reported": 1,
        "launches": 2,
    }
    summary = _score(tmp_path)
    assert summary["cost"]["cost_usd"]["total_measured"] is None
    assert summary["cost"]["cost_usd"]["known_part_of_unknown"] == pytest.approx(0.0025)
    assert summary["cost"]["cost_usd"]["launches_reporting"] == 1


def test_a_step_the_run_log_lost_leaves_the_run_incomplete_and_its_figures_unknown(tmp_path):
    run = _loop_run(tmp_path)
    # A step directory with no line: a launch the journal lost (a crash inside it).
    (run.logs / f"{run.seq + 1:03d}-review-1").mkdir()
    (card,) = _score(tmp_path)["run_cards"]
    assert card["incomplete"] and not card["log"]["complete"]
    assert "1 step(s) have no line in the run log" in card["log"]["problems"][0]
    for measure in (
        card["latency"]["agent_seconds"],
        card["latency"]["wall_clock_seconds"],
        card["cost"]["cost_usd"],
    ):
        assert measure["value"] is None and measure["provenance"] == "unknown"
        assert measure["known_part"] > 0
    # The lost line could be a launch on another PR, whose rounds the state no longer
    # holds: the rounds are unknown, the recorded ones their known part.
    assert _rounds(card) == {
        "review_rounds": ("unknown", 2),
        "review_rounds_needing_fix": ("unknown", 1),
        "fix_rounds": ("unknown", 1),
    }


def test_a_lost_launch_line_leaves_every_launch_count_unknown_never_exact(tmp_path):
    """R4-F1 of PR #619: a launch whose line the run log lost could be any launch (a
    relaunch, a correction, a failed one, a timeout, of any phase), so no launch count of
    the run is exact: each is unknown, what the admitted lines show its known part, in
    the card, the summary and the rendered text alike."""
    run = _loop_run(tmp_path)
    (run.logs / f"{run.seq + 1:03d}-review-1").mkdir()
    summary = _score(tmp_path)
    (card,) = summary["run_cards"]
    assert _launches(card) == {
        "launches": ("unknown", 5),
        "relaunches": ("unknown", 1),
        "corrections": ("unknown", 0),
        "failed_launches": ("unknown", 1),
        "timeouts": ("unknown", 0),
        "ANALYZE_EXECUTE": ("unknown", 1),
        "FIX": ("unknown", 2),
        "REVIEW": ("unknown", 2),
    }
    churn = summary["churn"]
    for measure in [churn[key] for key in run_scorecard.LAUNCH_MEASURES] + list(
        churn["launches_by_phase"].values()
    ):
        assert measure["total_measured"] is None and measure["runs_unknown"] == 1
    assert churn["relaunches"]["known_part_of_unknown"] == 1
    assert churn["launches_by_phase"]["REVIEW"]["known_part_of_unknown"] == 2
    text = run_scorecard.render(summary)
    assert re.search(
        r"REVIEW / FIX launches +unknown for 1 run\(s\) \(known part 2\) / "
        r"unknown for 1 run\(s\) \(known part 2\)",
        text,
    )
    assert "relaunches: unknown for 1 run(s) (known part 1)" in text
    assert "corrections: unknown for 1 run(s) (known part 0)" in text
    assert "timeouts: unknown for 1 run(s) (known part 0)" in text


def test_an_absent_run_log_leaves_a_phase_no_line_shows_unknown_never_zero(tmp_path):
    """A run with no run log at all shows no launch, and that is no zero: every launch
    count, a phase the summary always names included, is unknown with a known part of 0,
    beside a run whose zero is established."""
    run = Run(tmp_path, "nolog", Phase.READY_FOR_MERGE)
    run.logs.rmdir()
    clean = Run(tmp_path, "clean", Phase.READY_FOR_MERGE)
    clean.agent("ANALYZE_EXECUTE", 0, 10, parsed_result={})
    summary = _score(tmp_path)
    cards = {card["run_id"]: card for card in summary["run_cards"]}
    assert not cards[run.run_id]["log"]["complete"]
    assert _launches(cards[run.run_id])["launches"] == ("unknown", 0)
    assert _launches(cards[clean.run_id])["launches"] == 1
    review = summary["churn"]["launches_by_phase"]["REVIEW"]
    assert (review["runs_measured"], review["total_measured"], review["runs_unknown"]) == (
        1,
        0,
        1,
    )
    assert re.search(
        r"REVIEW / FIX launches +0 over 1 run\(s\); unknown for 1 run\(s\) \(known part 0\) / ",
        run_scorecard.render(summary),
    )
    assert run_scorecard._run_row(cards[run.run_id])[5] == "unknown (0 known)"


def _lost_unblock_run(tmp_path: Path, name: str, phase: Phase, **kw) -> Run:
    """A run whose unblock the engine applied, recorded in the state's unblock_history,
    and whose run log lost the unblock's line (its step directory stands, no line)."""
    unblocked = {"at": _stamp(20), "reason": "r", "block_reason": "b", "phase": "FIX", "detail": ""}
    run = Run(tmp_path, name, phase, unblock_history=[unblocked], **kw)
    run.agent("ANALYZE_EXECUTE", 0, 10, parsed_result={"status": "blocked"})
    run.unblock(20)
    run.lines.pop()
    run.write()
    return run


def test_a_lost_applied_unblock_line_leaves_the_blocked_stops_unknown_never_zero(tmp_path):
    """R4-F1 of PR #619: the line of an applied unblock lost from the run log made a run
    with a manual BLOCKED stop read zero. Its blocked stops are unknown now, and the
    state's unblock_history, where the engine records each applied unblock too, is its
    known part; the summary and the rendered rows say so."""
    run = _lost_unblock_run(tmp_path, "lost-unblock", Phase.READY_FOR_MERGE)
    summary = _score(tmp_path)
    (card,) = summary["run_cards"]
    assert card["run_id"] == run.run_id and not card["log"]["complete"]
    assert card["blocks"] == {
        "unblocks_applied": {"value": None, "provenance": "unknown", "known_part": 1},
        "ends_blocked": False,
        "blocked_stops": {"value": None, "provenance": "unknown", "known_part": 1},
        "stop_code": "",
    }
    blocks = summary["blocks"]
    assert blocks["blocked_stops"]["total_measured"] is None
    assert blocks["blocked_stops"]["runs_unknown"] == 1
    assert blocks["blocked_stops"]["known_part_of_unknown"] == 1
    assert (blocks["runs_with_a_block"], blocks["runs_with_a_block_unknown"]) == (1, 0)
    text = run_scorecard.render(summary)
    assert re.search(
        r"manual BLOCKED stops +unknown for 1 run\(s\) \(known part 1\) \(ended by unblock: "
        r"unknown for 1 run\(s\) \(known part 1\); still blocked: 0\)",
        text,
    )
    assert run_scorecard._run_row(card)[5] == "unknown (1 known)"


def test_a_lost_unblock_line_with_no_history_is_unknown_with_a_known_part_of_zero(tmp_path):
    """Without the state's history (a state from before unblock_history, here an empty
    one), the lost line leaves nothing known of the unblocks: the run still holds its
    BLOCKED, which the state alone establishes, and whether it had another block is
    unknown, never a zero."""
    run = Run(tmp_path, "bare", Phase.BLOCKED, block_reason="x", stop_code="agent-blocked")
    run.agent("ANALYZE_EXECUTE", 0, 10, parsed_result={"status": "blocked"})
    (run.logs / f"{run.seq + 1:03d}-blocked-unblock-1").mkdir()
    other = Run(tmp_path, "other", Phase.READY_FOR_MERGE)
    (other.logs / "001-analyze_execute-1").mkdir()
    summary = _score(tmp_path)
    cards = {card["run_id"]: card for card in summary["run_cards"]}
    assert cards[run.run_id]["blocks"]["blocked_stops"] == {
        "value": None,
        "provenance": "unknown",
        "known_part": 1,
    }
    assert cards[other.run_id]["blocks"]["blocked_stops"] == {
        "value": None,
        "provenance": "unknown",
        "known_part": 0,
    }
    blocks = summary["blocks"]
    assert (blocks["runs_with_a_block"], blocks["runs_with_a_block_unknown"]) == (1, 1)
    assert blocks["runs_ending_blocked"] == 1


def test_an_unblock_line_that_does_not_say_whether_it_applied_is_no_exact_count(tmp_path):
    run = Run(tmp_path, "unsaid", Phase.READY_FOR_MERGE)
    run.agent("ANALYZE_EXECUTE", 0, 10, parsed_result={})
    run.add("BLOCKED-unblock", 20, 20, profile="(operator unblock; no agent)", metadata={})
    (card,) = _score(tmp_path)["run_cards"]
    assert card["blocks"]["unblocks_applied"] == {
        "value": None,
        "provenance": "unknown",
        "known_part": 0,
    }


def test_a_launch_without_readable_stamps_leaves_its_time_unknown_with_the_known_part(tmp_path):
    run = Run(tmp_path, "stamps", Phase.READY_FOR_MERGE)
    run.agent("ANALYZE_EXECUTE", 0, 30, parsed_result={})
    # A launch refused before it started has empty stamps.
    run.add("REVIEW", None, None, profile="p", provider="claude")
    (card,) = _score(tmp_path)["run_cards"]
    assert card["latency"]["agent_seconds"] == {
        "launches": 2,
        "timed": 1,
        "value": None,
        "provenance": "unknown",
        "known_part": 30,
    }


def test_another_runs_line_is_never_counted_and_marks_the_log_incomplete(tmp_path):
    run = _loop_run(tmp_path)
    foreign = dict(run.lines[0], run_id=_id("other"))
    run.lines.append(foreign)
    run.write()
    (card,) = _score(tmp_path)["run_cards"]
    assert card["churn"]["launches_by_phase"]["ANALYZE_EXECUTE"]["known_part"] == 1
    assert card["incomplete"]


def test_the_success_rate_counts_only_runs_that_stopped(tmp_path):
    Run(tmp_path, "ready", Phase.READY_FOR_MERGE)
    Run(tmp_path, "done", Phase.DONE)
    Run(tmp_path, "blocked", Phase.BLOCKED, block_reason="agent blocked", stop_code="agent-blocked")
    Run(tmp_path, "failed", Phase.FAILED, block_reason="gave up")
    Run(tmp_path, "open", Phase.REVIEW)
    summary = _score(tmp_path)
    assert summary["success"] == {
        "succeeded": 2,
        "needs_human": 2,
        "open": 1,
        "undecided": 0,
        "rate": 0.5,
    }
    assert summary["blocks"]["runs_ending_blocked"] == 1
    assert summary["blocks"]["stop_codes_needing_human"]["agent-blocked"] == 1
    assert summary["outcomes"]["blocked"] == 1


def test_no_stopped_run_has_no_rate(tmp_path):
    Run(tmp_path, "open", Phase.REVIEW)
    summary = _score(tmp_path)
    assert summary["success"]["rate"] is None
    assert "-" in run_scorecard.render(summary).splitlines()[1]


def test_a_run_found_twice_is_scored_once(tmp_path):
    _loop_run(tmp_path / "a")
    summary_a = _score(tmp_path / "a")
    summary_both = _score(tmp_path / "a", tmp_path / "a")
    assert summary_both["runs"] == summary_a["runs"] == 1


def test_report_writes_nothing_but_the_html_it_was_told_to(tmp_path, capsys):
    corpus = tmp_path / "corpus"
    run = _loop_run(corpus)
    run.agent(
        "REVIEW", 250, 260, pr_url=PR, parsed_result={"status": "success", "needs_fix_round": False}
    )
    before = state_tree(corpus)
    page = tmp_path / "out" / "card.html"
    page.parent.mkdir()
    hostile = tmp_path / "<script>alert(1)</script>"
    assert run_scorecard.main(["report", "--html", str(page), str(corpus), str(hostile)]) == 0
    assert state_tree(corpus) == before
    text = page.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>")
    # Self-contained, and every value escaped: a path given is quoted, never markup.
    assert "<script" not in text and "&lt;script&gt;" in text
    assert not re.search(r"""(?:src|href)\s*=""", text)
    out = capsys.readouterr().out
    assert "end-to-end success" in out and "limitations:" in out


def test_report_refuses_to_write_its_html_inside_what_it_reads(tmp_path):
    _loop_run(tmp_path)
    before = state_tree(tmp_path)
    with pytest.raises(SystemExit) as exc:
        run_scorecard.main(["report", "--html", str(tmp_path / "loop" / "x.html"), str(tmp_path)])
    assert exc.value.code == 2
    assert state_tree(tmp_path) == before


def test_report_json_is_the_schema_document(tmp_path, capsys):
    _loop_run(tmp_path)
    assert run_scorecard.main(["report", "--json", str(tmp_path)]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["schema"] == run_scorecard.SCHEMA
    assert document["limitations"] == list(run_scorecard.LIMITATIONS)
    assert len(document["run_cards"]) == 1


def test_an_unreadable_path_is_reported_never_counted(tmp_path):
    summary = _score(tmp_path / "missing")
    assert summary["runs"] == 0
    assert summary["unreadable"][0]["stage"] == "discovery"


# -- the pre-remediation baseline -------------------------------------------------------------


@pytest.fixture(scope="module")
def fresh_play(tmp_path_factory) -> tuple[dict, dict]:
    return run_scorecard.play_baseline(tmp_path_factory.mktemp("baseline"))


@pytest.fixture(scope="module")
def fresh_baseline(fresh_play) -> bytes:
    return run_scorecard.baseline_bytes(fresh_play[0])


def _recorded() -> dict:
    return json.loads(run_scorecard.BASELINE_FILE.read_text(encoding="utf-8"))


def _recorded_latency() -> dict:
    return json.loads(run_scorecard.LATENCY_FILE.read_text(encoding="utf-8"))


def test_the_recorded_baseline_is_pinned_to_main_before_the_remediation():
    recorded = _recorded()
    assert recorded["schema"] == run_scorecard.BASELINE_SCHEMA
    assert recorded["pinned_main_sha"] == run_scorecard.PINNED_MAIN_SHA
    assert re.fullmatch(r"[0-9a-f]{40}", recorded["pinned_main_sha"])
    assert recorded["evidence"] == "fixture" and "never a measure" in recorded["not_evidence"]
    assert recorded["arm"] == "single_agent_no_memory"
    assert all(run["harness_checks_pass"] for run in recorded["runs"].values())
    # Its fixture figures are synthetic, never measured.
    for run in recorded["runs"].values():
        provenances = {m["provenance"] for m in run["scorecard"]["latency"].values()}
        assert "measured" not in provenances


def test_the_recorded_baseline_holds_every_scenario_of_the_fixtures_baseline_group():
    fixtures = json.loads(
        (run_scorecard.REPO / "tests/fixtures/evaluation/fixture_tasks.json").read_text()
    )
    names = {f"{s['task']} seed {s['seed']}" for s in fixtures["baseline"]}
    assert set(_recorded()["runs"]) == names


def test_the_baseline_is_reproducible(fresh_baseline, tmp_path_factory):
    """Byte for byte. While nothing it is computed from has changed since it was
    recorded, a fresh baseline is the recorded one; once something has, the recorded
    one is a reference to compare against (``baseline --compare``), and two fresh
    runs must still agree."""
    recorded = run_scorecard.BASELINE_FILE.read_bytes()
    fresh = json.loads(fresh_baseline)
    if fresh["inputs_sha256"] == json.loads(recorded)["inputs_sha256"]:
        assert fresh_baseline == recorded
    else:
        again = run_scorecard.fixture_baseline(tmp_path_factory.mktemp("again"))
        assert run_scorecard.baseline_bytes(again) == fresh_baseline


def test_a_comparison_names_each_difference_and_decides_nothing():
    recorded = _recorded()
    moved = json.loads(json.dumps(recorded))
    moved["quality"]["outcomes"]["verified_success"] += 1
    moved["runs"]["fx-retry seed 1"]["scorecard"]["churn"]["relaunches"]["value"] = 0
    differences = run_scorecard.compare(recorded, moved)
    assert len(differences) == 2
    assert any(d.startswith("quality.outcomes.verified_success: ") for d in differences)
    assert run_scorecard.compare(recorded, recorded) == []


def test_the_baseline_document_states_the_pin_and_the_recorded_file():
    text = DOC.read_text(encoding="utf-8")
    assert run_scorecard.PINNED_MAIN_SHA in text
    assert "tests/fixtures/scorecard/inner_loop_baseline.json" in text
    # The headline figures the document quotes are the recorded file's.
    recorded = _recorded()
    assert f"`inputs_sha256` `{recorded['inputs_sha256']}`" in text
    for name, run in recorded["runs"].items():
        assert f"| {name} | {run['quality']['outcome']} |" in text


# -- the recorded latency (R1-F1 of PR #619) ---------------------------------------------------


def test_the_recorded_latency_is_the_recorded_baselines_with_its_environment():
    recorded, latency = _recorded(), _recorded_latency()
    assert recorded["latency_record"] == "tests/fixtures/scorecard/inner_loop_latency.json"
    assert latency["schema"] == run_scorecard.LATENCY_SCHEMA
    # Taken with the recorded baseline, at the same pin and from the same inputs.
    assert latency["pinned_main_sha"] == run_scorecard.PINNED_MAIN_SHA
    assert latency["inputs_sha256"] == recorded["inputs_sha256"]
    assert (
        latency["baseline_sha256"]
        == hashlib.sha256(run_scorecard.BASELINE_FILE.read_bytes()).hexdigest()
    )
    assert latency["evidence"] == "fixture" and latency["provenance"] == "synthetic"
    assert "never a model's speed" in latency["not_evidence"]
    assert set(latency["environment"]) == {
        "python",
        "implementation",
        "system",
        "machine",
        "cpu_count",
    }
    assert latency["plays"] >= 2 and latency["unit"] == "seconds"
    assert set(latency["runs"]) == set(recorded["runs"])
    for name, measures in latency["runs"].items():
        card = recorded["runs"][name]["scorecard"]["latency"]
        for key in run_scorecard.LATENCY_MEASURES:
            measure = measures[key]
            # Every seconds value the baseline file leaves out is here, from every play.
            assert measure["provenance"] == "synthetic" and measure["unknown_samples"] == 0
            assert len(measure["samples"]) == latency["plays"]
            assert all(v >= 0 for v in measure["samples"])
            assert measure["min"] <= measure["median"] <= measure["max"]
            assert measure.get("launches") == card[key].get("launches")
        # The deterministic feedback: established, and above zero, where a command ran.
        if card["feedback_seconds"]["launches"]:
            assert measures["feedback_seconds"]["min"] > 0
    for key in run_scorecard.LATENCY_MEASURES:
        assert len(latency["totals"][key]["samples"]) == latency["plays"]


def test_a_latency_record_keeps_every_play_and_an_unknown_apart(fresh_play):
    document, first = fresh_play
    unknown = json.loads(json.dumps(first))
    name = sorted(unknown)[0]
    unknown[name]["feedback_seconds"] = {"value": None, "provenance": "unknown", "launches": 1}
    record = run_scorecard.latency_record(document, [first, unknown])
    assert record["plays"] == 2
    assert (
        record["baseline_sha256"]
        == hashlib.sha256(run_scorecard.baseline_bytes(document)).hexdigest()
    )
    feedback = record["runs"][name]["feedback_seconds"]
    assert feedback["unknown_samples"] == 1 and len(feedback["samples"]) == 1
    # A total is established only over the plays where every run's measure is.
    assert len(record["totals"]["feedback_seconds"]["samples"]) == 1
    assert len(record["totals"]["agent_seconds"]["samples"]) == 2


def test_a_latency_comparison_reports_each_median_and_the_environment():
    recorded = _recorded_latency()
    moved = json.loads(json.dumps(recorded))
    name = sorted(moved["runs"])[0]
    moved["runs"][name]["feedback_seconds"]["median"] *= 2
    moved["environment"]["machine"] = "elsewhere"
    lines = run_scorecard.compare_latency(recorded, moved)
    assert lines[0].startswith("environment: ")
    assert any(
        line.startswith(f"{name} feedback_seconds median: ") and line.endswith("(x2.00)")
        for line in lines
    )


def _canned_play(monkeypatch) -> None:
    """``baseline`` without the engine: the recorded document, and the recorded medians
    as its play's seconds."""
    recorded, latency = _recorded(), _recorded_latency()
    seconds = {
        name: {
            key: {"value": m["median"], "provenance": "synthetic"}
            | ({"launches": m["launches"]} if "launches" in m else {})
            for key, m in measures.items()
        }
        for name, measures in latency["runs"].items()
    }
    monkeypatch.setattr(run_scorecard, "play_baseline", lambda workspace: (recorded, seconds))


def test_baseline_json_stays_one_document_when_a_comparison_is_asked_for(monkeypatch, capsys):
    """R1-F3 of PR #619: with --json, stdout is the document alone; both comparisons
    go to stderr."""
    _canned_play(monkeypatch)
    argv = [
        "baseline",
        "--json",
        "--compare",
        str(run_scorecard.BASELINE_FILE),
        "--compare-latency",
        str(run_scorecard.LATENCY_FILE),
        "--latency-samples",
        "1",
    ]
    assert run_scorecard.main(argv) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == _recorded()
    assert out.encode("utf-8") == run_scorecard.BASELINE_FILE.read_bytes()
    assert "compared with" in err and "0 difference(s); inputs unchanged" in err
    assert "seconds compared with" in err and "feedback_seconds median" in err


def test_baseline_text_prints_its_comparison_on_stdout(monkeypatch, capsys):
    _canned_play(monkeypatch)
    assert run_scorecard.main(["baseline", "--compare", str(run_scorecard.BASELINE_FILE)]) == 0
    out, err = capsys.readouterr()
    assert "compared with" in out and "compared with" not in err


def test_the_baseline_document_quotes_the_recorded_latency():
    text = DOC.read_text(encoding="utf-8")
    latency = _recorded_latency()
    assert "tests/fixtures/scorecard/inner_loop_latency.json" in text
    assert f"over {latency['plays']} plays" in text
    for name, measures in latency["runs"].items():
        feedback = measures["feedback_seconds"]
        assert f"| {name} | {feedback['launches']} | {feedback['median']:.4f} |" in text
