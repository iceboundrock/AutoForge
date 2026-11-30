"""A lightweight scorecard of AutoForge runs, from what ``.autoforge/`` already holds (#617).

No test: the tool a maintainer runs by hand to see, at a glance, how the inner
loop is doing while EPIC #573 changes it. It reads the state directories it is
given, read only, and reports for each run and over all of them:

- the **outcome**: how the run stopped (:mod:`autoforge.stop_classification`,
  as ``tests/stop_corpus.py`` classifies it), and whether that is an
  end-to-end success, a stop that needs a human, or a run still open;
- **round churn**: the REVIEW and FIX rounds the controller recorded as completed
  (:func:`recorded_rounds`), and apart from them the launches: by phase, relaunches,
  correction launches, failed launches and timeouts, each ``unknown`` on an incomplete
  run log (:func:`churn`);
- **blocks**: each BLOCKED stop a human had to end (an applied ``unblock``)
  or that still stands, with its reason code (:func:`blocks`);
- **latency**: the seconds the agents ran, the seconds the controller's own
  commands (validation, pre-merge verification) ran, and the run's wall clock;
- **cost**: the USD cost and the context tokens each launch reported, with
  how many launches reported none.

::

    uv run python -m tests.run_scorecard report ~/code/AutoForge/.autoforge
    uv run python -m tests.run_scorecard report --json RUN_DIR [RUN_DIR ...] > card.json
    uv run python -m tests.run_scorecard report --html card.html RUN_DIR
    uv run python -m tests.run_scorecard baseline [--json] [--out FILE] [--compare FILE]
        [--latency-out FILE] [--compare-latency FILE] [--latency-samples N]

``report`` writes nothing but the one HTML file ``--html`` names, which may not
lie inside a path it reads. ``baseline`` plays the evaluation fixture's
single-agent baseline (``tests/evaluation_fixture.py``, #318) through the real
engine in a temporary directory and scores it twice, by the #318 harness and by
this scorecard: the pre-remediation baseline of ``docs/inner-loop-baseline.md``.
Its seconds vary from play to play, so they are kept apart, in a latency record
taken over several plays with the host's environment (``--latency-out``), and
compared as a report (``--compare-latency``). With ``--json``, stdout is the one
JSON document, and every comparison goes to stderr.

**Conventions it keeps (#318).** A value is ``measured`` only when every launch
it sums is on record and reported it; otherwise it is ``unknown``, with what is
known of it as ``known_part``, never a zero. A run log line is read only when
``tests/evaluation.py`` admits it, so a lost or foreign line makes the run's log
incomplete instead of being parsed around. Only typed fields are read: no
``block_reason``, no error text, no agent prose. Discovery, de-duplication of a
run found twice and classification are ``tests/stop_corpus.py``'s.

**What it adds to nothing.** No state protocol version, no new file under
``.autoforge/``, no service: everything it reports is already written by the
controller, and its limitations (:data:`LIMITATIONS`) are printed with every
summary.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import platform
import statistics
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from autoforge.loop_guard import RESULT_NEEDS_FIX
from autoforge.state import AutoForgeState
from autoforge.stop_classification import StopOutcome
from tests import stop_corpus
from tests.evaluation import (
    MEASURED,
    SYNTHETIC,
    UNKNOWN,
    _agent_lines,
    _instant,
    _usage,
    _wall_clock,
    admitted_lines,
    read_journal,
    run_log_problems,
)
from tests.stop_corpus import launch_kind, operator_kind

SCHEMA = "autoforge.run-scorecard/1"
BASELINE_SCHEMA = "autoforge.inner-loop-baseline/1"
LATENCY_SCHEMA = "autoforge.inner-loop-latency/1"

# The default branch's head the pre-remediation baseline is pinned to: main
# before any of #575 to #579 landed (docs/inner-loop-baseline.md).
PINNED_MAIN_SHA = "17c0d549dad458a4a1c5747ceaf731eafbc2f1a5"
REPO = Path(__file__).resolve().parent.parent
BASELINE_FILE = REPO / "tests" / "fixtures" / "scorecard" / "inner_loop_baseline.json"
# The seconds the same baseline took, kept apart from it (R1-F1 of PR #619): they are
# the host's speed, so they vary between two plays and would make the baseline file
# unreproducible, but a later evaluation compares latency against them.
LATENCY_FILE = REPO / "tests" / "fixtures" / "scorecard" / "inner_loop_latency.json"
LATENCY_SAMPLES = 5
LATENCY_MEASURES = ("agent_seconds", "feedback_seconds", "wall_clock_seconds")
# What a fixture baseline is computed from: the controller, the fixture harness
# and this scorecard. Equal digests mean a fresh baseline must equal the recorded
# one byte for byte; a moved digest makes a comparison a report, never a gate.
BASELINE_INPUTS = (
    "src/autoforge",
    "tests/conftest.py",
    "tests/evaluation.py",
    "tests/evaluation_fixture.py",
    "tests/fixtures/evaluation",
    "tests/run_scorecard.py",
    "tests/stop_corpus.py",
)

# How each stop's eligibility (tests/stop_corpus.py) reads on a scorecard.
SUCCEEDED, NEEDS_HUMAN, OPEN, UNDECIDED = "succeeded", "needs_human", "open", "undecided"
VERDICTS = {
    "intentional": SUCCEEDED,  # DONE, READY_FOR_MERGE, a scheduler's hand-off
    "needs_human": NEEDS_HUMAN,  # BLOCKED, FAILED, a pause
    "deterministic": OPEN,  # in progress, or a phase resume re-enters
    "undecidable": UNDECIDED,
}

LIMITATIONS = (
    "a success is a stop by design (DONE, READY_FOR_MERGE, a scheduler's hand-off), never "
    "a verified one: no hidden test or oracle runs here; tests/evaluation.py's "
    "verified_success needs a task with hidden tests",
    "the success rate's denominator is the runs that stopped (succeeded or needs a human); "
    "a run still open and one whose stop cannot be decided are counted apart",
    "a REVIEW or FIX round is one the controller recorded as completed in the run's final "
    "state: its review_round, and the review_history entries holding a FIX's resolutions "
    "(#453); no launch is attributed to a round, and launches are counted apart; the state "
    "holds the rounds of its current PR only, so a run whose launches name another PR, or "
    "whose log lost a line, has its rounds unknown, the current PR's apart",
    "a launch count (by phase, relaunches, corrections, failed launches, timeouts) is read "
    "from the run log alone, so a run log that lost or refused a line, or is absent, "
    "leaves every one of them unknown, with what the admitted lines show apart",
    "a blocked stop is an applied unblock in the run log, or the BLOCKED the run still "
    "holds; a refused unblock ends nothing, and no block_reason text is read; a run log "
    "that lost a line, or an unblock line that does not say whether it applied, leaves "
    "the blocked stops unknown, with the larger of the applied lines and the state's "
    "unblock_history entries apart",
    "latency is from each launch's own started_at and finished_at; a launch without "
    "readable stamps, or a run log that lost a line, leaves its total unknown, with what is "
    "known of it apart",
    "cost and context tokens are what each launch's provider reported (claude's "
    "cost_micro_usd; no provider reports context_tokens yet); one launch that reported "
    "none leaves the run's total unknown, never zero",
    "a run is counted, classified and de-duplicated as tests/stop_corpus.py does, and its "
    "limitations hold here too: the runs are the directories given and nothing else",
)


# -- one run ----------------------------------------------------------------------------------


def _seconds(line: Mapping) -> float | None:
    began, ended = _instant(line.get("started_at", "")), _instant(line.get("finished_at", ""))
    if began is None or ended is None or ended < began:
        return None
    return (ended - began).total_seconds()


def timing(lines: Sequence[Mapping], log_complete: bool, provenance: str = MEASURED) -> dict:
    """The seconds ``lines`` ran, summed, with the median and the longest launch.

    ``provenance`` (``measured``; ``synthetic`` for a fixture run) when the run
    log is complete and every launch has stamps in order; otherwise
    ``unknown``, with what the readable ones add up to apart. No launch on a
    complete log is ``0`` seconds.
    """
    seconds = [s for s in (_seconds(line) for line in lines) if s is not None]
    out: dict = {"launches": len(lines), "timed": len(seconds)}
    if log_complete and len(seconds) == len(lines):
        out |= {"value": sum(seconds), "provenance": provenance}
        if seconds:
            out |= {"median": statistics.median(seconds), "max": max(seconds)}
        return out
    out |= {"value": None, "provenance": UNKNOWN}
    if seconds:
        out["known_part"] = sum(seconds)
    return out


def usage(
    agents: Sequence[Mapping], key: str, scale: float, log_complete: bool, provenance: str
) -> dict:
    """``tests/evaluation.py``'s total of a launch-reported figure, with how many reported it."""
    out = _usage(agents, key, provenance, scale, log_complete)
    reported = [(line.get("provider_summary") or {}).get(key) for line in agents]
    out["reported"] = sum(
        isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in reported
    )
    out["launches"] = len(agents)
    return out


# Round churn (the criterion as restated on #617 after PR #619's three review rounds):
# the rounds the controller recorded as completed, read from the run's final state, and
# the launches apart. No launch is attributed to a round: a review_history entry names
# its round, the reviewed HEAD and the review comment, never the launch it came from,
# and nothing else the controller writes binds a completed round to one launch.
ROUND_MEASURES = ("review_rounds", "review_rounds_needing_fix", "fix_rounds")


def _pr(url: object) -> str:
    return str(url or "").strip().rstrip("/").lower()


def _count(value: int, established: bool, provenance: str) -> dict:
    if established:
        return {"value": value, "provenance": provenance}
    return {"value": None, "provenance": UNKNOWN, "known_part": value}


def recorded_rounds(
    state: AutoForgeState | None,
    agents: Sequence[Mapping],
    log_complete: bool,
    provenance: str = MEASURED,
) -> dict[str, dict]:
    """The REVIEW and FIX rounds the controller recorded as completed, each a measure.

    - ``review_rounds`` is the state's ``review_round``: the rounds of its PR the
      controller consumed, a stale round's included. The engine moves it only when it
      records the round (``src/autoforge/engine.py``), so a result it refused after the
      parse, a blocked or failure result and a relaunched launch add nothing.
    - ``review_rounds_needing_fix`` is the ``review_history`` entries whose result is
      ``needs_fix``.
    - ``fix_rounds`` is the entries holding a FIX's resolutions, which only the
      controller's completion of that round's FIX writes (#453), a partial FIX it read
      back included.

    The state keeps the rounds of its current PR only, so a run whose launches also name
    another PR (a replan's or an adopted one's), or whose log is incomplete and so might,
    leaves every figure ``unknown``, the current PR's counts as its known part. So does a
    history that does not hold one entry for each consumed round (rounds reviewed before
    ``review_history`` existed) for the two figures read from it, and an entry the
    migration marked ``fix_resolutions_unknown`` for ``fix_rounds``.
    """
    if state is None:
        return {name: _count(0, False, provenance) for name in ROUND_MEASURES}
    current = _pr(state.current_pr_url)
    named = {_pr(line.get("pr_url")) for line in agents} - {""}
    one_pr = log_complete and named <= ({current} if current else set())
    history = [e for e in state.review_history if isinstance(e, Mapping)]
    rounds = state.review_round if current else 0
    covered = sorted(e.get("round") for e in history) == list(range(1, rounds + 1))
    fix_known = covered and not any(e.get("fix_resolutions_unknown") for e in history)
    return {
        "review_rounds": _count(rounds, one_pr, provenance),
        "review_rounds_needing_fix": _count(
            sum(e.get("result") == RESULT_NEEDS_FIX for e in history),
            one_pr and covered,
            provenance,
        ),
        "fix_rounds": _count(
            sum("fix_resolutions" in e for e in history), one_pr and fix_known, provenance
        ),
    }


# The launches, counted from the run log's lines (R4-F1 of PR #619): each is a measure,
# established only on a complete log. A line the log lost or refused may be any launch, so
# on an incomplete or absent log every count is ``unknown``, what the admitted lines show
# its known part, never a total and never a zero.
LAUNCH_MEASURES = ("launches", "relaunches", "corrections", "failed_launches", "timeouts")
# The phases a summary always names, so that a phase no admitted line shows still says
# whether its zero is established.
SUMMARY_PHASES = ("REVIEW", "FIX")


def churn(
    agents: Sequence[Mapping],
    state: AutoForgeState | None = None,
    log_complete: bool = True,
    provenance: str = MEASURED,
) -> dict:
    """Round churn: the rounds the final state recorded (:func:`recorded_rounds`), and the
    agent launches by their typed fields, which are launches, never rounds.

    Every launch count, ``launches_by_phase``'s included, is established only when the run
    log is complete; otherwise it is ``unknown``, with the lines' count as its known part.
    """

    def count(value: int) -> dict:
        return _count(value, log_complete, provenance)

    phases = Counter(str(line.get("phase", "")) for line in agents)
    return recorded_rounds(state, agents, log_complete, provenance) | {
        "launches": count(len(agents)),
        "relaunches": count(
            sum(isinstance(line.get("attempt"), int) and line["attempt"] > 1 for line in agents)
        ),
        "corrections": count(sum(line.get("correction") is True for line in agents)),
        "failed_launches": count(sum(bool(stop_corpus.failed(line)) for line in agents)),
        "timeouts": count(sum(line.get("timed_out") is True for line in agents)),
        "launches_by_phase": {phase: count(n) for phase, n in sorted(phases.items())},
    }


def blocks(
    lines: Sequence[Mapping],
    state: AutoForgeState | None,
    ends_blocked: bool,
    log_complete: bool,
    stop_code: str,
    provenance: str = MEASURED,
) -> dict:
    """The BLOCKED stops a human had to end, and the one the run still holds.

    ``unblocks_applied`` is the run log's applied ``unblock`` lines. It is established only
    when the log is complete and every unblock line says whether it was applied; otherwise
    it is ``unknown`` (R4-F1 of PR #619), and its known part is the larger of the lines'
    count and the state's ``unblock_history``, where the engine records each applied
    unblock too: a lower bound either way, since a state from before that history existed
    holds none. ``blocked_stops`` adds the BLOCKED the state still holds, which the final
    state alone establishes, and is ``unknown`` with ``unblocks_applied``.
    """
    unblocks = [line for line in lines if str(line.get("phase", "")).endswith("-unblock")]
    kinds = [operator_kind(dict(line)) for line in unblocks]
    applied = kinds.count("unblock-applied")
    established = log_complete and None not in kinds
    if not established and state is not None:
        applied = max(applied, len(state.unblock_history))
    return {
        "unblocks_applied": _count(applied, established, provenance),
        "ends_blocked": ends_blocked,
        "blocked_stops": _count(applied + int(ends_blocked), established, provenance),
        "stop_code": stop_code,
    }


def score_run(
    report: stop_corpus.RunReport, state: AutoForgeState | None, provenance: str = MEASURED
) -> dict:
    """One run's scorecard: its stop, churn, blocks, latency and cost.

    ``provenance`` is what an established figure is: ``measured`` for a real
    run, ``synthetic`` for a fixture's, whose agents are scripted.
    """
    if report.journal is not None:
        log_dir = Path(report.journal.state_dir)
        raw, bad, status = read_journal(log_dir, report.run_id)
        problems = run_log_problems(log_dir, report.run_id, raw, bad, status)
        lines, _ = admitted_lines(log_dir, report.run_id, raw)
    else:
        problems, lines = ["the run log is absent"], []
    complete = not problems
    agents = _agent_lines(lines)
    commands = [
        line for line in lines if not operator_kind(line) and launch_kind(line) == "command"
    ]
    blocked = report.final.outcome is StopOutcome.BLOCKED
    verdict = VERDICTS[report.eligibility]
    issues = {str(line.get("issue_url", "")) for line in agents if line.get("issue_url")}
    wall = (
        _wall_clock(state, lines, complete, provenance)
        if state is not None
        else {"value": None, "provenance": UNKNOWN}
    )
    return {
        "run_id": report.run_id,
        "state_file": report.state_file,
        "outcome": report.final.outcome.value,
        "code": report.final.code.value,
        "verdict": verdict,
        "issues": len(issues),
        "churn": churn(agents, state, complete, provenance),
        "blocks": blocks(
            lines,
            state,
            blocked,
            complete,
            report.final.code.value if verdict == NEEDS_HUMAN else "",
            provenance,
        ),
        "latency": {
            "agent_seconds": timing(agents, complete, provenance),
            "feedback_seconds": timing(commands, complete, provenance),
            "wall_clock_seconds": wall,
        },
        "cost": {
            "cost_usd": usage(agents, "cost_micro_usd", 1e-6, complete, provenance),
            "context_tokens": usage(agents, "context_tokens", 1, complete, provenance),
        },
        "log": {"complete": complete, "problems": problems},
        "incomplete": report.incomplete or not complete,
    }


# -- the corpus -------------------------------------------------------------------------------


def read_scorecards(
    paths: Iterable[Path], provenance: str = MEASURED
) -> tuple[list[dict], stop_corpus.Corpus]:
    """Every run under ``paths``, each once, scored; and the corpus it was read as."""
    discovery = stop_corpus.discover(paths)
    scans = [stop_corpus.scan_state_dir(d) for d in discovery.state_dirs]
    corpus = stop_corpus.build_corpus(scans, discovery)
    sources: dict[str, list[stop_corpus.StateSource]] = {}
    for scan in scans:
        for source in scan.states:
            if source.run_id:
                sources.setdefault(source.run_id, []).append(source)
    cards = []
    for report in corpus.runs:
        found = sources.get(report.run_id)
        state = stop_corpus._pick_state(found).state if found else None
        cards.append(score_run(report, state, provenance))
    return cards, corpus


def _measure_summary(values: Sequence[Mapping]) -> dict:
    """Per-run totals of one measure: summed over the runs where it is established, apart
    from the runs where it is ``unknown``, whose known parts are summed apart again."""
    measured = [v["value"] for v in values if v.get("value") is not None]
    unknown = [v for v in values if v.get("value") is None]
    return {
        "runs_measured": len(measured),
        "runs_unknown": len(unknown),
        "total_measured": sum(measured) if measured else None,
        "median_per_run": statistics.median(measured) if measured else None,
        "known_part_of_unknown": sum(v.get("known_part", 0) or 0 for v in unknown),
    }


def _count_summary(values: Sequence[Mapping]) -> dict:
    """:func:`_measure_summary` of a count (rounds, launches, blocks), with the most one run
    established: a run whose count is ``unknown`` is in ``runs_unknown`` and its known part
    in ``known_part_of_unknown``, never in the total."""
    measured = [v["value"] for v in values if v.get("value") is not None]
    return _measure_summary(values) | {"max_per_run": max(measured, default=None)}


def _phase_launches(card: Mapping, phase: str) -> dict:
    """``card``'s launches of ``phase``; a phase no admitted line shows is an established
    zero on a complete log, and ``unknown`` with a known part of zero otherwise."""
    found = card["churn"]["launches_by_phase"].get(phase)
    if found is not None:
        return found
    if card["log"]["complete"]:
        return {"value": 0, "provenance": card["churn"]["launches"]["provenance"]}
    return {"value": None, "provenance": UNKNOWN, "known_part": 0}


def summarize(cards: Sequence[Mapping], corpus: stop_corpus.Corpus | None = None) -> dict:
    """The scorecard over ``cards``: each figure in its own denominator, never mixed."""
    verdicts = Counter(card["verdict"] for card in cards)
    decided = verdicts[SUCCEEDED] + verdicts[NEEDS_HUMAN]
    codes = Counter(card["blocks"]["stop_code"] for card in cards if card["blocks"]["stop_code"])
    phases = sorted(
        set(SUMMARY_PHASES).union(*(card["churn"]["launches_by_phase"] for card in cards))
    )
    stops = [card["blocks"]["blocked_stops"] for card in cards]
    return {
        "schema": SCHEMA,
        "runs": len(cards),
        "outcomes": dict(sorted(Counter(card["outcome"] for card in cards).items())),
        "success": {
            "succeeded": verdicts[SUCCEEDED],
            "needs_human": verdicts[NEEDS_HUMAN],
            "open": verdicts[OPEN],
            "undecided": verdicts[UNDECIDED],
            "rate": verdicts[SUCCEEDED] / decided if decided else None,
        },
        "churn": {
            key: _count_summary([card["churn"][key] for card in cards])
            for key in ROUND_MEASURES + LAUNCH_MEASURES
        }
        | {
            "launches_by_phase": {
                phase: _count_summary([_phase_launches(card, phase) for card in cards])
                for phase in phases
            }
        },
        "blocks": {
            "blocked_stops": _count_summary(stops),
            "unblocks_applied": _count_summary(
                [card["blocks"]["unblocks_applied"] for card in cards]
            ),
            "runs_ending_blocked": sum(card["blocks"]["ends_blocked"] for card in cards),
            # The runs known to have had a block, and apart the runs whose blocks are unknown
            # and none of them known: whether those had one, nothing on record says.
            "runs_with_a_block": sum(
                ((s["value"] if s.get("value") is not None else s.get("known_part", 0)) or 0) > 0
                for s in stops
            ),
            "runs_with_a_block_unknown": sum(
                s.get("value") is None and not s.get("known_part") for s in stops
            ),
            "stop_codes_needing_human": dict(sorted(codes.items())),
        },
        "latency": {
            key: _measure_summary([card["latency"][key] for card in cards])
            for key in ("agent_seconds", "feedback_seconds", "wall_clock_seconds")
        },
        "cost": {
            key: _measure_summary([card["cost"][key] for card in cards])
            | {
                "launches": sum(card["cost"][key]["launches"] for card in cards),
                "launches_reporting": sum(card["cost"][key]["reported"] for card in cards),
            }
            for key in ("cost_usd", "context_tokens")
        },
        "incomplete_runs": sum(card["incomplete"] for card in cards),
        "unidentified_states": len(corpus.unidentified_states) if corpus else 0,
        "unreadable": [
            {"path": path, "stage": stage, "error": error}
            for path, stage, error in (corpus.unreadable if corpus else [])
        ],
        "limitations": list(LIMITATIONS),
        "run_cards": list(cards),
    }


# -- rendering --------------------------------------------------------------------------------


def _figure(measure: Mapping, unit: str = "", digits: int = 2) -> str:
    if measure.get("total_measured") is None and not measure.get("runs_unknown"):
        return "-"
    known = measure["total_measured"]
    text = (
        f"{known:.{digits}f}{unit} over {measure['runs_measured']} run(s)"
        if known is not None
        else ""
    )
    if measure["runs_unknown"]:
        part = measure["known_part_of_unknown"]
        text += ("; " if text else "") + (
            f"unknown for {measure['runs_unknown']} run(s) (known part {part:.{digits}f}{unit})"
        )
    return text


def _tally(measure: Mapping) -> str:
    """A summed count: the bare total when every run established it, otherwise
    :func:`_figure`'s established part and the unknown runs' known part, apart."""
    if not measure["runs_unknown"]:
        return "-" if measure["total_measured"] is None else str(measure["total_measured"])
    return _figure(measure, "", 0)


def _rate(success: Mapping) -> str:
    rate = success["rate"]
    return "-" if rate is None else f"{rate:.0%}"


def summary_rows(summary: Mapping) -> list[tuple[str, str]]:
    """The scorecard's headline rows, shared by the text and the HTML rendering."""
    success, blocks, churn_, latency, cost = (
        summary["success"],
        summary["blocks"],
        summary["churn"],
        summary["latency"],
        summary["cost"],
    )
    stopped = success["succeeded"] + success["needs_human"]
    return [
        ("runs", str(summary["runs"])),
        (
            "end-to-end success",
            f"{_rate(success)} ({success['succeeded']} of {stopped} stopped runs; "
            f"{success['open']} open, {success['undecided']} undecided)",
        ),
        ("outcomes", ", ".join(f"{k} {v}" for k, v in summary["outcomes"].items()) or "-"),
        (
            "REVIEW rounds",
            f"{_figure(churn_['review_rounds'], '', 0)}; needing a fix: "
            f"{_figure(churn_['review_rounds_needing_fix'], '', 0)}; most in one run: "
            + _most(churn_["review_rounds"]),
        ),
        ("FIX rounds", _figure(churn_["fix_rounds"], "", 0)),
        (
            "REVIEW / FIX launches",
            f"{_tally(churn_['launches_by_phase']['REVIEW'])} / "
            f"{_tally(churn_['launches_by_phase']['FIX'])} (launches, never rounds; all "
            f"launches: {_tally(churn_['launches'])})",
        ),
        (
            "rework",
            f"relaunches: {_tally(churn_['relaunches'])}; corrections: "
            f"{_tally(churn_['corrections'])}; failed launches: "
            f"{_tally(churn_['failed_launches'])}; timeouts: {_tally(churn_['timeouts'])}",
        ),
        (
            "manual BLOCKED stops",
            f"{_tally(blocks['blocked_stops'])} (ended by unblock: "
            f"{_tally(blocks['unblocks_applied'])}; still blocked: "
            f"{blocks['runs_ending_blocked']})",
        ),
        ("agent time", _figure(latency["agent_seconds"], "s")),
        ("feedback (controller commands)", _figure(latency["feedback_seconds"], "s")),
        ("wall clock", _figure(latency["wall_clock_seconds"], "s")),
        (
            "cost",
            _figure(cost["cost_usd"], " USD", 4)
            + f" [{cost['cost_usd']['launches_reporting']}/{cost['cost_usd']['launches']} "
            "launches reported]",
        ),
        (
            "context tokens",
            _figure(cost["context_tokens"], "", 0)
            + f" [{cost['context_tokens']['launches_reporting']}/"
            f"{cost['context_tokens']['launches']} launches reported]",
        ),
        ("incomplete runs", str(summary["incomplete_runs"])),
    ]


def _most(measure: Mapping) -> str:
    return "-" if measure["max_per_run"] is None else str(measure["max_per_run"])


def _cell(measure: Mapping) -> str:
    if measure.get("value") is not None:
        return str(measure["value"])
    return f"unknown ({measure.get('known_part', 0)} known)"


def _run_row(card: Mapping) -> list[str]:
    churn_, latency, cost = card["churn"], card["latency"], card["cost"]

    def value(measure: Mapping, fmt: str) -> str:
        if measure.get("value") is None:
            return "unknown"
        return fmt.format(measure["value"])

    return [
        card["run_id"],
        f"{card['outcome']}:{card['code']}",
        card["verdict"],
        _cell(churn_["review_rounds"]),
        _cell(churn_["fix_rounds"]),
        _cell(card["blocks"]["blocked_stops"]),
        value(latency["agent_seconds"], "{:.1f}s"),
        value(latency["feedback_seconds"], "{:.1f}s"),
        value(cost["cost_usd"], "${:.4f}"),
        "yes" if card["incomplete"] else "",
    ]


RUN_COLUMNS = (
    "run",
    "outcome",
    "verdict",
    "REVIEW",
    "FIX",
    "blocks",
    "agent",
    "feedback",
    "cost",
    "incomplete",
)


def render(summary: Mapping) -> str:
    rows = summary_rows(summary)
    width = max(len(name) for name, _ in rows)
    lines = [f"{name:<{width}}  {text}" for name, text in rows]
    if summary["unreadable"]:
        lines.append("paths that could not be read (what they hold is counted nowhere):")
        lines += [f"  {u['path']} ({u['stage']}): {u['error']}" for u in summary["unreadable"]]
    lines.append("")
    lines.append("  ".join(RUN_COLUMNS))
    lines += ["  ".join(_run_row(card)) for card in summary["run_cards"]]
    lines.append("")
    lines.append("limitations:")
    lines += [f"  - {text}" for text in summary["limitations"]]
    return "\n".join(lines)


def render_html(summary: Mapping) -> str:
    """One self-contained page: no script, no stylesheet or font fetched, every value escaped."""
    esc = html.escape

    def table(head: Sequence[str], body: Iterable[Sequence[str]]) -> str:
        th = "".join(f"<th>{esc(h)}</th>" for h in head)
        trs = "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in body)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>"

    unreadable = "".join(
        f"<li>{esc(u['path'])} ({esc(u['stage'])}): {esc(u['error'])}</li>"
        for u in summary["unreadable"]
    )
    limitations = "".join(f"<li>{esc(text)}</li>" for text in summary["limitations"])
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        "<title>AutoForge run scorecard</title><style>"
        "body{font-family:system-ui,sans-serif;margin:2em;max-width:72em}"
        "table{border-collapse:collapse;margin:1em 0}"
        "td,th{border:1px solid #999;padding:.25em .6em;text-align:left;vertical-align:top}"
        "th{background:#eee}</style></head><body>"
        f"<h1>AutoForge run scorecard</h1><p>{esc(SCHEMA)}</p>"
        + table(("measure", "value"), summary_rows(summary))
        + (f"<h2>Paths that could not be read</h2><ul>{unreadable}</ul>" if unreadable else "")
        + "<h2>Runs</h2>"
        + table(RUN_COLUMNS, (_run_row(card) for card in summary["run_cards"]))
        + f"<h2>Limitations</h2><ul>{limitations}</ul></body></html>\n"
    )


def _inside(path: Path, roots: Iterable[Path]) -> bool:
    target = path.resolve()
    return any(target == r.resolve() or r.resolve() in target.parents for r in roots)


# -- the pre-remediation baseline -------------------------------------------------------------


def inputs_digest(root: Path = REPO) -> str:
    """A digest of every file a fixture baseline is computed from (:data:`BASELINE_INPUTS`)."""
    h = hashlib.sha256()
    for relpath in BASELINE_INPUTS:
        base = root / relpath
        files = [base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())
        for path in files:
            rel = path.relative_to(root).as_posix()
            if "__pycache__" in path.parts or rel.endswith(".pyc"):
                continue
            data = path.read_bytes()
            h.update(f"{rel}\0{len(data)}\0".encode())
            h.update(data)
    return h.hexdigest()


def deterministic_card(card: Mapping) -> dict:
    """A run's card without what differs between two runs of the same inputs: its run id,
    its paths and its seconds. Each measure keeps its provenance and its launch counts."""
    latency = {
        key: {k: v for k, v in measure.items() if k in ("provenance", "launches", "timed")}
        for key, measure in card["latency"].items()
    }
    return {
        key: value
        for key, value in card.items()
        if key not in ("run_id", "state_file", "latency", "log")
    } | {
        "latency": latency,
        "log": {"complete": card["log"]["complete"], "problems": len(card["log"]["problems"])},
    }


def deterministic_summary(summary: Mapping) -> dict:
    latency = {
        key: {k: measure[k] for k in ("runs_measured", "runs_unknown")}
        for key, measure in summary["latency"].items()
    }
    return {
        key: value
        for key, value in summary.items()
        if key not in ("run_cards", "latency", "unreadable", "limitations")
    } | {"latency": latency}


def _quality(record: Mapping) -> dict:
    """The #318 record's quality, verification and rework figures: what a baseline compares."""
    return {
        "outcome": record["outcome"],
        "unverified_reasons": record["unverified_reasons"],
        "validation": record["validation"],
        "certificate_held": record["certificate"]["held"],
        "counts": record["counts"],
        "unknown_counts": record["unknown_counts"],
        "usage_provenance": {key: value["provenance"] for key, value in record["usage"].items()},
        "journal_problems": len(record["journal_problems"]),
    }


def play_baseline(workspace: Path) -> tuple[dict, dict[str, dict]]:
    """One play of the #318 fixture's single-agent baseline, scored by both harnesses.

    Returns the baseline document, which holds nothing that differs between two
    plays of the same inputs, and each run's latency measures as this play
    established them (seconds, kept apart: :func:`latency_record`).
    """
    # Imported here: it patches the engine's process-wide hooks while it runs,
    # which `report` never needs.
    from tests import evaluation_fixture

    records, checks = evaluation_fixture.run_all(workspace, groups=("baseline",))
    runs: dict[str, dict] = {}
    latency: dict[str, dict] = {}
    all_cards = []
    for record in records:
        name = f"{record['task']} seed {record['seed']}"
        cards, _ = read_scorecards(
            [workspace / f"{record['task']}-{record['seed']}"], provenance=SYNTHETIC
        )
        if len(cards) != 1:
            raise SystemExit(f"{name}: {len(cards)} runs found where one was played")
        all_cards += cards
        latency[name] = cards[0]["latency"]
        runs[name] = {
            "quality": _quality(record),
            "scorecard": deterministic_card(cards[0]),
            "harness_checks_pass": all(checks[name].values()),
        }
    outcomes = Counter(record["outcome"] for record in records)
    document = {
        "schema": BASELINE_SCHEMA,
        "pinned_main_sha": PINNED_MAIN_SHA,
        "evidence": "fixture",
        "not_evidence": (
            "scripted agents on the real engine: a check that the single-agent path and its "
            "scoring hold, never a measure of any model's quality"
        ),
        "inputs_sha256": inputs_digest(),
        "arm": evaluation_fixture.BASELINE_ARM,
        "latency_record": LATENCY_FILE.relative_to(REPO).as_posix(),
        "quality": {
            "runs": len(records),
            "outcomes": dict(sorted(outcomes.items())),
            "verified_success_rate": outcomes["verified_success"] / len(records)
            if records
            else None,
        },
        "scorecard": deterministic_summary(summarize(all_cards)),
        "runs": runs,
    }
    return document, latency


def fixture_baseline(workspace: Path) -> dict:
    """The single-agent baseline of the #318 fixture, scored by both harnesses."""
    return play_baseline(workspace)[0]


def environment() -> dict:
    """What the seconds of a latency record depend on, besides the inputs: the host's
    kind, never its name, user or paths."""
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "system": platform.system(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
    }


def _spread(values: Sequence[float]) -> dict:
    """``values`` and their median, min and max, to the microsecond the stamps hold."""
    return {
        "samples": [round(v, 6) for v in values],
        "median": round(statistics.median(values), 6),
        "min": round(min(values), 6),
        "max": round(max(values), 6),
    }


def latency_record(document: Mapping, plays: Sequence[Mapping[str, Mapping]]) -> dict:
    """The seconds ``plays`` of the baseline ``document`` took, per run and measure.

    Each play is :func:`play_baseline`'s latency; a measure keeps every play's
    value (``samples``) and their median, min and max, and its launch counts,
    which are the baseline document's. A measure a play left ``unknown`` is
    counted in ``unknown_samples``, never a zero. Every figure is ``synthetic``:
    the agents are scripted, so ``agent_seconds`` is the engine's own handling of
    a launch, while ``feedback_seconds`` is the controller's real validation
    commands and ``wall_clock_seconds`` the whole run, on this host.
    """
    runs: dict[str, dict] = {}
    for name in sorted(document["runs"]):
        measures = {}
        for key in LATENCY_MEASURES:
            taken = [play[name][key] for play in plays]
            values = [m["value"] for m in taken if m.get("value") is not None]
            entry: dict = {
                "provenance": SYNTHETIC if values else UNKNOWN,
                "unknown_samples": len(taken) - len(values),
            }
            if "launches" in taken[0]:
                entry["launches"] = taken[0]["launches"]
            if values:
                entry |= _spread(values)
            measures[key] = entry
        runs[name] = measures
    totals = {}
    for key in LATENCY_MEASURES:
        per_play = [
            sum(play[name][key]["value"] for name in document["runs"])
            for play in plays
            if all(play[name][key].get("value") is not None for name in document["runs"])
        ]
        totals[key] = (
            {"provenance": SYNTHETIC} | _spread(per_play) if per_play else {"provenance": UNKNOWN}
        )
    return {
        "schema": LATENCY_SCHEMA,
        "pinned_main_sha": document["pinned_main_sha"],
        "inputs_sha256": document["inputs_sha256"],
        "baseline_sha256": hashlib.sha256(baseline_bytes(document)).hexdigest(),
        "evidence": "fixture",
        "provenance": SYNTHETIC,
        "not_evidence": (
            "the seconds scripted agents on the real engine took on one host: a reference "
            "for the controller's own overhead and its validation commands, never a "
            "model's speed, and comparable only on a like environment"
        ),
        "environment": environment(),
        "plays": len(plays),
        "unit": "seconds",
        "totals": totals,
        "runs": runs,
    }


def measure_latency(document: Mapping, first: Mapping, workspace: Path, samples: int) -> dict:
    """:func:`latency_record` over ``samples`` plays: ``first``, and more played under
    ``workspace``. A play whose document differs from ``document`` is no sample of it."""
    plays = [first]
    for n in range(1, samples):
        again, seconds = play_baseline(workspace / f"play-{n}")
        if baseline_bytes(again) != baseline_bytes(document):
            raise SystemExit(f"play {n + 1} of the baseline differs from the first")
        plays.append(seconds)
    return latency_record(document, plays)


def compare_latency(recorded: Mapping, fresh: Mapping) -> list[str]:
    """Each run and measure's median, recorded against fresh, with their ratio. A report:
    seconds move with the host, so a ratio is read beside the two environments."""
    out = []
    if recorded.get("environment") != fresh.get("environment"):
        out.append(
            f"environment: {json.dumps(recorded.get('environment'), sort_keys=True)} -> "
            f"{json.dumps(fresh.get('environment'), sort_keys=True)} (seconds compare poorly)"
        )
    if recorded.get("inputs_sha256") != fresh.get("inputs_sha256"):
        out.append("inputs: changed since the latency was recorded")
    sides = [("totals", recorded.get("totals", {}), fresh.get("totals", {}))] + [
        (name, recorded.get("runs", {}).get(name, {}), fresh.get("runs", {}).get(name, {}))
        for name in sorted(set(recorded.get("runs", {})) | set(fresh.get("runs", {})))
    ]
    for name, old, new in sides:
        for key in LATENCY_MEASURES:
            a, b = (old.get(key) or {}).get("median"), (new.get(key) or {}).get("median")
            if a is None and b is None:
                continue
            ratio = f" (x{b / a:.2f})" if a and b is not None else ""
            fa = "unknown" if a is None else f"{a:.4f}s"
            fb = "unknown" if b is None else f"{b:.4f}s"
            out.append(f"{name} {key} median: {fa} -> {fb}{ratio}")
    return out


def baseline_bytes(document: Mapping) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _flatten(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, Mapping):
        out: dict[str, object] = {}
        for key, item in value.items():
            out |= _flatten(item, f"{prefix}.{key}" if prefix else str(key))
        return out
    return {prefix: value}


def compare(recorded: Mapping, fresh: Mapping) -> list[str]:
    """Each leaf where ``fresh`` differs from ``recorded``, as ``path: old -> new``. A report:
    the recorded baseline is a reference to compare against, never a gate."""
    old, new = _flatten(recorded), _flatten(fresh)
    return [
        f"{key}: {json.dumps(old.get(key))} -> {json.dumps(new.get(key))}"
        for key in sorted(set(old) | set(new))
        if old.get(key, ...) != new.get(key, ...)
    ]


# -- the command ------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.run_scorecard", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    rep = sub.add_parser("report", help="score the runs under the given state directories")
    rep.add_argument("paths", nargs="+", type=Path, help="state directories, or their parents")
    rep.add_argument("--json", action="store_true", help=f"print the {SCHEMA} document")
    rep.add_argument("--html", type=Path, help="also write a single-file HTML summary here")
    base = sub.add_parser("baseline", help="the pre-remediation fixture baseline")
    base.add_argument("--json", action="store_true", help=f"print the {BASELINE_SCHEMA} document")
    base.add_argument("--out", type=Path, help="write the baseline document here")
    base.add_argument("--compare", type=Path, help="report how it differs from this baseline")
    base.add_argument(
        "--latency-out", type=Path, help=f"write the {LATENCY_SCHEMA} record of its seconds here"
    )
    base.add_argument(
        "--compare-latency", type=Path, help="report how its seconds differ from this record"
    )
    base.add_argument(
        "--latency-samples",
        type=_positive,
        default=LATENCY_SAMPLES,
        help=f"plays a latency record is taken over (default {LATENCY_SAMPLES})",
    )
    args = parser.parse_args(argv)

    if args.command == "report":
        if args.html is not None and _inside(args.html, args.paths):
            parser.error("--html may not write inside a directory the scorecard reads")
        cards, corpus = read_scorecards(args.paths)
        summary = summarize(cards, corpus)
        print(json.dumps(summary, indent=2, sort_keys=True) if args.json else render(summary))
        if args.html is not None:
            args.html.write_text(render_html(summary), encoding="utf-8")
        return 0

    # With --json, stdout is the one document; every report beside it goes to stderr
    # (R1-F3 of PR #619).
    prose = sys.stderr if args.json else sys.stdout
    want_latency = args.latency_out is not None or args.compare_latency is not None
    with tempfile.TemporaryDirectory(prefix="autoforge-scorecard-") as workspace:
        document, seconds = play_baseline(Path(workspace) / "play-0")
        latency = (
            measure_latency(document, seconds, Path(workspace), args.latency_samples)
            if want_latency
            else None
        )
    data = baseline_bytes(document)
    if args.json:
        print(data.decode("utf-8"), end="")
    else:
        q = document["quality"]
        print(f"baseline at main {document['pinned_main_sha']} (fixture; no model ran)")
        print(
            f"  #318 outcomes {q['outcomes']}; verified success rate {q['verified_success_rate']}"
        )
        print(f"  scorecard success {document['scorecard']['success']}")
        print(f"  inputs sha256 {document['inputs_sha256']}")
    print(f"baseline sha256 {hashlib.sha256(data).hexdigest()}", file=sys.stderr)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(data)
    if latency is not None and args.latency_out is not None:
        args.latency_out.parent.mkdir(parents=True, exist_ok=True)
        args.latency_out.write_bytes(baseline_bytes(latency))
    if args.compare is not None:
        recorded = json.loads(args.compare.read_text(encoding="utf-8"))
        same_inputs = recorded.get("inputs_sha256") == document["inputs_sha256"]
        differences = compare(recorded, document)
        print(
            f"compared with {args.compare}: {len(differences)} difference(s); inputs "
            + ("unchanged" if same_inputs else "changed since it was recorded"),
            file=prose,
        )
        for line in differences:
            print(f"  {line}", file=prose)
    if latency is not None and args.compare_latency is not None:
        recorded = json.loads(args.compare_latency.read_text(encoding="utf-8"))
        print(
            f"seconds compared with {args.compare_latency} over {latency['plays']} play(s) "
            "(a report, never a gate):",
            file=prose,
        )
        for line in compare_latency(recorded, latency):
            print(f"  {line}", file=prose)
    harness = all(run["harness_checks_pass"] for run in document["runs"].values())
    return 0 if harness else 1


if __name__ == "__main__":
    sys.exit(main())
