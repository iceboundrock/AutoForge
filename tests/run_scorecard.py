"""A lightweight scorecard of AutoForge runs, from what ``.autoforge/`` already holds (#617).

No test: the tool a maintainer runs by hand to see, at a glance, how the inner
loop is doing while EPIC #573 changes it. It reads the state directories it is
given, read only, and reports for each run and over all of them:

- the **outcome**: how the run stopped (:mod:`autoforge.stop_classification`,
  as ``tests/stop_corpus.py`` classifies it), and whether that is an
  end-to-end success, a stop that needs a human, or a run still open;
- **round churn**: REVIEW and FIX results the controller applied (:class:`RoundEvidence`),
  the highest review round of a PR, relaunches and correction launches;
- **blocks**: each BLOCKED stop a human had to end (an applied ``unblock``)
  or that still stands, with its reason code;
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
from tests.stop_corpus import bookkeeping_kind, launch_kind, operator_kind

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
    "a REVIEW or FIX round is a result the controller applied, read only from what it wrote "
    "after the parse, never from how the launch ended: the step's delivered-result "
    "settlement (#479), the PR's review round moving past a REVIEW's, or the final state's "
    "review_history entry holding a FIX's resolutions (#453); a blocked or failure result, "
    "a partial FIX included, a refused or not-accepted reply, a result its step relaunched "
    "after and a round the state never recorded are counted as not completed, and a result "
    "no record settles as uncertain, apart from the rounds: the state holds the history of "
    "its current PR only, so a FIX of an earlier PR of the run is uncertain; a failed "
    "launch with no result is a relaunch, never a round",
    "a blocked stop is an applied unblock in the run log, or the BLOCKED the run still "
    "holds; a refused unblock ends nothing, and no block_reason text is read",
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


# What became of one REVIEW or FIX result (R1-F2, R2-F1 of PR #619): the controller
# applied it as a completed round; it is not one (a blocked or failure status, a reply
# the controller refused, did not accept, or replaced by a relaunch of the same step, a
# round the controller never recorded); or no record establishes either.
ACCEPTED, NOT_COMPLETED, UNCERTAIN = "accepted", "not_completed", "uncertain"
ROUND_PHASES = {"REVIEW": "review", "FIX": "fix"}


def _settlements(lines: Sequence[Mapping]) -> dict[str, set[str]]:
    """Each launch step's settlement, from the controller-only ``<PHASE>-delivered-result``
    lines (#479): what the step did with a reply its failed launch delivered."""
    out: dict[str, set[str]] = {}
    for line in lines:
        if bookkeeping_kind(dict(line)) != "other":
            continue
        if not str(line.get("phase", "")).endswith("-delivered-result"):
            continue
        record = line.get("delivered_result")
        step = record.get("launch_step") if isinstance(record, Mapping) else None
        if isinstance(step, str) and step:
            out.setdefault(step, set()).add(str(record.get("outcome", "")))
    return out


def _pr(url: object) -> str:
    return str(url or "").strip().rstrip("/").lower()


def _round_of(line: Mapping) -> int | None:
    value = line.get("review_round")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _resolution_pairs(resolutions: object) -> set[tuple[str, str]] | None:
    """A FIX's resolutions as (finding id, resolution kind) pairs; ``None`` when untyped."""
    if not isinstance(resolutions, list):
        return None
    pairs = set()
    for r in resolutions:
        if not isinstance(r, Mapping):
            return None
        finding, kind = r.get("finding_id"), r.get("resolution")
        if not isinstance(finding, str) or not isinstance(kind, str):
            return None
        pairs.add((finding, kind))
    return pairs


class RoundEvidence:
    """What the controller wrote after it parsed a REVIEW or FIX result: the only place a
    round's acceptance is read from (R2-F1 of PR #619).

    A parsed ``success`` is a claim the step still checks after the parse (the operator's
    checkout, the PR's owner, the phase's own verification, ``src/autoforge/engine.py``),
    so neither the parse nor how the launch ended says it was applied: every launch end
    goes through :meth:`verdict`, which returns :data:`ACCEPTED` only on a record the
    controller writes when it applies a result, and :data:`UNCERTAIN` when none settles
    it. The records, all typed:

    - the step's own ``<PHASE>-delivered-result`` settlement of a reply a failed launch
      delivered (#479): ``accepted`` or ``not-accepted``;
    - a later launch of the same step (phase, PR, ``review_round``): the step ran again, so
      this result was not applied (an applied REVIEW moves the PR's round on, an applied
      FIX hands the PR to REVIEW, whose completion moves it on);
    - for a REVIEW, the PR's round moved past the launch's: a later launch on the PR at a
      higher ``review_round``, or the final state of the run on that PR. A round moves
      only by the controller's recording of a review, so the last REVIEW launch before
      the move is the one it applied. The final state still at the launch's round, with no
      plan of the step saved, is a round never recorded;
    - for a FIX, the round's ``review_history`` entry in the final state, which only the
      controller's completion of that round's FIX writes (#453): its recorded resolutions
      are this result's, or another FIX's. The state holds the entries of its current PR
      only, so a FIX of an earlier PR of the run is uncertain.

    A conclusion that rests on the launch being the last of its step needs the whole run
    log: with a lost line it is uncertain.
    """

    def __init__(
        self,
        agents: Sequence[Mapping],
        lines: Sequence[Mapping],
        state: AutoForgeState | None,
        log_complete: bool,
    ) -> None:
        self.agents = list(agents)
        self.settlements = _settlements(lines)
        self.state = state
        self.complete = log_complete

    def verdict(self, index: int) -> str | None:
        """The result of the launch ``agents[index]``; ``None`` for one with no parsed
        result (a failed launch, which a relaunch follows, never a round)."""
        line = self.agents[index]
        parsed = line.get("parsed_result")
        if not isinstance(parsed, Mapping):
            return None
        status = parsed.get("status")
        if status in ("blocked", "failure"):
            # The agent's own stop (a partial FIX included): no completed round, whether
            # or not the controller then recorded the stop.
            return NOT_COMPLETED
        if status != "success":
            return UNCERTAIN
        delivered = line.get("delivered_result")
        if delivered:
            outcome = delivered.get("outcome") if isinstance(delivered, Mapping) else None
            if outcome == "refused":
                return NOT_COMPLETED
            if outcome != "provisional":
                return UNCERTAIN
            log_dir = line.get("log_dir")
            settled = (
                self.settlements.get(Path(log_dir).name, set())
                if isinstance(log_dir, str)
                else set()
            )
            if settled == {"not-accepted"}:
                return NOT_COMPLETED
            if settled != {"accepted"}:
                return UNCERTAIN
            # The step's own record says it applied the reply as its result.
            return ACCEPTED
        return self._applied(index, line, parsed)

    def _applied(self, index: int, line: Mapping, parsed: Mapping) -> str:
        phase, pr, round_ = str(line.get("phase", "")), _pr(line.get("pr_url")), _round_of(line)
        if not pr or round_ is None:
            return UNCERTAIN
        later = [
            other
            for other in self.agents[index + 1 :]
            if _pr(other.get("pr_url")) == pr and _round_of(other) is not None
        ]
        if any(str(o.get("phase", "")) == phase and _round_of(o) == round_ for o in later):
            return NOT_COMPLETED
        verdict = (
            self._review_applied(pr, round_, later)
            if phase == "REVIEW"
            else self._fix_applied(pr, round_, parsed)
        )
        if verdict == ACCEPTED and not self.complete:
            return UNCERTAIN
        return verdict

    def _final_state_on(self, pr: str) -> AutoForgeState | None:
        state = self.state
        return state if state is not None and _pr(state.current_pr_url) == pr else None

    def _plan_pending(self, state: AutoForgeState) -> bool:
        """The state holds a step's saved plan or kept reply: its acceptance may be on the
        way, and a resume completes it."""
        return bool(state.effect_records or state.completion_context or state.delivered_reply)

    def _review_applied(self, pr: str, round_: int, later: Sequence[Mapping]) -> str:
        if any((_round_of(o) or 0) > round_ for o in later):
            return ACCEPTED
        state = self._final_state_on(pr)
        if state is None:
            return UNCERTAIN
        if state.review_round > round_:
            return ACCEPTED
        if state.review_round == round_ and not self._plan_pending(state):
            return NOT_COMPLETED
        return UNCERTAIN

    def _fix_applied(self, pr: str, round_: int, parsed: Mapping) -> str:
        state = self._final_state_on(pr)
        if state is None:
            return UNCERTAIN
        entries = [e for e in state.review_history if e.get("round") == round_]
        if len(entries) != 1 or entries[0].get("fix_resolutions_unknown"):
            return UNCERTAIN
        entry = entries[0]
        if "fix_resolutions" not in entry:
            if state.review_round == round_ and self._plan_pending(state):
                return UNCERTAIN
            return NOT_COMPLETED
        recorded = _resolution_pairs(entry.get("fix_resolutions"))
        claimed = _resolution_pairs(parsed.get("resolutions"))
        if recorded is None or claimed is None:
            return UNCERTAIN
        if entry.get("fix_resolutions_truncated") is True:
            return ACCEPTED if recorded <= claimed else NOT_COMPLETED
        return ACCEPTED if recorded == claimed else NOT_COMPLETED


def churn(
    agents: Sequence[Mapping],
    lines: Sequence[Mapping] = (),
    state: AutoForgeState | None = None,
    log_complete: bool = True,
) -> dict:
    """Round churn, from the agent launches' typed fields and what the controller wrote
    after them: the run log's settlements and later launches, and the run's final state."""
    phases = Counter(str(line.get("phase", "")) for line in agents)
    evidence = RoundEvidence(agents, lines, state, log_complete)
    results: dict[str, Counter] = {name: Counter() for name in ROUND_PHASES.values()}
    reviews = []
    for index, line in enumerate(agents):
        name = ROUND_PHASES.get(str(line.get("phase", "")))
        verdict = evidence.verdict(index) if name else None
        if name is None or verdict is None:
            continue
        results[name][verdict] += 1
        if name == "review" and verdict == ACCEPTED:
            reviews.append(line)
    per_pr = Counter(str(line.get("pr_url", "")) for line in reviews)
    needs_fix = sum(line["parsed_result"].get("needs_fix_round") is True for line in reviews)
    return {
        "review_rounds": results["review"][ACCEPTED],
        "review_rounds_needing_fix": needs_fix,
        "review_results_not_completed": results["review"][NOT_COMPLETED],
        "review_results_uncertain": results["review"][UNCERTAIN],
        "fix_rounds": results["fix"][ACCEPTED],
        "fix_results_not_completed": results["fix"][NOT_COMPLETED],
        "fix_results_uncertain": results["fix"][UNCERTAIN],
        "max_review_rounds_per_pr": max(per_pr.values(), default=0),
        "relaunches": sum(
            isinstance(line.get("attempt"), int) and line["attempt"] > 1 for line in agents
        ),
        "corrections": sum(line.get("correction") is True for line in agents),
        "failed_launches": sum(stop_corpus.failed(line) for line in agents),
        "timeouts": sum(line.get("timed_out") is True for line in agents),
        "launches_by_phase": dict(sorted(phases.items())),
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
    applied = sum(operator_kind(line) == "unblock-applied" for line in lines)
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
        "churn": churn(agents, lines, state, complete),
        "blocks": {
            "unblocks_applied": applied,
            "ends_blocked": blocked,
            "blocked_stops": applied + int(blocked),
            "stop_code": report.final.code.value if verdict == NEEDS_HUMAN else "",
        },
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


def _count_summary(values: Sequence[int]) -> dict:
    return {
        "total": sum(values),
        "max_per_run": max(values, default=0),
        "median_per_run": statistics.median(values) if values else None,
    }


def summarize(cards: Sequence[Mapping], corpus: stop_corpus.Corpus | None = None) -> dict:
    """The scorecard over ``cards``: each figure in its own denominator, never mixed."""
    verdicts = Counter(card["verdict"] for card in cards)
    decided = verdicts[SUCCEEDED] + verdicts[NEEDS_HUMAN]
    churn_keys = (
        "review_rounds",
        "review_rounds_needing_fix",
        "review_results_not_completed",
        "review_results_uncertain",
        "fix_rounds",
        "fix_results_not_completed",
        "fix_results_uncertain",
        "max_review_rounds_per_pr",
        "relaunches",
        "corrections",
        "failed_launches",
        "timeouts",
    )
    codes = Counter(card["blocks"]["stop_code"] for card in cards if card["blocks"]["stop_code"])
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
            key: _count_summary([card["churn"][key] for card in cards]) for key in churn_keys
        },
        "blocks": {
            "blocked_stops": sum(card["blocks"]["blocked_stops"] for card in cards),
            "unblocks_applied": sum(card["blocks"]["unblocks_applied"] for card in cards),
            "runs_ending_blocked": sum(card["blocks"]["ends_blocked"] for card in cards),
            "runs_with_a_block": sum(card["blocks"]["blocked_stops"] > 0 for card in cards),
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


def _rate(success: Mapping) -> str:
    rate = success["rate"]
    return "-" if rate is None else f"{rate:.0%}"


def _apart(churn_: Mapping, name: str) -> str:
    """The results of a phase that are not established rounds, when there are any."""
    done = churn_[f"{name}_results_not_completed"]["total"]
    unsure = churn_[f"{name}_results_uncertain"]["total"]
    if not done and not unsure:
        return ""
    return f"; apart: {done} result(s) not completed, {unsure} uncertain"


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
            f"{churn_['review_rounds']['total']} ({churn_['review_rounds_needing_fix']['total']} "
            f"needing a fix; most in one PR {churn_['max_review_rounds_per_pr']['max_per_run']})"
            + _apart(churn_, "review"),
        ),
        ("FIX rounds", str(churn_["fix_rounds"]["total"]) + _apart(churn_, "fix")),
        (
            "rework",
            f"{churn_['relaunches']['total']} relaunch(es), {churn_['corrections']['total']} "
            f"correction(s), {churn_['failed_launches']['total']} failed launch(es), "
            f"{churn_['timeouts']['total']} timeout(s)",
        ),
        (
            "manual BLOCKED stops",
            f"{blocks['blocked_stops']} ({blocks['unblocks_applied']} ended by unblock, "
            f"{blocks['runs_ending_blocked']} still blocked)",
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


def _rounds(churn_: Mapping, name: str) -> str:
    unsure = churn_[f"{name}_results_uncertain"]
    return str(churn_[f"{name}_rounds"]) + (f" (+{unsure} uncertain)" if unsure else "")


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
        _rounds(churn_, "review"),
        _rounds(churn_, "fix"),
        str(card["blocks"]["blocked_stops"]),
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
