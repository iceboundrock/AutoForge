"""The local run scorecard and the inner loop's recorded baseline (#617).

``tests/run_scorecard.py`` on synthetic runs and on the #318 fixture.

The synthetic runs are each a state directory as the controller leaves one; the
fixture's single-agent group goes through the real engine. The scorecard
counts rounds from the final state alone and launches as launches, reports
whatever its artifacts cannot show as ``unknown`` with the known part apart
(in a run's card, in every total and in both renderings), prints one JSON
document under ``--json`` whatever else was asked, and writes nothing but the
page ``--html`` names. The recorded baseline is pinned, holds its seconds with
where they were measured, and is what the tool reproduces while the controller
and the instrument are the pinned ones.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from autoforge.loop_guard import review_record, with_fix_resolutions
from autoforge.runlog import ExecutionRecord
from autoforge.state import AutoForgeState
from autoforge.transitions import Phase
from tests import evaluation
from tests import run_scorecard as sc
from tests.conftest import (
    EPIC,
    ISSUE,
    NO_AUTO_MAINTENANCE,
    PR,
    git_repo,
    state_tree,
    unloadable_state,
)

# The main commit the recorded baseline is pinned to: the head #575 to #579 start from.
PIN = "17c0d549dad458a4a1c5747ceaf731eafbc2f1a5"
DOC = sc.REPO / "docs" / "inner-loop-baseline.md"
T0 = "2026-11-30T00:00:00+00:00"


def _at(seconds: float) -> str:
    return f"2026-11-30T00:00:{seconds:06.3f}+00:00"


def _id(name: str) -> str:
    return f"af-20261130T000000Z-{name}"


def _agent(seq: int, phase: str = "ANALYZE_EXECUTE", *, took: float = 2.0, **kw) -> ExecutionRecord:
    """An agent launch's line: step ``seq`` starts at second ``10 * seq`` and takes ``took``."""
    record = ExecutionRecord(
        run_id="",
        seq=seq,
        phase=phase,
        profile=phase.lower(),
        provider="claude",
        started_at=_at(seq),
        finished_at=_at(seq + took / 10),
        ended_by="exit",
    )
    for key, value in kw.items():
        setattr(record, key, value)
    return record


def _command(seq: int, *, took: float = 1.0, **kw) -> ExecutionRecord:
    """A controller-run validation command's line."""
    record = ExecutionRecord(
        run_id="",
        seq=seq,
        phase="ANALYZE_EXECUTE-candidate-validation",
        profile="(controller candidate validation command)",
        timeout_seconds=60,
        started_at=_at(seq),
        finished_at=_at(seq + took / 10),
    )
    for key, value in kw.items():
        setattr(record, key, value)
    return record


def _unblock(seq: int, *, applied: bool = True) -> ExecutionRecord:
    return ExecutionRecord(
        run_id="",
        seq=seq,
        phase="BLOCKED-unblock",
        profile="(operator unblock; no agent)",
        metadata={"applied": applied},
    )


def _unblocked(phase: str = "REVIEW") -> dict:
    return {"at": T0, "reason": "r", "block_reason": "b", "phase": phase, "detail": "d"}


def _state(name: str, phase: Phase, **kw) -> AutoForgeState:
    return AutoForgeState(
        run_id=_id(name),
        repository="owner/repo",
        epic_url=EPIC,
        current_issue_url=ISSUE,
        phase=phase,
        created_at=T0,
        updated_at=_at(59),
        **kw,
    )


def _history(*rounds: str) -> list[dict]:
    """A PR's review history: ``needs_fix`` (reviewed, no FIX recorded), ``fixed`` (its FIX
    recorded) or ``clean``, one entry per round from the first."""
    history: list[dict] = []
    for number, kind in enumerate(rounds, start=1):
        finding = {"id": f"R{number}-F1", "required_resolution": f"fix {number}"}
        if kind == "clean":
            history.append(review_record(number, "a" * 40, "clean", []))
            continue
        history.append(review_record(number, "a" * 40, "needs_fix", [finding]))
        if kind == "fixed":
            resolution = {
                "finding_id": finding["id"],
                "resolution": "fixed",
                "commit_sha": "b" * 40,
            }
            history = with_fix_resolutions(history, number, [resolution])
    return history


def _write_run(
    root: Path,
    state: AutoForgeState | None,
    records: list[ExecutionRecord],
    *,
    run: str = "",
    lost: tuple[int, ...] = (),
    extra: bytes = b"",
    log: bool = True,
) -> Path:
    """One state directory: the state as given (its stamps kept) and the run log.

    Every record's step directory is published, as the controller publishes
    it before the line; ``lost`` names the steps whose line never made it.
    """
    run_id = state.run_id if state is not None else _id(run)
    state_dir = root / (run or run_id) / ".autoforge"
    state_dir.mkdir(parents=True)
    if state is not None:
        (state_dir / "state.json").write_text(json.dumps(state.to_dict()), encoding="utf-8")
    if not log:
        return state_dir
    logs = state_dir / "logs" / run_id
    logs.mkdir(parents=True)
    lines = []
    for record in records:
        record.run_id = run_id
        (logs / f"{record.seq:03d}-{record.phase.lower()}-{record.attempt}").mkdir()
        if record.seq not in lost:
            lines.append(json.dumps(asdict(record), sort_keys=True).encode())
    # One line per record, as the controller appends them: an empty log holds no byte.
    (logs / "events.jsonl").write_bytes(b"".join(line + b"\n" for line in lines) + extra)
    return state_dir


def _card(state_dir: Path) -> dict:
    (run,) = sc.scorecard([state_dir])["runs"]
    return run


def _figures(tree: object, path: str = "") -> dict[str, dict]:
    """Every figure of a document part, by its dotted path."""
    if isinstance(tree, dict) and "value" in tree:
        return {path: tree}
    if isinstance(tree, dict):
        found: dict[str, dict] = {}
        for key, value in tree.items():
            found |= _figures(value, f"{path}.{key}" if path else key)
        return found
    return {}


def exact(value: float) -> dict:
    return {"value": value}


def at_least(part: float) -> dict:
    return {"value": None, "known_part": part}


UNKNOWN = {"value": None}


# -- figures ---------------------------------------------------------------------------------


def test_a_total_is_known_only_when_every_part_is():
    assert sc.total([sc.Figure.exact(2), sc.Figure.exact(3)]) == sc.Figure.exact(5)
    mixed = sc.total([sc.Figure.exact(2), sc.Figure.at_least(3), sc.UNKNOWN])
    assert mixed.as_dict() == at_least(5)
    assert sc.total([]) == sc.Figure.exact(0)


def test_nothing_seen_is_no_part_and_never_a_zero():
    assert sc.Figure.at_least(0).as_dict() == UNKNOWN
    assert sc.total([sc.UNKNOWN, sc.Figure.at_least(0)]).as_dict() == UNKNOWN
    assert sc.shown(UNKNOWN) == "unknown"
    assert sc.shown(at_least(2)) == "unknown (at least 2)"
    assert sc.shown(exact(0)) == "0"


# -- a run whose artifacts are whole -----------------------------------------------------------


def _whole_run(root: Path) -> Path:
    state = _state(
        "whole",
        Phase.READY_FOR_MERGE,
        current_pr_url=PR,
        review_round=2,
        review_history=_history("fixed", "clean"),
        unblock_history=[_unblocked()],
    )
    records = [
        _agent(1, provider_summary={"cost_micro_usd": 1000, "context_tokens": 100}),
        _command(2, exit_code=1, error="validation failed"),
        _agent(3, attempt=2, provider_summary={"cost_micro_usd": 2000, "context_tokens": 200}),
        _command(4),
        _agent(5, "REVIEW", provider_summary={"cost_micro_usd": 500, "context_tokens": 50}),
        _agent(6, "FIX", timed_out=True, exit_code=-9, ended_by="max_runtime"),
        _unblock(7),
        _agent(8, "FIX", attempt=2, correction=True),
        _agent(9, "REVIEW", provider_summary={"cost_micro_usd": 500, "context_tokens": 50}),
    ]
    for record in (records[5], records[7]):
        record.provider_summary = {"cost_micro_usd": 0, "context_tokens": 0}
    return _write_run(root, state, records)


def test_a_whole_run_reports_outcome_churn_blocks_latency_and_usage(tmp_path):
    card = _card(_whole_run(tmp_path))
    assert card["state"] == "loaded" and card["run_log"] == {"status": "complete", "problems": []}
    assert card["outcome"] == {
        "result": "success",
        "outcome": "ready_for_merge",
        "code": "ready-for-merge",
        "phase": "READY_FOR_MERGE",
    }
    assert card["rounds"] == {
        "earlier_prs": exact(0),
        "review": exact(2),
        "needs_fix": exact(1),
        "fix": exact(1),
    }
    assert card["launches"] == {
        "agent": exact(6),
        "by_phase": {"ANALYZE_EXECUTE": exact(2), "FIX": exact(2), "REVIEW": exact(2)},
        "relaunches": exact(1),
        "corrections": exact(1),
        "failed": exact(1),
        "timeouts": exact(1),
        "commands": exact(2),
        "commands_failed": exact(1),
    }
    assert card["blocks"] == {
        "ended_by_unblock": exact(1),
        "standing": exact(0),
        "standing_code": "",
        "total": exact(1),
    }
    assert card["latency"] == {
        "wall_clock_seconds": exact(59.0),
        "agent_seconds": exact(1.2),
        "feedback_seconds": exact(0.2),
    }
    assert card["usage"] == {
        "cost_usd": exact(0.004),
        "cost_reported_launches": exact(6),
        "context_tokens": exact(400),
        "context_tokens_reported_launches": exact(6),
    }


def test_the_summary_of_whole_runs_is_exact_and_every_rendering_says_so(tmp_path):
    document = sc.scorecard([_whole_run(tmp_path)])
    assert all(figure["value"] is not None for figure in _figures(document["summary"]).values())
    text = sc.render(document)
    assert "unknown" not in text.split("Limitations")[0].replace("its rounds unknown", "")
    assert "launches that reported a cost: 6 of 6 agent launches" in text
    assert "ended in success: 1 of 1 that ended" in text and "success rate: 100.0%" in text


# -- round churn: what the final state records, never a launch (R1-F2, R2-F1, R3-F1) ----------


def test_rounds_are_the_final_states_whatever_the_launches_returned(tmp_path):
    """Results that were parsed, delivered or even applied in part never make a round:
    three REVIEW and two FIX launches, each with a parsed result, against a state that
    recorded one clean round and no FIX."""
    state = _state(
        "launches",
        Phase.READY_FOR_MERGE,
        current_pr_url=PR,
        review_round=1,
        review_history=_history("clean"),
    )
    parsed = {"status": "success", "needs_fix_round": True}
    records = [
        _agent(1),
        _agent(2, "REVIEW", parsed_result={**parsed, "status": "blocked"}),
        _agent(3, "REVIEW", attempt=2, parsed_result=parsed, delivered_result={"outcome": "x"}),
        _agent(4, "FIX", parsed_result={"status": "failure"}),
        _agent(5, "FIX", attempt=2, parsed_result=parsed, exit_code=1, error="refused"),
        _agent(6, "REVIEW", attempt=3, parsed_result=parsed),
    ]
    card = _card(_write_run(tmp_path, state, records))
    assert card["rounds"] == {
        "earlier_prs": exact(0),
        "review": exact(1),
        "needs_fix": exact(0),
        "fix": exact(0),
    }
    assert card["launches"]["by_phase"] == {
        "ANALYZE_EXECUTE": exact(1),
        "FIX": exact(2),
        "REVIEW": exact(3),
    }


def test_a_round_reviewed_but_not_yet_fixed_is_no_fix_round(tmp_path):
    state = _state(
        "open",
        Phase.FIX,
        current_pr_url=PR,
        review_round=2,
        review_history=_history("fixed", "needs_fix"),
    )
    rounds = _card(_write_run(tmp_path, state, [_agent(1)]))["rounds"]
    assert rounds["review"] == exact(2)
    assert rounds["needs_fix"] == exact(2)
    assert rounds["fix"] == exact(1)


@pytest.mark.parametrize(
    "earlier, prs, review",
    [
        (
            {"superseded_prs": [{"pr_url": "https://x/pull/7", "review_round": 5}]},
            {"value": 1},
            {"value": None, "known_part": 7},
        ),
        (
            {"superseded_prs": [{"pr_url": "https://x/pull/7", "review_round": "5"}]},
            {"value": 1},
            {"value": None, "known_part": 2},
        ),
        # Past a merge the state no longer names the PRs a replan superseded before it.
        (
            {"counted_merged_prs": ["https://x/pull/7"]},
            {"value": None, "known_part": 1},
            {"value": None, "known_part": 2},
        ),
    ],
)
def test_an_earlier_pr_leaves_the_runs_rounds_unknown_with_the_recorded_part(
    tmp_path, earlier, prs, review
):
    """A replan's superseded PR keeps how many rounds it took and nothing of which asked
    for a fix; a PR merged before the next issue keeps no round at all."""
    state = _state(
        "earlier",
        Phase.REVIEW,
        current_pr_url=PR,
        review_round=2,
        review_history=_history("fixed", "clean"),
        **earlier,
    )
    rounds = _card(_write_run(tmp_path, state, [_agent(1)]))["rounds"]
    assert rounds == {
        "earlier_prs": prs,
        "review": review,
        "needs_fix": at_least(1),
        "fix": at_least(1),
    }


def test_the_held_pr_once_merged_is_no_earlier_pr(tmp_path):
    state = _state(
        "merged",
        Phase.DONE,
        current_pr_url=PR,
        counted_merged_prs=[PR],
        review_round=1,
        review_history=_history("clean"),
    )
    rounds = _card(_write_run(tmp_path, state, [_agent(1)]))["rounds"]
    assert rounds["earlier_prs"] == exact(0) and rounds["review"] == exact(1)


def test_a_history_that_does_not_cover_its_rounds_leaves_what_it_lacks_unknown(tmp_path):
    """A PR reviewed before the history existed: the count of rounds is the state's own,
    and how many asked for a fix is known only for the rounds the history holds."""
    history = [entry for entry in _history("fixed", "fixed", "fixed") if entry["round"] == 3]
    state = _state("short", Phase.REVIEW, current_pr_url=PR, review_round=3, review_history=history)
    rounds = _card(_write_run(tmp_path, state, [_agent(1)]))["rounds"]
    assert rounds["review"] == exact(3)
    assert rounds["needs_fix"] == at_least(1)
    assert rounds["fix"] == at_least(1)


def test_a_round_whose_fix_an_older_controller_never_kept_leaves_fix_rounds_unknown(tmp_path):
    history = _history("needs_fix", "fixed", "clean")
    history[0]["fix_resolutions_unknown"] = True
    state = _state(
        "older", Phase.READY_FOR_MERGE, current_pr_url=PR, review_round=3, review_history=history
    )
    rounds = _card(_write_run(tmp_path, state, [_agent(1)]))["rounds"]
    assert rounds["needs_fix"] == exact(2)
    assert rounds["fix"] == at_least(1)


def test_a_run_with_no_state_has_no_round_to_report(tmp_path):
    card = _card(_write_run(tmp_path, None, [_agent(1, "REVIEW")], run="logonly"))
    assert card["state"] == "absent" and card["outcome"]["result"] == "undecided"
    assert card["rounds"] == {
        "earlier_prs": UNKNOWN,
        "review": UNKNOWN,
        "needs_fix": UNKNOWN,
        "fix": UNKNOWN,
    }
    assert card["launches"]["by_phase"] == {"REVIEW": exact(1)}
    assert card["latency"]["wall_clock_seconds"] == UNKNOWN


# -- a run log that does not show every launch (R4-F1, R5-F1) ---------------------------------

LOG_FIGURES = ("launches", "latency", "usage")


def _lossy_run(root: Path, loss: str) -> Path:
    """The whole run with one line lost, torn, another run's or malformed."""
    if loss == "absent":
        state = _state("lossy", Phase.READY_FOR_MERGE, current_pr_url=PR)
        return _write_run(root, state, [], log=False)
    state_dir = _whole_run(root)
    journal = next(state_dir.glob("logs/*/events.jsonl"))
    lines = journal.read_bytes().splitlines()
    review = json.loads(lines[4])
    assert review["phase"] == "REVIEW" and review["seq"] == 5
    if loss == "a lost launch line":
        del lines[4]
    elif loss == "a torn line":
        lines[4] = lines[4][:40]
    elif loss == "another run's line":
        lines[4] = json.dumps({**review, "run_id": _id("other")}).encode()
    elif loss == "a malformed attempt":
        lines[4] = json.dumps({**review, "attempt": "1"}).encode()
    else:
        raise AssertionError(loss)
    journal.write_bytes(b"\n".join(lines) + b"\n")
    return state_dir


LOSSES = (
    "a lost launch line",
    "a torn line",
    "another run's line",
    "a malformed attempt",
    "absent",
)


@pytest.mark.parametrize("loss", LOSSES)
def test_no_figure_read_from_an_incomplete_run_log_is_exact(tmp_path, loss):
    """Per run, in the summary, and in both renderings: every launch count, every
    denominator, every sum of seconds and every usage total, whatever is added later."""
    document = sc.scorecard([_lossy_run(tmp_path, loss)])
    (card,) = document["runs"]
    assert card["run_log"]["status"] == ("absent" if loss == "absent" else "incomplete")
    assert card["run_log"]["problems"]
    for part in (card, document["summary"]):
        figures = {
            path: figure
            for section in LOG_FIGURES
            for path, figure in _figures(part[section], section).items()
        }
        assert len(figures) >= 14
        exact_ones = {path for path, figure in figures.items() if figure["value"] is not None}
        assert exact_ones == set(), exact_ones
    assert document["summary"]["runs"]["incomplete_run_logs"] == 1
    for rendering in (sc.render(document), sc.render_html(document)):
        body = rendering.split("Limitations")[0]
        for label in (
            "agent launches (none attributed to a round)",
            "relaunches",
            "failed launches",
            "controller commands",
            "wall clock",
            "inside agent launches",
            "cost",
            "launches that reported a cost",
        ):
            values = re.findall(rf"{re.escape(label)}(?:: |</th><td>)([^<\n]*)", body)
            assert values and all(value.startswith("unknown") for value in values), (label, values)
        assert not re.search(r"\d+ of \d+ agent launches", body)
        phases = re.findall(r"agent launches by phase(?:: |</th><td>)([^<\n]*)", body)
        assert phases and all(
            row == "unknown" or row.endswith(", and others not known") for row in phases
        ), phases


def test_a_lost_launch_line_keeps_what_the_other_lines_show_as_a_part(tmp_path):
    card = _card(_lossy_run(tmp_path, "a lost launch line"))
    assert card["run_log"]["problems"] == [
        "1 step(s) have no line in the run log, 005-review-1 first"
    ]
    assert card["launches"]["agent"] == at_least(5)
    assert card["launches"]["by_phase"]["REVIEW"] == at_least(1)
    assert card["launches"]["timeouts"] == at_least(1)
    assert card["latency"]["agent_seconds"] == at_least(1.0)
    assert card["usage"]["cost_usd"] == at_least(0.0035)
    assert card["usage"]["cost_reported_launches"] == at_least(5)
    text = sc.render(sc.scorecard([tmp_path]))
    assert "launches that reported a cost: unknown (at least 5) of unknown (at least 5)" in text
    assert "cost: unknown (at least $0.003500)" in text


def test_rounds_and_blocks_come_from_the_state_so_a_lost_line_does_not_move_them(tmp_path):
    """The applied unblock's line is the one lost: the state's own history still has it."""
    state_dir = _whole_run(tmp_path)
    journal = next(state_dir.glob("logs/*/events.jsonl"))
    lines = journal.read_bytes().splitlines()
    assert json.loads(lines[6])["phase"] == "BLOCKED-unblock"
    journal.write_bytes(b"\n".join(lines[:6] + lines[7:]) + b"\n")
    document = sc.scorecard([state_dir])
    (card,) = document["runs"]
    assert card["run_log"]["status"] == "incomplete"
    assert card["blocks"]["ended_by_unblock"] == exact(1) and card["blocks"]["total"] == exact(1)
    assert card["rounds"]["review"] == exact(2)
    assert document["summary"]["blocks"]["total"] == exact(1)
    assert "BLOCKED stops a human had to lift: 1" in sc.render(document)


def test_without_a_state_the_run_logs_unblocks_are_a_part_and_never_a_total(tmp_path):
    state_dir = _write_run(tmp_path, None, [_agent(1), _unblock(2), _unblock(3)], run="logonly")
    blocks = _card(state_dir)["blocks"]
    assert blocks["ended_by_unblock"] == at_least(2)
    assert blocks["standing"] == UNKNOWN and blocks["total"] == at_least(2)
    quiet = _card(_write_run(tmp_path, None, [_agent(1)], run="quiet"))["blocks"]
    assert quiet["ended_by_unblock"] == UNKNOWN and quiet["total"] == UNKNOWN


def test_a_total_over_runs_is_unknown_as_soon_as_one_runs_log_is_incomplete(tmp_path):
    """The whole run's own six launches stay a known part of a total nobody can state, and
    a phase only the whole run shows is unknown too: the other run may hold launches of it."""
    _whole_run(tmp_path)
    other = _state("other", Phase.REVIEW, current_pr_url=PR)
    _write_run(tmp_path, other, [_agent(1), _agent(2, "REVIEW")], lost=(2,))
    summary = sc.scorecard([tmp_path])["summary"]
    assert summary["launches"]["agent"] == at_least(7)
    assert summary["launches"]["by_phase"] == {
        "ANALYZE_EXECUTE": at_least(3),
        "FIX": at_least(2),
        "REVIEW": at_least(2),
    }
    assert summary["usage"]["cost_reported_launches"] == at_least(6)
    assert summary["latency"]["agent_seconds"] == at_least(1.4)
    assert summary["rounds"]["review"] == exact(2)
    assert summary["runs"]["incomplete_run_logs"] == 1


# -- latency, cost and tokens -----------------------------------------------------------------


def test_a_launch_that_reported_no_cost_leaves_the_total_unknown_never_a_smaller_sum(tmp_path):
    state = _state("usage", Phase.REVIEW, current_pr_url=PR)
    records = [
        _agent(1, provider_summary={"cost_micro_usd": 1500}),
        _agent(2, "REVIEW"),
        _agent(3, "REVIEW", provider_summary={"cost_micro_usd": True, "context_tokens": -1}),
    ]
    usage = _card(_write_run(tmp_path, state, records))["usage"]
    assert usage == {
        "cost_usd": at_least(0.0015),
        "cost_reported_launches": exact(1),
        "context_tokens": UNKNOWN,
        "context_tokens_reported_launches": exact(0),
    }


def test_a_launch_whose_stamps_do_not_say_how_long_it_took_leaves_the_seconds_a_part(tmp_path):
    state = _state("stamps", Phase.REVIEW, current_pr_url=PR)
    records = [_agent(1), _agent(2, "REVIEW", started_at="", finished_at=""), _command(3)]
    latency = _card(_write_run(tmp_path, state, records))["latency"]
    assert latency["agent_seconds"] == at_least(0.2)
    assert latency["feedback_seconds"] == exact(0.1)
    assert latency["wall_clock_seconds"] == at_least(59.0)


# -- outcomes ---------------------------------------------------------------------------------


def _ended_runs(root: Path) -> None:
    for name, phase, extra in (
        ("done", Phase.DONE, {}),
        ("ready", Phase.READY_FOR_MERGE, {"current_pr_url": PR}),
        ("blocked", Phase.BLOCKED, {"block_reason": "b", "stop_code": "agent-blocked"}),
        ("failed", Phase.FAILED, {"block_reason": "f", "stop_code": "execution-failed"}),
        ("open", Phase.REVIEW, {"current_pr_url": PR}),
    ):
        _write_run(root, _state(name, phase, **extra), [_agent(1)])


def test_the_success_rate_is_over_the_runs_that_ended_and_an_open_run_is_counted_apart(tmp_path):
    _ended_runs(tmp_path)
    document = sc.scorecard([tmp_path])
    runs = document["summary"]["runs"]
    assert (runs["found"], runs["undecided"], runs["states_not_established"]) == (5, 0, 0)
    assert (runs["success"], runs["needs_human"], runs["open"]) == (exact(2), exact(2), exact(1))
    assert runs["ended"] == exact(4) and runs["success_rate"] == exact(0.5)
    assert runs["by_outcome"] == {
        "blocked": 1,
        "done": 1,
        "failed": 1,
        "in_progress": 1,
        "ready_for_merge": 1,
    }
    blocks = document["summary"]["blocks"]
    assert blocks["standing"] == exact(1) and blocks["standing_by_code"] == {"agent-blocked": 1}
    text = sc.render(document)
    assert "ended in success: 2 of 4 that ended" in text and "success rate: 50.0%" in text


def test_a_run_nothing_classifies_leaves_the_outcome_counts_and_the_rate_unknown(tmp_path):
    """A state that does not load may be a success, a stop or an open run: it is in no
    count as a zero, in the rate's denominator included."""
    _ended_runs(tmp_path)
    torn = _write_run(tmp_path, _state("torn", Phase.DONE), [_agent(1)])
    saved = (torn / "state.json").read_bytes()
    (torn / "state.json").write_bytes(unloadable_state("unknown-label", saved)[0])
    document = sc.scorecard([tmp_path])
    runs = document["summary"]["runs"]
    assert (runs["found"], runs["undecided"], runs["states_not_established"]) == (6, 1, 1)
    assert runs["success"] == at_least(2) and runs["needs_human"] == at_least(2)
    assert runs["open"] == at_least(1) and runs["ended"] == at_least(4)
    assert runs["success_rate"] == UNKNOWN
    summary = document["summary"]
    assert summary["blocks"]["standing"] == at_least(1)
    assert summary["blocks"]["total"] == at_least(1)
    assert summary["rounds"]["runs_with_earlier_prs"] == UNKNOWN
    assert summary["rounds"]["review"] == UNKNOWN
    text = sc.render(document)
    assert "ended in success: unknown (at least 2) of unknown (at least 4) that ended" in text
    assert "success rate: unknown" in text


def test_no_run_that_ended_has_no_rate(tmp_path):
    _write_run(tmp_path, _state("open", Phase.REVIEW, current_pr_url=PR), [_agent(1)])
    document = sc.scorecard([tmp_path])
    assert document["summary"]["runs"]["ended"] == exact(0)
    assert document["summary"]["runs"]["success_rate"] == UNKNOWN
    text = sc.render(document)
    assert "ended in success: 0 of 0 that ended" in text
    assert "success rate: none: no run ended" in text


def test_a_run_given_twice_or_copied_whole_is_one_run_with_its_figures(tmp_path):
    state_dir = _whole_run(tmp_path / "runs")
    shutil.copytree(state_dir, tmp_path / "backup" / ".autoforge")
    document = sc.scorecard([state_dir, tmp_path])
    (card,) = document["runs"]
    assert len(card["state_dirs"]) == 2 and card["state"] == "loaded"
    assert card["run_log"]["status"] == "complete"
    assert document["summary"]["runs"]["found"] == 1
    assert document["summary"]["launches"]["agent"] == exact(6)
    assert document["summary"]["rounds"]["review"] == exact(2)


def test_copies_of_a_run_that_disagree_establish_neither_its_state_nor_its_log(tmp_path):
    """An older copy beside the run it was taken from: nothing typed says which state is
    the final one, so no copy's rounds, outcome or launch counts are stated as the run's."""
    state_dir = _whole_run(tmp_path / "a-current")
    stale = tmp_path / "z-backup" / ".autoforge"
    shutil.copytree(state_dir, stale)
    earlier = _state("whole", Phase.REVIEW, current_pr_url=PR, review_round=1)
    (stale / "state.json").write_text(json.dumps(earlier.to_dict()), encoding="utf-8")
    journal = next(stale.glob("logs/*/events.jsonl"))
    journal.write_bytes(b"\n".join(journal.read_bytes().splitlines()[:2]) + b"\n")
    for step in sorted(journal.parent.glob("0*"))[2:]:
        step.rmdir()
    document = sc.scorecard([tmp_path])
    (card,) = document["runs"]
    assert card["state"] == "copies_disagree"
    assert card["outcome"] == {
        "result": "undecided",
        "outcome": "unknown",
        "code": "unknown",
        "phase": "",
    }
    assert card["rounds"]["review"] == UNKNOWN and card["blocks"]["standing"] == UNKNOWN
    assert card["run_log"]["status"] == "incomplete"
    assert card["run_log"]["problems"] == ["the 2 copies of the run log disagree"]
    figures = _figures({key: card[key] for key in (*LOG_FIGURES, "rounds")})
    assert {path for path, figure in figures.items() if figure["value"] is not None} == set()
    assert card["launches"]["agent"]["known_part"] in (1, 6)  # whichever copy is read
    runs = document["summary"]["runs"]
    assert (runs["found"], runs["undecided"], runs["states_not_established"]) == (1, 1, 1)
    assert runs["success"] == UNKNOWN and runs["success_rate"] == UNKNOWN


@pytest.mark.parametrize("where", ["another directory", "moved aside beside it"])
def test_a_refused_copy_of_a_run_leaves_the_copy_that_loads_unestablished(tmp_path, where):
    """R2-F1: an older copy that loads beside one of the same run the loader refuses (a
    newer protocol): what the refused one records may be another outcome, so the loaded
    one's outcome and rounds are not stated as the run's. Its run log still counts."""
    state_dir = _whole_run(tmp_path / "a-current")
    saved = (state_dir / "state.json").read_bytes()
    newer = unloadable_state("unknown-label", saved)[0]
    if where == "another directory":
        copy = tmp_path / "z-newer" / ".autoforge"
        shutil.copytree(state_dir, copy)
        (copy / "state.json").write_bytes(newer)
    else:
        (state_dir / "state.json.corrupt-20261130T000100Z").write_bytes(newer)
    document = sc.scorecard([tmp_path])
    (card,) = document["runs"]
    assert card["run_id"] == _id("whole")
    assert card["state"] == "copy_refused"
    assert card["outcome"]["result"] == "undecided" and card["outcome"]["outcome"] == "unknown"
    assert all(figure == UNKNOWN for figure in card["rounds"].values()), card["rounds"]
    assert card["blocks"]["standing"] == UNKNOWN
    # The run log is the same in every copy: what it establishes stays exact.
    assert card["run_log"]["status"] == "complete"
    assert card["launches"]["agent"] == exact(6)
    runs = document["summary"]["runs"]
    assert (runs["found"], runs["undecided"], runs["states_not_established"]) == (1, 1, 1)
    assert runs["success"] == UNKNOWN and runs["success_rate"] == UNKNOWN
    assert document["summary"]["rounds"]["review"] == UNKNOWN
    assert document["input_incomplete"] is False  # every path read, every file names its run
    # Without the refused copy the copy that loads is the run's final state, exactly.
    shutil.rmtree(tmp_path / "z-newer", ignore_errors=True)
    for refused in state_dir.glob("state.json.corrupt-*"):
        refused.unlink()
    (whole,) = sc.scorecard([tmp_path])["runs"]
    assert whole["state"] == "loaded" and whole["rounds"]["review"] == exact(2)
    assert whole["outcome"]["result"] == "success"


def test_what_could_not_be_read_leaves_every_total_a_part(tmp_path):
    """A path given that is not there, and a state file that names no run: what either
    holds is in no card, so no total over the runs is stated as the whole."""
    state_dir = _whole_run(tmp_path / "runs")
    whole = sc.scorecard([state_dir])
    assert whole["input_incomplete"] is False
    torn = tmp_path / "torn" / ".autoforge"
    torn.mkdir(parents=True)
    (torn / "state.json").write_text("{", encoding="utf-8")
    for paths in ([state_dir, tmp_path / "missing"], [state_dir, torn]):
        document = sc.scorecard(paths)
        assert document["input_incomplete"] is True
        summary = document["summary"]
        assert summary["runs"]["found"] == 1
        assert summary["runs"]["success"] == at_least(1)
        assert summary["runs"]["success_rate"] == UNKNOWN
        assert summary["launches"]["agent"] == at_least(6)
        assert summary["rounds"]["review"] == at_least(2)
        assert summary["blocks"]["total"] == at_least(1)
        assert summary["usage"]["cost_usd"] == at_least(0.004)
        totals = {
            path: figure
            for path, figure in _figures(summary).items()
            if figure["value"] is not None
        }
        assert totals == {}, totals
        # The run that was read keeps its own exact figures.
        assert document["runs"] == whole["runs"]
        assert "complete: no" in sc.render(document)
    assert [
        entry["stage"] for entry in sc.scorecard(paths[:1] + [tmp_path / "missing"])["unreadable"]
    ] == ["discovery"]
    assert sc.scorecard([state_dir, torn])["unidentified_states"] == 1


def test_every_state_directory_below_a_path_is_a_run_however_deep_or_nested(tmp_path):
    """R1-F2: a scheduler's states lie below the common dir past stop_corpus's depth, and
    a state directory can hold another: neither is left out of a scorecard that then
    reads as the whole input."""
    root = tmp_path / "repo"
    issues = root / ".git" / "autoforge" / "scheduler" / "issues"
    deep = _write_run(issues / "7", _state("seven", Phase.READY_FOR_MERGE), [], run="state")
    assert len(deep.relative_to(root).parts) > sc.stop_corpus.MAX_DEPTH
    outer = _write_run(root, _state("outer", Phase.DONE), [], run="outer")
    inner = _write_run(outer, _state("inner", Phase.REVIEW, current_pr_url=PR), [], run="inner")
    document = sc.scorecard([root])
    assert sorted(card["run_id"] for card in document["runs"]) == sorted(
        _id(name) for name in ("seven", "outer", "inner")
    )
    found = {path for card in document["runs"] for path in card["state_dirs"]}
    assert found == {str(path.resolve()) for path in (deep, outer, inner)}
    assert document["input_incomplete"] is False
    runs = document["summary"]["runs"]
    assert (runs["found"], runs["success"], runs["open"]) == (3, exact(2), exact(1))


# What a directory found below a parent may hold: every shape a state.json that names no run
# can take, under a configured name or the default one, with no run log and nothing moved aside.
NAMELESS_STATES = {
    "torn": "{",
    "empty": "",
    "not-json": "not json",
    "empty-object": "{}",
    "a-list": "[]",
    "memory-off-fixture": (
        sc.REPO / "tests" / "fixtures" / "memory_off_baseline" / "state.json"
    ).read_text(encoding="utf-8"),
}


@pytest.mark.parametrize("name", [".autoforge", "custom-state", "deep/er/state"])
@pytest.mark.parametrize("shape", sorted(NAMELESS_STATES))
def test_a_state_json_naming_no_run_below_a_parent_leaves_every_total_a_part(tmp_path, shape, name):
    """R3-F1, R2-F2: what a state.json that names no run is cannot be told from what it
    lacks (a damaged run under a configured name has a fixture's shape), so none found
    below a parent is taken for unrelated. Each leaves the input incomplete and is listed,
    beside a run or alone, whatever it holds and wherever it lies."""
    root = tmp_path / "repo"
    found = root / name
    found.mkdir(parents=True)
    (found / "state.json").write_text(NAMELESS_STATES[shape], encoding="utf-8")
    listed = [str((found / "state.json").resolve())]
    for beside in (False, True):
        if beside:
            _write_run(root, _state("done", Phase.DONE), [_agent(1)], run="done")
        document = sc.scorecard([root])
        assert document["input_incomplete"] is True
        assert document["unidentified_state_files"] == listed
        assert document["excluded"] == []
        runs = document["summary"]["runs"]
        assert runs["success"] == (at_least(1) if beside else UNKNOWN)
        assert runs["success_rate"] == UNKNOWN
        assert all(f["value"] is None for f in _figures(document["summary"]).values())
        text = sc.render(document)
        assert "complete: no" in text and f"{listed[0]}: names no run" in text


def test_a_damaged_custom_state_directory_is_no_proof_of_an_unrelated_file(tmp_path):
    """R3-F1: a parent holds genuine runs, a configured state directory whose state.json
    is torn and whose log is gone (no run id, no log survives), this repository's
    Memory-off fixture and other files named state.json. Nothing is set aside by what it
    lacks: the totals stay a part until the reader names what to leave out, and leaving
    out the fixtures still leaves the damaged run's uncertainty in every total."""
    root = tmp_path / "repo"
    _write_run(root, _state("done", Phase.DONE), [_agent(1)], run="done")
    # A state directory under a configured name, marked by its run log.
    renamed = root / "custom-state"
    renamed.mkdir(parents=True)
    _write_run(tmp_path / "scratch", _state("renamed", Phase.READY_FOR_MERGE), [_agent(1)])
    for entry in (tmp_path / "scratch" / _id("renamed") / ".autoforge").iterdir():
        entry.rename(renamed / entry.name)
    named = root / "elsewhere"
    named.mkdir()
    (named / "state.json").write_text(
        json.dumps(_state("named", Phase.REVIEW, current_pr_url=PR).to_dict()), encoding="utf-8"
    )
    # The damaged run: a configured name, a torn state, no run log.
    damaged = root / "runs-state"
    damaged.mkdir()
    (damaged / "state.json").write_text('{"run_id": "', encoding="utf-8")
    fixtures = root / "tests" / "fixtures"
    copied = fixtures / "memory_off_baseline"
    copied.mkdir(parents=True)
    shutil.copy2(
        sc.REPO / "tests" / "fixtures" / "memory_off_baseline" / "state.json",
        copied / "state.json",
    )
    (fixtures / "tool").mkdir()
    (fixtures / "tool" / "state.json").write_text("{}", encoding="utf-8")
    genuine = sorted(_id(name) for name in ("done", "renamed", "named"))
    nameless = {str((d / "state.json").resolve()) for d in (damaged, copied, fixtures / "tool")}

    def report(*exclude: Path) -> dict:
        document = sc.scorecard([root], exclude)
        assert sorted(card["run_id"] for card in document["runs"]) == genuine
        assert document["excluded"] == sorted(str(path.resolve()) for path in exclude)
        return document

    everything = report()
    assert set(everything["unidentified_state_files"]) == nameless
    # The fixtures named as no run's: the damaged run is still read, still a part.
    without_fixtures = report(fixtures)
    assert without_fixtures["unidentified_state_files"] == [str((damaged / "state.json").resolve())]
    for document in (everything, without_fixtures):
        assert document["input_incomplete"] is True
        runs = document["summary"]["runs"]
        assert (runs["found"], runs["success"], runs["open"]) == (3, at_least(2), at_least(1))
        assert runs["success_rate"] == UNKNOWN
        assert "complete: no" in sc.render(document)
    text = sc.render(without_fixtures)
    assert f"{fixtures.resolve()}: excluded by --exclude" in text
    # Only once the reader names the damaged one too is the narrower scope whole.
    named_scope = report(fixtures, damaged)
    assert named_scope["input_incomplete"] is False
    assert named_scope["unidentified_state_files"] == []
    runs = named_scope["summary"]["runs"]
    assert (runs["found"], runs["success"], runs["open"]) == (3, exact(2), exact(1))
    # An exclusion is the reader's to make: given as a path, a fixture is read.
    given = sc.scorecard([copied])
    assert given["unidentified_states"] == 1 and given["input_incomplete"] is True


def test_an_exclusion_names_a_directory_or_is_refused(tmp_path, capsys):
    """--exclude is the one way out of the figures: a name that is no directory (a typo, a
    link, a file) is refused before anything is read, and one that is is listed."""
    runs = tmp_path / "runs"
    _write_run(runs, _state("done", Phase.DONE), [_agent(1)], run="done")
    (runs / "file").write_text("", encoding="utf-8")
    (runs / "link").symlink_to(runs / "done")
    for wrong in ("missing", "file", "link"):
        assert sc.main(["report", str(runs), "--exclude", str(runs / wrong)]) == 2
        assert f"--exclude {runs / wrong}" in capsys.readouterr().err
    assert sc.main(["report", str(runs), "--exclude", str(runs / "done"), "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["excluded"] == [str((runs / "done").resolve())]
    assert document["runs"] == [] and document["input_incomplete"] is False


def test_an_exclusion_covers_every_path_below_it_however_given(tmp_path):
    """An exclusion leaves out its directory and all below it: a descendant given directly,
    or overlapping another path given, is not read, nor is a run log inside the exclusion."""
    root = tmp_path / "root"
    _write_run(root, _state("kept", Phase.DONE), [_agent(1)], run="kept")
    excluded = root / "excluded"
    nested = excluded / "nested"
    _write_run(nested, _state("hidden", Phase.DONE), [_agent(1)], run="hidden")
    (nested / "tool").mkdir()
    (nested / "tool" / "state.json").write_text("{}", encoding="utf-8")
    unreadable = nested / "missing"  # given, but under the exclusion: no error either
    inputs = (
        [root, nested],
        [nested, root],
        [nested],
        [excluded],
        [root, excluded, nested / "hidden"],
        [root, unreadable],
    )
    for paths in inputs:
        document = sc.scorecard(paths, [excluded])
        reached = [p for p in paths if not str(p.resolve()).startswith(str(excluded.resolve()))]
        expected = [_id("kept")] if reached else []
        assert [card["run_id"] for card in document["runs"]] == expected, paths
        assert document["unidentified_state_files"] == [], paths
        assert document["unreadable"] == [] and document["input_incomplete"] is False, paths
        assert document["excluded"] == [str(excluded.resolve())]
    # Given through a different spelling (a `..` hop) it is still below the exclusion.
    around = nested / ".." / "nested"
    assert sc.scorecard([around], [excluded])["runs"] == []
    # Without the exclusion the same overlapping paths read the nested run once.
    document = sc.scorecard([root, nested])
    assert sorted(card["run_id"] for card in document["runs"]) == sorted(
        [_id("kept"), _id("hidden")]
    )
    assert document["unidentified_states"] == 1

    # A run log directory inside an exclusion is no evidence, even below a state directory
    # that is read: the run keeps its state and has no log; one only logged is not found.
    state_dir = _write_run(tmp_path / "logged", _state("half", Phase.DONE), [_agent(1)], run="half")
    other = state_dir / "logs" / _id("only-logged")
    other.mkdir()
    (other / "events.jsonl").write_bytes(b"")
    document = sc.scorecard([state_dir], [state_dir / "logs" / _id("half"), other])
    (card,) = document["runs"]
    assert card["run_id"] == _id("half")
    assert card["state"] == "loaded" and card["run_log"]["status"] == "absent"
    # The whole logs directory excluded: a state directory with nothing else is none.
    logs_only = tmp_path / "logs-only"
    (logs_only / "logs" / _id("ghost")).mkdir(parents=True)
    (logs_only / "logs" / _id("ghost") / "events.jsonl").write_bytes(b"")
    assert sc.scorecard([logs_only])["runs"] != []
    assert sc.scorecard([logs_only], [logs_only / "logs"])["runs"] == []


def test_a_breakdown_says_none_only_for_a_known_zero(tmp_path):
    """Beside a total that is not known, no phase and no reason code reads as none."""
    quiet = _state("quiet", Phase.BLOCKED, block_reason="b", stop_code="agent-blocked")
    _write_run(tmp_path / "whole", quiet, [])
    text = sc.render(sc.scorecard([tmp_path / "whole"]))
    assert text.count("agent launches by phase: none") == 2  # the summary and the run
    assert "still BLOCKED, by reason code: agent-blocked 1" in text
    assert "still BLOCKED: 1 (agent-blocked)" in text
    _write_run(tmp_path / "bare", _state("bare", Phase.REVIEW, current_pr_url=PR), [], log=False)
    blocked = _state("torn", Phase.BLOCKED, block_reason="b")
    torn = _write_run(tmp_path / "bare", blocked, [], log=False)
    saved = (torn / "state.json").read_bytes()
    (torn / "state.json").write_bytes(unloadable_state("unknown-label", saved)[0])
    document = sc.scorecard([tmp_path / "bare"])
    for rendering in (sc.render(document), sc.render_html(document)):
        body = rendering.split("Limitations")[0]
        assert not re.search(r"(?:: |<td>)none\b", body), body
        assert len(re.findall(r"agent launches by phase(?:: |</th><td>)unknown", body)) == 3
        assert re.search(r"still BLOCKED, by reason code(?:: |</th><td>)unknown", body)


def test_a_complete_log_with_no_launch_used_nothing(tmp_path):
    _write_run(tmp_path, _state("quiet", Phase.REVIEW, current_pr_url=PR), [])
    document = sc.scorecard([tmp_path])
    (card,) = document["runs"]
    assert card["run_log"]["status"] == "complete"
    assert card["launches"]["agent"] == exact(0)
    assert card["usage"]["cost_usd"] == exact(0) and card["usage"]["context_tokens"] == exact(0)
    assert document["summary"]["usage"]["cost_usd"] == exact(0)
    assert sc.scorecard([tmp_path / "nothing-here"])["summary"]["runs"]["found"] == 0


# -- the command: one JSON document, one page, nothing else written (R1-F3) -------------------


def test_report_reads_and_writes_nothing_but_the_page_it_was_asked_for(tmp_path, capsys):
    runs = tmp_path / "runs"
    _whole_run(runs)
    before = state_tree(runs)
    page = tmp_path / "out" / "card.html"
    page.parent.mkdir()
    assert sc.main(["report", str(runs), "--html", str(page)]) == 0
    assert sc.main(["report", str(runs), "--json"]) == 0
    assert state_tree(runs) == before
    assert [entry.name for entry in page.parent.iterdir()] == ["card.html"]
    assert "AutoForge run scorecard" in capsys.readouterr().out


def test_a_page_onto_or_inside_a_path_that_is_read_is_refused(tmp_path, capsys):
    state_dir = _whole_run(tmp_path / "runs")
    earlier = tmp_path / "before.json"
    earlier.write_text(json.dumps(sc.scorecard([state_dir])), encoding="utf-8")
    before = state_tree(tmp_path)
    runs = str(tmp_path / "runs")
    for target in (state_dir / "card.html", tmp_path / "runs" / "card.html", earlier):
        command = ["report", str(state_dir), runs, "--against", str(earlier), "--html"]
        assert sc.main([*command, str(target)]) == 2
    assert sc.main(["baseline", "--against", str(sc.RECORD), "--html", str(sc.RECORD)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.count("is only read") == 4
    assert state_tree(tmp_path) == before


def test_a_page_onto_another_name_for_what_is_read_never_writes_into_it(tmp_path, capsys):
    """R1-F1: a hard link outside the input to a state file or a run log is no input's
    name, so the page goes there, as a new file renamed onto it: the input keeps its
    bytes. A second name for an input itself, or for a directory above the page, is
    refused as the input is."""
    state_dir = _whole_run(tmp_path / "runs")
    journal = next(state_dir.glob("logs/*/events.jsonl"))
    out = tmp_path / "out"
    out.mkdir()
    aliases = {out / "state.html": state_dir / "state.json", out / "log.html": journal}
    for alias, original in aliases.items():
        alias.hardlink_to(original)
    before = state_tree(tmp_path / "runs")
    saved = {original: original.read_bytes() for original in aliases.values()}
    for alias in aliases:
        assert sc.main(["report", str(state_dir), "--html", str(alias)]) == 0
        assert alias.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert {original: original.read_bytes() for original in aliases.values()} == saved
    assert state_tree(tmp_path / "runs") == before
    assert all(original.stat().st_nlink == 1 for original in aliases.values())
    assert sorted(entry.name for entry in out.iterdir()) == ["log.html", "state.html"]
    capsys.readouterr()

    earlier = tmp_path / "before.json"
    earlier.write_text(json.dumps(sc.scorecard([state_dir])), encoding="utf-8")
    (out / "before.html").hardlink_to(earlier)
    command = ["report", str(state_dir), "--against", str(earlier), "--html"]
    assert sc.main([*command, str(out / "before.html")]) == 2
    assert earlier.read_bytes() == (out / "before.html").read_bytes()
    assert "another name for a path that is only read" in capsys.readouterr().err


def test_a_page_whose_directory_is_another_name_for_an_input_is_refused(tmp_path, monkeypatch):
    """A directory reached by a name no resolution undoes (a bind mount) is the input by
    what it is: compared by device and inode, its page is refused."""
    state_dir = _whole_run(tmp_path / "runs")
    mounted = tmp_path / "mounted"
    mounted.mkdir()
    real = sc._identity

    def as_if_bound(path: Path):
        return real(state_dir) if Path(path) == mounted.resolve() else real(path)

    monkeypatch.setattr(sc, "_identity", as_if_bound)
    before = state_tree(tmp_path)
    assert sc.main(["report", str(state_dir), "--html", str(mounted / "card.html")]) == 2
    assert state_tree(tmp_path) == before


def test_a_failed_page_leaves_no_file_behind(tmp_path, monkeypatch):
    state_dir = _whole_run(tmp_path / "runs")
    out = tmp_path / "out"
    out.mkdir()

    def refuse(*_args):
        raise PermissionError

    monkeypatch.setattr(sc.os, "replace", refuse)
    assert sc.main(["report", str(state_dir), "--html", str(out / "card.html")]) == 2
    assert list(out.iterdir()) == []


def test_json_output_is_one_document_whatever_else_is_asked(tmp_path, capsys):
    runs = tmp_path / "runs"
    _whole_run(runs)
    assert sc.main(["report", str(runs), "--json"]) == 0
    earlier = tmp_path / "before.json"
    earlier.write_text(capsys.readouterr().out, encoding="utf-8")
    _write_run(runs, _state("later", Phase.BLOCKED, block_reason="b"), [_agent(1)])
    page = tmp_path / "card.html"
    assert sc.main(["report", str(runs), "--json", "--against", str(earlier)]) == 0
    compared = json.loads(capsys.readouterr().out)
    assert sc.main(["report", str(runs), "--json", "--html", str(page)]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == sc.SCHEMA
    moved = {entry["path"]: entry for entry in compared["comparison"]["differences"]}
    assert moved["runs.found"] == {"path": "runs.found", "before": "1", "after": "2"}
    assert moved["launches.agent"]["after"] == "7"
    assert moved["blocks.standing_by_code.unknown"]["before"] == "absent"
    assert "rounds.review" not in moved


def test_what_moved_since_an_earlier_scorecard_is_rendered_and_an_unknown_reads_as_one(tmp_path):
    runs = tmp_path / "runs"
    state_dir = _whole_run(runs)
    earlier = sc.scorecard([runs])
    journal = next(state_dir.glob("logs/*/events.jsonl"))
    journal.write_bytes(b"\n".join(journal.read_bytes().splitlines()[:-1]) + b"\n")
    document = sc.scorecard([runs])
    document["comparison"] = sc.compare_scorecards(earlier, document, "before.json")
    text = sc.render(document)
    assert "What moved since before.json" in text
    assert "launches.agent: 6 -> unknown (at least 5)" in text
    same = sc.compare_scorecards(earlier, earlier, "before.json")
    assert same["differences"] == []
    assert "differences: none" in sc.render({**earlier, "comparison": same})


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"schema": "autoforge.stop-corpus/4"}',
        '{"schema": "autoforge.run-scorecard/1"}',
        '{"schema": "autoforge.run-scorecard/1", "summary": 3}',
        '{"schema": "autoforge.run-scorecard/1", "summary": {"runs": {"value": "many"}}}',
    ],
)
def test_a_file_that_is_no_scorecard_is_refused_before_anything_is_printed(
    tmp_path, capsys, content
):
    earlier = tmp_path / "before.json"
    earlier.write_text(content, encoding="utf-8")
    assert sc.main(["report", str(tmp_path), "--json", "--against", str(earlier)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "before.json" in captured.err


def test_the_page_is_self_contained_and_escapes_what_it_shows(tmp_path):
    hostile = tmp_path / "<script>alert(1)</script>&"
    _whole_run(hostile)
    page = sc.render_html(sc.scorecard([tmp_path]))
    assert "<script" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;&amp;" in page
    assert not re.search(r"https?://|<link|<img|<iframe|@import|url\(", page)
    assert page.startswith("<!doctype html>") and page.count("<h2>") >= 6


# -- the recorded baseline ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def record() -> dict:
    return json.loads(sc.RECORD.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def fresh() -> dict:
    """This checkout's baseline, two passes: it raises if they disagree."""
    return sc.baseline_document(repetitions=2)


def test_the_record_is_pinned_and_says_what_kind_of_evidence_it_is(record):
    assert record["schema"] == sc.BASELINE_SCHEMA
    assert record["pin"] == {"main_sha": PIN}
    assert record["evidence"] == evaluation.FIXTURE and "no real run" in record["not_evidence"]
    assert set(record["subject"]) == {"controller_sha256", "instrument_sha256"}
    assert len(record["reproducible"]["runs"]) == 6
    assert all(
        not run["harness_checks_failed"] and run["scorecard"]["run_log"]["status"] == "complete"
        for run in record["reproducible"]["runs"].values()
    )


def test_the_record_holds_its_seconds_and_where_they_were_measured(record):
    """R1-F1: the latency a later evaluation compares with is in the record itself."""
    latency = record["latency"]
    assert latency["provenance"] == evaluation.SYNTHETIC
    assert set(latency["environment"]) == {"system", "machine", "python", "cpu_count"}
    assert all(latency["environment"].values()) and re.fullmatch(
        r"\d{4}-\d\d-\d\d", latency["date"]
    )
    assert latency["repetitions"] >= 5
    spreads = [latency["totals"][key] for key in sc.LATENCY_MEASURES]
    spreads += [latency["feedback_seconds_per_command"]]
    spreads += [run[key] for run in latency["runs"].values() for key in sc.LATENCY_MEASURES]
    assert len(spreads) == 4 + 6 * 3
    for spread in spreads:
        assert len(spread["samples"]) == latency["repetitions"]
        assert all(isinstance(sample, float) and sample >= 0 for sample in spread["samples"])
        assert spread["min"] <= spread["median"] <= spread["max"]
    assert latency["totals"]["feedback_seconds"]["median"] > 0
    assert latency["feedback_commands"] == 8


def test_the_records_summary_is_what_its_runs_add_up_to(record):
    runs = record["reproducible"]["runs"].values()
    summary = record["reproducible"]["summary"]
    views = [run["evaluation"] for run in runs]
    assert summary["evaluation"]["runs"] == len(views)
    assert summary["evaluation"]["verified_success"] == sum(
        view["outcome"] == evaluation.VERIFIED for view in views
    )
    cards = [run["scorecard"] for run in runs]
    for section, key in (
        ("rounds", "review"),
        ("rounds", "fix"),
        ("launches", "agent"),
        ("launches", "relaunches"),
        ("launches", "commands"),
        ("blocks", "total"),
        ("usage", "cost_reported_launches"),
    ):
        assert summary["scorecard"][section][key] == exact(
            sum(card[section][key]["value"] for card in cards)
        ), (section, key)
    # Two of sixteen launches reported a cost, so the total is the known part, never a sum.
    assert summary["scorecard"]["usage"]["cost_usd"] == at_least(0.0015)
    assert summary["scorecard"]["usage"]["context_tokens"] == UNKNOWN


def test_a_fresh_baseline_is_the_record_while_the_controller_is_the_pinned_one(record, fresh):
    """The record is what the tool produces from the pinned controller, whatever has changed
    in the instrument since: a change there that moves a figure fails here, and is either
    undone or re-recorded at the pin, which the controller still is. Once the controller
    itself moves (#575 to #579 will move it) a difference is what ``baseline --against``
    reports, and no test decides it."""
    comparison = sc.compare_baselines(record, fresh, "the record")
    if not comparison["controller_unchanged"]:
        pytest.skip("src/autoforge has moved since the pin: the comparison is a report now")
    assert comparison["differences"] == []


def test_a_fresh_baseline_has_the_records_shape_and_its_seconds_compare(record, fresh):
    comparison = sc.compare_baselines(record, fresh, "the record")
    assert fresh["pin"] is None and fresh["schema"] == record["schema"]
    assert fresh["subject"] == sc.subject()
    assert set(fresh["reproducible"]["runs"]) == set(record["reproducible"]["runs"])
    assert _figures(fresh["reproducible"]).keys() == _figures(record["reproducible"]).keys()
    assert {entry["measure"] for entry in comparison["latency"]} == {
        *sc.LATENCY_MEASURES,
        "feedback_seconds_per_command",
    }
    assert all(entry["ratio"] > 0 for entry in comparison["latency"])
    page = sc.render_html({**fresh, "comparison": comparison})
    assert "Against the record the record" in page and "<script" not in page


def test_a_comparison_lists_what_moved_and_seconds_decide_nothing(record):
    moved = json.loads(json.dumps(record))
    moved["subject"]["controller_sha256"] = "0" * 64
    moved["reproducible"]["summary"]["scorecard"]["launches"]["agent"] = at_least(15)
    for spread in moved["latency"]["totals"].values():
        spread["median"] *= 2
    comparison = sc.compare_baselines(record, moved, "RECORD.json")
    assert comparison["controller_unchanged"] is False
    assert comparison["instrument_unchanged"] is True
    assert comparison["recorded_pin"] == PIN
    assert comparison["differences"] == [
        {
            "path": "summary.scorecard.launches.agent",
            "before": "16",
            "after": "unknown (at least 15)",
        }
    ]
    ratios = {entry["measure"]: entry["ratio"] for entry in comparison["latency"]}
    assert ratios["feedback_seconds"] == 2.0 and ratios["feedback_seconds_per_command"] == 1.0
    text = sc.render({**moved, "comparison": comparison})
    assert "controller: changed since the record" in text
    assert "summary.scorecard.launches.agent: 16 -> unknown (at least 15)" in text
    assert "decides nothing" in text


def test_two_passes_that_disagree_state_no_baseline(monkeypatch, record):
    passes = iter(
        [
            (record["reproducible"], {}),
            ({**record["reproducible"], "summary": {"evaluation": {"runs": 7}}}, {}),
        ]
    )
    monkeypatch.setattr(sc, "measure_baseline", lambda workspace: next(passes))
    with pytest.raises(sc.ScorecardError, match="two passes of the fixture disagree"):
        sc.baseline_document(repetitions=2)


def test_baseline_json_is_one_document_with_its_comparison_inside(capsys, monkeypatch, fresh):
    monkeypatch.setattr(
        sc, "baseline_document", lambda repetitions, pin: json.loads(json.dumps(fresh))
    )
    assert sc.main(["baseline", "--json", "--against", str(sc.RECORD)]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["comparison"]["against"] == str(sc.RECORD)
    assert sc.main(["baseline", "--against", str(sc.RECORD)]) == 0
    assert "Against the record" in capsys.readouterr().out


def _commit_all(repo: Path, message: str) -> str:
    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), *NO_AUTO_MAINTENANCE, *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)
    return git("rev-parse", "HEAD")


def test_a_pin_is_refused_unless_this_checkouts_controller_is_that_commits(tmp_path):
    repo = git_repo(tmp_path / "repo")
    module = repo / sc.CONTROLLER / "engine.py"
    module.parent.mkdir(parents=True)
    module.write_text("A = 1\n", encoding="utf-8")
    pinned = _commit_all(repo, "the pin")
    sc.verify_pin(pinned, repo)
    (repo / "tests").mkdir()
    (repo / "tests" / "tool.py").write_text("B = 2\n", encoding="utf-8")
    sc.verify_pin(pinned, repo)  # the instrument may be newer than the pin
    later = _commit_all(repo, "tooling")
    sc.verify_pin(pinned, repo)
    (module.parent / "new.py").write_text("C = 3\n", encoding="utf-8")
    with pytest.raises(sc.ScorecardError, match="is not what"):
        sc.verify_pin(pinned, repo)
    (module.parent / "new.py").unlink()
    module.write_text("A = 2\n", encoding="utf-8")
    with pytest.raises(sc.ScorecardError, match="is not what"):
        sc.verify_pin(later, repo)
    with pytest.raises(sc.ScorecardError, match="full 40-character"):
        sc.verify_pin(pinned[:12], repo)
    with pytest.raises(sc.ScorecardError, match="could not compare"):
        sc.verify_pin("0" * 40, repo)


# -- the document held to the record -----------------------------------------------------------


def test_the_baseline_document_quotes_the_record(record):
    text = " ".join(DOC.read_text(encoding="utf-8").split())
    summary = record["reproducible"]["summary"]
    quality, card = summary["evaluation"], summary["scorecard"]
    latency = record["latency"]
    environment = latency["environment"]
    for quoted in (
        PIN,
        record["subject"]["controller_sha256"],
        f"{quality['verified_success']} of {quality['runs']} runs are verified successes",
        f"{card['runs']['success']['value']} of {card['runs']['ended']['value']} runs that ended",
        f"| REVIEW rounds recorded | {card['rounds']['review']['value']} |",
        f"| Rounds that asked for a fix | {card['rounds']['needs_fix']['value']} |",
        f"| FIX rounds recorded | {card['rounds']['fix']['value']} |",
        f"| Agent launches | {card['launches']['agent']['value']} |",
        f"| Relaunches | {card['launches']['relaunches']['value']} |",
        f"| Controller commands | {card['launches']['commands']['value']} |",
        f"| Controller commands that failed | {card['launches']['commands_failed']['value']} |",
        f"| Manual `BLOCKED` stops | {card['blocks']['total']['value']} |",
        f"{card['usage']['cost_reported_launches']['value']} of "
        f"{card['launches']['agent']['value']} launches reported a cost",
        f"{latency['repetitions']} passes",
        f"{environment['system']} {environment['machine']}",
        f"Python {environment['python']}",
        latency["date"],
    ):
        assert quoted in text, quoted
    for key in (*sc.LATENCY_MEASURES, "feedback_seconds_per_command"):
        spread = latency["totals"].get(key) or latency[key]
        row = f"| `{key}` | {spread['median']:.3f} | {spread['min']:.3f} | {spread['max']:.3f} |"
        assert row in text, row


def test_the_documents_commands_are_the_tools(record):
    text = DOC.read_text(encoding="utf-8")
    for command in (
        "uv run python -m tests.run_scorecard report",
        "uv run python -m tests.run_scorecard baseline --against "
        "tests/fixtures/inner_loop_baseline/baseline.json",
        f"uv run python -m tests.run_scorecard baseline --pin {PIN} --json",
    ):
        assert command in text, command
    assert sc.RECORD.relative_to(sc.REPO).as_posix() in text
