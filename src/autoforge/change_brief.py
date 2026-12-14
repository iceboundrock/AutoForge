"""What the controller observed of a change, and how it says so (#624, ADR 0016 D4 to D6).

Four things the engine calls, each built from what the controller itself
read or ran and from nothing an agent wrote:

- :func:`observe_slice` reads a slice's facts: the issue's labels from GitHub
  (:mod:`autoforge.path_contract`) and the diff of two commits from the
  object store (:mod:`autoforge.change_size`).
- :func:`slice_stop_reason` says whether those facts stop a producer's candidate
  before it is validated: a path outside the issue's contract, or a contract
  that could not be checked. The changed-lines measure never stops anything:
  it is a shadow, recorded by :func:`slice_log_record` in the run log, which #617's
  scorecard reads, and shown to REVIEW and FIX.
- :func:`render_brief` is the ``{{CHANGE_BRIEF}}`` of the REVIEW and FIX
  prompts. Every line is labelled *controller-observed* or *agent claim*.
- :func:`verification_section` is the section a PR description carries:
  the validation commands the controller ran on one commit, their outcomes
  and record numbers, and the agent's ``tests`` entries compared with them.

**Provenance.** The controller keeps no copy of a description it published
and GitHub lets whoever can edit a description change it, so nothing on
GitHub can show afterwards that a section is the controller's. The
controller therefore never reads the section back: every description it
composes gets a section rendered again from the records it holds then
(:func:`autoforge.effects.verified_text`), and the brief tells REVIEW and
FIX that the description, that section included, is a claim. What the brief
states as observed is read for that prompt, not copied from the PR.

Nothing here is persisted in ``state.json``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from .change_size import ChangeSize, measure, parse_diff
from .effects import (
    MAX_VERIFICATION_CHARS,
    VERIFICATION_END,
    VERIFICATION_HEADING,
    verified_text,
)
from .errors import ExecutionError, GitHubError, GitHubUnavailableError, VerificationError
from .evidence import Outcome, RecordView, bound_records
from .materialize import Runner, read_diff
from .path_contract import (
    LABEL_PREFIX,
    Violation,
    check,
    contract_kind,
    describe_violations,
)
from .prompts import escape_inline
from .redaction import redact
from .result_parser import (
    CONTROLLER_SECTION_HEADING,
    AnalyzeExecuteResult,
    ReplanReexecuteResult,
    markdown_code_span,
    published_text_problem,
)
from .runlog import ExecutionRecord, RunLogger
from .state import AutoForgeState, utcnow_iso
from .transitions import Phase

# The run log line a producer gate writes for the slice it gated: a
# controller record of no launch, like an automatic-recovery decision's.
LOG_PHASE_SUFFIX = "-slice-facts"
LOG_PROFILE = "(slice facts at the producer gate; no agent)"

MAX_PROBLEM_CHARS = 300
# How much of a validation command the PR section quotes.
MAX_SECTION_ARGV_CHARS = 100

# ``{{CHANGE_BRIEF}}`` outside a REVIEW or FIX launch (a plan, a dry run).
CHANGE_BRIEF_PENDING = (
    "(Written by the controller immediately before the launch: what it observed of the "
    "change, each line labelled with its source.)"
)
OBSERVED = "**controller-observed**"
CLAIM = "**agent claim**"


class _Labels(Protocol):
    def get_issue_labels(self, url: str) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class SliceFacts:
    """What the controller read of the change from ``base`` to ``commit``.

    A problem field says why something could not be read; what could not be
    read is unknown, never empty: no ``size`` is not a size of zero, and
    unread labels are not an issue without a contract.
    """

    base: str
    commit: str
    labels_problem: str = ""
    kind: str = ""
    kind_problem: str = ""
    size: ChangeSize | None = None
    diff_problem: str = ""
    changed_paths: int = 0
    violations: tuple[Violation, ...] = ()

    def to_metadata(self) -> dict[str, object]:
        """The run log line's metadata: the shadow measure and the contract's outcome."""
        return {
            "base": self.base,
            "candidate": self.commit,
            "budget": "shadow",
            "size": self.size.to_dict() if self.size is not None else None,
            "size_problem": self.diff_problem,
            "contract": self.kind,
            "contract_problem": self.labels_problem or self.kind_problem,
            "changed_paths": self.changed_paths,
            "paths_outside_contract": len(self.violations),
        }


def _problem(exc: BaseException) -> str:
    text = redact(str(exc)) or type(exc).__name__
    return text if len(text) <= MAX_PROBLEM_CHARS else text[: MAX_PROBLEM_CHARS - 1] + "…"


def observe_slice(
    github: _Labels,
    runner: Runner,
    repo: str,
    issue_url: str,
    base: str,
    commit: str,
    *,
    strict: bool,
) -> SliceFacts:
    """Read the facts of the change from ``base`` to ``commit`` of ``issue_url``'s run.

    One label read and one local ``git diff-tree``. With ``strict`` (a
    producer gate) a transient GitHub failure is raised, as for every other
    read of that step, and ``resume`` reads again; without it (a prompt's
    brief) it is recorded like a conclusive one. Nothing else is raised: a
    read that fails is a fact of its own, which :func:`slice_stop_reason` judges.
    """
    labels_problem = kind = kind_problem = ""
    try:
        kind, kind_problem = contract_kind(github.get_issue_labels(issue_url))
    except GitHubUnavailableError as exc:
        if strict:
            raise
        labels_problem = _problem(exc)
    except GitHubError as exc:
        labels_problem = _problem(exc)
    size: ChangeSize | None = None
    diff_problem = ""
    paths: set[str] = set()
    try:
        if not base:
            raise ValueError("no base commit is recorded for it")
        files = parse_diff(read_diff(runner, repo, base, commit))
        size = measure(files)
        paths = {path for changed in files for path in changed.paths}
    except (VerificationError, ExecutionError, ValueError) as exc:
        diff_problem = _problem(exc)
    return SliceFacts(
        base=base,
        commit=commit,
        labels_problem=labels_problem,
        kind=kind,
        kind_problem=kind_problem,
        size=size,
        diff_problem=diff_problem,
        changed_paths=len(paths),
        violations=check(kind, paths) if kind and size is not None else (),
    )


class SliceStop(str):
    """A stop reason's text, and which of the two stops it is.

    The engine names the stop's code (ADR 0011): ``github-read-failed``
    when ``labels_unread``, else ``path-contract``. This module decides no
    code and reads no classification.
    """

    labels_unread: bool

    def __new__(cls, text: str, labels_unread: bool = False) -> SliceStop:
        made = super().__new__(cls, text)
        made.labels_unread = labels_unread
        return made


def slice_stop_reason(
    facts: SliceFacts, issue_url: str, *, unblock: bool = True
) -> SliceStop | None:
    """Why ``facts`` stop the candidate before its validation, or ``None`` (ADR 0016 D4).

    A path outside the issue's contract, two contract labels, or a contract
    whose changed paths could not be read is the path-contract stop. Labels
    that could not be read conclusively are a failed GitHub read: whether a
    contract applies is then unknown, and what cannot be assessed counts as
    the highest risk. A diff that could not be read under no contract stops
    nothing: the measure is a shadow. ``unblock`` is whether the stop is one
    'unblock' leaves (ANALYZE_EXECUTE, FIX) or a replan's rejection, which
    is final.
    """
    nothing = "Nothing was validated, pushed or published"
    candidate = facts.commit[:12]
    if facts.labels_problem:
        return SliceStop(
            f"the labels of {issue_url} could not be read, so the controller cannot tell "
            f"whether a path contract applies to the candidate {candidate}: "
            f"{facts.labels_problem}. This is not a transient GitHub failure. {nothing}"
            + (". Fix the cause, then 'unblock'" if unblock else ""),
            labels_unread=True,
        )
    if facts.kind_problem:
        problem = f"{facts.kind_problem}. Leave one of them on the issue"
    elif not facts.kind:
        return None
    elif facts.size is None:
        problem = (
            f"the issue carries `{LABEL_PREFIX}{facts.kind}`, but the paths the candidate "
            f"{candidate} changes against {facts.base[:12] or '(no base)'} could not be read "
            f"({facts.diff_problem}), so its path contract cannot be checked. Fix the cause"
        )
    elif facts.violations:
        problem = (
            f"the candidate {candidate} is outside its issue's path contract: "
            f"{describe_violations(facts.kind, facts.violations)}. If the issue's kind is "
            "wrong, change its label; otherwise the change has to stay inside the contract"
        )
    else:
        return None
    after = (
        ". Then 'unblock': the labels and the candidate are read again at the next producer gate"
        if unblock
        else ""
    )
    return SliceStop(f"{problem}. {nothing}, and no review started{after}")


def slice_log_record(
    facts: SliceFacts, state: AutoForgeState, phase: str, at: str
) -> ExecutionRecord:
    """The run log line of ``facts`` for ``phase``'s producer gate: no launch, no agent."""
    return ExecutionRecord(
        run_id=state.run_id,
        seq=0,
        phase=f"{phase}{LOG_PHASE_SUFFIX}",
        issue_url=state.current_issue_url,
        pr_url=state.current_pr_url,
        review_round=state.review_round,
        profile=LOG_PROFILE,
        prompt_version=state.prompt_version,
        started_at=at,
        finished_at=at,
        metadata=facts.to_metadata(),
    )


def reviewed_records(
    binding: Mapping[str, object], records: Sequence[RecordView], commit: str
) -> list[RecordView]:
    """The records a review round's ``review_evidence`` binding names for ``commit``.

    None when the state holds no binding or one for another commit: records
    of another candidate are never shown as this one's.
    """
    candidate = binding.get("candidate")
    if not isinstance(candidate, dict) or candidate.get("commit") != commit:
        return []
    return bound_records(binding, records)


@dataclass(frozen=True)
class SliceReads:
    """What the engine hands over to read a slice with: GitHub, git, the checkout, the state."""

    github: _Labels
    runner: Runner
    repo: str
    state: AutoForgeState


def gate_slice(
    reads: SliceReads, logger: RunLogger, phase: Phase, commit: str, base: str
) -> SliceStop | None:
    """A producer gate's first check (ADR 0016 D4): the stop, or ``None`` to go on.

    Reads the facts of the change from the slice's base (the reviewed merge
    base for a FIX, whose ``base`` is the reviewed HEAD) and writes their run
    log line whatever they say. A REPLAN_REEXECUTE reason offers no
    'unblock': the caller rejects the replacement with it.
    """
    state = reads.state
    if phase is Phase.FIX:
        base = state.reviewed_merge_base_sha
    issue = state.current_issue_url
    facts = observe_slice(reads.github, reads.runner, reads.repo, issue, base, commit, strict=True)
    logger.log_execution(slice_log_record(facts, state, phase.value, utcnow_iso()))
    return slice_stop_reason(facts, issue, unblock=phase is not Phase.REPLAN_REEXECUTE)


# -- the change brief of a REVIEW or FIX prompt ------------------------------------------


def _contract_line(facts: SliceFacts) -> str:
    if facts.labels_problem:
        return (
            f"the issue's labels could not be read ({escape_inline(facts.labels_problem)}): "
            "whether a path contract applies is unknown"
        )
    if facts.kind_problem:
        return escape_inline(facts.kind_problem)
    if not facts.kind:
        return (
            f"the issue carries none of the path-contract labels (`{LABEL_PREFIX}…`): no "
            "path contract applies"
        )
    label = f"the issue carries `{LABEL_PREFIX}{facts.kind}`"
    if facts.size is None:
        return f"{label}, but the changed paths could not be read: the contract is unchecked"
    if facts.violations:
        return f"{label}; {escape_inline(describe_violations(facts.kind, facts.violations))}"
    return f"{label}; all {facts.changed_paths} changed path(s) are inside that contract"


def render_brief(facts: SliceFacts, records: Sequence[RecordView]) -> str:
    """``{{CHANGE_BRIEF}}``: what the controller observed, and what is only claimed.

    ``facts`` were read for this prompt (:func:`observe_slice`); ``records`` are
    the validation records the round's binding names. Deterministic: the
    same facts and records give the same text.
    """
    span = f"`{facts.base or '(none)'}` to `{facts.commit}`"
    if facts.size is not None:
        size = (
            f"the diff of {span}: {facts.size.describe()}. Shadow changed-lines measure: "
            f"{facts.size.budget_lines} (authored lines added plus deleted); no budget is "
            "enforced"
        )
    else:
        size = (
            f"the diff of {span} could not be read ({escape_inline(facts.diff_problem)}): "
            "its size is unknown, not zero"
        )
    if records:
        ran = ", ".join(f"`[{v.index}]` {v.outcome.value} (record #{v.seq})" for v in records)
        validation = f"validation of `{facts.commit}`: {ran}"
    else:
        validation = (
            f"validation of `{facts.commit}`: the controller holds no validation record for it"
        )
    lines = [
        "## Change brief (rendered by the controller)",
        "",
        f"Each line names its source. {OBSERVED} is what the controller itself read or ran "
        f"on the commits named. {CLAIM} is text an agent or a person wrote: the controller "
        "recorded it and did not verify it. Do not treat a claim as evidence.",
        "",
        f"- {OBSERVED}: {size}.",
        f"- {OBSERVED}: {_contract_line(facts)}.",
        f"- {OBSERVED}: {validation}.",
        f"- {CLAIM}: the pull request's title and description, including any section headed "
        f'"{CONTROLLER_SECTION_HEADING}". The controller renders that section when it writes '
        "a description, but a description on GitHub is not signed and whoever can edit it can "
        "change it. Use the lines above, not that text.",
        f"- {CLAIM}: the earlier findings and FIX resolutions this prompt lists. A finding is "
        "a reviewer's claim and a resolution a fixer's: the controller validated their form "
        "and recorded them, and judged neither.",
    ]
    return "\n".join(lines)


def change_brief(reads: SliceReads, *, launching: bool) -> str:
    """``{{CHANGE_BRIEF}}`` for the state's phase: read for a REVIEW or FIX launch.

    Of the head and merge base the round is bound to (REVIEW binds the PR's
    current ones before it launches; FIX works on the reviewed ones). A
    placeholder for any other phase and outside a launch (a plan, a dry
    run), so rendering a prompt to show it reads nothing.
    """
    state = reads.state
    if not launching or state.phase not in (Phase.REVIEW, Phase.FIX):
        return CHANGE_BRIEF_PENDING
    review = state.phase is Phase.REVIEW
    head = (state.current_head_sha if review else state.reviewed_head_sha).lower()
    base = state.current_merge_base_sha if review else state.reviewed_merge_base_sha
    facts = observe_slice(
        reads.github, reads.runner, reads.repo, state.current_issue_url, base, head, strict=False
    )
    records = reviewed_records(state.review_evidence, state.validation_evidence(), head)
    return render_brief(facts, records)


# -- the verification section of a PR description ----------------------------------------

_FAIL_WORDS = (
    r"(?:fail(?:s|ed|ing|ure|ures)?|errors?|errored|broken?|time(?:d|s)?[ -]?out|timeout"
    r"|unsuccessful(?:ly)?|red)"
)
_PASS_WORDS = r"(?:pass(?:es|ed|ing)?|succeed(?:s|ed)?|success(?:ful(?:ly)?)?|ok|green)"
# A negation and at most one word before what it negates: "0 failed", "no
# test failures", "did not pass", "isn't green".
_NEGATION = r"(?:\b(?:no|not|never|without|zero|none|0)|n't)\s+(?:\w+\s+)?"
_FAIL_RE = re.compile(rf"\b{_FAIL_WORDS}\b", re.IGNORECASE)
_PASS_RE = re.compile(rf"\b{_PASS_WORDS}\b", re.IGNORECASE)
_NO_FAIL_RE = re.compile(rf"{_NEGATION}{_FAIL_WORDS}\b", re.IGNORECASE)
_NO_PASS_RE = re.compile(rf"{_NEGATION}{_PASS_WORDS}\b", re.IGNORECASE)

AGREES = "agree with a record"
DISAGREES = "disagree with a record"
UNSTATED = "name a command the controller ran, with no outcome it can compare"
UNMATCHED = "name no command the controller ran"
VERDICTS = (AGREES, DISAGREES, UNSTATED, UNMATCHED)


def compare_claim(claim: str, records: Sequence[RecordView]) -> str:
    """How one ``tests`` entry of an agent stands against the controller's records.

    The entry names a record when the record's command line is part of it,
    spacing aside. Its outcome is what its words state: a failure word or a
    negated pass word, a pass word, or neither or both, which is no outcome
    that can be compared. A negated failure word ("0 failed", "no errors")
    states no failure and, alone, no pass.
    The answer is one of :data:`VERDICTS`; the entry stays a claim whatever
    the answer, and an agreement verifies only that the words match.
    """
    text = " ".join(claim.split())
    commands = {v.seq: " ".join(" ".join(v.argv).split()) for v in records}
    named = [v for v in records if commands[v.seq] and commands[v.seq] in text]
    if not named:
        return UNMATCHED
    # The outcome is read from the words around the commands, not from a
    # command's own text (``--maxfail``, a test named ``test_ok``).
    for view in named:
        text = text.replace(commands[view.seq], " ")
    # A negated failure ("0 failed", "no errors") states none, and is no
    # pass either: only a pass word makes the entry a claim of passing. A
    # negated pass ("did not pass", "not ok") states a failure.
    text = _NO_FAIL_RE.sub(" ", text)
    text, not_passing = _NO_PASS_RE.subn(" ", text)
    fails = not_passing > 0 or _FAIL_RE.search(text) is not None
    passes = _PASS_RE.search(text) is not None
    if fails == passes:
        return UNSTATED
    return AGREES if all((v.outcome is Outcome.PASS) == passes for v in named) else DISAGREES


def _record_line(view: RecordView) -> str:
    argv = escape_inline(" ".join(view.argv))
    if len(argv) > MAX_SECTION_ARGV_CHARS:
        argv = argv[: MAX_SECTION_ARGV_CHARS - 1] + "…"
    shown = markdown_code_span(argv)
    if published_text_problem("command", shown) is not None:
        shown = "(command not shown: its text may not be published)"
    detail = f"exit {view.exit_code}" if view.exit_code is not None else "no exit status"
    return (
        f"- `[{view.index}]` {shown}: **{view.outcome.value}** ({detail}), "
        f"validation record #{view.seq}"
    )


def _claims_text(
    claims: Sequence[str], records: Sequence[RecordView], field: str, numbered: bool
) -> str:
    if not claims:
        return f"The agent reported no `{field}` entry."
    verdicts = [compare_claim(claim, records) for claim in claims]
    parts = []
    for verdict in VERDICTS:
        entries = [str(i) for i, found in enumerate(verdicts, 1) if found == verdict]
        if entries:
            which = ", ".join(entries) if numbered else f"{len(entries)} of {len(claims)}"
            parts.append(f"Entries that {verdict}: {which}.")
    return (
        f"The agent's `{field}` field is a claim. Its {len(claims)} entries, compared with the "
        "records above by the command each names and the outcome its words state, by entry "
        "number. " + " ".join(parts)
    )


def verification_section(
    commit: str,
    records: Sequence[RecordView],
    *,
    context: str,
    claims: Sequence[str] | None,
    field: str = "tests",
) -> str:
    """The controller's section of a PR description, about ``commit`` alone.

    ``records`` are the validation records the controller holds for
    ``commit`` (a producer gate's, or a review round's binding); ``context``
    says in a few words which commit that is. ``claims`` are the entries of
    the agent's result field ``field``, compared record by record
    (:func:`compare_claim`), or ``None`` where no result's entries are about
    this commit.

    The section opens with :data:`~autoforge.effects.VERIFICATION_HEADING`
    and closes with :data:`~autoforge.effects.VERIFICATION_END`, and is at
    most :data:`~autoforge.effects.MAX_VERIFICATION_CHARS` long: when the
    full form, one line per record and each entry by number, would be
    longer, the short form gives counts instead. It is never left out.
    """
    opening = (
        "The controller rendered this section from its own validation records; no agent "
        f"wrote it. It describes commit `{commit}` ({context}) and no later commit."
    )

    def render(full: bool) -> str:
        if not records:
            ran = (
                "The controller holds no validation record for this commit: no validation "
                "command is configured (`validation.commands`), or none has run on it."
            )
        elif full:
            ran = "\n".join(_record_line(view) for view in records)
        else:
            passed = sum(view.outcome is Outcome.PASS for view in records)
            ran = (
                f"The controller ran {len(records)} validation command(s) on this commit: "
                f"{passed} PASS, {len(records) - passed} not PASS (validation records "
                f"#{records[0].seq} to #{records[-1].seq})."
            )
        parts = [VERIFICATION_HEADING, opening, ran]
        if claims is not None:
            parts.append(_claims_text(claims, records, field, numbered=full))
        return "\n\n".join([*parts, VERIFICATION_END])

    section = render(full=True)
    return section if len(section) <= MAX_VERIFICATION_CHARS else render(full=False)


def candidate_text(
    phase: Phase,
    result: AnalyzeExecuteResult | ReplanReexecuteResult,
    records: Sequence[RecordView],
    text: str,
) -> str:
    """``text`` behind the section about the candidate ``phase``'s gate just passed (K2, K3, K7).

    ``result`` is the accepted result that reported the candidate: its
    ``head_sha`` is the commit described and its ``tests`` entries
    (``verification.tests_run`` for a replan) are the claims compared.
    ``records`` are the gate's own; one of another commit is left out, so
    that no record is ever shown as this candidate's by where it was kept.
    """
    records = [view for view in records if view.candidate.commit == result.head_sha.lower()]
    if isinstance(result, AnalyzeExecuteResult):
        claims, field = result.tests, "tests"
    else:
        claims, field = result.tests_run, "verification.tests_run"
    section = verification_section(
        result.head_sha,
        records,
        context=f"the candidate {phase.value} produced",
        claims=claims,
        field=field,
    )
    return verified_text(section, text)


def reviewed_text(state: AutoForgeState, text: str) -> str:
    """``text`` behind the section about the reviewed HEAD: a FIX's replacement description (K12).

    Rendered from the state alone, the round's ``review_evidence`` binding,
    so the record planned when the result is checked and the one planned
    when it is applied hold the same bytes and the same action id, which an
    operator's approval or decline names. The fixer's ``tests`` are about a
    later commit and are not compared here. Nothing of the description being
    replaced is kept: its section is rendered again, never copied.
    """
    head = state.reviewed_head_sha.lower()
    section = verification_section(
        head,
        reviewed_records(state.review_evidence, state.validation_evidence(), head),
        context=f"the head review round {state.review_round} reviewed",
        claims=None,
    )
    return verified_text(section, text)
