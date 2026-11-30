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

import json
import re
from dataclasses import asdict
from pathlib import Path

import pytest

from autoforge.runlog import ExecutionRecord
from autoforge.state import AutoForgeState, save_state
from autoforge.transitions import Phase
from tests import run_scorecard
from tests.conftest import EPIC, ISSUE, state_tree

PR = "https://github.com/owner/repo/pull/7"
DOC = run_scorecard.REPO / "docs" / "inner-loop-baseline.md"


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
        (self.logs / f"{self.seq:03d}-{phase.lower()}-{attempt}").mkdir()
        record = asdict(
            ExecutionRecord(
                run_id=self.run_id,
                seq=self.seq,
                phase=phase,
                issue_url=ISSUE,
                started_at=_stamp(began) if began is not None else "",
                finished_at=_stamp(ended) if ended is not None else "",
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
    run = Run(tmp_path, "loop", Phase.READY_FOR_MERGE, unblock_history=[unblocked])
    run.agent("ANALYZE_EXECUTE", 0, 100, parsed_result={"status": "success"})
    run.command("ANALYZE_EXECUTE-candidate-validation", 100, 110)
    run.agent(
        "REVIEW", 110, 150, pr_url=PR, review_round=0, parsed_result={"needs_fix_round": True}
    )
    run.agent("FIX", 150, 160, pr_url=PR, exit_code=1, error="exited 1")
    run.unblock(170)
    run.agent("FIX", 180, 200, pr_url=PR, attempt=2, parsed_result={"status": "success"})
    run.command("FIX-candidate-validation", 200, 215)
    run.agent(
        "REVIEW", 215, 245, pr_url=PR, review_round=1, parsed_result={"needs_fix_round": False}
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
    assert card["churn"] == {
        "review_rounds": 2,
        "review_rounds_needing_fix": 1,
        "fix_rounds": 1,  # the failed FIX is a relaunch, never a round
        "max_review_rounds_per_pr": 2,
        "relaunches": 1,
        "corrections": 0,
        "failed_launches": 1,
        "timeouts": 0,
        "launches_by_phase": {"ANALYZE_EXECUTE": 1, "FIX": 2, "REVIEW": 2},
    }
    # The unblock is an operator's action, no launch: a block ended by a human.
    assert card["blocks"] == {
        "unblocks_applied": 1,
        "ends_blocked": False,
        "blocked_stops": 1,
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
    assert summary["blocks"]["blocked_stops"] == 1


def test_a_launch_that_reported_no_cost_leaves_the_total_unknown_never_zero(tmp_path):
    run = Run(tmp_path, "cost", Phase.READY_FOR_MERGE)
    run.agent("ANALYZE_EXECUTE", 0, 10, cost=2500, parsed_result={})
    run.agent("REVIEW", 10, 20, cost=None, parsed_result={"needs_fix_round": False})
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
    assert card["churn"]["launches_by_phase"]["ANALYZE_EXECUTE"] == 1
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
    run.agent("REVIEW", 250, 260, pr_url=PR, parsed_result={"needs_fix_round": False})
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
def fresh_baseline(tmp_path_factory) -> bytes:
    workspace = tmp_path_factory.mktemp("baseline")
    return run_scorecard.baseline_bytes(run_scorecard.fixture_baseline(workspace))


def _recorded() -> dict:
    return json.loads(run_scorecard.BASELINE_FILE.read_text(encoding="utf-8"))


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
    moved["runs"]["fx-retry seed 1"]["scorecard"]["churn"]["relaunches"] = 0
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
