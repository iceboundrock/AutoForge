"""A scorecard of AutoForge runs, from their state and run logs, read only (#617).

No test: the first slice of ADR 0016 D8's run scorecard, which a maintainer
runs by hand over the state directories of runs they choose::

    uv run python -m tests.run_scorecard STATE_DIR [STATE_DIR ...]
    uv run python -m tests.run_scorecard --json STATE_DIR [STATE_DIR ...] > scorecard.json

**Inputs.** Each argument is one state directory, named explicitly: the
directory that holds a run's ``state.json``, whose run log is
``logs/<run id>/events.jsonl`` beside it. Nothing is searched for: no
default path, no walk below a directory, no state moved aside, no other run
id's log. Nothing is written, locked, launched or sent; GitHub is not read.
The state is read by the controller's own strict loader
(:func:`autoforge.state.load_state`) and the run log descriptor-relative,
links unfollowed, within its size bound, by the readers of
:mod:`tests.stop_corpus`. The same inputs give the same output: no clock,
no environment and no ordering but the arguments' is read.

**Protocol.** Only a protocol-25 state is read. A state of any other
protocol is reported ``unsupported`` with the label it carries and the
loader's class for it (``unsupported-older``, ``-newer``, ``-unknown``); it
is not converted, and its run log is not read either.

**The operational baseline** (Q13 on #184, 2026-12-07; ADR 0016 §9) is
``main`` at ``69bafe059201e718e251d3971888f105d626ce52``, state protocol
23. #637 (``e9310f94``), #628 (``721cc6b2``), #632 (``11ae4dd1``), #626
(``f1bdad3d``), #505 (``148ecf90``), #579 (``7c4eee0d``) and #575
(``69bafe05``) landed before it, so it is **not** a pre-remediation
baseline, and nothing this tool prints at or after that commit is one. The
historical structural baseline stays #574's audit at ``fdee87e``.

**What each run reports:**

- the **controller outcome**: the phase the final state records, its stop
  classification (:func:`autoforge.stop_classification.classify_state`) and
  the stop code its sink saved; a hand-off phase in a directory whose view
  is not known is ``unknown``;
- the **verified outcome** of the current PR, apart from it and never
  derived from it or from an agent's text: ``merged`` when
  ``counted_merged_prs`` holds the current PR (the controller counts a
  merge only once it read the PR back as merged from GitHub; the run's
  earlier issues' merged PRs are listed apart), else ``certified`` when the
  state's review certificate still applies to it: of the completed, still
  clean round, bound to the state's review and to the revision the
  controller last observed (ADR 0006 D12: the controller saw a clean review
  and every validation record it presented PASS on that exact commit; no
  proof the code is correct and no permission to merge), else
  ``unverified`` with the reason;
- **round churn** as the 2026-11-30 decision on #617 defines it: REVIEW
  rounds are ``review_round`` of the PR the state holds; rounds that asked
  for a fix are ``review_history``'s ``needs_fix`` entries; FIX rounds are
  the entries holding a completed FIX's resolutions. The run's total over
  every PR it held is ``unknown`` when it held another one (a replan's
  superseded PR, a merged PR of an earlier issue): those PRs' rounds were
  cleared;
- **launches**, as launches, never attributed to a round: agent launches by
  phase, relaunches (a later launch of the same phase entry that is not a
  correction), correction launches, failed launches, timeouts and the
  automatic-recovery decisions; controller-run commands apart. The state's
  ``launch_seq`` counts every agent launch's intent save, so a run log with
  fewer agent lines is ``incomplete`` by that many;
- **stops**: whether the run is BLOCKED now, and the operator's applied
  ``unblock`` exits (each ended a BLOCKED stop that needed a human);
- **duration and cost** where the artifacts record them, with how many
  launches reported each: a launch's ``started_at`` to ``finished_at``, and
  the ``cost_micro_usd`` a provider's summary carries;
- **slices**: each ``<phase>-slice-facts`` line the producer gate wrote
  (#624, ADR 0016 D5), in run log order: its phase, base and candidate,
  the shadow changed-lines count (counted, added and deleted lines,
  lockfile and generated lines, moved and binary files) or ``unreadable``
  with the reason the controller recorded, and the path contract with its
  violations. No budget is enforced, so the count is a measurement for
  calibration, never a verdict. A line whose facts do not have the
  producer's shape is ``malformed``, counted and not read; a run whose
  agents produced at ANALYZE_EXECUTE or FIX but whose log holds no such
  line is ``unknown`` (a log written before #624, or no gate reached).

**Never zero, never a pass.** What the artifacts cannot show is reported
``unknown``, what they contradict ``inconsistent`` or ``invalid``, each
with its reasons and whatever part is known: a state that is absent, does
not load or is of another protocol; a run log that is absent, too large,
not a regular file, torn, repeats a step of its sequence or holds a
line of another run, of no run or of an unexpected type; a ``review_history`` that
does not cover the rounds.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from autoforge.certificate import _binding_problem
from autoforge.errors import StateError, StateProtocolError
from autoforge.loop_guard import RESULT_NEEDS_FIX
from autoforge.redaction import redact
from autoforge.runlog import RUN_ID_RE
from autoforge.safefs import SafeRoot, UnsafePathError, entry_kind
from autoforge.state import LOGS_DIRNAME, STATE_FILENAME, AutoForgeState, load_state
from autoforge.stop_classification import classify_state
from autoforge.transitions import Phase
from autoforge.validation import parse_pr_url
from tests.stop_corpus import (
    JOURNAL_NAME,
    _journal_bytes,
    _open_dir,
    bookkeeping_kind,
    failed,
    launch_kind,
    operator_kind,
    state_dir_view,
    well_typed,
)

SCHEMA = "autoforge.run-scorecard/1"
PROTOCOL = "25"
BASELINE_SHA = "69bafe059201e718e251d3971888f105d626ce52"
UNKNOWN = "unknown"
MAX_REASON_CHARS = 300

# The fields this tool reads beyond the stop corpus's, and their types. A
# line with one of another type is malformed: counted, never converted.
_EXTRA_TYPES: dict[str, tuple[type, ...]] = {
    "attempt": (int,),
    "correction": (bool,),
    "started_at": (str,),
    "finished_at": (str,),
    "provider_summary": (dict,),
    "seq": (int,),
}


def _run_id(value: object) -> bool:
    """Whether ``value`` is a run id ``RunLogger`` would accept (``validate_run_id``)."""
    return isinstance(value, str) and bool(RUN_ID_RE.match(value)) and value not in (".", "..")


def _typed(record: dict) -> bool:
    if not well_typed(record):
        return False
    for name, kinds in _EXTRA_TYPES.items():
        if name not in record:
            continue
        value = record[name]
        if isinstance(value, bool) and bool not in kinds:
            return False
        if not isinstance(value, kinds):
            return False
    return True


def _reason(exc: BaseException) -> str:
    """A refusal's class and its redacted, bounded text."""
    text = redact(str(exc)).replace("\n", " ")
    if len(text) > MAX_REASON_CHARS:
        text = text[:MAX_REASON_CHARS] + "..."
    return f"{type(exc).__name__}: {text}"


def _seconds(started: object, finished: object) -> int | None:
    """Whole seconds from one ISO 8601 time to the next, or ``None`` when they do not say."""
    if not (isinstance(started, str) and isinstance(finished, str) and started and finished):
        return None
    try:
        start, end = datetime.fromisoformat(started), datetime.fromisoformat(finished)
        delta = (end - start).total_seconds()
    except (ValueError, TypeError):  # TypeError: one aware, one naive
        return None
    return int(delta) if delta >= 0 else None


# -- the state ---------------------------------------------------------------------------------


def read_state(root: SafeRoot, state_dir: Path) -> tuple[dict, AutoForgeState | None]:
    """The state file's status and, when it is a protocol-25 state that loads, the state."""
    st = root.lstat(STATE_FILENAME)
    if st is None:
        return {"status": "absent", "reasons": [f"no {STATE_FILENAME}"]}, None
    if entry_kind(st.st_mode) is not None:
        return {"status": "invalid", "reasons": [f"{STATE_FILENAME} is not a regular file"]}, None
    try:
        state = load_state(state_dir / STATE_FILENAME, root=root)
    except StateProtocolError as exc:
        return {
            "status": "unsupported",
            "protocol": exc.label,
            "support": exc.support,
            "run_id": exc.run_id,
            "reasons": [f"protocol {exc.label} is {exc.support}; only {PROTOCOL} is read"],
        }, None
    except StateError as exc:
        return {"status": "invalid", "reasons": [_reason(exc)]}, None
    return {"status": "read", "protocol": state.protocol_version}, state


def controller_outcome(state: AutoForgeState, view: bool | None) -> dict:
    """The final phase, its stop outcome and saved code.

    With the directory's view not known (``view is None``, a scheduler
    namespace copied elsewhere, say), a phase the two views classify apart
    (MERGE and UPDATE_EPIC: a standalone run's ``in_progress``, a
    scheduler's ``handoff``) is ``unknown``, as the stop corpus makes it
    undecidable; it is never given the standalone view's outcome.
    """
    outcome = classify_state(state, scheduler=view).outcome.value
    reasons: list[str] = []
    if view is None:
        views = {
            name: classify_state(state, scheduler=scheduler).outcome.value
            for name, scheduler in (("standalone", False), ("scheduler", True))
        }
        if len(set(views.values())) > 1:
            outcome = UNKNOWN
            reasons.append(
                "the directory may be a scheduler namespace's or a standalone run's, and the "
                "two views classify this phase apart: "
                + ", ".join(f"{name} {value}" for name, value in views.items())
            )
    return {
        "phase": state.phase.value,
        "outcome": outcome,
        "stop_code": state.stop_code,
        "reasons": reasons,
    }


def _canonical(url: str) -> str:
    try:
        return parse_pr_url(url).canonical
    except Exception:  # noqa: BLE001 - a URL the loader kept but that does not parse
        return url


def certificate_problem(state: AutoForgeState) -> str:
    """Why the state's review certificate does not certify its current PR, or ``""``.

    The state-only part of :func:`autoforge.certificate.certificate_problem`
    (ADR 0006 D12.3): the certificate is of the PR the state holds, of the
    completed round, whose result is still ``clean``, and its review binding
    is the state's (:func:`autoforge.certificate._binding_problem`: PR,
    HEAD, base, merge base, candidate commit, review comment). The
    configuration and policy checks need the configuration in force, which
    a read of the artifacts has not, so they are not made. A PR revision
    the controller observed after the round (``current_*``) must still be
    the certified one: a certificate is never carried to a revision it did
    not review. The loader has already checked its digest and its records.
    """
    certificate = state.review_certificate
    if not certificate:
        return "no review certificate is held"
    current = _canonical(state.current_pr_url) if state.current_pr_url else ""
    if not current or certificate.get("reviewed_pr_url") != current:
        return "the review certificate held is not of the current PR"
    if certificate.get("review_round") != state.review_round:
        return (
            f"the certificate is of review round {certificate.get('review_round')}, not of the "
            f"completed round {state.review_round}"
        )
    if state.last_review_result != "clean":
        return (
            f"the last review result is {state.last_review_result or 'unrecorded'!r}, not the "
            "clean round the certificate is of"
        )
    problem = _binding_problem(certificate, state)
    if problem:
        return f"the certificate's binding is not the state's: {problem}"
    for name, observed in (
        ("reviewed_head_sha", state.current_head_sha.lower()),
        ("reviewed_base_ref", state.current_base_ref),
        ("reviewed_merge_base_sha", state.current_merge_base_sha.lower()),
    ):
        if observed and certificate.get(name) != observed:
            return (
                f"the controller observed the PR at {name.removeprefix('reviewed_')} "
                f"{observed[:40]!r} after the certified round, not the certified "
                f"{str(certificate.get(name))[:40]!r}"
            )
    return ""


def verified_outcome(state: AutoForgeState) -> dict:
    """What an existing artifact records as independently verified of the current PR.

    Never the phase. ``counted_merged_prs`` is the run's, kept across issues,
    so only the current PR's own merge makes the outcome ``merged``; the
    earlier issues' merged PRs are listed apart.
    """
    current = _canonical(state.current_pr_url) if state.current_pr_url else ""
    merged = sorted({_canonical(url) for url in state.counted_merged_prs})
    earlier = [url for url in merged if url != current]
    if current and current in merged:
        return {
            "value": "merged",
            "evidence": [f"merge read back from GitHub: {current}"],
            "earlier_merged": earlier,
        }
    problem = certificate_problem(state)
    if not problem:
        certificate = state.review_certificate
        return {
            "value": "certified",
            "evidence": [
                f"review certificate of {current} at "
                f"{str(certificate.get('reviewed_head_sha', ''))[:12]}, "
                f"review round {certificate.get('review_round')}"
            ],
            "earlier_merged": earlier,
        }
    return {
        "value": "unverified",
        "evidence": [],
        "earlier_merged": earlier,
        "reasons": [problem],
    }


def rounds(state: AutoForgeState) -> dict:
    """Round churn by the 2026-11-30 definition; the run's total ``unknown`` when it cannot be."""
    current = _canonical(state.current_pr_url) if state.current_pr_url else ""
    review_rounds = state.review_round
    history = state.review_history
    recorded = {entry["round"] for entry in history}
    needs_fix = sum(1 for entry in history if entry["result"] == RESULT_NEEDS_FIX)
    fix = sum(1 for entry in history if "fix_resolutions" in entry)
    reasons: list[str] = []
    # One entry per round: the loader does not refuse two entries of one
    # round, so the count is checked beside the set.
    covered = recorded == set(range(1, review_rounds + 1)) and len(history) == review_rounds
    if not covered:
        reasons.append(
            f"review_history holds {len(history)} entr(ies) for rounds {sorted(recorded)}, "
            f"not one for each of rounds 1 to {review_rounds}"
        )
    held = {_canonical(str(item.get("pr_url", ""))) for item in state.superseded_prs}
    held |= {_canonical(url) for url in state.counted_merged_prs}
    earlier = sorted(held - {current, ""})
    if earlier:
        reasons.append(
            f"the run held {len(earlier)} other PR(s) whose rounds were cleared: "
            + ", ".join(earlier)
        )
    result: dict[str, object] = {
        "current_pr": current,
        "review_rounds": review_rounds,
        "needs_fix_rounds": needs_fix if covered else UNKNOWN,
        "fix_rounds": fix if covered else UNKNOWN,
        "run_review_rounds": review_rounds if not earlier else UNKNOWN,
        "reasons": reasons,
    }
    if not covered:
        result["known_needs_fix_rounds"] = needs_fix
        result["known_fix_rounds"] = fix
    return result


def stops(state: AutoForgeState) -> dict:
    return {
        "blocked_now": state.phase is Phase.BLOCKED,
        "stop_code": state.stop_code,
        "operator_unblocks": len(state.unblock_history),
    }


# -- the run log -------------------------------------------------------------------------------


class _Launches:
    def __init__(self) -> None:
        self.agent_by_phase: Counter[str] = Counter()
        self.commands = 0
        self.unknown_producer = 0
        self.relaunches = 0
        self.corrections = 0
        self.failed = 0
        self.timeouts = 0
        self.auto_recovery = 0
        self.operator_lines: Counter[str] = Counter()
        self.torn = 0
        self.foreign = 0
        self.unidentified = 0
        self.malformed = 0
        self.seconds = 0
        self.timed = 0
        self.cost = 0
        self.costed = 0
        self.repeated = 0
        self.slices: list[dict] = []
        self.malformed_slices = 0
        self._seqs: set[int] = set()

    def count(self, data: bytes, run_id: str) -> None:
        for line in data.splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                self.torn += 1
                continue
            if not isinstance(record, dict):
                self.torn += 1
                continue
            if not _typed(record):
                self.malformed += 1
                continue
            line_run = record.get("run_id")
            if line_run != run_id:
                # Only a line that names another run is another run's: one
                # whose run id is missing, empty or no name ``RunLogger``
                # accepts may be this run's, so it leaves the log incomplete.
                if _run_id(line_run):
                    self.foreign += 1
                else:
                    self.unidentified += 1
                continue
            # Each line the run log holds is one step of the controller's
            # sequence, agent or not, so a second line of one ``seq`` is no
            # second launch: it could stand in for a lost line and keep the
            # count equal to ``launch_seq``. It is counted apart, never in a
            # launch, a duration or a cost.
            # ``RunLogger.log_execution`` numbers every line it writes, so a
            # line without a step number is not established as one of them:
            # two copies of one launch without it would be counted twice.
            seq = record.get("seq")
            if not isinstance(seq, int) or seq < 1:
                self.malformed += 1
                continue
            if seq in self._seqs:
                self.repeated += 1
                continue
            self._seqs.add(seq)
            operator = operator_kind(record)
            if operator is None:
                self.malformed += 1
                continue
            if operator:
                self.operator_lines[operator] += 1
                continue
            if kept := bookkeeping_kind(record):
                if kept == "auto-recovery":
                    self.auto_recovery += 1
                elif kept == "slice-facts":
                    self._slice(record, seq)
                continue
            self._launch(record)

    def _slice(self, record: dict, seq: int) -> None:
        facts = slice_facts(record.get("metadata"))
        if facts is None:
            self.malformed_slices += 1
            return
        phase = str(record.get("phase", "")).removesuffix("-slice-facts")
        self.slices.append({"seq": seq, "phase": phase, **facts})

    def _launch(self, record: dict) -> None:
        kind = launch_kind(record)
        if kind == "command":
            self.commands += 1
            return
        if kind == "unknown":
            self.unknown_producer += 1
            return
        self.agent_by_phase[record.get("phase", "")] += 1
        if record.get("correction", False):
            self.corrections += 1
        elif record.get("attempt", 1) > 1:
            self.relaunches += 1
        if failed(record):
            self.failed += 1
        if record.get("timed_out", False) or record.get("ended_by", "") in ("idle", "max_runtime"):
            self.timeouts += 1
        seconds = _seconds(record.get("started_at"), record.get("finished_at"))
        if seconds is not None:
            self.seconds += seconds
            self.timed += 1
        cost = (record.get("provider_summary") or {}).get("cost_micro_usd")
        if isinstance(cost, int) and not isinstance(cost, bool) and cost >= 0:
            self.cost += cost
            self.costed += 1

    @property
    def agents(self) -> int:
        return sum(self.agent_by_phase.values())


# The producer's slice facts (``autoforge.change_brief.SliceFacts.record``):
# the size's counts, each a non-negative integer (``ChangeSize.to_dict``).
SIZE_FIELDS = (
    "files",
    "counted_lines",
    "added",
    "deleted",
    "lockfile_lines",
    "generated_lines",
    "moved_files",
    "pure_moves",
    "binary_files",
)
_SHA_CHARS = frozenset("0123456789abcdef")


def _sha(value: object) -> bool:
    return isinstance(value, str) and len(value) == 40 and set(value) <= _SHA_CHARS


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def slice_facts(metadata: object) -> dict | None:
    """One slice-facts line's facts as the scorecard reports them, ``None`` when malformed.

    The shape is the producer's: a candidate SHA, a base SHA or "" (none
    recorded), the size as its counts or ``null`` with a non-empty reason,
    the contract's kinds and its violations, the labels or ``null`` with a
    reason, and ``budget: shadow``. Anything else is not read as a slice:
    a count is never guessed from a field of another type.
    """
    if not isinstance(metadata, dict):
        return None
    base, commit = metadata.get("base"), metadata.get("commit")
    size, size_problem = metadata.get("size"), metadata.get("size_problem")
    labels, labels_problem = metadata.get("labels"), metadata.get("labels_problem")
    contract, violations = metadata.get("contract"), metadata.get("violations")
    if (
        not _sha(commit)
        or not (base == "" or _sha(base))
        or metadata.get("budget") != "shadow"
        or not isinstance(size_problem, str)
        or not isinstance(labels_problem, str)
        or not (
            labels is None or (isinstance(labels, list) and all(isinstance(x, str) for x in labels))
        )
        or (labels is None) != bool(labels_problem)
        or not (isinstance(contract, list) and all(isinstance(x, str) for x in contract))
        or not (isinstance(violations, list) and all(isinstance(x, dict) for x in violations))
    ):
        return None
    facts: dict[str, object] = {
        "base": base,
        "commit": commit,
        "contract": list(contract),
        "violations": len(violations),
        "labels": "read" if labels is not None else "unreadable",
    }
    if labels is None:
        facts["labels_problem"] = labels_problem
    if size is None:
        if not size_problem:
            return None
        facts["size"] = "unreadable"
        facts["size_problem"] = size_problem
        return facts
    if (
        size_problem
        or not isinstance(size, dict)
        or set(size) != set(SIZE_FIELDS)
        or not all(_count(size[name]) for name in SIZE_FIELDS)
    ):
        return None
    facts["size"] = "read"
    facts.update({name: size[name] for name in SIZE_FIELDS})
    return facts


# The phases whose accepted result reaches the producer gate, which writes a slice-facts line.
PRODUCER_PHASES = ("ANALYZE_EXECUTE", "FIX")


def slices_section(counted: _Launches) -> dict:
    """The run's shadow changed-lines measurements (#624): every slice, never a verdict."""
    reasons: list[str] = []
    unreadable = sum(1 for s in counted.slices if s["size"] == "unreadable")
    if unreadable:
        reasons.append(f"{unreadable} slice(s) whose changed lines the controller could not read")
    if counted.malformed_slices:
        reasons.append(
            f"{counted.malformed_slices} slice-facts line(s) without the producer's shape, not read"
        )
    producers = sum(counted.agent_by_phase[p] for p in PRODUCER_PHASES)
    if not counted.slices:
        status = UNKNOWN
        if producers:
            reasons.append(
                f"{producers} agent launch(es) at ANALYZE_EXECUTE or FIX and no readable "
                "slice-facts line: the run log predates #624, or no result reached the "
                "producer gate"
            )
        else:
            reasons.append("no slice-facts line: no producer gate ran")
    elif unreadable or counted.malformed_slices:
        status = "partial"
    else:
        status = "complete"
    return {
        "status": status,
        "budget": "shadow",
        "slices": counted.slices,
        "malformed": counted.malformed_slices,
        "reasons": reasons,
    }


_STATUS_RANK = {"complete": 0, "incomplete": 1, "inconsistent": 2}


def _worse(status: str, other: str) -> str:
    """The worse of two run log statuses: a contradiction outranks a gap."""
    return max(status, other, key=_STATUS_RANK.__getitem__)


def read_log(root: SafeRoot, state: AutoForgeState) -> tuple[dict, dict, dict, dict]:
    """The run log's launches, duration, cost and slices, each with what it cannot show."""
    relpath = f"{LOGS_DIRNAME}/{state.run_id}/{JOURNAL_NAME}"
    try:
        status, data = _journal_bytes(root, relpath)
    except UnsafePathError:
        status, data = "not-regular", b""
    if status != "read":
        reason = f"run log {relpath}: {status}"
        launches = {
            "status": UNKNOWN,
            "log": status,
            "launch_seq": state.launch_seq,
            "reasons": [reason],
        }
        none = {"status": UNKNOWN, "reasons": [reason]}
        return launches, dict(none), dict(none), dict(none)
    counted = _Launches()
    counted.count(data, state.run_id)
    reasons: list[str] = []
    status = "complete"
    if not data.endswith(b"\n") and data:
        reasons.append("the run log's last line is not terminated: it was cut")
        status = "incomplete"
    for n, what in (
        (counted.torn, "line(s) that do not parse"),
        (counted.malformed, "line(s) with a field of an unexpected type or no step number"),
        (counted.foreign, "line(s) of another run"),
        (counted.unidentified, "line(s) that name no run"),
        # A line of this run whose producer cannot be established may be an
        # agent launch that is then in no count, no duration and no cost.
        (counted.unknown_producer, "line(s) of this run whose producer is not established"),
    ):
        if n:
            reasons.append(f"{n} {what}, not counted")
            if what != "line(s) of another run":
                status = _worse(status, "incomplete")
    if counted.repeated:
        reasons.append(
            f"{counted.repeated} line(s) repeat the step sequence number of an earlier line, "
            "not counted: the run log contradicts itself"
        )
        status = _worse(status, "inconsistent")
    gap = state.launch_seq - counted.agents
    if gap > 0:
        reasons.append(
            f"the state saved {state.launch_seq} agent launch intent(s) and the run log has "
            f"{counted.agents} agent line(s): {gap} launch(es) left no line"
        )
        status = _worse(status, "incomplete")
    elif gap < 0:
        reasons.append(
            f"the run log has {counted.agents} agent line(s), more than the "
            f"{state.launch_seq} launch intent(s) the state saved"
        )
        status = _worse(status, "inconsistent")
    launches = {
        "status": status,
        "log": "read",
        "launch_seq": state.launch_seq,
        "agent": counted.agents,
        "agent_by_phase": dict(sorted(counted.agent_by_phase.items())),
        "relaunches": counted.relaunches,
        "corrections": counted.corrections,
        "failed": counted.failed,
        "timeouts": counted.timeouts,
        "auto_recovery_decisions": counted.auto_recovery,
        "commands": counted.commands,
        "unknown_producer": counted.unknown_producer,
        "repeated_seq": counted.repeated,
        "operator_lines": dict(sorted(counted.operator_lines.items())),
        "reasons": reasons,
    }
    partial = status != "complete"

    def measure(name: str, total: int, reported: int) -> dict:
        """A sum over the launches that reported it: ``unknown`` when none did, never 0."""
        if not reported:
            return {"status": UNKNOWN, name: UNKNOWN, "reported_by": 0, "of": counted.agents}
        whole = not partial and reported == counted.agents
        return {
            "status": "complete" if whole else "partial",
            name: total,
            "reported_by": reported,
            "of": counted.agents,
        }

    slices = slices_section(counted)
    if partial and slices["status"] == "complete":
        # A line the log lost may have been a slice's.
        slices["status"] = "partial"
        slices["reasons"].append(f"the run log is {status}: a slice-facts line may be missing")
    return (
        launches,
        measure("agent_seconds", counted.seconds, counted.timed),
        measure("micro_usd", counted.cost, counted.costed),
        slices,
    )


# -- one run, every run --------------------------------------------------------------------


def opened_path(state_dir: Path) -> Path:
    """The absolute path the scorecard opens for ``state_dir``: the directory it names.

    Absolute, so ``.`` has a name to open and a short relative path to a
    scheduler namespace's ``state`` is seen in its view. Its parent is
    resolved on the filesystem, never lexically: in ``link/../state`` the
    ``..`` is the parent of the directory ``link`` names, as the kernel
    reads it, so collapsing it first would name a sibling and score another
    run. The last component is kept as given, so a link there is still
    refused by the opening; one that is ``..`` names no entry that could be
    a link, and the whole path is resolved.

    The resolution is strict, and the kernel must also reach the same
    directory through the path as given: a missing component, a dangling
    link or a file before ``..`` raises ``OSError`` (``FileNotFoundError``
    for a missing one) rather than naming whatever the rest of the path
    collapses to.
    """
    absolute = Path.cwd() / state_dir
    whole = absolute.name in ("", "..")
    walked = absolute if whole else absolute.parent
    resolved = os.path.realpath(walked, strict=True)
    if not os.path.samestat(os.stat(walked), os.stat(resolved)):
        raise NotADirectoryError(f"{walked} does not name the directory {resolved}")
    return Path(resolved) if whole else Path(resolved) / absolute.name


def score(state_dir: Path) -> dict:
    """One state directory's scorecard; never raises for what the directory holds.

    The path is opened at :func:`opened_path`; the card names it as it was given.
    """
    card: dict[str, object] = {"state_dir": str(state_dir)}
    try:
        state_dir = opened_path(state_dir)
        with _open_dir(state_dir) as root:
            state_status, state = read_state(root, state_dir)
            if state is not None:
                card["state"] = state_status
                card["run_id"] = state.run_id
                card["controller_outcome"] = controller_outcome(state, state_dir_view(state_dir))
                card["verified_outcome"] = verified_outcome(state)
                card["rounds"] = rounds(state)
                card["stops"] = stops(state)
                logged = read_log(root, state)
                card["launches"], card["duration"], card["cost"], card["slices"] = logged
                return card
            why = "the state was not read"
    except FileNotFoundError:
        state_status = {"status": "absent", "reasons": ["no such directory"]}
        why = "the state was not read"
    except (OSError, StateError) as exc:
        state_status = {"status": "invalid", "reasons": [_reason(exc)]}
        why = "the state directory could not be read"
    card["state"] = state_status
    card["run_id"] = state_status.get("run_id", "") or UNKNOWN
    for key in ("controller_outcome", "verified_outcome", "rounds", "stops"):
        card[key] = {"value": UNKNOWN, "reasons": [why]}
    for key in ("launches", "duration", "cost", "slices"):
        card[key] = {"status": UNKNOWN, "reasons": [why]}
    return card


def scorecard(paths: Sequence[Path]) -> dict:
    return {
        "schema": SCHEMA,
        "protocol": PROTOCOL,
        "baseline": {
            "commit": BASELINE_SHA,
            "kind": "operational",
            "note": "not a pre-remediation baseline: #637, #628, #632, #626, #505, #579 "
            "and #575 landed before it (Q13, ADR 0016 §9)",
        },
        "runs": [score(path) for path in paths],
    }


def _line(name: str, section: object) -> str:
    if not isinstance(section, dict):
        return f"  {name}: {section}"
    shown = {k: v for k, v in section.items() if k != "reasons"}
    parts = [f"{k}={json.dumps(v, sort_keys=True)}" for k, v in shown.items()]
    text = f"  {name}: " + " ".join(parts)
    for reason in section.get("reasons", []) or []:
        text += f"\n    - {reason}"
    return text


def render(document: dict) -> str:
    lines = [
        f"run scorecard ({document['schema']}), protocol {document['protocol']} only",
        f"operational baseline {document['baseline']['commit']}: {document['baseline']['note']}",
    ]
    for card in document["runs"]:
        lines.append("")
        lines.append(f"{card['state_dir']}  run {card['run_id']}")
        for key in (
            "state",
            "controller_outcome",
            "verified_outcome",
            "rounds",
            "stops",
            "launches",
            "duration",
            "cost",
            "slices",
        ):
            lines.append(_line(key, card[key]))
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.run_scorecard",
        description="Score AutoForge runs from the state directories named, read only (#617).",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON document")
    parser.add_argument("state_dirs", nargs="+", type=Path, metavar="STATE_DIR")
    args = parser.parse_args(argv)
    document = scorecard(args.state_dirs)
    if args.json:
        sys.stdout.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render(document))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
