"""A local scorecard of AutoForge runs, and the inner loop's pre-remediation baseline (#617).

No test: a tool a maintainer runs by hand. ``report`` reads the state
directories of past runs, read only, and says how they ended, how much
REVIEW/FIX churn their final states record, how often a human had to lift a
``BLOCKED`` stop, and what their run logs show of launches, latency, cost and
tokens. ``baseline`` plays the #318 fixture's single-agent group through the
unchanged engine and reports the same figures for it, which is how
``tests/fixtures/inner_loop_baseline/baseline.json`` was recorded
(``docs/inner-loop-baseline.md``)::

    uv run python -m tests.run_scorecard report ~/code/AutoForge/.autoforge
    uv run python -m tests.run_scorecard report STATE_DIR --json > before.json
    uv run python -m tests.run_scorecard report STATE_DIR --against before.json --html card.html
    uv run python -m tests.run_scorecard report . --exclude tests/fixtures
    uv run python -m tests.run_scorecard baseline --against RECORD.json

It adds no state field, protocol version or service: discovery, the choice of
one state file per run id and the stop classification are
``tests/stop_corpus.py``'s (#369), and the run log's admitted lines, its
completeness, the wall clock and the usage totals are ``tests/evaluation.py``'s
(#318). ``report`` writes nothing but the one file ``--html`` names, and locks,
launches and sends nothing; ``baseline`` runs the fixture in a temporary
directory (the engine, scripted agents, local git and the fixture's own
validation commands), with no model, no credential and nothing sent. Only typed
fields are read: no ``block_reason``, no error text, no agent prose.

**What a figure is.** Every number here is a :class:`Figure`: a value the
artifacts establish, or ``unknown`` with the part they do show apart, never a
zero standing in for what is missing. A figure read from a run log exists only
through :class:`RunLog`, which holds the log's lines to itself and hands out
figures that are exact only when the log shows every launch of the run. Sums
(:func:`total`) and both renderings read figures, so neither a total nor a
denominator can be more certain than its parts.

**What the measures are** (the definitions #617 settled):

- *success* is a stop by design: ``DONE``, ``READY_FOR_MERGE`` or a scheduler's
  hand-off. The rate's denominator is the runs that ended, in success or needing
  a human; a run ``resume`` would re-enter is counted apart, and a run nothing
  classifies leaves those counts ``unknown``. No oracle runs here, so a success
  is not a verified success.
- *REVIEW rounds* are the rounds the run's final state records as completed for
  the PR it holds (``review_round``); the rounds that asked for a fix are that
  PR's ``needs_fix`` entries of ``review_history``, and the *FIX rounds* are the
  entries that hold a FIX's recorded resolutions (#453; a partial fix the
  controller published is recorded the same way, #433). The rounds of an earlier
  PR of the run (one a replan superseded, one merged before the next issue) are
  ``unknown``, as is what a history that does not cover its rounds leaves out.
- *launches* are run log lines, counted as launches: by phase, relaunches,
  correction launches, failed launches and timeouts. None is attributed to a
  round: no state entry names the launch it came from.
- *manual BLOCKED stops* are the applied ``unblock``\\ s the state's own history
  records, and a run still ``BLOCKED``.
- *latency* is wall clock (#318's), the seconds inside agent launches, and the
  seconds inside the controller's own commands (candidate validation, pre-merge
  verification): the deterministic feedback a run waited for.
- *cost and tokens* are what the launches reported, with how many reported any.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import platform
import re
import stat
import statistics
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from autoforge.errors import AutoForgeError
from autoforge.loop_guard import RESULT_NEEDS_FIX
from autoforge.state import AutoForgeState
from autoforge.stop_classification import StopOutcome
from tests import evaluation, stop_corpus

SCHEMA = "autoforge.run-scorecard/1"
BASELINE_SCHEMA = "autoforge.inner-loop-baseline/1"

REPO = Path(__file__).resolve().parent.parent
RECORD = REPO / "tests" / "fixtures" / "inner_loop_baseline" / "baseline.json"
# What the baseline measures, and what measures it. A comparison says whether
# either moved since a record was made (subject).
CONTROLLER = "src/autoforge"
INSTRUMENT = (
    "tests/run_scorecard.py",
    "tests/evaluation.py",
    "tests/evaluation_fixture.py",
    "tests/stop_corpus.py",
    "tests/conftest.py",
    "tests/fixtures/evaluation/fixture_tasks.json",
)
# The #318 fixture's single-agent, no-memory trajectories.
BASELINE_GROUP = "baseline"
DEFAULT_REPETITIONS = 5

AGENT, COMMAND = "agent", "command"
UNBLOCK_APPLIED = "operator:unblock-applied"
# How a run ended, from its stop classification's eligibility (stop_corpus.ELIGIBILITY).
RESULTS = {
    "intentional": "success",
    "needs_human": "needs_human",
    "deterministic": "open",
    "undecidable": "undecided",
}
LATENCY_MEASURES = ("wall_clock_seconds", "agent_seconds", "feedback_seconds")

LIMITATIONS = (
    "a success is a stop by design (DONE, READY_FOR_MERGE, a scheduler's hand-off), not a "
    "verified success: no oracle runs here, and a READY_FOR_MERGE candidate can still be wrong",
    "the success rate is over the runs that ended, in success or needing a human; a run "
    "'resume' would re-enter is counted apart, and a run nothing classifies may be any of "
    "these, so it leaves each of those counts and the rate 'unknown'",
    "REVIEW and FIX rounds are what the run's final state records for the PR it holds; the "
    "rounds of an earlier PR of the run and of a history that does not cover its rounds are "
    "'unknown', with the recorded part apart",
    "launches are counted as launches and never attributed to a round: no state entry names "
    "the launch it came from",
    "a figure read from a run log is exact only when the log shows every launch (no step "
    "without a line, no torn, foreign or malformed line); otherwise it is 'unknown' with the "
    "part the log shows apart, and so is every total and denominator it enters",
    "manual BLOCKED stops are the applied unblocks in the state's own history plus a run "
    "still BLOCKED; a run whose state does not load has them 'unknown'",
    "a run id found in several directories is one run: state files that load and differ, "
    "or one that loads beside one of the same run the loader refused, leave it without a "
    "final state, run logs that differ leave its log incomplete, and a path that cannot be "
    "read or a state file that names no run leaves every total a part",
    "every directory below a path given that holds a state file or a run log is read, "
    "whatever its name: nothing is taken for unrelated by what it lacks, so a state.json "
    "that names no run (a damaged state, a fixture, another tool's file) leaves every total "
    "a part; only a directory named with --exclude is left out, with all below it however "
    "it is reached (a path given below it, a run log in it), and the document lists it",
    "cost and tokens are what the launches reported: a launch that reported none leaves the "
    "total 'unknown', and no provider's run log reports context tokens today (#154)",
    "wall clock runs from the state's creation to the last thing on record, so it includes "
    "the time a run waited for a human",
    "no block_reason, error text or agent prose is read, and the runs are the directories "
    "given: what selected them is the reader's to say",
)
NOT_EVIDENCE = (
    "fixture evidence: scripted agents on a toy repository, so every figure is synthetic. It "
    "shows what the controller and this scorecard do on known trajectories, and nothing "
    "about any model's quality, cost or speed; no real run has been made"
)


class ScorecardError(AutoForgeError):
    """An input this tool refuses: a record of another schema, an output inside an input."""


# -- figures ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Figure:
    """A number the artifacts establish, or the part of one they show.

    ``value`` is ``None`` for a figure that is not known; ``known_part`` then
    holds what was seen of it, when anything was. Built by :meth:`exact`,
    :meth:`at_least` and :func:`total` only.
    """

    value: float | None
    known_part: float | None = None

    @classmethod
    def exact(cls, value: float) -> Figure:
        return cls(_rounded(value))

    @classmethod
    def at_least(cls, part: float | None) -> Figure:
        """Not known; ``part`` is what was seen, and nothing seen is no part."""
        return cls(None, _rounded(part) if part else None)

    @property
    def known(self) -> bool:
        return self.value is not None

    @property
    def seen(self) -> float:
        """What the artifacts show of it: the whole when known, else the part."""
        return (self.value if self.known else self.known_part) or 0

    def as_dict(self) -> dict:
        if self.known:
            return {"value": self.value}
        return {"value": None, **({"known_part": self.known_part} if self.known_part else {})}


UNKNOWN = Figure(None)


def _rounded(value: float) -> float:
    """A float at the resolution its sources have (a microsecond, a micro-dollar)."""
    return round(value, 6) if isinstance(value, float) else value


def total(figures: Iterable[Figure]) -> Figure:
    """The sum, known only when every part is; otherwise what the parts show of it."""
    parts = list(figures)
    seen = sum(part.seen for part in parts)
    return Figure.exact(seen) if all(part.known for part in parts) else Figure.at_least(seen)


def _plain(value: Any) -> Any:
    """A card or summary as JSON holds it: every figure as its dictionary."""
    if isinstance(value, Figure):
        return value.as_dict()
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


# -- one run log -----------------------------------------------------------------------------


def _typed(line: Mapping) -> bool:
    """Whether the fields this module reads beyond #318's have the controller's types."""
    attempt = line.get("attempt")
    return (
        stop_corpus.well_typed(dict(line))
        and isinstance(attempt, int)
        and not isinstance(attempt, bool)
        and isinstance(line.get("correction"), bool)
    )


def _kind(line: dict) -> str:
    """What an admitted line records: an agent launch, a controller command, or no launch."""
    operator = stop_corpus.operator_kind(line)
    if operator:
        return f"operator:{operator}"
    if stop_corpus.bookkeeping_kind(line):
        return "bookkeeping"
    return stop_corpus.launch_kind(line)


def _span(line: Mapping) -> float | None:
    """The seconds a line's launch took, or ``None`` when its stamps do not say."""
    began = evaluation._instant(line["started_at"])
    ended = evaluation._instant(line["finished_at"])
    if began is None or ended is None or ended < began:
        return None
    return (ended - began).total_seconds()


def _reported(line: Mapping, key: str) -> bool:
    """Whether a launch's provider summary holds ``key`` as #318's usage total reads it."""
    value = (line.get("provider_summary") or {}).get(key)
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class RunLog:
    """One run's log, as far as it can back a figure.

    The lines stay in here: the only way a count, a sum of seconds or a usage
    total leaves is as a :class:`Figure` made by :meth:`_figure`, which is
    exact only when the log is complete. ``problems`` says why it is not
    (:func:`tests.evaluation.run_log_problems`: a step with no line, a line
    that is torn, another run's or malformed, a log that is absent or cannot
    be read).
    """

    def __init__(self, lines: Sequence[dict], problems: Sequence[str], *, found: bool = True):
        self._entries = [(_kind(line), line) for line in lines]
        self.problems = list(problems)
        self.found = found

    @classmethod
    def absent(cls) -> RunLog:
        return cls((), ["the run log is absent"], found=False)

    @classmethod
    def read(cls, state_dir: Path, run_id: str) -> RunLog:
        try:
            read, bad, status = evaluation.read_journal(state_dir, run_id)
            problems = evaluation.run_log_problems(state_dir, run_id, read, bad, status)
            admitted, _ = evaluation.admitted_lines(state_dir, run_id, read)
        except (OSError, AutoForgeError) as exc:
            return cls((), [f"the run log could not be read ({type(exc).__name__})"])
        lines = [line for line in admitted if _typed(line)]
        if len(lines) != len(admitted):
            problems.append(
                f"{len(admitted) - len(lines)} line(s) of the run log hold a malformed "
                "attempt, correction or exit field"
            )
        return cls(lines, problems, found=status != "absent")

    @classmethod
    def of_copies(cls, state_dirs: Sequence[Path], run_id: str) -> RunLog:
        """The log of a run id whose log lies in several directories: one log when they agree.

        Copies that differ are snapshots of one append-only log taken at different
        times, and nothing typed says which is the last: the first is kept, as a
        part.
        """
        if not state_dirs:
            return cls.absent()
        first, *others = (cls.read(state_dir, run_id) for state_dir in state_dirs)
        if any(o._entries != first._entries or o.problems != first.problems for o in others):
            first.problems.append(f"the {len(others) + 1} copies of the run log disagree")
        return first

    @property
    def complete(self) -> bool:
        return not self.problems

    @property
    def status(self) -> str:
        if not self.found:
            return "absent"
        return "complete" if self.complete else "incomplete"

    def _figure(self, seen: float, whole: bool = True) -> Figure:
        """The one place a number read from the lines becomes a figure."""
        return Figure.exact(seen) if self.complete and whole else Figure.at_least(seen)

    def _lines(self, kind: str) -> list[dict]:
        return [line for found, line in self._entries if found == kind]

    def count(self, kind: str, where: Callable[[dict], bool] = lambda line: True) -> Figure:
        return self._figure(sum(1 for line in self._lines(kind) if where(line)))

    def phases(self) -> list[str]:
        """The phases the log shows an agent launch of: names, never a count."""
        return sorted({line["phase"] for line in self._lines(AGENT)})

    def launches_of(self, phase: str) -> Figure:
        return self.count(AGENT, lambda line: line["phase"] == phase)

    def seconds(self, kind: str) -> Figure:
        """The seconds inside the launches of ``kind``; a launch whose stamps do not
        say how long it took leaves the sum a part."""
        spans = [_span(line) for line in self._lines(kind)]
        timed = [span for span in spans if span is not None]
        return self._figure(sum(timed), whole=len(timed) == len(spans))

    def usage(self, key: str, scale: float) -> Figure:
        """A launch-reported total as #318 reads it (``tests.evaluation._usage``).

        One case is decided here: a complete log with no agent launch used
        nothing, which #318's total, made for runs that launched, leaves unstated.
        """
        if self.complete and not self._lines(AGENT):
            return Figure.exact(0)
        measure = evaluation._usage(
            self._lines(AGENT), key, evaluation.MEASURED, scale, self.complete
        )
        if measure["value"] is None:
            return Figure.at_least(measure.get("known_part"))
        return Figure.exact(measure["value"])

    def reported(self, key: str) -> Figure:
        return self.count(AGENT, lambda line: _reported(line, key))

    def wall_clock(self, state: AutoForgeState) -> Figure:
        """From the state's creation to the last thing on record (#318's ``_wall_clock``)."""
        lines = [line for _, line in self._entries]
        measure = evaluation._wall_clock(state, lines, self.complete, evaluation.MEASURED)
        if measure["value"] is None:
            return Figure.at_least(measure.get("known_part"))
        return Figure.exact(measure["value"])


# -- one run ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Card:
    """One run's scorecard, its figures still figures, and the log they were read from."""

    fields: dict
    log: RunLog


def _rounds(state: AutoForgeState | None) -> dict:
    """REVIEW/FIX churn as the final state records it; no launch is consulted."""
    if state is None:
        return {"earlier_prs": UNKNOWN, "review": UNKNOWN, "needs_fix": UNKNOWN, "fix": UNKNOWN}
    history = state.review_history
    covered = {entry["round"] for entry in history} >= set(range(1, state.review_round + 1))
    merged_before = {url for url in state.counted_merged_prs if url != state.current_pr_url}
    earlier = len(state.superseded_prs) + len(merged_before)
    # The superseded PRs are kept per issue and the merged ones for the whole run, so
    # past a merge the state no longer names every PR an earlier issue went through.
    earlier_prs = Figure.at_least(earlier) if merged_before else Figure.exact(earlier)
    # A superseded PR's entry keeps how many rounds it took (replan_txn); nothing
    # keeps which of them asked for a fix, and a merged PR's entry keeps no round.
    superseded = sum(
        rounds
        for rounds in (entry.get("review_round") for entry in state.superseded_prs)
        if isinstance(rounds, int) and not isinstance(rounds, bool) and rounds > 0
    )
    fix_unknown = any(entry.get("fix_resolutions_unknown") for entry in history)

    def figure(seen: int, whole: bool) -> Figure:
        return Figure.exact(seen) if whole else Figure.at_least(seen)

    return {
        "earlier_prs": earlier_prs,
        "review": figure(state.review_round + superseded, not earlier),
        "needs_fix": figure(
            sum(entry["result"] == RESULT_NEEDS_FIX for entry in history),
            not earlier and covered,
        ),
        "fix": figure(
            sum("fix_resolutions" in entry for entry in history),
            not earlier and covered and not fix_unknown,
        ),
    }


def _launches(log: RunLog) -> dict:
    return {
        "agent": log.count(AGENT),
        "by_phase": {phase: log.launches_of(phase) for phase in log.phases()},
        "relaunches": log.count(AGENT, lambda line: line["attempt"] > 1 and not line["correction"]),
        "corrections": log.count(AGENT, lambda line: line["correction"]),
        "failed": log.count(AGENT, stop_corpus.failed),
        "timeouts": log.count(AGENT, lambda line: line["timed_out"]),
        "commands": log.count(COMMAND),
        "commands_failed": log.count(COMMAND, stop_corpus.failed),
    }


def _blocks(report: stop_corpus.RunReport, state: AutoForgeState | None, log: RunLog) -> dict:
    """The BLOCKED stops a human had to lift, from the state's own history.

    Without a state, the run log's applied unblocks are a part at most: a
    line may be lost, and nothing says whether the run is BLOCKED now.
    """
    if state is None:
        seen = Figure.at_least(log.count(UNBLOCK_APPLIED).seen)
        return {"ended_by_unblock": seen, "standing": UNKNOWN, "standing_code": "", "total": seen}
    standing = report.final.outcome is StopOutcome.BLOCKED
    ended = Figure.exact(len(state.unblock_history))
    return {
        "ended_by_unblock": ended,
        "standing": Figure.exact(int(standing)),
        "standing_code": report.final.code.value if standing else "",
        "total": total([ended, Figure.exact(int(standing))]),
    }


def _latency(state: AutoForgeState | None, log: RunLog) -> dict:
    return {
        "wall_clock_seconds": log.wall_clock(state) if state is not None else UNKNOWN,
        "agent_seconds": log.seconds(AGENT),
        "feedback_seconds": log.seconds(COMMAND),
    }


def _usage(log: RunLog) -> dict:
    return {
        "cost_usd": log.usage("cost_micro_usd", 1e-6),
        "cost_reported_launches": log.reported("cost_micro_usd"),
        "context_tokens": log.usage("context_tokens", 1),
        "context_tokens_reported_launches": log.reported("context_tokens"),
    }


def score(
    report: stop_corpus.RunReport,
    state: AutoForgeState | None,
    log: RunLog,
    *,
    undetermined: str = "",
) -> Card:
    """One run id's card: its final state's records and what its run log can back.

    ``undetermined`` names why no state file of a run id that loads is its final
    one: ``copies_disagree``, state files of it that load and differ, or
    ``copy_refused``, one that loads beside one the loader refused that names
    the same run (a newer protocol, a torn save), which may record another
    outcome. Nothing typed says which is the final one, so the card is that of
    a run with no state, and no copy's outcome is taken for the run's.
    """
    if undetermined:
        state = None
        outcome = {"result": "undecided", "outcome": "unknown", "code": "unknown", "phase": ""}
    else:
        outcome = {
            "result": RESULTS[report.eligibility],
            "outcome": report.final.outcome.value,
            "code": report.final.code.value,
            "phase": state.phase.value if state is not None else "",
        }
    fields = {
        "run_id": report.run_id,
        "state_dirs": report.state_dirs,
        "state": undetermined or report.state,
        "run_log": {"status": log.status, "problems": log.problems},
        "outcome": outcome,
        "rounds": _rounds(state),
        "launches": _launches(log),
        "blocks": _blocks(report, state, log),
        "latency": _latency(state, log),
        "usage": _usage(log),
    }
    return Card(fields, log)


def read_runs(
    paths: Iterable[Path], exclude: Iterable[Path] = ()
) -> tuple[stop_corpus.Corpus, list[Card]]:
    """Every run the paths hold evidence of, each run id once (``tests.stop_corpus``).

    A run id found in several directories is one run. Its copies must agree to
    be read as one state and one log: states that differ, or one that loads
    beside one of the same run the loader refused, leave the run without a final
    state, and logs that differ leave its log incomplete.

    Every state directory found is read, whatever it holds: nothing is judged
    unrelated by what it lacks, so a ``state.json`` that names no run (a damaged
    state under any name, a fixture, another tool's file) is an unidentified
    state and leaves every total a part. What is left out is only what
    ``exclude`` names, the directories at or below each, listed in the corpus.
    """
    # Every state directory below the paths: no depth cut and none nested in another left out,
    # so the cards are all the runs the paths hold and no total is exact over fewer. The one
    # way out of the figures is an exclusion the reader named, and the document lists it.
    excluded = sorted({Path(path).resolve() for path in exclude})
    discovery = stop_corpus.discover(paths, None, within_state_dirs=True, exclude=excluded)
    scans = [stop_corpus.scan_state_dir(found, excluded) for found in discovery.state_dirs]
    corpus = stop_corpus.build_corpus(scans, discovery)
    corpus.excluded = [str(path) for path in excluded]
    states: dict[str, AutoForgeState] = {}
    loaded: dict[str, set[str]] = {}
    refused: set[str] = set()
    logged: dict[str, list[Path]] = {}
    for scan in scans:
        for source in scan.states:
            if source.state is not None:
                states[str(Path(source.state_dir) / source.name)] = source.state
                held = evaluation.canonical(source.state.to_dict())
                loaded.setdefault(source.run_id, set()).add(held)
            elif source.run_id:
                refused.add(source.run_id)
        for journal in scan.journals:
            if journal.status != "absent":
                logged.setdefault(journal.run_id, []).append(Path(journal.state_dir))
    cards = []
    for report in corpus.runs:
        chosen = Path(report.journal.state_dir) if report.journal is not None else None
        copies = sorted(logged.get(report.run_id, []), key=lambda found: found != chosen)
        cards.append(
            score(
                report,
                states.get(report.state_file),
                RunLog.of_copies(copies, report.run_id),
                undetermined=_undetermined(report.run_id, loaded, refused),
            )
        )
    return corpus, cards


def _undetermined(run_id: str, loaded: Mapping[str, set[str]], refused: set[str]) -> str:
    """Why no loaded state file of ``run_id`` is established as its final one, or ``""``."""
    copies = loaded.get(run_id, set())
    if len(copies) > 1:
        return "copies_disagree"
    # A refused copy beside a loaded one: what the refused one records is not known,
    # so the loaded one is not established as the run's last word.
    return "copy_refused" if copies and run_id in refused else ""


# -- every run -------------------------------------------------------------------------------


def _ended(card: Card, result: str) -> Figure:
    """Whether a run ended as ``result``: 1 or 0, and not known for a run nothing classifies."""
    found = card.fields["outcome"]["result"]
    return UNKNOWN if found == "undecided" else Figure.exact(int(found == result))


def summarize(cards: Sequence[Card], *, whole_input: bool = True) -> dict:
    """The runs together; every total is :func:`total`'s, so no sum outruns a part.

    ``whole_input`` is false when a path given could not be read or a state
    file names no run: what those hold is in no card, so every total over the
    runs is then a part.
    """
    unread = Figure.exact(0) if whole_input else UNKNOWN

    def over(figures: Iterable[Figure]) -> Figure:
        return total([*figures, unread])

    def totals(section: str, *keys: str) -> dict[str, Figure]:
        return {key: over(card.fields[section][key] for card in cards) for key in keys}

    success, needs_human, still_open = (
        over(_ended(card, result) for card in cards)
        for result in ("success", "needs_human", "open")
    )
    ended = total([success, needs_human])
    phases = sorted({phase for card in cards for phase in card.log.phases()})
    codes = Counter(
        card.fields["blocks"]["standing_code"]
        for card in cards
        if card.fields["blocks"]["standing_code"]
    )
    return {
        "runs": {
            # What was read: exact whatever the runs' own evidence lacks.
            "found": len(cards),
            "by_outcome": dict(
                sorted(Counter(card.fields["outcome"]["outcome"] for card in cards).items())
            ),
            "undecided": sum(card.fields["outcome"]["result"] == "undecided" for card in cards),
            "states_not_established": sum(card.fields["state"] != "loaded" for card in cards),
            "incomplete_run_logs": sum(not card.log.complete for card in cards),
            # How they ended: an undecided run may be any of these.
            "success": success,
            "needs_human": needs_human,
            "open": still_open,
            "ended": ended,
            "success_rate": (
                Figure.exact(round(success.seen / ended.seen, 4))
                if success.known and ended.known and ended.seen
                else UNKNOWN
            ),
        },
        "rounds": {
            **totals("rounds", "review", "needs_fix", "fix"),
            "runs_with_earlier_prs": over(
                Figure.exact(int(bool(earlier.seen))) if earlier.known else UNKNOWN
                for earlier in (card.fields["rounds"]["earlier_prs"] for card in cards)
            ),
        },
        "launches": {
            **totals(
                "launches",
                "agent",
                "relaunches",
                "corrections",
                "failed",
                "timeouts",
                "commands",
                "commands_failed",
            ),
            # A run whose log is incomplete may hold launches of a phase it shows none of.
            "by_phase": {
                phase: over(card.log.launches_of(phase) for card in cards) for phase in phases
            },
        },
        "blocks": {
            **totals("blocks", "ended_by_unblock", "standing", "total"),
            "standing_by_code": dict(sorted(codes.items())),
        },
        "latency": totals("latency", *LATENCY_MEASURES),
        "usage": totals(
            "usage",
            "cost_usd",
            "cost_reported_launches",
            "context_tokens",
            "context_tokens_reported_launches",
        ),
    }


def scorecard(paths: Sequence[Path], exclude: Sequence[Path] = ()) -> dict:
    """The ``autoforge.run-scorecard/1`` document of the runs under ``paths``.

    ``excluded`` lists what ``exclude`` left out, resolved: the scope of
    every figure is the paths without those. ``unidentified_state_files`` are
    the state files that name no run, each leaving the input incomplete, for
    the reader to judge and, if one is no run's, to exclude by name.
    """
    corpus, cards = read_runs(paths, exclude)
    whole_input = not corpus.unreadable and not corpus.unidentified_states
    document = {
        "schema": SCHEMA,
        "summary": summarize(cards, whole_input=whole_input),
        "runs": [card.fields for card in cards],
        # What could not be read is in no card, and leaves every total a part.
        "input_incomplete": not whole_input,
        "unreadable": [
            {"path": path, "stage": stage, "error": error}
            for path, stage, error in corpus.unreadable
        ],
        "unidentified_states": len(corpus.unidentified_states),
        "unidentified_state_files": sorted(
            str(Path(source.state_dir) / source.name) for source in corpus.unidentified_states
        ),
        "excluded": list(corpus.excluded),
        "limitations": list(LIMITATIONS),
    }
    return _plain(document)


# -- what moved between two documents --------------------------------------------------------


def _is_figure(value: Any) -> bool:
    return isinstance(value, Mapping) and "value" in value


def shown(figure: Mapping, unit: str = "") -> str:
    """A figure as every rendering prints it: its value, or ``unknown`` and its part."""

    def amount(number: float) -> str:
        if unit == "s":
            return f"{number:.3f}s"
        if unit == "$":
            return f"${number:.6f}"
        return str(number) if isinstance(number, int) else f"{number:g}"

    if figure["value"] is not None:
        return amount(figure["value"])
    part = figure.get("known_part")
    return f"unknown (at least {amount(part)})" if part else "unknown"


def _leaves(value: Any, path: str = "") -> dict[str, str]:
    """Every figure and plain value of a document part, by its dotted path."""
    if isinstance(value, Mapping) and not _is_figure(value):
        found: dict[str, str] = {}
        for key in sorted(value):
            found |= _leaves(value[key], f"{path}.{key}" if path else str(key))
        return found
    text = shown(value) if _is_figure(value) else json.dumps(value, sort_keys=True)
    return {path: text}


def differences(before: Any, after: Any) -> list[dict]:
    """Where two document parts differ, leaf by leaf; ``absent`` for a leaf one lacks."""
    old, new = _leaves(before), _leaves(after)
    return [
        {"path": path, "before": old.get(path, "absent"), "after": new.get(path, "absent")}
        for path in sorted(old.keys() | new.keys())
        if old.get(path) != new.get(path)
    ]


# The parts of each document a comparison reads.
_PARTS = {SCHEMA: ("summary",), BASELINE_SCHEMA: ("subject", "reproducible", "latency")}


def _read_document(path: Path, schema: str) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ScorecardError(f"{path} cannot be read as JSON ({type(exc).__name__})") from None
    if not isinstance(document, dict) or document.get("schema") != schema:
        raise ScorecardError(f"{path} is no {schema} document")
    if not all(isinstance(document.get(part), dict) for part in _PARTS[schema]):
        raise ScorecardError(f"{path} does not hold what a {schema} document holds")
    return document


def _compared(
    compare: Callable[[Mapping, Mapping, str], dict], earlier: Mapping, fresh: Mapping, path: Path
) -> dict:
    """``fresh`` against the document read from ``path``, refused if it lacks what one holds."""
    try:
        return compare(earlier, fresh, str(path))
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ScorecardError(
            f"{path} does not hold what a {fresh['schema']} document holds"
        ) from None


def compare_scorecards(before: Mapping, after: Mapping, against: str) -> dict:
    """What moved in the summary since an earlier scorecard; a report, never a verdict."""
    return {"against": against, "differences": differences(before["summary"], after["summary"])}


# -- the baseline ----------------------------------------------------------------------------


def _digest(paths: Iterable[Path]) -> str:
    """A digest of files' names and bytes, in name order."""
    seen = hashlib.sha256()
    for path in sorted(paths):
        name = path.relative_to(REPO).as_posix().encode("utf-8")
        data = path.read_bytes()
        seen.update(len(name).to_bytes(8, "big") + name + len(data).to_bytes(8, "big") + data)
    return seen.hexdigest()


def _controller_files(repo: Path) -> list[Path]:
    """Every file of the package in ``repo``, byte-compiled caches aside."""
    return [
        path
        for path in (repo / CONTROLLER).rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    ]


def subject() -> dict:
    """What a baseline pass measures, and with what: the controller's and the instrument's bytes."""
    return {
        "controller_sha256": _digest(_controller_files(REPO)),
        "instrument_sha256": _digest(REPO / name for name in INSTRUMENT),
    }


def verify_pin(sha: str, repo: Path = REPO) -> None:
    """Refuse a pin whose ``src/autoforge`` is not the one this checkout holds.

    The baseline is of the controller at the pinned commit, so the commit's
    tree of it must be what runs here: no tracked file differs from it, and
    the files :func:`subject` digests are the tracked ones and no other.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ScorecardError("--pin takes a full 40-character commit SHA")
    moved = evaluation._git_read(str(repo), "diff", "--name-only", sha, "--", CONTROLLER)
    tracked = evaluation._git_read(str(repo), "ls-files", "--", CONTROLLER)
    if moved is None or tracked is None:
        raise ScorecardError(f"git could not compare {CONTROLLER} here with {sha}")
    here = {path.relative_to(repo).as_posix() for path in _controller_files(repo)}
    if moved.strip() or here != set(tracked.splitlines()):
        raise ScorecardError(
            f"{CONTROLLER} here is not what {sha} holds, so a baseline of it cannot be "
            "pinned to that commit"
        )


def _evaluation_view(record: Mapping) -> dict:
    """What #318's harness says of a run, without what differs between hosts or passes."""
    return {
        "outcome": record["outcome"],
        "unverified_reasons": record["unverified_reasons"],
        "validation": record["validation"],
        "certificate_held": record["certificate"]["held"],
        "oracle": record["oracle"].get(record["final_candidate"], "not_run"),
        "pristine_checkers": record["pristine_checkers"]["status"],
        "counts": record["counts"],
        "unknown_counts": record["unknown_counts"],
        "usage": record["usage"],
    }


def measure_baseline(workspace: Path) -> tuple[dict, dict]:
    """One pass of the fixture's single-agent group in ``workspace``.

    Returns what two passes must share (each run as #318's harness and this
    scorecard read it, and their summary) and this pass's seconds, by run.
    """
    # Imported here: it brings pytest's fixtures in, which `report` never needs.
    from tests import evaluation_fixture

    fixtures = evaluation_fixture.load_fixture_tasks()
    records, checks = evaluation_fixture.run_all(workspace, groups=(BASELINE_GROUP,))
    runs: dict[str, dict] = {}
    seconds: dict[str, dict] = {}
    cards: list[Card] = []
    for scenario, record in zip(fixtures[BASELINE_GROUP], records, strict=True):
        name = f"{scenario['task']} seed {scenario['seed']}"
        state_dir = workspace / f"{scenario['task']}-{scenario['seed']}" / "state"
        _, (card,) = read_runs([state_dir])
        cards.append(card)
        fields = _plain(card.fields)
        seconds[name] = {key: fields["latency"][key]["value"] for key in LATENCY_MEASURES}
        runs[name] = {
            "evaluation": _evaluation_view(record),
            "harness_checks_failed": sorted(k for k, held in checks[name].items() if not held),
            "scorecard": {
                key: value
                for key, value in fields.items()
                if key not in ("run_id", "state_dirs", "latency")
            },
        }
    summary = _plain(summarize(cards))
    del summary["latency"]
    views = [run["evaluation"] for run in runs.values()]
    reproducible = {
        "runs": runs,
        "summary": {
            "evaluation": {
                "runs": len(views),
                "verified_success": sum(v["outcome"] == evaluation.VERIFIED for v in views),
                "by_outcome": dict(sorted(Counter(v["outcome"] for v in views).items())),
                "by_validation": dict(sorted(Counter(v["validation"] for v in views).items())),
                "harness_checks_failed": sum(
                    bool(run["harness_checks_failed"]) for run in runs.values()
                ),
            },
            "scorecard": summary,
        },
    }
    return reproducible, seconds


def _spread(samples: Sequence[float | None]) -> dict:
    """The samples and their median and range; none of the three with a sample missing."""
    if any(sample is None for sample in samples):
        return {"samples": list(samples), "median": None, "min": None, "max": None}
    timed = [float(sample) for sample in samples if sample is not None]
    return {
        "samples": [round(sample, 6) for sample in timed],
        "median": round(statistics.median(timed), 6),
        "min": round(min(timed), 6),
        "max": round(max(timed), 6),
    }


def _latency_record(passes: Sequence[Mapping[str, Mapping]], commands: float | None) -> dict:
    """Every pass's seconds, by run and summed over the runs, with where they were measured."""
    runs = {
        name: {key: _spread([seconds[name][key] for seconds in passes]) for key in LATENCY_MEASURES}
        for name in passes[0]
    }
    sums: dict[str, list[float | None]] = {}
    for key in LATENCY_MEASURES:
        sums[key] = [
            None
            if any(run[key] is None for run in seconds.values())
            else sum(run[key] for run in seconds.values())
            for seconds in passes
        ]
    feedback = sums["feedback_seconds"]
    return {
        "provenance": evaluation.SYNTHETIC,
        "what": (
            "seconds of the fixture's runs on this host, one sample per pass, each pass in a "
            "fresh workspace: wall clock from the state's creation to the last record, the "
            "seconds inside agent launches (scripted here, so near zero) and the seconds "
            "inside the controller's own validation commands, the deterministic feedback"
        ),
        "environment": {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
        },
        "date": datetime.now(UTC).date().isoformat(),
        "repetitions": len(passes),
        "runs": runs,
        "totals": {key: _spread(sums[key]) for key in LATENCY_MEASURES},
        "feedback_commands": commands,
        "feedback_seconds_per_command": _spread(
            [None if sample is None or not commands else sample / commands for sample in feedback]
        ),
    }


def baseline_document(repetitions: int = DEFAULT_REPETITIONS, pin: str = "") -> dict:
    """The ``autoforge.inner-loop-baseline/1`` document of this checkout, measured now."""
    if repetitions < 1:
        raise ScorecardError("--repetitions must be at least 1")
    if pin:
        verify_pin(pin)
    passes = []
    for _ in range(repetitions):
        with tempfile.TemporaryDirectory(prefix="autoforge-baseline-") as workspace:
            passes.append(measure_baseline(Path(workspace)))
    reproducible = passes[0][0]
    for other, _ in passes[1:]:
        moved = differences(reproducible, other)
        if moved:
            raise ScorecardError(
                "two passes of the fixture disagree, so there is no reproducible baseline to "
                f"state: {moved[0]['path']} is {moved[0]['before']} and then {moved[0]['after']}"
            )
    commands = reproducible["summary"]["scorecard"]["launches"]["commands"]["value"]
    return {
        "schema": BASELINE_SCHEMA,
        "pin": {"main_sha": pin} if pin else None,
        "subject": subject(),
        "evidence": evaluation.FIXTURE,
        "not_evidence": NOT_EVIDENCE,
        "reproducible": reproducible,
        "latency": _latency_record([seconds for _, seconds in passes], commands),
        "limitations": list(LIMITATIONS),
    }


def _medians(latency: Mapping) -> dict[str, float | None]:
    """Each latency measure's median over the passes, summed over the runs."""
    medians = {key: spread["median"] for key, spread in latency["totals"].items()}
    medians["feedback_seconds_per_command"] = latency["feedback_seconds_per_command"]["median"]
    return medians


def compare_baselines(record: Mapping, fresh: Mapping, against: str) -> dict:
    """A fresh baseline against a recorded one; a report, never a gate.

    The reproducible part is compared leaf by leaf. Seconds are a host's, so
    they are shown side by side with their ratio and decide nothing.
    """
    old, new = _medians(record["latency"]), _medians(fresh["latency"])
    latency = [
        {
            "measure": key,
            "recorded_median": old.get(key),
            "fresh_median": new[key],
            "ratio": round(new[key] / old[key], 3)
            if old.get(key) and new[key] is not None
            else None,
        }
        for key in new
    ]
    return {
        "against": against,
        "recorded_pin": (record.get("pin") or {}).get("main_sha", ""),
        "controller_unchanged": record["subject"]["controller_sha256"]
        == fresh["subject"]["controller_sha256"],
        "instrument_unchanged": record["subject"]["instrument_sha256"]
        == fresh["subject"]["instrument_sha256"],
        "differences": differences(record["reproducible"], fresh["reproducible"]),
        "latency": latency,
        "recorded_environment": record["latency"]["environment"],
    }


# -- rendering -------------------------------------------------------------------------------

Section = tuple[str, list[tuple[str, str]]]


def _named(counts: Mapping[str, object]) -> str:
    """``name value`` pairs of a mapping of counts or figures, or ``none``."""
    pairs = [
        f"{name} {shown(value) if _is_figure(value) else value}" for name, value in counts.items()
    ]
    return ", ".join(pairs) or "none"


def _breakdown(parts: Mapping[str, object], whole: Mapping) -> str:
    """A total's parts by name; ``none`` only where the total is a known zero.

    Beside a total that is not known, the parts listed are not all of it: a
    phase or a reason code the artifacts show nothing of may still have some.
    """
    named = _named(parts) if parts else ""
    if whole["value"] is not None:
        return named or "none"
    return f"{named}, and others not known" if named else "unknown"


def _churn_rows(rounds: Mapping, launches: Mapping) -> list[tuple[str, str]]:
    return [
        ("REVIEW rounds recorded", shown(rounds["review"])),
        ("rounds that asked for a fix", shown(rounds["needs_fix"])),
        ("FIX rounds recorded", shown(rounds["fix"])),
        ("agent launches (none attributed to a round)", shown(launches["agent"])),
        ("agent launches by phase", _breakdown(launches["by_phase"], launches["agent"])),
        ("relaunches", shown(launches["relaunches"])),
        ("correction launches", shown(launches["corrections"])),
        ("failed launches", shown(launches["failed"])),
        ("timeouts", shown(launches["timeouts"])),
        ("controller commands", shown(launches["commands"])),
        ("controller commands that failed", shown(launches["commands_failed"])),
    ]


def _block_rows(blocks: Mapping) -> list[tuple[str, str]]:
    return [
        ("BLOCKED stops a human had to lift", shown(blocks["total"])),
        ("ended by an applied unblock", shown(blocks["ended_by_unblock"])),
        (
            "still BLOCKED",
            shown(blocks["standing"])
            + (f" ({blocks['standing_code']})" if blocks.get("standing_code") else ""),
        ),
    ]


def _latency_rows(latency: Mapping) -> list[tuple[str, str]]:
    return [
        ("wall clock", shown(latency["wall_clock_seconds"], "s")),
        ("inside agent launches", shown(latency["agent_seconds"], "s")),
        (
            "inside controller commands (deterministic feedback)",
            shown(latency["feedback_seconds"], "s"),
        ),
    ]


def _usage_rows(usage: Mapping, launches: Mapping) -> list[tuple[str, str]]:
    of = f"of {shown(launches['agent'])} agent launches"
    return [
        ("cost", shown(usage["cost_usd"], "$")),
        ("launches that reported a cost", f"{shown(usage['cost_reported_launches'])} {of}"),
        ("context tokens", shown(usage["context_tokens"])),
        (
            "launches that reported context tokens",
            f"{shown(usage['context_tokens_reported_launches'])} {of}",
        ),
    ]


def _summary_sections(summary: Mapping) -> list[Section]:
    runs = summary["runs"]
    rate = runs["success_rate"]
    if rate["value"] is not None:
        rate_text = f"{rate['value']:.1%}"
    else:
        rate_text = "none: no run ended" if runs["ended"]["value"] == 0 else "unknown"
    sections: list[Section] = [
        (
            "Outcomes",
            [
                ("runs found", str(runs["found"])),
                (
                    "ended in success",
                    f"{shown(runs['success'])} of {shown(runs['ended'])} that ended",
                ),
                ("success rate", rate_text),
                ("ended needing a human", shown(runs["needs_human"])),
                ("open ('resume' re-enters)", shown(runs["open"])),
                ("undecided (may be any of the above)", str(runs["undecided"])),
                ("by outcome", _named(runs["by_outcome"])),
                ("runs whose final state is not established", str(runs["states_not_established"])),
                ("run logs that do not show every launch", str(runs["incomplete_run_logs"])),
            ],
        ),
        (
            "Round churn and launches",
            [
                *_churn_rows(summary["rounds"], summary["launches"]),
                (
                    "runs with an earlier PR (its rounds unknown)",
                    shown(summary["rounds"]["runs_with_earlier_prs"]),
                ),
            ],
        ),
        (
            "Manual BLOCKED stops",
            [
                *_block_rows(summary["blocks"]),
                (
                    "still BLOCKED, by reason code",
                    _breakdown(
                        summary["blocks"]["standing_by_code"], summary["blocks"]["standing"]
                    ),
                ),
            ],
        ),
    ]
    if "latency" in summary:
        sections.append(("Latency, summed over the runs", _latency_rows(summary["latency"])))
    sections.append(("Cost and tokens", _usage_rows(summary["usage"], summary["launches"])))
    return sections


def _run_section(run: Mapping) -> Section:
    outcome, log = run["outcome"], run["run_log"]
    rows = [
        ("state directories", ", ".join(run["state_dirs"])),
        ("outcome", f"{outcome['result']}: {outcome['outcome']} ({outcome['code']})"),
        ("state", run["state"]),
        ("run log", log["status"]),
        *[("run log problem", problem) for problem in log["problems"]],
        ("earlier PRs of the run", shown(run["rounds"]["earlier_prs"])),
        *_churn_rows(run["rounds"], run["launches"]),
        *_block_rows(run["blocks"]),
        *_latency_rows(run["latency"]),
        *_usage_rows(run["usage"], run["launches"]),
    ]
    return (f"Run {run['run_id']}", rows)


def _difference_rows(moved: Sequence[Mapping]) -> list[tuple[str, str]]:
    if not moved:
        return [("differences", "none")]
    return [(entry["path"], f"{entry['before']} -> {entry['after']}") for entry in moved]


def _scorecard_sections(document: Mapping) -> list[Section]:
    sections = _summary_sections(document["summary"])
    comparison = document.get("comparison")
    if comparison:
        sections.append(
            (
                f"What moved since {comparison['against']}",
                _difference_rows(comparison["differences"]),
            )
        )
    sections += [_run_section(run) for run in document["runs"]]
    unreadable = [
        (entry["path"], f"{entry['stage']}: {entry['error']}") for entry in document["unreadable"]
    ]
    sections.append(
        (
            "Input",
            [
                (
                    "complete",
                    "no: what the paths below hold is in no figure"
                    if document["input_incomplete"]
                    else "yes",
                ),
                *unreadable,
                ("state files that name no run", str(document["unidentified_states"])),
                *(
                    (path, "names no run: every total is a part (--exclude it if no run's)")
                    for path in document["unidentified_state_files"]
                ),
                *(
                    (path, "excluded by --exclude: nothing at or below it is in any figure")
                    for path in document["excluded"]
                ),
            ],
        )
    )
    sections.append(("Limitations", [("", text) for text in document["limitations"]]))
    return sections


def _seconds(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.3f}s"


def _baseline_run_row(name: str, run: Mapping) -> tuple[str, str]:
    view, card = run["evaluation"], run["scorecard"]
    reasons = f" ({', '.join(view['unverified_reasons'])})" if view["unverified_reasons"] else ""
    return (
        name,
        f"{view['outcome']}{reasons}; validation {view['validation']}; scorecard "
        f"{card['outcome']['result']} ({card['outcome']['outcome']}); REVIEW rounds "
        f"{shown(card['rounds']['review'])}, FIX rounds {shown(card['rounds']['fix'])}, agent "
        f"launches {shown(card['launches']['agent'])}",
    )


def _baseline_sections(document: Mapping) -> list[Section]:
    reproducible, latency = document["reproducible"], document["latency"]
    quality = reproducible["summary"]["evaluation"]
    pin = (document["pin"] or {}).get("main_sha", "")
    environment = latency["environment"]
    sections: list[Section] = [
        (
            "Baseline",
            [
                ("pinned to main at", pin or "no pin: a measurement of this checkout"),
                ("evidence", document["not_evidence"]),
                ("controller sha256", document["subject"]["controller_sha256"]),
                ("instrument sha256", document["subject"]["instrument_sha256"]),
            ],
        ),
        (
            "Single-agent quality and verification (#318's harness)",
            [
                ("runs", str(quality["runs"])),
                ("verified successes", f"{quality['verified_success']} of {quality['runs']}"),
                ("by outcome", _named(quality["by_outcome"])),
                ("validation", _named(quality["by_validation"])),
                ("runs with a failed harness check", str(quality["harness_checks_failed"])),
            ],
        ),
        ("The fixture's runs", [_baseline_run_row(*run) for run in reproducible["runs"].items()]),
        *_summary_sections(reproducible["summary"]["scorecard"]),
        (
            f"Latency, summed over the runs ({latency['provenance']}; passes: "
            f"{latency['repetitions']}; {environment['system']} {environment['machine']}, Python "
            f"{environment['python']}, {environment['cpu_count']} CPUs, {latency['date']})",
            [
                *[
                    (
                        key,
                        f"median {_seconds(spread['median'])} "
                        f"(min {_seconds(spread['min'])}, max {_seconds(spread['max'])})",
                    )
                    for key, spread in latency["totals"].items()
                ],
                (
                    "feedback_seconds per controller command",
                    f"median {_seconds(latency['feedback_seconds_per_command']['median'])} over "
                    f"{latency['feedback_commands']} commands",
                ),
            ],
        ),
    ]
    comparison = document.get("comparison")
    if comparison:

        def same(unchanged: bool) -> str:
            return "unchanged" if unchanged else "changed since the record"

        sections.append(
            (
                f"Against the record {comparison['against']}",
                [
                    ("the record's pin", comparison["recorded_pin"] or "none"),
                    ("controller", same(comparison["controller_unchanged"])),
                    ("instrument", same(comparison["instrument_unchanged"])),
                    *_difference_rows(comparison["differences"]),
                    *[
                        (
                            f"{entry['measure']} (a host's seconds; decides nothing)",
                            f"recorded median {_seconds(entry['recorded_median'])}, now "
                            f"{_seconds(entry['fresh_median'])}"
                            + (f", ratio {entry['ratio']}" if entry["ratio"] is not None else ""),
                        )
                        for entry in comparison["latency"]
                    ],
                ],
            )
        )
    sections.append(("Limitations", [("", text) for text in document["limitations"]]))
    return sections


def sections_of(document: Mapping) -> tuple[str, list[Section]]:
    """A document's title and rows: what the text and the HTML page both print."""
    if document["schema"] == BASELINE_SCHEMA:
        return "AutoForge inner-loop baseline", _baseline_sections(document)
    return "AutoForge run scorecard", _scorecard_sections(document)


def render(document: Mapping) -> str:
    title, sections = sections_of(document)
    lines = [title]
    for heading, rows in sections:
        lines.append("")
        lines.append(heading)
        lines += [f"  {label}: {text}" if label else f"  - {text}" for label, text in rows]
    return "\n".join(lines)


_STYLE = (
    "body{font-family:system-ui,sans-serif;margin:2rem;max-width:70rem}"
    "table{border-collapse:collapse;margin-bottom:1.5rem}"
    "th,td{border:1px solid #999;padding:.25rem .6rem;text-align:left;vertical-align:top}"
    "th{font-weight:normal;background:#f2f2f2}"
)


def render_html(document: Mapping) -> str:
    """One self-contained page: no script, nothing fetched, every value escaped."""
    title, sections = sections_of(document)
    escape = html.escape
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{escape(title)}</h1>",
    ]
    for heading, rows in sections:
        parts.append(f"<h2>{escape(heading)}</h2><table>")
        parts += [
            f"<tr><th>{escape(label)}</th><td>{escape(text)}</td></tr>" for label, text in rows
        ]
        parts.append("</table>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"


# -- the command -----------------------------------------------------------------------------


def _identity(path: Path) -> tuple[int, int] | None:
    """The file a path names, whatever name it is reached by: its device and inode."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _refuse_read_path(target: Path, inputs: Sequence[Path]) -> None:
    """Refuse a page onto or inside a path this run reads: those are never written.

    A path is compared by name, once resolved, and by the file it names, so a
    second name for an input or for a directory above the page (a hard link, a
    bind mount) is refused as the input itself would be. A hard link to a file
    *inside* an input is no input's name; :func:`_write_html` never writes into
    a file that exists, so such a link is replaced and the input keeps its bytes.
    """
    resolved = target.resolve()
    read = {identity for given in inputs if (identity := _identity(given)) is not None}
    for given in inputs:
        root = given.resolve()
        if resolved == root or root in resolved.parents:
            raise ScorecardError(f"--html {target} is or lies inside {given}, which is only read")
    for path in (resolved, *resolved.parents):
        if _identity(path) in read:
            raise ScorecardError(
                f"--html {target} is or lies inside another name for a path that is only read"
            )


def _write_html(target: Path, document: Mapping) -> None:
    """Write the page as a new file and rename it onto ``target``, never into a file.

    A file already at ``target`` is replaced, not truncated: whatever else names
    that file (a hard link to a state file or a run log) keeps its bytes.
    """
    resolved = target.resolve()
    temporary = None
    try:
        handle, name = tempfile.mkstemp(prefix=f".{resolved.name}.", dir=resolved.parent)
        temporary = Path(name)
        with os.fdopen(handle, "w", encoding="utf-8") as page:
            page.write(render_html(document))
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(temporary, 0o666 & ~mask)
        os.replace(temporary, resolved)
        temporary = None
    except OSError as exc:
        raise ScorecardError(f"--html {target} cannot be written ({type(exc).__name__})") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _check_exclusions(exclude: Iterable[Path]) -> None:
    """Refuse an exclusion that names no directory: a typo would leave out nothing it meant."""
    for path in exclude:
        try:
            mode = os.lstat(path).st_mode
        except OSError as exc:
            why = type(exc).__name__
            raise ScorecardError(f"--exclude {path} cannot be read ({why})") from None
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise ScorecardError(f"--exclude {path} is not a directory (no link is followed)")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.run_scorecard", description=(__doc__ or "").split("\n")[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="the scorecard of the runs under each PATH")
    report.add_argument("paths", nargs="+", type=Path, help="state directories, or their parents")
    report.add_argument(
        "--exclude",
        action="append",
        default=[],
        type=Path,
        metavar="DIR",
        help="leave out this directory and all below it (listed in the document); repeatable",
    )
    baseline = commands.add_parser("baseline", help="the #318 fixture's single-agent baseline")
    baseline.add_argument("--repetitions", type=int, default=DEFAULT_REPETITIONS)
    baseline.add_argument("--pin", default="", help="the main commit this checkout's controller is")
    for command, what in (
        (report, "an earlier `report --json`"),
        (baseline, "a recorded baseline"),
    ):
        command.add_argument("--against", type=Path, help=f"{what}, to list what moved since")
        command.add_argument("--json", action="store_true", help="print the document as JSON")
        command.add_argument("--html", type=Path, help="also write one self-contained HTML page")
    args = parser.parse_args(argv)
    try:
        # What can be refused without reading a run or playing the fixture is refused first.
        read = [*(args.paths if args.command == "report" else []), *filter(None, [args.against])]
        if args.html:
            _refuse_read_path(args.html, read)
        if args.command == "report":
            _check_exclusions(args.exclude)
            earlier = _read_document(args.against, SCHEMA) if args.against else None
            document, compare = scorecard(args.paths, args.exclude), compare_scorecards
        else:
            earlier = _read_document(args.against, BASELINE_SCHEMA) if args.against else None
            document, compare = baseline_document(args.repetitions, args.pin), compare_baselines
        if earlier is not None:
            document["comparison"] = _compared(compare, earlier, document, args.against)
        if args.html:
            _write_html(args.html, document)
    except ScorecardError as exc:
        print(f"run_scorecard: {exc}", file=sys.stderr)
        return 2
    # The one write to stdout: with --json it is the document and nothing else.
    print(json.dumps(document, indent=2, sort_keys=True) if args.json else render(document))
    return 0


if __name__ == "__main__":
    sys.exit(main())
