"""The deterministic recovery action package (#374): what a stop proves, waits on and allows.

``status`` prints a stop's typed classification (ADR 0011) and the persisted
``block_reason``, which is text for a human. This module projects, from the
same strictly loaded state, what an operator needs to act on a stop without
interpreting that text: what the controller has proven, which action of the
saved plan is pending on which exact target, what is forbidden, what data
and worktree must not be touched, and the exact next commands. With
``status --live`` it adds ``unblock``'s own dry-run decision, which the CLI
reads from GitHub (ADR 0012 D3: inspection, which writes nothing).

Every claim carries its freshness: ``snapshot`` (the state file as last
saved, ``observed_at`` its ``updated_at``), ``live`` (read from GitHub by
this command, ``observed_at`` when), ``configuration`` (the configuration
this command loaded; no ``observed_at``) or ``unknown`` (none either). Only a
live read carries this command's clock, so two ``status`` runs over one state
and one configuration print the same package.

The diagnosis is the stop's reason code, which the controller sink that
entered ``BLOCKED`` or ``FAILED`` saved with it (``stop_code``, ADR 0011 D5 as
amended by #374), and what that code means and asks of the operator
(:data:`DIAGNOSES`). A stop no code was saved with has none derived from the
reason's text: its diagnosis is ``unknown``.

Advice, never authorization. Every command named here re-checks what it acts
on and may refuse: ``unblock`` decides again from its own reads, so a live
preview's "would re-enter" is neither a transition nor a permission, and
nothing that decides a phase, a write or a permission imports this module
(``tests/test_recovery_package.py``). Every action id, target and payload
reference comes from a persisted, validated effect record, and a command is
named only where the record's stage and authorization make it one that
``status`` or ``unblock`` accepts.

Every text the package carries from the state or a live read (a decision's
detail, a conflict's reason, an error) is redacted before it is bounded, so a
credential a cut would split is never left partly visible
(``docs/agent-guides/secrets-and-logging.md``); the CLI redacts the whole
output again.

Pure: no I/O, no clock, no GitHub, no state write. The state it is given
is read, never changed.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum

from .claims import ACCEPTANCE, OPERATOR_COMMENT, render_follow_up_marker, scan
from .effects import (
    AUTHORIZATION_POLICY,
    FOLLOW_UP_SOURCE_ENTRY,
    MAX_EFFECT_ATTEMPTS,
    AnalyzeContext,
    EffectKind,
    EffectRecord,
    FixContext,
    PhaseEffects,
    Stage,
    sha256_text,
    unverified_before,
)
from .evidence import canonical_json
from .loop_guard import step_budget_reason
from .pr_description import pr_update_set_text, pr_update_words
from .redaction import redact
from .sandbox_pin import SandboxPin, removed_pin
from .state import MAX_DECLINES_PER_ROUND, AutoForgeState
from .stop_classification import (
    REASON_FAMILY,
    StopClassification,
    StopOutcome,
    StopReasonCode,
)
from .transitions import Phase
from .validation import same_issue_url

SCHEMA = "autoforge.recovery/1"

#: The longest text one field of the package carries (a live decision's
#: detail, a conflict's reason); a longer one is clipped, and says so.
MAX_TEXT_CHARS = 2000
#: The most pending actions listed; the rest are counted in ``unknown``.
MAX_PENDING = 32

#: What a live preview is, said wherever one is shown.
PREVIEW_NOTE = (
    "a preview of what a plain 'unblock' would decide from GitHub as read now; not a "
    "transition and not an authorization: 'unblock' reads GitHub again and decides then"
)

# The troubleshooting guide (#260) is the symptom-indexed source of truth;
# the package points into it and restates none of it.
GUIDE_BLOCKED = "docs/troubleshooting.md#blocked-the-controller-will-not-decide-alone"
GUIDE_WAITS = "docs/troubleshooting.md#the-run-waits-for-you-acceptance-and-operator-actions"
GUIDE_REPLAN = "docs/troubleshooting.md#a-replan"
GUIDE_STOPPED = "docs/troubleshooting.md#blocked-failed-or-state-unchanged"
GUIDE_RESUME = "docs/troubleshooting.md#resume-unblock-or-a-new-run"
GUIDE_SANDBOX = "docs/troubleshooting.md#the-outer-sandbox"
GUIDE_STATE = "docs/troubleshooting.md#find-the-run-and-read-its-state"
GUIDE_READY = "docs/usage.md#ready_for_merge-a-human-merges-unless-the-gate-is-open"
GUIDE_PR_BODY = "docs/usage.md#when-a-fix-replaces-the-pr-description"
GUIDE_SCHEDULER = "docs/usage.md#recovery-and-exit-codes"
GUIDE_PAUSE = "docs/usage.md#an-agent-asked-for-permission-or-input"

_WHY = '"..."'


class Freshness(Enum):
    """How current a claim is, and where it was read."""

    #: The state file as last saved (``observed_at`` is its ``updated_at``).
    SNAPSHOT = "snapshot"
    #: Read from GitHub by this command (``status --live``).
    LIVE = "live"
    #: The configuration this command loaded (no ``observed_at``: this command's).
    CONFIGURATION = "configuration"
    #: Not known: nothing typed says, or nothing was read.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Claim:
    """One statement of the package, with its freshness and when it was observed."""

    key: str
    text: str
    freshness: Freshness
    observed_at: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "text": self.text,
            "freshness": self.freshness.value,
            "observed_at": self.observed_at,
        }

    def line(self) -> str:
        return _one_line(f"[{self.freshness.value}] {self.text}")


@dataclass(frozen=True)
class PendingAction:
    """A record of the saved plan that is not observed: what it waits for, on what.

    ``state`` is the state ``status`` already gives the record's kind
    (``awaiting_approval``, ``pending``, ``conflict``, ...), or the record's
    stage for a kind without one; ``required`` is what has to be true before
    the plan goes on (:data:`ENDED_REQUIRED` when it never does), and
    ``observed`` what the controller last recorded of it (``status``'s label,
    or a conflict's reason). The payload is referenced, never quoted.
    """

    position: int
    kind: str
    action_id: str
    performer: str
    target: str
    stage: str
    attempts: int
    state: str
    authorization: str
    finding_id: str
    required: str
    observed: str
    payload_chars: int | None
    payload_sha256: str
    payload_command: str
    observed_at: str | None

    def as_dict(self) -> dict[str, object]:
        return {
            "position": self.position,
            "kind": self.kind,
            "action_id": self.action_id,
            "performer": self.performer,
            "target": self.target,
            "stage": self.stage,
            "attempts": self.attempts,
            "max_attempts": MAX_EFFECT_ATTEMPTS,
            "state": self.state,
            "authorization": self.authorization,
            "finding_id": self.finding_id,
            "required": self.required,
            "observed": self.observed,
            "payload_chars": self.payload_chars,
            "payload_sha256": self.payload_sha256,
            "payload_command": self.payload_command,
            "freshness": Freshness.SNAPSHOT.value,
            "observed_at": self.observed_at,
        }

    def line(self) -> str:
        name = self.action_id or f"effect {self.position}"
        text = f"[snapshot] {name} {self.kind} on {self.target}: {self.observed or self.state}"
        if self.payload_command:
            text += f"; payload {self.payload_chars} chars, sha256 {self.payload_sha256}"
        return _one_line(text)


@dataclass(frozen=True)
class Step:
    """One next step: an exact command, or a step no command performs (``command`` "").

    ``alternative`` marks a choice in place of the steps before it, rather
    than the next one in sequence.
    """

    command: str
    text: str
    alternative: bool = False

    def as_dict(self) -> dict[str, object]:
        return {"command": self.command, "text": self.text, "alternative": self.alternative}


@dataclass(frozen=True)
class Commands:
    """How the CLI spells the commands of this run, so the package invents none.

    ``cli`` renders a command of this run with the global flags this
    process was given; ``scheduler`` an ``epic`` command (``--config`` only);
    ``resume`` is what continues the run (``epic resume`` for a scheduler
    namespace's), ``""`` when which view applies is not known; ``worktree``
    describes the issue's agent worktree without reading git.
    """

    cli: Callable[..., str]
    scheduler: Callable[..., str]
    resume: str
    worktree: str


@dataclass(frozen=True)
class Policy:
    """The bounds and gates of the configuration this command loaded."""

    max_total_steps: int
    max_review_rounds: int
    allow_merge: bool
    # Whether ``unblock --approve-action`` records an approval of a PR description
    # update under it: ``safety.pr_body_updates`` is not ``off``, which ``unblock``
    # refuses every such approval under (PR #470 R2-F2).
    pr_body_approvals: bool
    # The same of an acceptance action: ``safety.acceptance_actions`` is not
    # ``off`` (PR #470 R3-F1).
    acceptance_approvals: bool


@dataclass(frozen=True)
class LiveInspection:
    """What ``status --live`` read: a plain ``unblock``'s dry-run decision, or why none.

    ``target_phase`` is the phase it would re-enter, ``""`` when it would
    stay BLOCKED; ``problem`` says why nothing was decided (a run that is not
    BLOCKED, a configuration ``unblock`` refuses, a read that failed), and
    then the decision fields are empty. ``configuration`` is the recorded-
    configuration check's notice, which ``unblock`` prints too.
    """

    observed_at: str | None
    applies: bool
    target_phase: str = ""
    detail: str = ""
    pr_url: str = ""
    pr_state: str = ""
    pr_head_sha: str = ""
    pr_base_ref: str = ""
    configuration: str = ""
    problem: str = ""

    @property
    def decided(self) -> bool:
        return self.applies and not self.problem


@dataclass(frozen=True)
class RecoveryPackage:
    """The package of one stop; see the module docstring.

    ``snapshot_sha256`` is :func:`snapshot_digest` of the state it was built
    from, so that a consumer given both can tell a package of another state
    (#662). It is not a claim, and ``as_dict`` leaves it out.
    """

    outcome: StopOutcome
    code: StopReasonCode
    view: str
    snapshot_at: str | None
    diagnosis: dict[str, object]
    proven: tuple[Claim, ...]
    unknown: tuple[Claim, ...]
    pending: tuple[PendingAction, ...]
    forbidden: tuple[Claim, ...]
    preserve: tuple[Claim, ...]
    next: tuple[Step, ...]
    guide: str
    snapshot_sha256: str
    live: dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        """``recovery`` of ``status --json``: stable keys, derived, never merged into state."""
        return {
            "schema": SCHEMA,
            "outcome": self.outcome.value,
            "code": self.code.value,
            "view": self.view,
            "snapshot_at": self.snapshot_at,
            "diagnosis": dict(self.diagnosis),
            "proven": [c.as_dict() for c in self.proven],
            "unknown": [c.as_dict() for c in self.unknown],
            "pending": [p.as_dict() for p in self.pending],
            "forbidden": [c.as_dict() for c in self.forbidden],
            "preserve": [c.as_dict() for c in self.preserve],
            "next": [s.as_dict() for s in self.next],
            "live": dict(self.live),
            "guide": self.guide,
        }

    def lines(self) -> list[str]:
        """The human ``Recovery`` block of ``status`` (unredacted; the caller redacts)."""
        out = [
            "",
            f"Recovery ({self.outcome.value}; claims from the state saved at "
            f"{self.snapshot_at or 'an unknown time'} unless marked otherwise; advice, "
            "never an authorization):",
        ]
        if self.diagnosis:
            d = self.diagnosis
            out.append(
                "  "
                + _one_line(
                    f"diagnosis: [{d['freshness']}] {d['code']} ({d['family']}): {d['meaning']}"
                )
            )
        sections: list[tuple[str, list[str]]] = [
            ("proven", [c.line() for c in self.proven]),
            ("unknown", [c.line() for c in self.unknown]),
            ("pending", [p.line() for p in self.pending]),
            ("forbidden", [c.line() for c in self.forbidden]),
            ("do not touch", [c.line() for c in self.preserve]),
        ]
        for title, items in sections:
            if items:
                out.append(f"  {title}:")
                out += [f"    - {item}" for item in items]
        if self.next:
            out.append("  next:")
            number = 0
            for step in self.next:
                if step.alternative:
                    head = "      or:"
                else:
                    number += 1
                    head = f"    {number}."
                text = _one_line(step.text)
                body = f"{_command_line(step.command)}  ({text})" if step.command else text
                out.append(f"{head} {body}")
        out += _live_lines(self.live)
        if self.guide:
            out.append(f"  guide: {self.guide}")
        return out


def _live_lines(live: dict[str, object]) -> list[str]:
    if not live.get("requested"):
        if live.get("applies"):
            return ["  live: not read; 'status --live' reads unblock's decision from GitHub"]
        return []
    if not live.get("applies") or live.get("problem"):
        return ["  " + _one_line(f"live: [unknown] {live.get('problem')}")]
    head = f"  live (read from GitHub at {live['observed_at']}; {PREVIEW_NOTE}):"
    lines = [head]
    if live["target_phase"]:
        decision = f"would re-enter {live['target_phase']}"
    else:
        decision = "would stay BLOCKED"
    lines.append("    " + _one_line(f"decision: [live] {decision}: {live['detail']}"))
    pr = live.get("pr")
    if isinstance(pr, dict):
        lines.append(
            f"    PR: [live] {pr['url']} {pr['state'] or '-'} at HEAD {pr['head_sha'] or '-'}"
        )
    drift = live.get("drift")
    for moved in drift if isinstance(drift, list) else []:
        lines.append(
            f"    drift: [live] {moved['key']} is {moved['live'] or '-'}; the snapshot "
            f"says {moved['snapshot'] or '-'}"
        )
    if live.get("configuration"):
        lines.append("    " + _one_line(f"configuration: {live['configuration']}"))
    return lines


def _clip(text: str) -> str:
    """``text`` redacted, then within :data:`MAX_TEXT_CHARS` (``--json`` keeps it whole).

    Redacted first: a credential whose shape needs its full length, cut in
    two by the bound, would no longer match the redactor and be left mostly
    visible (PR #470 R1-F4). The output is redacted again where it is printed.
    """
    text = redact(str(text))
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return text[: MAX_TEXT_CHARS - 1] + "…"


def _one_line(text: str) -> str:
    """``text`` on one line, for the human block: each character that is not printable
    (a line break, a tab, any other control or separator but the space) becomes a space.

    Spaces are kept as they are, never collapsed: a text names paths and commands
    whose runs of spaces are part of them (PR #470 R5-F2). A step's own command is
    rendered by :func:`_command_line`, which keeps every character.
    """
    return "".join(c if c.isprintable() else " " for c in str(text))


def _command_line(command: str) -> str:
    """``command`` for the human block, on one line, the arguments' bytes unchanged.

    A command whose every character is printable is shown exactly as built:
    spaces inside a quoted path are part of the argument (PR #470 R5-F2). Each
    character that is not (a path holding a line break, a tab or an escape) is
    written as a dollar-single-quoted part, ``$'\\ooo'`` per UTF-8 byte (a path
    Python read as surrogate escapes keeps its original bytes), closing and
    reopening the quote around it. The shell joins the parts into the same
    argument, so the line stays one line and puts nothing raw on the terminal.
    That quoting is POSIX.1-2024's, which bash, zsh and ksh read (dash does not);
    ``--json`` holds the command as built.
    """
    if command.isprintable():
        return command
    out: list[str] = []
    quote = ""
    for char in command:
        if char.isprintable():
            if char == quote:
                quote = ""
            elif not quote and char in "'\"":
                quote = char
            out.append(char)
            continue
        try:
            data = char.encode("utf-8", "surrogateescape")
        except UnicodeEncodeError:
            data = char.encode("utf-8", "surrogatepass")
        octal = "".join(f"\\{byte:03o}" for byte in data)
        out.append(f"{quote}$'{octal}'{quote}")
    return "".join(out)


def _granted(record: EffectRecord) -> str:
    """What already authorizes a K9 or K12 record :attr:`EffectRecord.authorized` holds."""
    if record.precondition.get("authorization") == AUTHORIZATION_POLICY:
        return "no approval: the policy recorded with the plan authorized it"
    return "no further approval: one of exactly this action id is recorded"


def _target_of(record: EffectRecord) -> str:
    """The object a record writes to, as :meth:`EffectRecord.describe` names it."""
    for key in ("epic_url", "pr_url", "issue_url", "ref", "repository"):
        value = record.target.get(key)
        if value:
            return str(value)
    return "-"


# -- the labels status gives each kind of action (#211, #243, #423) ----------------------


def acceptance_label(record: EffectRecord) -> tuple[str, str]:
    """``(state, label)`` of a persisted K9 record, as ``status`` names it (#211)."""
    if record.stage is Stage.OBSERVED:
        return "verified", f"verified: {(record.observed or {}).get('url', '-')}"
    if record.stage is Stage.CONFLICT:
        return "verification_failed", f"verification failed: {record.reason}"
    if record.stage is Stage.ATTEMPTED:
        return (
            "published_unverified",
            f"published, not yet verified ({record.attempts}/{MAX_EFFECT_ATTEMPTS})",
        )
    if not record.authorized:
        return "awaiting_approval", "awaiting approval"
    if record.precondition["authorization"] == AUTHORIZATION_POLICY:
        return "authorized_by_policy", "authorized by policy, not yet published"
    return "approved", "approved, not yet published"


def k12_base_text(record: EffectRecord) -> str:
    """Where a K12 record expects the PR before its write, as a step restores it (PR #653 R1-F2).

    The title's base is named only for a record that replaces the title; a
    title-only record still needs the description at its base.
    """
    text = f"the PR description back to sha256 {record.precondition.get('base_sha256', '-')}"
    if "title" in record.payload:
        text += f" and its title to sha256 {record.precondition['base_title_sha256']}"
    return text


def pr_body_label(record: EffectRecord) -> tuple[str, str]:
    """``(state, label)`` of a persisted K12 record, as ``status`` names it (#423)."""
    if record.stage is Stage.OBSERVED:
        digest = (record.observed or {}).get("body_sha256", "-")
        return "verified", f"verified: sha256 {digest}; read again before FIX completes"
    if record.stage is Stage.CONFLICT:
        return "conflict", f"conflict: {record.reason}"
    if record.stage is Stage.ATTEMPTED:
        return (
            "written_unverified",
            f"written, not yet verified ({record.attempts}/{MAX_EFFECT_ATTEMPTS})",
        )
    if not record.authorized:
        return "awaiting_approval", "awaiting approval"
    if record.precondition["authorization"] == AUTHORIZATION_POLICY:
        return "authorized_by_policy", "authorized by policy, not yet written"
    return "approved", "approved, not yet written"


def operator_label(record: EffectRecord) -> tuple[str, str]:
    """``(state, label)`` of a persisted K10 record, as ``status`` names it (#243).

    "pending" means not yet verified, never "not posted": ``status`` reads
    nothing from GitHub for it. ``verification_failed`` is a conflict, or
    what FIX's last verification of a pending action found wrong (a changed
    or deleted bound comment, a target that cannot be read or no longer
    qualifies), kept on the record as its reason (PR #254 R3-F3).
    """
    if record.stage is Stage.OBSERVED:
        observed = record.observed or {}
        how = (
            "exact"
            if observed.get("evidence") == "exact"
            else "operator-bound; adequacy not verified by the controller"
        )
        return "verified", f"verified ({how}): {observed.get('url', '-')}"
    if record.stage is Stage.CONFLICT:
        return "verification_failed", f"verification failed: {record.reason}"
    if record.reason:
        return (
            "verification_failed",
            f"verification failed at FIX's last check: {record.reason}",
        )
    if record.binding is not None:
        return (
            "evidence_bound",
            f"evidence bound, not yet verified: {record.binding['comment_url']}",
        )
    return "pending", "pending (not yet verified)"


# -- what a saved code means and asks of the operator (#374) ----------------------------------


@dataclass(frozen=True)
class Diagnosis:
    """What a stop's reason code says happened, and what the operator does about it.

    Each restates the refusal or recovery text its sinks already write
    (``engine.py``), never a new rule; ``remedy`` ends where the package's
    own steps (the live preview, ``unblock``, ``resume``) take over.
    """

    meaning: str
    remedy: str


_UNBLOCK_AFTER = "then 'unblock' (it re-reads GitHub and may refuse)"

#: A diagnosis for every code a ``BLOCKED`` or ``FAILED`` sink of the engine
#: names (``tests/test_recovery_package.py`` holds the engine to it). A code
#: with none here gets :func:`diagnosis_of`'s family text.
DIAGNOSES: dict[StopReasonCode, Diagnosis] = {
    StopReasonCode.STEP_BUDGET: Diagnosis(
        "the run used every step workflow.max_total_steps allows; 'resume' does not reset the "
        "count",
        f"raise workflow.max_total_steps in the configuration, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.REVIEW_ROUND_CAP: Diagnosis(
        "the review and fix loop reached workflow.max_review_rounds with findings still open, "
        "so no further round starts",
        "inspect the open findings and the PR; to let the loop go on, raise "
        "workflow.max_review_rounds in the configuration first ('unblock' refuses while the "
        f"cap holds), {_UNBLOCK_AFTER}; or leave the PR to a human",
    ),
    StopReasonCode.REVIEW_STAGNATION: Diagnosis(
        "review rounds stopped making progress: the same findings, or as many, came back "
        "round after round (workflow.stagnation_identical_rounds and "
        "workflow.stagnation_unchanged_count_rounds)",
        "inspect the findings the rounds repeat and the PR; resolve them by hand or relax "
        f"those bounds, {_UNBLOCK_AFTER}: it re-enters FIX with the open findings, and "
        "'unblock --rereview' asks for a fresh review round instead",
    ),
    StopReasonCode.REVIEW_FAILURE_CLASS_RECURRING: Diagnosis(
        "review rounds kept raising one failure class under new wording: the reviewers "
        "linked a blocking finding of each round to earlier ones (same_root_cause_as) that "
        "FIX resolved as fixed, one of them after it was asked to change the mechanism "
        "(workflow.stagnation_class_rounds)",
        "decide whether the design must change or the acceptance criterion the findings "
        "apply be restated, and resolve it on the PR or the issue, or relax that bound, "
        f"{_UNBLOCK_AFTER}: it re-enters FIX with the open findings, and 'unblock "
        "--rereview' asks for a fresh review round instead",
    ),
    # With a replan journal recorded; without one, :data:`REPLAN_POLICY_REFUSED`.
    StopReasonCode.REPLAN_REFUSED: Diagnosis(
        "the replacement of the PR (REPLAN_REEXECUTE) was refused, and the refusal is recorded "
        "in the replan journal",
        "inspect the replan journal and the PRs it names: 'unblock' refuses while a journal "
        "is recorded, so a new run is the way on",
    ),
    StopReasonCode.PRODUCER_VALIDATION_BOUND: Diagnosis(
        "the agent's candidate failed the configured validation commands as often as the "
        "bound allows (ADR 0006)",
        "inspect the validation records and the candidate in the agent worktree; fix the "
        f"code or the validation commands, {_UNBLOCK_AFTER}: it sets the validation override "
        "watermark, so the next gate validates again",
    ),
    StopReasonCode.VALIDATION_INTERRUPTED: Diagnosis(
        "a validation run of the candidate was interrupted (a crash or a killed process), "
        "so its outcome is unknown",
        f"{_UNBLOCK_AFTER}: it sets the validation override watermark, so the same candidate "
        "is validated again",
    ),
    StopReasonCode.VALIDATION_INCONCLUSIVE: Diagnosis(
        "the controller could not validate the candidate to a verdict before publishing it; "
        "nothing was pushed or published",
        f"fix what kept the validation from running (the reason names it), {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.PATH_CONTRACT: Diagnosis(
        "the candidate changes a path outside the path contract its issue's kind label "
        "names (`autoforge:tests-only`, `autoforge:refactor`, `autoforge:dependency-upgrade` "
        "or `autoforge:docs-only`), or that contract could not be checked; nothing was "
        "validated, pushed or published (ADR 0016 D4)",
        "if the issue's kind is wrong, change its label; otherwise the change has to stay "
        f"inside the contract, {_UNBLOCK_AFTER}: the next producer gate reads the labels and "
        "the candidate again",
    ),
    StopReasonCode.SELECTION_REJECTED: Diagnosis(
        "UPDATE_EPIC selected an unusable next issue as often as it may; the run stays on "
        "its issue and nothing was switched",
        "pick the next issue by hand (a new run for it), or fix the EPIC, then 'unblock'",
    ),
    StopReasonCode.ACCEPTANCE_ACTION: Diagnosis(
        "the saved FIX plan waits for the operator: an acceptance comment (A-...) or a PR "
        "description update (B-...) awaits approval, an authorized acceptance comment waits "
        "for the run's issue to be open in the run's repository again, or what it wrote no "
        "longer holds",
        "the action's own steps below",
    ),
    StopReasonCode.OPERATOR_ACTIONS: Diagnosis(
        "the saved FIX plan waits for operator actions (X-...): comments only the operator "
        "posts, on other issues, which the controller then verifies",
        "the actions' own steps below",
    ),
    StopReasonCode.UNJOURNALED_WRITE: Diagnosis(
        "GitHub holds an object of the kind this phase writes (a comment, an issue, a PR, a "
        "branch) that this run's journal does not record, so the controller cannot tell it "
        "for its own",
        "inspect the object the reason names: remove it if it is not this run's, or leave it "
        f"if it is, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.EFFECT_CONFLICT: Diagnosis(
        "a write of the saved plan met an object it did not expect: one carrying its "
        "identity that is not its own, or one changed after the controller verified it",
        "inspect the object the conflict names; the conflict's own steps below say what "
        "puts it right",
    ),
    # With a PR bound; with none, :data:`CLAIM_AMBIGUOUS_UNBOUND`. What may stay
    # depends on the kind of object (PR #511 R2-F2): the controller never adopts a
    # round comment it did not journal, so keeping one of two stops REVIEW again.
    StopReasonCode.CLAIM_AMBIGUOUS: Diagnosis(
        "more than one object claims the identity the controller looks for (two PRs with the "
        "issue's marker, two comments of one review round, two follow-up issues of one "
        "finding, two progress comments on the EPIC), or one claims it with a marker that "
        "cannot be read, and the controller never chooses between them",
        "go by the kind of object the reason names. Review comments of one round: the "
        "controller never adopts one it did not journal (ADR 0004 D9.6), so keeping one of "
        "them stops the run again. Check who posted each ('status' shows what GitHub and this "
        "checkout's state directories hold about them). If every one is stray or foreign, "
        "delete each, or its marker, then 'unblock': the reviewer runs again. If one is "
        "another controller's run's review, delete none and do not 'unblock': it is that "
        "run's record, its FIX may be working from it, and this run would post a competing "
        "review; stop one of the two runs. Follow-up issues of one finding, or progress "
        "comments on the EPIC: close, delete or repair the extra ones so that at most one "
        "remains, as the reason says. PRs with the issue's marker: keep the run's own, and "
        "close each other one or remove its marker, never the run's own. Then 'unblock', or "
        "a new run where the reason says to start one",
    ),
    StopReasonCode.PR_OWNER: Diagnosis(
        "the PR's implementation marker does not name this run (another run, no run, or a "
        "marker that cannot be read), and a run drives only a PR its marker names",
        "leave the PR to the run its marker names; or, if this run should drive it, take it "
        "over (the operator's decision, below)",
    ),
    # With no ANALYZE_EXECUTE plan saved; with one, :func:`_default_branch_after_plan`.
    StopReasonCode.DEFAULT_BRANCH: Diagnosis(
        "the repository's default branch is not the one this phase's entry recorded, or a "
        "write would have targeted it; the controller never writes to the default branch. "
        "No ANALYZE_EXECUTE plan is saved, so nothing was pushed or created",
        "inspect the repository's default branch; 'unblock' starts a fresh entry that reads "
        "it again",
    ),
    StopReasonCode.READ_BACK_MISMATCH: Diagnosis(
        "what GitHub holds after a write of the plan is not what the plan wrote (a PR head "
        "the plan did not put there, a body that reads back otherwise)",
        "inspect the object the reason names on GitHub; the controller writes nothing over "
        f"it, so put it right or start a new run, {_UNBLOCK_AFTER}",
    ),
    # With no FIX plan saved; with one, :func:`_fix_plan_contradicted` or
    # :func:`_fix_plan_self_deferral`.
    StopReasonCode.FIX_PLAN_REFUSED: Diagnosis(
        "no FIX plan is saved: before the fixer was launched, or before its accepted result "
        "was planned, an issue the plan would write to was not as the controller requires "
        "(the run's own issue carrying a finding's follow-up marker, a follow-up issue closed "
        "or in another repository, or one whose body cannot take the marker), or the plan "
        "would not fit the state file; nothing was created, appended or pushed",
        "inspect the issue the reason names and repair it; 'unblock' (it re-reads GitHub and "
        "may refuse) re-enters FIX, whose next step launches the fixer afresh",
    ),
    StopReasonCode.EPIC_ROADMAP: Diagnosis(
        "the EPIC's roadmap markers cannot be read as one section (repeated, unbalanced or "
        "out of order), and the controller edits only the text between them",
        "repair the EPIC's body so that it carries one roadmap section (or none), then 'unblock'",
    ),
    StopReasonCode.GITHUB_READ_FAILED: Diagnosis(
        "a GitHub read failed conclusively (authentication, permissions or malformed data), "
        "not transiently: reading again gets the same answer",
        "fix the access: 'gh auth status', the credential's scopes, and its access to the "
        f"repository and to the object the reason names; {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.GITHUB_CHECKS_REFUSED: Diagnosis(
        "GitHub refused this credential the PR's check runs (#291): a permission problem, "
        "never 'no checks' and never a pass, so the merge gate cannot judge the checks",
        "run AutoForge with a credential that may read check runs: 'gh auth login' (an OAuth "
        "login) or a classic token with the 'repo' scope, since a fine-grained token cannot "
        "be given Checks: read, and a GitHub App token needs Checks: read granted; "
        f"{_UNBLOCK_AFTER}",
    ),
    StopReasonCode.MERGE_INCONCLUSIVE: Diagnosis(
        "the merge gate's verification of the PR stayed inconclusive within its bound",
        f"inspect the PR on GitHub, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.PR_IDENTITY: Diagnosis(
        "the PR the run is bound to is not the PR its review, branch or repository says it "
        "is, and the controller never re-binds a review to another PR",
        "inspect the state's PR and review binding and the PR on GitHub",
    ),
    StopReasonCode.PR_NOT_OPEN: Diagnosis(
        "the PR is not open, and only an open PR is merged",
        "reopen the PR, or start a new run",
    ),
    StopReasonCode.UNREVIEWED_MERGE: Diagnosis(
        "the PR was merged at a revision no clean review of this run decided on, so the "
        "controller does not count it",
        "inspect the merge; update the EPIC by hand and start a new run for the next issue",
    ),
    StopReasonCode.MERGE_CHECKS: Diagnosis(
        "the PR's checks at the reviewed HEAD did not all pass (failing, pending, or none "
        "reported), and the merge gate needs every required one to pass",
        f"fix or re-run the checks on GitHub, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.MERGE_CONFLICT: Diagnosis(
        "the PR has merge conflicts with its base",
        f"resolve the conflict on the PR's branch (a new HEAD is reviewed again), {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.MERGE_NOT_READY: Diagnosis(
        "GitHub reports the PR not ready to merge (a draft, a required review or a branch "
        "protection rule it does not meet)",
        f"meet what GitHub requires, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.MERGE_WRITE: Diagnosis(
        "a merge write failed or its outcome is not known, and the controller does not send "
        "a merge again",
        f"inspect the PR on GitHub, merged or not, {_UNBLOCK_AFTER}: it reconciles a merge",
    ),
    StopReasonCode.PREMERGE_VERIFICATION: Diagnosis(
        "the configured pre-merge verification commands failed or could not run on the PR's "
        "revision; nothing was merged or counted",
        f"fix the cause, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.REVIEW_CERTIFICATE: Diagnosis(
        "the clean review has no applicable review certificate (ADR 0006): the candidate's "
        "validation does not back it",
        f"{_UNBLOCK_AFTER}: from a clean review it holds none for, it decides a fresh "
        "validated REVIEW round",
    ),
    StopReasonCode.REVIEW_NOT_BACKED: Diagnosis(
        "the review comment the state names does not back a clean review of this revision "
        "on this PR",
        "inspect the state's review binding and the PR's review comments",
    ),
    StopReasonCode.CHECKOUT_DRIFT: Diagnosis(
        "the operator's checkout (its HEAD or branch) moved while an agent ran",
        f"inspect the checkout and put it back, and the agent's GitHub work, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.RECORD_DRIFT: Diagnosis(
        "a record the controller relies on (its state file, the configuration file, a local "
        "branch or the worktree registry) changed while an agent ran; the launch's result was "
        "not used",
        f"inspect and repair what the reason names before any other command, {_UNBLOCK_AFTER}",
    ),
    StopReasonCode.SANDBOX_TAMPER: Diagnosis(
        "the issue's private object directory names another object store or holds what no "
        "store does (ADR 0005 D6.5); nothing was read from it",
        "inspect the agent worktree's object directory; a human decides",
    ),
    StopReasonCode.CONTROL_RESULT_INVALID: Diagnosis(
        "a reply the agent delivered before its launch timed out or exited badly was kept in "
        "the state across an interruption (#479), and it no longer passes the checks of a "
        "clean exit's reply (its candidate moved, or the run's PR, round or HEAD did); it "
        "was dropped, and nothing was launched, published or applied",
        "inspect the agent worktree and the PR; 'unblock' then launches the phase's agent "
        "afresh, which sees the worktree as it is now",
    ),
    StopReasonCode.AGENT_BLOCKED: Diagnosis(
        "the phase's agent reported 'blocked'; its message, the reason, is its claim, never "
        "evidence",
        "read the agent's message and its run log, and resolve what it asks for; 'unblock' "
        "then launches the phase's agent again",
    ),
    StopReasonCode.PARTIAL_FIX: Diagnosis(
        "the FIX agent reported 'blocked' with a partial fix: the controller verified the "
        "commits it made for some findings, completed its plan and read them back as the PR "
        "head (its own push, or one it found there; the reason says which), and the round's "
        "findings stay open, none marked resolved; the fixer's message and reasons are its "
        "claims, never evidence",
        "read the fixer's message and reasons in the reason and resolve what it asks for; "
        "'unblock' then re-enters REVIEW of the published HEAD with the round's findings "
        "carried, once the agent worktree holds nothing that HEAD does not, and no fixer is "
        "launched before it",
    ),
    StopReasonCode.AGENT_FAILURE: Diagnosis(
        "the phase's agent reported 'failure'; FAILED has no outgoing edge",
        "read the agent's message and its run log; a new run starts over",
    ),
}


#: ``replan-refused`` with no replan journal (PR #470 R2-F3): REVIEW's replan
#: policy refused a replacement before any transaction began, so there is no
#: journal for ``unblock`` to refuse over, and it decides as for any stop of the
#: review loop.
REPLAN_POLICY_REFUSED = Diagnosis(
    "after a review round with findings the replan policy (review.replan) called for "
    "replacing the PR and refused it: the issue used review.replan.max_replans_per_issue "
    "replacements, a round's findings were saved incomplete, or the decision could not bind "
    "the PR. No replan transaction began: no journal is recorded, nothing was closed or "
    "replaced, and the run stays on its PR",
    "inspect the open findings and the PR; to let the loop go on, run 'unblock' (it re-reads "
    "GitHub and may refuse): it re-enters FIX with the open findings, and the policy decides "
    "again after the next review round, so it refuses again while its cause holds; or leave "
    "the PR to a human",
)

#: ``claim-ambiguous`` with no PR bound (PR #511 R1-F1, R2-F1). Only
#: ANALYZE_EXECUTE's probe of the issue's PRs names it so, and it names it for
#: every PR it cannot work on, not only for two candidates: a marked PR headed
#: in a fork or in another repository is never adopted or taken over, and a
#: listing that failed names no PR at all. So the remedy goes by what the
#: reason names. Where the operator keeps a marked PR of two, a plain 'unblock'
#: refuses it (ADR 0004 D9.4a) and the take-over binds it, which the package
#: offers only as an alternative (:meth:`_Builder.unbound_ambiguity`).
CLAIM_AMBIGUOUS_UNBOUND = Diagnosis(
    "ANALYZE_EXECUTE's probe of the issue's open PRs could not name one it may work on, and "
    "this run recorded none of them. The reason names why: two or more carry the issue's "
    "implementation marker, or one carries a marker that cannot be read; the one marked PR "
    "is headed in a fork or is in another repository, and the controller never adopts such "
    "a PR; it has no readable head; or the PRs could not be listed. The controller never "
    "chooses between PRs",
    "go by what the reason names. Two or more PRs with the issue's marker, or one with a "
    "marker that cannot be read: decide whether one of them is the issue's, your decision "
    "and never the controller's. If one is, keep that PR open with its marker (repair the "
    "marker if it cannot be read), and close each other PR or remove its marker, never the "
    "one kept; only a PR headed in this repository can be kept, since one headed in a fork "
    "is never taken over. If none is, close each or remove its marker. A marked PR headed in "
    "a fork or in another repository: close it or remove its marker, as the reason says; "
    "the controller never adopts it (ADR 0004 D9.4). A failed read or a PR without a "
    "readable head: fix what the reason names, and close nothing for it. Then the plain "
    "'unblock' below, unless you kept a marked PR: a plain 'unblock' refuses a marked PR "
    "this run has no record of (ADR 0004 D9.4a), and the take-over below binds the one kept",
)


def diagnosis_in(code: StopReasonCode, state: AutoForgeState) -> Diagnosis:
    """:func:`diagnosis_of` ``code``, where the state tells one code's two stops apart.

    ``replan-refused`` is named by REPLAN_REEXECUTE refusing a transaction it
    recorded in the replan journal, and by REVIEW's replan policy refusing a
    replacement before any transaction began, with no journal. Only the first
    is one ``unblock`` refuses (PR #470 R2-F3).

    ``default-branch`` and ``fix-plan-refused`` are each named before a plan
    is saved and by a saved plan's completion (PR #470 R6-F1). ``unblock``
    keeps a saved plan, and the phase it re-enters completes that plan from
    the journal without launching an agent, or stops on the same cause again:
    so a saved plan's diagnosis gives its repair, says what of it is already
    on GitHub, and promises no fresh entry or launch.

    ``claim-ambiguous`` with no PR bound is ANALYZE_EXECUTE's probe of the
    issue's PRs, none of them the run's own: two candidates, but also one PR
    the controller never adopts, or a listing that failed. Its remedy goes by
    what the reason names (:data:`CLAIM_AMBIGUOUS_UNBOUND`, PR #511 R1-F1 and
    R2-F1).
    """
    if code is StopReasonCode.REPLAN_REFUSED and not state.replan_transaction:
        return REPLAN_POLICY_REFUSED
    if code is StopReasonCode.CLAIM_AMBIGUOUS and not state.current_pr_url:
        return CLAIM_AMBIGUOUS_UNBOUND
    if code is StopReasonCode.DEFAULT_BRANCH:
        effects = state.phase_effects()
        if _saved_analyze_plan(effects):
            return _default_branch_after_plan(effects)
    if code is StopReasonCode.FIX_PLAN_REFUSED:
        effects = state.phase_effects()
        if isinstance(effects.context, FixContext):
            selves = self_deferrals(state, effects)
            if selves:
                return _fix_plan_self_deferral(effects, selves)
            return _fix_plan_contradicted(effects)
    return diagnosis_of(code)


#: The remedy of a ``BLOCKED`` run pinned to a removed ``sandbox.mode`` (#682), in
#: place of its code's, which ends in an ``unblock`` that refuses.
ABANDONED_REMEDY = (
    "abandon the run: it is pinned to a sandbox.mode removed with the outer sandbox (#682), so "
    "no repair lets 'unblock', 'resume' or a scheduler's worker continue it. Start a new run, or "
    "release a scheduler's issue with 'epic archive'; repair the cause first where the new run "
    "would meet it too"
)


#: ``required`` of every record of an ended run's plan (``_Builder.ended``, #682): what
#: the record would wait for in a run that goes on is not asked of the operator here,
#: since an approval, a decline, a post or a restored text could complete nothing.
ENDED_REQUIRED = (
    "nothing: no command completes this run's plan, so the record is history and asks for no "
    "approval and no edit on GitHub"
)


def _saved_analyze_plan(effects: PhaseEffects) -> bool:
    """Whether ``effects`` hold a saved ANALYZE_EXECUTE plan of the push and its PR."""
    return isinstance(effects.context, AnalyzeContext) and any(
        r.kind is EffectKind.PUSH for r in effects.records
    )


def _written(records: Sequence[EffectRecord]) -> str:
    """What of a saved plan is already on GitHub, by record, or that nothing was sent yet.

    The diagnosis of a saved plan's stop says it, never "nothing was sent": a
    write the plan made before the stop stays on GitHub (PR #470 R6-F1).
    """

    def named(record: EffectRecord) -> str:
        url = str((record.observed or {}).get("url", ""))
        name = record.describe()
        return f"{name} ({url})" if url and url not in name else name

    observed = [named(r) for r in records if r.stage is Stage.OBSERVED]
    attempted = [named(r) for r in records if r.stage is Stage.ATTEMPTED]
    parts = []
    if observed:
        parts.append(f"written and verified: {', '.join(observed)}")
    if attempted:
        parts.append(f"sent, its outcome not read back yet: {', '.join(attempted)}")
    if not parts:
        return "Nothing of the plan was sent yet"
    return (
        f"Of the plan, {'; '.join(parts)}. What is written stays on GitHub, and the plan "
        "never sends it again: it reconciles each record by its identity first"
    )


def _default_branch_after_plan(effects: PhaseEffects) -> Diagnosis:
    """``default-branch`` named by a saved ANALYZE_EXECUTE plan's completion (PR #470 R6-F1).

    The plan opens its PR onto the default branch its entry read; while that
    branch is not the default, the completion sends nothing more of the plan,
    the push included, and blocks. ``unblock`` keeps the plan, so its
    re-entry completes it without a launch once the branch is the default
    again, and stops here again until then.
    """
    planned = next(
        (
            str(r.target.get("base", ""))
            for r in effects.records
            if r.kind is EffectKind.IMPLEMENTATION_PR
        ),
        "",
    )
    if planned:
        base = repr(planned)
        what = (
            f"no longer {base}, the branch the saved ANALYZE_EXECUTE plan opens the "
            "implementation PR onto (ADR 0004 K2), so the controller sends nothing more of "
            "that plan: no push and no PR create"
        )
    else:
        base = "the branch the plan's entry read"
        what = (
            "not the one the saved ANALYZE_EXECUTE plan's entry read, so the controller "
            "sends nothing more of that plan"
        )
    return Diagnosis(
        f"the repository's default branch is {what}. The plan stays saved: 'unblock' keeps "
        "it, and the re-entry completes it from the journal without launching the agent, or "
        f"stops here again while {base} is not the default branch. "
        f"{_written(effects.records)}",
        f"make {base} the default branch of the repository again, {_UNBLOCK_AFTER}: "
        "ANALYZE_EXECUTE then completes the saved plan without launching the agent. "
        "'unblock' accepts before that too, and its preview says it would re-enter "
        f"ANALYZE_EXECUTE, but the re-entry stops here again. If {base} is not to be the "
        "default again, this plan cannot complete: the issue's PR is opened by hand, or a "
        "new run replaces this one",
    )


def self_deferrals(state: AutoForgeState, effects: PhaseEffects) -> list[str]:
    """The findings a saved FIX plan defers to the run's own issue, sorted (PR #470 R6-F1).

    The issue each deferral names is the one its source names, as FIX's
    completion reads it: the entry observation's for a reused follow-up, the
    record's target for an append, the issue a create read back. FIX refuses
    such a plan before anything else, whatever GitHub holds, so ``unblock``
    cannot complete it.
    """
    context = effects.context
    if not isinstance(context, FixContext):
        return []
    # Stored in its canonical form, which the load checks (the form FIX renders it in).
    pr_url = context.pr_url
    objects = effects.observation.objects if effects.observation is not None else {}
    selves = []
    for resolution in context.resolutions:
        fid = str(resolution["finding_id"])
        source = resolution["follow_up_source"]
        url: object = None
        if source == FOLLOW_UP_SOURCE_ENTRY:
            url = objects.get(render_follow_up_marker(pr_url, fid))
        elif isinstance(source, int) and 0 <= source < len(effects.records):
            record = effects.records[source]
            url = record.target.get("issue_url") or (record.observed or {}).get("url")
        if url and same_issue_url(str(url), state.current_issue_url):
            selves.append(fid)
    return sorted(selves)


def _fix_plan_round(effects: PhaseEffects) -> str:
    context = effects.context
    return f" of review round {context.round}" if isinstance(context, FixContext) else ""


@dataclass(frozen=True)
class FollowUpTerms:
    """What a saved FIX plan's completion requires of its findings' follow-up markers (R7-F1).

    FIX holds the open issues to the plan, never to who wrote them
    (``engine.py``'s ``_fix_disposition_problem``): ``required`` maps a deferred
    finding whose follow-up is settled to the one open issue that must carry
    its marker, with how the plan came by it: reused at FIX's entry (an issue
    the controller did not write, which the plan names all the same), or
    created or appended to by a record observed. ``none`` holds each finding
    no open issue may carry the marker of yet, with why: resolved without a
    deferral, or deferred by a record not sent yet, which writes it.
    ``unsettled`` holds a finding whose record was sent and not read back
    (or is in conflict): its reconciliation reads the marker first, and the
    check leaves it alone. ``reused`` repeats, as ``(finding id, issue)``,
    the follow-ups of ``required`` the plan reused at FIX's entry.
    """

    required: tuple[tuple[str, str, str], ...] = ()
    none: tuple[tuple[str, str], ...] = ()
    unsettled: tuple[tuple[str, str], ...] = ()
    reused: tuple[tuple[str, str], ...] = ()


def fix_follow_up_terms(effects: PhaseEffects) -> FollowUpTerms:
    """The :class:`FollowUpTerms` of the saved FIX plan ``effects`` hold (PR #470 R7-F1).

    Each follow-up is named as FIX's completion names it: a reused one by the
    entry observation, a created or appended one by what its record read back
    (the target's issue for an append not read back with one).
    """
    context = effects.context
    if not isinstance(context, FixContext):
        return FollowUpTerms()
    objects = effects.observation.objects if effects.observation is not None else {}
    required: list[tuple[str, str, str]] = []
    none: list[tuple[str, str]] = []
    unsettled: list[tuple[str, str]] = []
    reused: list[tuple[str, str]] = []
    for resolution in context.resolutions:
        fid = str(resolution["finding_id"])
        source = resolution["follow_up_source"]
        if source is None:
            none.append((fid, f"resolved as {resolution['resolution']}"))
            continue
        if source == FOLLOW_UP_SOURCE_ENTRY:
            url = str(objects.get(render_follow_up_marker(context.pr_url, fid)) or "-")
            required.append(
                (
                    fid,
                    url,
                    "reused: FIX's entry found it open carrying the marker, and the plan writes "
                    "nothing to it and creates no other",
                )
            )
            reused.append((fid, url))
            continue
        if not isinstance(source, int) or not 0 <= source < len(effects.records):
            continue  # the load refuses such a plan; nothing to say of it here
        record = effects.records[source]
        name = f"{record.kind.value} effect {record.position}"
        if record.stage is Stage.INTENDED:
            writes = "creates" if record.kind is EffectKind.FOLLOW_UP_ISSUE else "appends"
            none.append((fid, f"the plan's {name}, not sent yet, {writes} it"))
        elif record.stage is Stage.OBSERVED:
            issue = (record.observed or {}).get("url") or record.target.get("issue_url")
            how = (
                f"created by the saved plan ({name})"
                if record.kind is EffectKind.FOLLOW_UP_ISSUE
                else f"the saved plan appended the marker to it ({name})"
            )
            required.append((fid, str(issue or "-"), how))
        else:
            sent = (
                "in conflict"
                if record.stage is Stage.CONFLICT
                else "sent, its outcome not read back yet"
            )
            unsettled.append((fid, f"the plan's {name}, {sent}"))
    return FollowUpTerms(tuple(required), tuple(none), tuple(unsettled), tuple(reused))


def _follow_up_repair(terms: FollowUpTerms) -> str:
    """The repair of open issues that contradict a saved FIX plan, by its terms (R7-F1).

    Removal is advised only for an issue the plan names for no finding: a
    follow-up it reused is kept and repaired like one it wrote.
    """
    parts = ["inspect the issues the reason names and make them agree with the saved plan"]
    if terms.required:
        each = "; ".join(f"{fid}: {url}, {how}" for fid, url, how in terms.required)
        parts.append(
            "Keep each follow-up issue it requires open and carrying its finding's follow-up "
            "marker, reopening one that was closed and putting back a marker that was "
            f"removed: {each}"
        )
    if terms.none:
        each = "; ".join(f"{fid} ({why})" for fid, why in terms.none)
        parts.append(f"No open issue may carry the follow-up marker of {each}")
    if terms.required or terms.none:
        parts.append(
            "Close, or remove that marker from, any other open issue carrying the follow-up "
            "marker of one of those findings: the plan names it for none of them, and the "
            "controller never adopts it"
        )
    if terms.unsettled:
        each = "; ".join(f"{fid} ({why})" for fid, why in terms.unsettled)
        parts.append(
            f"Leave the issues carrying the follow-up marker of {each} as they are: FIX "
            "reconciles that record by its marker before it sends anything"
        )
    return (
        ". ".join(parts) + ". Then 'unblock' (it re-reads GitHub and may refuse): FIX completes "
        "the saved plan without launching the fixer, sending nothing GitHub already holds"
    )


def _fix_plan_contradicted(effects: PhaseEffects) -> Diagnosis:
    """``fix-plan-refused`` named by a saved FIX plan's completion (PR #470 R6-F1).

    The open issues contradict the plan's resolutions: FIX blocks with the
    plan kept, and ``unblock`` keeps it, so FIX completes it from the journal
    without launching the fixer once the issues agree, and stops here again
    until then. What the plan wrote before the stop stays on GitHub. The
    repair keeps every follow-up the plan names, the ones it reused at FIX's
    entry included, and removes only an issue it names for no finding
    (:func:`fix_follow_up_terms`, R7-F1).
    """
    return Diagnosis(
        f"the open issues contradict the saved FIX plan{_fix_plan_round(effects)}: each "
        "finding it defers needs exactly one open issue carrying its follow-up marker (the "
        "one the plan reused, created or appended to), and no other finding any. The "
        "controller never adopts, chooses between or recreates a follow-up issue, so it sent "
        "nothing more. The plan stays saved: 'unblock' keeps it, and FIX completes it from the "
        "journal without launching the fixer, or stops here again while the issues contradict "
        f"it. {_written(effects.records)}",
        _follow_up_repair(fix_follow_up_terms(effects)),
    )


def _fix_plan_self_deferral(effects: PhaseEffects, selves: Sequence[str]) -> Diagnosis:
    """``fix-plan-refused`` of a saved FIX plan deferring to the run's own issue (R6-F1)."""
    return Diagnosis(
        f"the saved FIX plan{_fix_plan_round(effects)} defers {', '.join(selves)} to the "
        "run's own issue, which is never a follow-up of its own PR's findings. The plan was "
        "saved without the check that refuses that, so it cannot complete as saved: "
        "'unblock' keeps it, and FIX refuses it again before anything else, whatever GitHub "
        f"holds. The round's fix is not recorded. {_written(effects.records)}",
        "inspect the plan ('status --json' holds it) and the run's issue, remove the follow-up "
        "marker from the run's issue, and start a new run",
    )


def diagnosis_of(code: StopReasonCode) -> Diagnosis:
    """The :class:`Diagnosis` of ``code``, or a family's when the table holds none."""
    found = DIAGNOSES.get(code)
    if found is not None:
        return found
    if code is StopReasonCode.UNKNOWN:
        return Diagnosis(
            "no code says why: the sink named none, or no code was saved with the stop",
            "read the reason and the run's log; the reason is text for a human, never evidence",
        )
    family = REASON_FAMILY[code].value.replace("_", " ")
    return Diagnosis(
        f"reason code {code.value} ({family})",
        "read the reason and the run's log",
    )


# -- the package ----------------------------------------------------------------------------


_ACTION_KINDS = frozenset(
    {EffectKind.ACCEPTANCE_COMMENT, EffectKind.OPERATOR_COMMENT, EffectKind.PR_BODY_UPDATE}
)


def snapshot_digest(state: AutoForgeState) -> str:
    """SHA-256 over every field of ``state``: which snapshot a package was built from.

    Of the values, not of the state file's bytes: two states with one digest
    give one package.
    """
    return sha256_text(canonical_json(state.to_dict()))


#: What :func:`pending_of` builds with: a pending action holds nothing of the
#: configuration, and of the commands only its ``payload_command``.
_NO_COMMANDS = Commands(cli=lambda *_: "", scheduler=lambda *_: "", resume="", worktree="")
_NO_POLICY = Policy(
    max_total_steps=0,
    max_review_rounds=0,
    allow_merge=False,
    pr_body_approvals=False,
    acceptance_approvals=False,
)


def pending_of(stop: StopClassification, state: AutoForgeState) -> tuple[PendingAction, ...]:
    """The ``pending`` of :func:`build_package`, each ``payload_command`` left empty.

    What a consumer holds a package's list to (#662): every action's status is
    derived again from its validated record, by the one code that labels them.
    """
    builder = _Builder(stop, state, _NO_COMMANDS, _NO_POLICY, state.updated_at or None)
    builder.pending_actions()
    return tuple(builder.pending)


def build_package(
    stop: StopClassification,
    state: AutoForgeState,
    *,
    commands: Commands,
    policy: Policy,
    live: LiveInspection | None = None,
) -> RecoveryPackage:
    """The package of ``stop``, the classification of the loaded ``state``.

    ``live`` is ``status --live``'s inspection, ``None`` when it was not
    requested. Nothing is read but its arguments.
    """
    at = state.updated_at or None
    builder = _Builder(stop, state, commands, policy, at)
    builder.build()
    return RecoveryPackage(
        outcome=stop.outcome,
        code=stop.code,
        view=stop.view,
        snapshot_at=at,
        diagnosis=_diagnosis_document(stop, state, at),
        proven=tuple(builder.proven),
        unknown=tuple(builder.unknown),
        pending=tuple(builder.pending),
        forbidden=tuple(builder.forbidden),
        preserve=tuple(builder.preserve),
        next=tuple(builder.steps),
        guide=builder.guide,
        snapshot_sha256=snapshot_digest(state),
        live=_live_document(state, live),
    )


def _diagnosis_document(
    stop: StopClassification, state: AutoForgeState, at: str | None
) -> dict[str, object]:
    """``recovery.diagnosis``: the saved code of a ``BLOCKED`` or ``FAILED``, and what it means.

    Empty for every other outcome, whose code is its outcome's own. The code
    is a snapshot fact, saved with the stop by the sink that entered it
    (``stop_code``), never derived from the reason's text; ``unknown`` when
    none was saved.
    """
    if stop.outcome not in (StopOutcome.BLOCKED, StopOutcome.FAILED):
        return {}
    known = stop.code is not StopReasonCode.UNKNOWN
    found = diagnosis_in(stop.code, state)
    if known:
        saved = "saved with the stop by the controller sink that entered it"
    elif state.stop_code:
        saved = f"the sink saved {state.stop_code!r}, which names no cause this controller knows"
    else:
        saved = "no code was saved with the stop"
    return {
        "code": stop.code.value,
        "family": stop.family.value,
        "meaning": found.meaning,
        "remedy": (
            ABANDONED_REMEDY
            if stop.abandoned and stop.outcome is StopOutcome.BLOCKED
            else found.remedy
        ),
        "source": saved,
        "freshness": (Freshness.SNAPSHOT if known else Freshness.UNKNOWN).value,
        "observed_at": at if known else None,
    }


def _live_document(state: AutoForgeState, live: LiveInspection | None) -> dict[str, object]:
    """``recovery.live``: always the same keys, ``requested`` false without ``--live``."""
    applies = state.phase is Phase.BLOCKED
    document: dict[str, object] = {
        "requested": live is not None,
        "applies": applies,
        "freshness": Freshness.UNKNOWN.value,
        "observed_at": None,
        "decision": "not_decided",
        "target_phase": None,
        "detail": "",
        "pr": None,
        "drift": [],
        "configuration": "",
        "problem": "",
        "note": PREVIEW_NOTE,
    }
    if live is None:
        if applies:
            document["problem"] = "not read: 'status --live' reads unblock's decision from GitHub"
        return document
    document["configuration"] = _clip(live.configuration)
    if not live.decided:
        document["problem"] = _clip(
            live.problem
            or f"'unblock' applies to BLOCKED runs only and this run is {state.phase.value}; "
            "nothing was read for it"
        )
        return document
    document.update(
        freshness=Freshness.LIVE.value,
        observed_at=live.observed_at,
        decision="would_reenter" if live.target_phase else "would_stay_blocked",
        target_phase=live.target_phase or None,
        detail=_clip(live.detail),
    )
    if live.pr_url:
        document["pr"] = {
            "url": live.pr_url,
            "state": live.pr_state,
            "head_sha": live.pr_head_sha,
            "base_ref": live.pr_base_ref,
        }
        drift = []
        for key, snapshot, now in (
            ("pr_url", state.current_pr_url, live.pr_url),
            ("pr_head_sha", state.current_head_sha, live.pr_head_sha),
            ("pr_base_ref", state.current_base_ref, live.pr_base_ref),
        ):
            if snapshot and now and snapshot != now:
                drift.append({"key": key, "snapshot": snapshot, "live": now})
        document["drift"] = drift
    return document


class _Builder:
    """Collects one package's sections from the state; reads nothing else."""

    def __init__(
        self,
        stop: StopClassification,
        state: AutoForgeState,
        commands: Commands,
        policy: Policy,
        at: str | None,
    ) -> None:
        self.stop = stop
        self.state = state
        self.commands = commands
        self.policy = policy
        self.at = at
        self.effects = state.phase_effects()
        self.records = self.effects.records
        self.proven: list[Claim] = []
        self.unknown: list[Claim] = []
        self.pending: list[PendingAction] = []
        self.forbidden: list[Claim] = []
        self.preserve: list[Claim] = []
        self.steps: list[Step] = []
        self.guide = ""
        # No command continues the run: FAILED has no outgoing edge, and every
        # command refuses a run pinned to a removed sandbox.mode (#682).
        self.ended = stop.outcome is StopOutcome.FAILED or stop.abandoned
        # A saved FIX plan that defers a finding to the run's own issue, on the stop
        # its completion names for it: 'unblock' cannot complete it (PR #470 R6-F1).
        self.self_deferral = (
            stop.outcome is StopOutcome.BLOCKED
            and stop.code is StopReasonCode.FIX_PLAN_REFUSED
            and bool(self_deferrals(state, self.effects))
        )

    # -- helpers --------------------------------------------------------------------------
    def snap(self, key: str, text: str) -> Claim:
        return Claim(key, text, Freshness.SNAPSHOT, self.at)

    def conf(self, key: str, text: str) -> Claim:
        return Claim(key, text, Freshness.CONFIGURATION, None)

    def cli(self, *words: str) -> str:
        return self.commands.cli(*words)

    @property
    def scheduler(self) -> bool | None:
        return self.stop.scheduler

    def plain_unblock(self) -> str:
        return f"{self.cli('unblock', '--reason')} {_WHY}"

    def unblock_text(self, text: str) -> str:
        """``text``, and for a namespace's run that ``unblock`` waits for its scheduler."""
        if self.scheduler:
            return f"{text} (once the scheduler has exited: it holds the controller lock)"
        return text

    def resume_step(self, text: str = "continue the run") -> Step:
        if self.commands.resume:
            return Step(self.commands.resume, text)
        return Step(
            "",
            f"{text} with 'resume', or 'epic resume' for a scheduler's issue (this command "
            "could not tell which applies: no git repository to find the scheduler root in)",
        )

    # -- the sections ---------------------------------------------------------------------
    def abandoned(self, pin: SandboxPin) -> None:
        """A run no command continues (#682): what it holds, then a new run.

        ``step``, ``resume`` and ``unblock``, and a scheduler's worker, refuse
        it in every phase, so the package offers none of them: what is
        pending and what to preserve still stand, and the next step replaces
        or releases the run.
        """
        self.guide = GUIDE_SANDBOX
        self.forbidden.append(
            self.snap(
                "sandbox-pin",
                "'step', 'resume', 'unblock', 'epic recheck' and the scheduler's workers: the "
                f"run is pinned to sandbox.mode {pin.describe()}, a mode removed with the outer "
                "sandbox (#682), and each refuses it, --accept-config-change or not",
            )
        )
        self.pending_actions()
        self.plan_preservation()
        self.worktree_note()
        self.new_run_steps(failed=True)

    def build(self) -> None:
        self.facts()
        outcome = self.stop.outcome
        pin = removed_pin(self.state)
        if pin is not None and outcome in (
            StopOutcome.BLOCKED,
            StopOutcome.IN_PROGRESS,
            StopOutcome.HANDOFF,
        ):
            self.abandoned(pin)
        elif outcome is StopOutcome.BLOCKED:
            self.blocked()
        elif outcome is StopOutcome.FAILED:
            self.failed()
        elif outcome is StopOutcome.IN_PROGRESS:
            self.in_progress()
        elif outcome is StopOutcome.READY_FOR_MERGE:
            self.ready_for_merge()
        elif outcome is StopOutcome.HANDOFF:
            self.handoff()
        elif outcome is StopOutcome.AWAITING_INPUT:
            self.guide = GUIDE_PAUSE
            self.steps.append(
                Step(
                    "",
                    "none: a pause is answered by its interaction owner (#126), and no "
                    "route answers one until #126 lands",
                )
            )
        elif outcome is StopOutcome.UNKNOWN:
            self.guide = GUIDE_STATE
            self.steps.append(Step("", "investigate: 'status', the run's logs and GitHub"))
        if self.scheduler:
            self.forbidden.append(
                self.snap(
                    "standalone-commands",
                    "a standalone 'resume', 'step' or 'run' on this state directory: it is a "
                    "scheduler namespace's, which they refuse; the scheduler's 'epic' "
                    "commands continue or release it",
                )
            )

    def facts(self) -> None:
        s = self.state
        self.proven.append(
            self.snap("phase", f"phase {s.phase.value}, after {s.step_count} step(s)")
        )
        self.proven.append(self.snap("issue", f"issue {s.current_issue_url or '-'}"))
        if s.current_pr_url:
            pr = f"PR {s.current_pr_url}"
            if s.current_head_sha:
                pr += f" at HEAD {s.current_head_sha}"
            if s.current_base_ref:
                pr += f" on base {s.current_base_ref}"
            self.proven.append(self.snap("pr", pr))
        else:
            self.proven.append(self.snap("pr", "no PR is bound to the run"))
        if s.current_branch:
            self.proven.append(self.snap("branch", f"branch {s.current_branch}"))
        if s.reviewed_head_sha:
            self.proven.append(
                self.snap(
                    "review",
                    f"review round {s.review_round} reviewed HEAD {s.reviewed_head_sha} "
                    f"(last result {s.last_review_result or '-'}, {len(s.open_findings)} "
                    "open finding(s))",
                )
            )
        push = self.push_record()
        if push is not None:
            self.proven.append(
                self.snap(
                    "candidate",
                    f"candidate {push.payload.get('sha', '-')} for "
                    f"{push.target.get('ref', '-')}: push effect {push.position} "
                    f"{push.stage.value}",
                )
            )
        for record in self.records:
            # A push is the candidate claim above.
            if record.stage is Stage.OBSERVED and record.kind is not EffectKind.PUSH:
                url = (record.observed or {}).get("url", "")
                name = record.action_id or record.describe()
                self.proven.append(
                    self.snap(
                        f"observed-{record.position}",
                        f"{name} ({record.kind.value}) observed" + (f": {url}" if url else ""),
                    )
                )
        if s.validation_attempt:
            self.proven.append(
                self.snap(
                    "validation-attempt",
                    "a validation attempt is marked pending"
                    if self.ended
                    else "a validation attempt is marked pending: the next step or resume "
                    "records it INTERRUPTED and runs it again",
                )
            )
        spent = " (reached)" if s.step_count >= self.policy.max_total_steps else ""
        self.proven.append(
            self.conf(
                "steps",
                f"{s.step_count} of workflow.max_total_steps {self.policy.max_total_steps} "
                f"step(s) used{spent}; 'resume' does not reset it",
            )
        )
        capped = " (reached)" if s.review_round >= self.policy.max_review_rounds else ""
        self.proven.append(
            self.conf(
                "review-rounds",
                f"{s.review_round} review round(s) completed; workflow.max_review_rounds is "
                f"{self.policy.max_review_rounds}{capped}",
            )
        )
        if self.stop.code is StopReasonCode.UNKNOWN and self.stop.outcome in (
            StopOutcome.BLOCKED,
            StopOutcome.FAILED,
        ):
            why = "the sink that entered it named none" if s.stop_code else "none was saved with it"
            self.unknown.append(
                Claim(
                    "code",
                    f"the reason code of the step that stopped: {why}, and the reason's text "
                    "is for a human, never evidence",
                    Freshness.UNKNOWN,
                    None,
                )
            )
        if self.unsaved_fix_candidate():
            self.unknown.append(
                Claim(
                    "candidate",
                    "whether the agent worktree holds a FIX candidate: FIX's entry for review "
                    f"round {s.review_round} (reviewed HEAD {s.reviewed_head_sha or '-'}) saved "
                    "no plan before the run stopped, so a commit the fixer made is in that "
                    "worktree only, and no record names it",
                    Freshness.UNKNOWN,
                    None,
                )
            )
        if self.scheduler is None:
            self.unknown.append(
                Claim(
                    "view",
                    "whether this state directory is a scheduler namespace's: no git "
                    "repository to find the scheduler root in, so only the routes both share "
                    "are given",
                    Freshness.UNKNOWN,
                    None,
                )
            )

    def push_record(self) -> EffectRecord | None:
        return next((r for r in self.records if r.kind is EffectKind.PUSH), None)

    def unsaved_fix_candidate(self) -> bool:
        """Whether FIX's entry was saved but no plan was (PR #470 R1-F3).

        The fixer commits in the agent worktree, and the controller names the
        candidate only in the plan it saves with the push (K1). A FIX that
        stopped between them (the fixer's own ``blocked``, a result check, a
        read before the plan) leaves whatever the fixer committed in the
        worktree and nowhere else, so what it holds is not known here.
        """
        return self.effects.phase is Phase.FIX and self.effects.context is None

    def unpushed(self) -> str:
        """The unpushed candidate the worktree holds, named, or "" when none is known."""
        push = self.push_record()
        if push is not None and push.stage is not Stage.OBSERVED:
            return f"the unpushed candidate {push.payload.get('sha', '-')}"
        if self.unsaved_fix_candidate():
            return (
                "whatever the fixer committed past the reviewed HEAD "
                f"{self.state.reviewed_head_sha or '-'} (no saved record names it)"
            )
        return ""

    def not_unblockable(self) -> None:
        """``unblock``'s own refusal of a run that is not BLOCKED (exit 2)."""
        self.forbidden.append(
            self.snap(
                "unblock",
                f"'unblock': it applies to BLOCKED runs only, and this run is "
                f"{self.state.phase.value}",
            )
        )

    def candidate_preservation(self) -> None:
        """The worktree of a FIX that stopped before its plan was saved (PR #470 R1-F3)."""
        if not self.unsaved_fix_candidate():
            return
        reviewed = self.state.reviewed_head_sha or "the reviewed HEAD"
        self.preserve.append(
            self.snap(
                "worktree",
                f"the agent worktree {self.commands.worktree}: it may hold a FIX candidate no "
                "saved record names (FIX stopped before its plan was saved); do not reset, "
                "clean or remove it. Inspect it read-only first: 'git log --oneline "
                f"{reviewed}..HEAD' and 'git status' in it. "
                + (
                    "A new run's agents work in it"
                    if self.ended
                    else "A FIX that runs again is launched in it as it is"
                ),
            )
        )

    def plan_preservation(self) -> None:
        """What a saved plan, or a FIX entry without one, asks the operator to leave as it is."""
        self.candidate_preservation()
        # A FIX plan whose resolutions write nothing is saved as its context alone.
        if not self.records and not isinstance(self.effects.context, FixContext):
            return
        if self.ended:
            use = "kept for the record; a new run replaces it, and what it sent stays on GitHub"
        elif self.self_deferral:
            use = (
                "kept for the record; it cannot complete as saved, so a new run replaces it, "
                "and what it sent stays on GitHub"
            )
        elif self.stop.outcome is StopOutcome.BLOCKED:
            use = "'unblock' and 'resume' complete it from the journal"
        else:
            use = "'resume' completes it from the journal"
        held = (
            f"{len(self.records)} effect record(s)"
            if self.records
            else "its completion context; no effect record"
        )
        self.preserve.append(
            self.snap(
                "journal",
                f"the saved plan in the state file ({held}): {use}; do not edit or remove the "
                "state file",
            )
        )
        push = self.push_record()
        if push is not None and push.stage is not Stage.OBSERVED:
            branch = str(push.target.get("ref", "")).removeprefix("refs/heads/")
            self.preserve.append(
                self.snap(
                    "worktree",
                    f"the agent worktree {self.commands.worktree}: it holds the unpushed "
                    f"candidate {push.payload.get('sha', '-')} (push effect {push.position} "
                    f"to {branch}); do not reset, clean or remove it",
                )
            )
        for record in self.records:
            if record.stage is not Stage.OBSERVED or record.kind not in _ACTION_KINDS:
                continue
            if record.kind is EffectKind.PR_BODY_UPDATE:
                digest = (record.observed or {}).get("body_sha256", "-")
                changed = self.k12_edited(record)
                if self.ended:
                    use = (
                        "no command completes the plan, so nothing reads it for this action again"
                        + ("; it changed since, and that edit stays as it is" if changed else "")
                    )
                else:
                    use = "FIX reads it again before it completes" + (
                        "; it changed since, so restore exactly that payload or decline the "
                        "update, and make no other edit"
                        if changed
                        else "; do not edit it"
                    )
                self.preserve.append(
                    self.snap(
                        f"evidence-{record.action_id}",
                        f"the description of {record.target.get('pr_url', '-')}, verified at "
                        f"sha256 {digest} for {record.action_id}: {use}",
                    )
                )
            else:
                url = (record.observed or {}).get("url", "-")
                use = (
                    "kept on GitHub for the record; no review of this run is handed it"
                    if self.ended
                    else "the next review is handed it as evidence; do not edit or delete it"
                )
                self.preserve.append(
                    self.snap(
                        f"evidence-{record.action_id}",
                        f"comment {url}, verified for {record.action_id}: {use}",
                    )
                )
        if self.ended or self.self_deferral:
            return
        for record in self.records:
            if record.stage is Stage.OBSERVED and record.kind not in _ACTION_KINDS:
                self.preserve.append(self.written(record))
        for fid, url in fix_follow_up_terms(self.effects).reused:
            self.preserve.append(self.reused(fid, url))

    def reused(self, finding_id: str, url: str) -> Claim:
        """A follow-up the saved FIX plan reused at FIX's entry (PR #470 R7-F1).

        The controller did not write it, but the plan names it as the one open
        issue carrying the finding's marker, as it names one it created: its
        completion reads the open issues again and stops while it is closed or
        unmarked, and nothing recreates or replaces it.
        """
        return self.snap(
            f"reused-{finding_id}",
            f"issue {url}, the follow-up of {finding_id} the saved plan reuses (FIX's entry "
            "found it open carrying the finding's marker; the plan writes nothing to it): keep "
            "it open, with that marker in its body, until FIX completes; FIX reads the open "
            "issues again first, and never adopts, creates or appends to another for it",
        )

    def written(self, record: EffectRecord) -> Claim:
        """A write the saved plan made and verified, which its completion counts on (R6-F1).

        The plan never sends an observed record again, and its completion reads
        what the record wrote again (the follow-up issues before FIX records
        the fix, the branch before the PR is opened onto it): one undone since
        stops the run again, and nothing recreates it.
        """
        key = f"written-{record.position}"
        url = str((record.observed or {}).get("url", ""))
        context = self.effects.context
        fids = ", ".join(
            str(r["finding_id"])
            for r in (context.resolutions if isinstance(context, FixContext) else ())
            if r["follow_up_source"] == record.position
        )
        if record.kind is EffectKind.PUSH:
            return self.snap(
                key,
                f"{record.target.get('ref', '-')} at {record.payload.get('sha', '-')}, pushed by "
                f"the saved plan (push effect {record.position}) and verified: do not delete, "
                "reset or force-push it; the plan never pushes it again",
            )
        if record.kind is EffectKind.FOLLOW_UP_ISSUE:
            return self.snap(
                key,
                f"issue {url or '-'}, created by the saved plan as the follow-up of "
                f"{fids or '-'} (follow_up_issue effect {record.position}) and verified: keep "
                "it open, with its marker as written, until FIX completes; FIX reads the open "
                "issues again first, and never creates it again",
            )
        if record.kind is EffectKind.FOLLOW_UP_APPEND:
            return self.snap(
                key,
                f"the follow-up marker(s) of {fids or '-'} the saved plan appended to issue "
                f"{record.target.get('issue_url', '-')} (follow_up_append effect "
                f"{record.position}) and verified: keep the issue open and the markers in its "
                "body until FIX completes; the plan never appends them again",
            )
        where = f" ({url})" if url and url not in record.describe() else ""
        return self.snap(
            key,
            f"{record.describe()}{where}, written by the saved plan and verified: leave it as "
            "written; the plan never sends it again",
        )

    def worktree_note(self) -> None:
        """The worktree, when no unpushed candidate already names it."""
        if any(c.key == "worktree" for c in self.preserve):
            return
        works = "a new run's agents work in it" if self.ended else "a resumed phase works in it"
        self.preserve.append(
            self.conf(
                "worktree",
                f"the agent worktree {self.commands.worktree} (not read here): the "
                f"controller never resets, deletes or prunes it, and {works}; inspect it "
                "before changing anything there",
            )
        )

    def pending_actions(self) -> None:
        """Every record not observed, and a verified one the run waits on again (R1-F5)."""
        listed = 0
        open_ = [r for r in self.records if r.stage is not Stage.OBSERVED or self.waits(r)]
        for record in open_:
            if listed == MAX_PENDING:
                left = len(open_) - listed
                self.unknown.append(
                    Claim(
                        "pending-omitted",
                        f"{left} more record(s) of the saved plan are not observed and not "
                        "listed here; 'status --json' holds every one in 'effect_records'",
                        Freshness.SNAPSHOT,
                        self.at,
                    )
                )
                return
            self.pending.append(self.pending_action(record))
            listed += 1

    def pending_action(self, record: EffectRecord) -> PendingAction:
        kind = record.kind
        finding = ""
        authorization = ""
        payload_command = ""
        chars: int | None = None
        digest = ""
        if kind is EffectKind.OPERATOR_COMMENT:
            state, label = operator_label(record)
            finding = scan(OPERATOR_COMMENT, record.marker).claims[0].finding_id
            required = (
                "exactly one comment on the target with this action's marker and exactly the "
                "payload's bytes, or an existing comment the operator binds; the operator "
                "posts it, never the controller"
            )
            target = str(record.target.get("issue_url", "-"))
        elif kind is EffectKind.ACCEPTANCE_COMMENT:
            state, label = acceptance_label(record)
            finding = scan(ACCEPTANCE, record.marker).claims[0].finding_id
            authorization = str(record.precondition.get("authorization", ""))
            # Whether an approval is recorded, never the mode alone: an approval the
            # operator gave is as satisfied as the policy's (PR #470 R3-F3).
            eligible = (
                f"the issue open in the run's repository {self.state.repository or '-'}: the "
                "controller publishes the comment, or adopts its exact payload, only while it is"
            )
            required = (
                f"{_granted(record)}; {eligible}"
                if record.authorized
                else "an approval of exactly this action id (none is recorded) or its exact "
                f"payload posted on the issue, and {eligible}"
            )
            target = str(record.target.get("issue_url", "-"))
        elif kind is EffectKind.PR_BODY_UPDATE:
            state, label = pr_body_label(record)
            authorization = str(record.precondition.get("authorization", ""))
            base = record.precondition.get("base_sha256", "-")
            if "title" in record.payload:
                base = f"{base}, and the title at sha256 {record.precondition['base_title_sha256']}"
            required = (
                f"{_granted(record)}; the description must still be at sha256 {base}"
                if record.authorized
                else "an approval of exactly this action id (none is recorded), then the "
                f"controller writes the payload over the description at sha256 {base}"
            )
            target = str(record.target.get("pr_url", "-"))
            if record.stage is Stage.OBSERVED:
                state = "changed_after_verification"
                label = (
                    f"verified at sha256 {(record.observed or {}).get('body_sha256', '-')}, then "
                    f"{pr_update_words(record).changed} changed: the run stopped with code "
                    "effect-conflict and no record in conflict"
                )
                restore = (
                    "the description back to exactly the payload"
                    if "title" not in record.payload
                    else f"the PR back at its payload: {pr_update_set_text(record, back=True)}"
                )
                required = (
                    f"{restore}; or, where 'unblock' allows one, a decline of exactly this id, "
                    "which keeps the edit and runs FIX again"
                )
            context = self.effects.context
            if isinstance(context, FixContext):
                ids = [
                    r["finding_id"] for r in context.resolutions if r["pr_body_source"] is not None
                ]
                finding = ", ".join(ids)
        else:
            state = record.stage.value
            label = record.reason
            required = (
                "the controller's write, reconciled by its identity before anything is sent again"
            )
            target = _target_of(record)
        if record.action_id:
            # What 'status --action' prints: a K12 record that leaves the body alone
            # prints its title (PR #653 R1-F2).
            printed = (
                record.title
                if kind is EffectKind.PR_BODY_UPDATE and "body" not in record.payload
                else record.body
            )
            chars = len(printed)
            digest = sha256_text(printed)
            payload_command = self.cli("status", "--action", record.action_id)
        if record.stage is Stage.CONFLICT:
            required = (
                "the object the conflict names repaired or removed, so that 'unblock' finds "
                "exactly the record's object, or none"
            )
        if self.ended:
            required = ENDED_REQUIRED
        return PendingAction(
            position=record.position,
            kind=kind.value,
            action_id=record.action_id,
            performer="operator" if record.operator_performed else "controller",
            target=target,
            stage=record.stage.value,
            attempts=record.attempts,
            state=state,
            authorization=authorization,
            finding_id=finding,
            required=required,
            observed=_clip(label),
            payload_chars=chars,
            payload_sha256=digest,
            payload_command=payload_command,
            observed_at=self.at,
        )

    def new_run_steps(self, failed: bool = False) -> None:
        s = self.state
        unpushed = self.unpushed()
        keep = (
            f"; its agents work in the same worktree, so keep {unpushed} first (a branch or a "
            "tag of your own) if you want it"
            if unpushed
            else ""
        )
        if self.scheduler:
            number = s.current_issue_url.rstrip("/").rsplit("/", 1)[-1]
            self.steps.append(
                Step(
                    self.commands.scheduler("epic", "archive", s.epic_url, number),
                    f"release the issue for a fresh admission by the scheduler{keep}",
                    alternative=not failed,
                )
            )
            return
        if self.scheduler is None:
            self.steps.append(
                Step(
                    "",
                    "a new run ('run --force' replaces this one), or 'epic archive' for a "
                    f"scheduler's issue{keep}",
                    alternative=not failed,
                )
            )
            return
        self.steps.append(
            Step(
                self.cli("run", "--force", "--epic", s.epic_url, "--issue", s.current_issue_url),
                f"abandon this run for a new one; nothing on GitHub is undone{keep}",
                alternative=not failed,
            )
        )

    # -- per outcome ----------------------------------------------------------------------
    def blocked(self) -> None:
        s = self.state
        self.forbidden.append(
            self.snap(
                "resume",
                "'resume' and 'step': both refuse a BLOCKED run; only 'unblock' leaves it, "
                "and no agent runs until it has",
            )
        )
        self.pending_actions()
        self.plan_preservation()
        self.worktree_note()
        budget = step_budget_reason(s.step_count, self.policy.max_total_steps)
        if s.replan_transaction:
            self.guide = GUIDE_REPLAN
            self.forbidden.append(
                self.snap(
                    "unblock-replan",
                    "a plain 'unblock': it refuses while a replan journal is recorded, since "
                    "REVIEW is that transaction's only entry",
                )
            )
            self.preserve.append(
                self.snap(
                    "replan-journal",
                    "the replan journal and the PRs it names: inspect them; do not edit the "
                    "journal",
                )
            )
            self.steps.append(Step("", "inspect the replan journal above and the PRs it names"))
            self.new_run_steps(failed=True)
            return
        code = self.stop.code
        if self.self_deferral:
            # PR #470 R6-F1: FIX refuses this saved plan before anything else, so an
            # applied 'unblock' only leads back here; a new run is the way on.
            self.guide = GUIDE_BLOCKED
            self.forbidden.append(
                self.snap(
                    "unblock-saved-plan",
                    "a plain 'unblock' as the way on: it keeps the saved FIX plan and "
                    "re-enters FIX, which refuses that plan again before sending anything, "
                    "whatever GitHub holds",
                )
            )
            self.steps.append(Step("", diagnosis_in(code, s).remedy))
            self.new_run_steps(failed=True)
            return
        if budget:
            self.forbidden.append(
                self.conf(
                    "unblock-budget",
                    f"a plain 'unblock' while the step budget is spent ({budget}): it refuses",
                )
            )
            self.steps.append(
                Step(
                    "",
                    "raise workflow.max_total_steps in the configuration ('resume' does not "
                    "reset the count)",
                )
            )
        capped = s.review_round >= self.policy.max_review_rounds
        if code is StopReasonCode.REVIEW_ROUND_CAP and capped:
            self.forbidden.append(
                self.conf(
                    "unblock-review-cap",
                    f"a plain 'unblock' while workflow.max_review_rounds is "
                    f"{self.policy.max_review_rounds} and {s.review_round} round(s) are done: "
                    "it refuses, since the next round could never start",
                )
            )
        # A saved plan's repair comes first: its completion checks the cause before it
        # verifies any action the operator takes for a wait (PR #470 R6-F1).
        repair = self.saved_plan_repair()
        if repair:
            self.steps.append(Step("", diagnosis_in(code, s).remedy))
        if self.operator_steps():
            self.new_run_steps()
            return
        self.guide = self.guide or GUIDE_BLOCKED
        conflicts = [r for r in self.records if r.stage is Stage.CONFLICT]
        if conflicts:
            for record in conflicts:
                self.steps.append(
                    Step(
                        "",
                        f"inspect the object this conflict names ({_clip(record.reason)}): "
                        "repair or remove it if it is not the run's own; the run's own "
                        "object, misread by a controller before #327, needs no change. "
                        "After 'unblock', the phase it re-enters reconciles the record "
                        "again and blocks again on a true conflict",
                    )
                )
        elif code is StopReasonCode.STEP_BUDGET:
            if not budget:
                self.steps.append(
                    Step(
                        "",
                        "the configuration loaded allows more steps than the run has used "
                        f"(workflow.max_total_steps {self.policy.max_total_steps})",
                    )
                )
        elif code is StopReasonCode.REVIEW_ROUND_CAP and not capped:
            self.steps.append(
                Step(
                    "",
                    "inspect the open findings and the PR: the configuration loaded allows "
                    f"another round (workflow.max_review_rounds {self.policy.max_review_rounds})",
                )
            )
        elif self.k12_edited() is None:
            self.k12_maybe_edited_step()
        elif self.held_acceptance(None) is not None:
            self.issue_hold_maybe_step()
        elif not repair:
            self.steps.append(Step("", diagnosis_in(code, s).remedy))
        if code is StopReasonCode.GITHUB_CHECKS_REFUSED:
            self.steps.append(
                Step(
                    self.cli("doctor"),
                    "check what the credential may read: its 'pull request check runs "
                    "readable' row tries the merge gate's checks read",
                )
            )
        self.steps.append(
            Step(
                self.cli("status", "--live"),
                "preview the decision 'unblock' would take from GitHub now; writes nothing",
            )
        )
        self.steps.append(
            Step(
                self.plain_unblock(),
                self.unblock_text(
                    "the controller re-reads GitHub and re-enters a phase, or refuses and "
                    "the run stays BLOCKED"
                ),
            )
        )
        self.steps.append(self.resume_step())
        self.code_alternatives(code)
        self.new_run_steps()

    def unbound_ambiguity(self) -> bool:
        """Whether the stop is ANALYZE_EXECUTE's probe of PRs the run recorded none of.

        ``claim-ambiguous`` with no PR bound (:data:`CLAIM_AMBIGUOUS_UNBOUND`).
        The probe names it for two marked PRs or an unreadable marker, but
        also for a PR the controller never adopts (headed in a fork or in
        another repository, or without a readable head) and for a listing
        that failed (PR #511 R2-F1). Only the first can leave a PR that the
        operator keeps and that this run may take over, and nothing typed
        says which it is. So the plain ``unblock`` stays the step in
        sequence, right for every cause once the reason's repair is made, and
        the take-over of a kept PR is an alternative in place of it
        (:meth:`code_alternatives`), which ``unblock --take-over`` re-checks.
        """
        return self.stop.code is StopReasonCode.CLAIM_AMBIGUOUS and not self.state.current_pr_url

    def saved_plan_repair(self) -> bool:
        """Whether the stop is a saved plan's, whose repair ``unblock`` replays (R6-F1).

        ``default-branch`` with a saved ANALYZE_EXECUTE plan, or
        ``fix-plan-refused`` with a saved FIX plan: ``unblock`` keeps the plan,
        and the re-entry completes it, launching nothing, once the cause is
        repaired (:func:`diagnosis_in`).
        """
        code = self.stop.code
        if code is StopReasonCode.DEFAULT_BRANCH:
            return _saved_analyze_plan(self.effects)
        return code is StopReasonCode.FIX_PLAN_REFUSED and isinstance(
            self.effects.context, FixContext
        )

    def code_alternatives(self, code: StopReasonCode) -> None:
        """Another way out that ``unblock`` takes for this code, where it applies."""
        if self.unbound_ambiguity():
            # PR #511 R1-F1, R2-F1: the command names no PR, so which one is the
            # issue's stays the operator's decision (K11 under #414).
            self.steps.append(
                Step(
                    f"{self.cli('unblock', '--take-over')} <PR URL> --reason {_WHY}",
                    self.unblock_text(
                        "or, in place of the plain unblock, where you kept a marked PR headed "
                        "in this repository: take it over, its URL in place of <PR URL>. The "
                        "controller refuses while another PR still carries the issue's "
                        "marker, and refuses a PR headed in a fork or in another repository; "
                        "otherwise it writes this run into the kept PR's marker and reads it "
                        "back first. Then 'resume'. If another run is driving that PR, leave "
                        "the issue to that run instead"
                    ),
                    alternative=True,
                )
            )
        if code is StopReasonCode.PR_OWNER:
            bound = (
                f" (the run is bound to {self.state.current_pr_url})"
                if self.state.current_pr_url
                else ""
            )
            self.steps.append(
                Step(
                    f"{self.cli('unblock', '--take-over')} <PR URL> --reason {_WHY}",
                    self.unblock_text(
                        "or, if this run should drive the PR the reason names, take it over "
                        f"in place of the plain unblock{bound}: the controller writes this run "
                        "into its marker and reads it back first; then 'resume'"
                    ),
                    alternative=True,
                )
            )
        rereview = code in (
            StopReasonCode.REVIEW_STAGNATION,
            StopReasonCode.REVIEW_FAILURE_CLASS_RECURRING,
        ) or (code is StopReasonCode.AGENT_BLOCKED and self.unsaved_fix_candidate())
        if rereview and self.state.open_findings:
            self.steps.append(
                Step(
                    f"{self.cli('unblock', '--rereview', '--reason')} {_WHY}",
                    self.unblock_text(
                        "or, if the findings were resolved outside the repository, a fresh "
                        "review round in place of another fixer launch (none is marked "
                        "resolved); then 'resume'"
                    ),
                    alternative=True,
                )
            )

    # -- what waits for the operator (K9, K10, K12) ---------------------------------------
    def k12_edited(self, record: EffectRecord | None = None) -> bool | None:
        """Whether the run stopped on a verified PR body update edited since (PR #470 R1-F5).

        A verified K12 stays observed, and FIX reads its body again before each
        later write: one that no longer holds the payload blocks with
        ``effect-conflict`` and no record in conflict. ``True`` when the saved
        code says so, ``False`` when it says otherwise or no verified update is
        in the plan, ``None`` when no code was saved (a stop before protocol
        16), so only a live read can tell.
        """
        record = record or self.observed_update()
        if record is None or self.stop.outcome is not StopOutcome.BLOCKED:
            return False
        if any(r.stage is Stage.CONFLICT for r in self.records):
            return False
        if self.stop.code is StopReasonCode.UNKNOWN:
            return None
        return self.stop.code is StopReasonCode.EFFECT_CONFLICT

    def observed_update(self) -> EffectRecord | None:
        return next(
            (
                r
                for r in self.records
                if r.kind is EffectKind.PR_BODY_UPDATE and r.stage is Stage.OBSERVED
            ),
            None,
        )

    def issue_held(self, record: EffectRecord) -> bool | None:
        """Whether the run stopped on an authorized K9 its issue holds (PR #470 R3-F3).

        FIX holds an acceptance comment that is authorized (by the policy, or
        by an approval of exactly its id) only while the run's issue does not
        qualify: it is closed, or not in the run's repository
        (:func:`~autoforge.effects.decide_acceptance`), and it blocks with
        ``acceptance-action`` then. So the saved code, on the plan's first
        record not observed, proves that hold as of the stop; which of the two
        conditions it was, and whether it still holds, nothing typed says.
        ``True`` when the code says so, ``None`` when no code was saved,
        ``False`` otherwise.
        """
        if (
            record.kind is not EffectKind.ACCEPTANCE_COMMENT
            or not record.authorized
            or record.stage not in (Stage.INTENDED, Stage.ATTEMPTED)
            or self.stop.outcome is not StopOutcome.BLOCKED
            or unverified_before(self.records, record)
        ):
            return False
        if self.stop.code is StopReasonCode.UNKNOWN:
            return None
        return self.stop.code is StopReasonCode.ACCEPTANCE_ACTION

    def held_acceptance(self, held: bool | None) -> EffectRecord | None:
        """The plan's K9 whose :meth:`issue_held` is ``held``, or ``None``."""
        return next((r for r in self.records if self.issue_held(r) is held), None)

    def waits(self, record: EffectRecord) -> bool:
        """Whether ``record`` waits for the operator before the plan can go on."""
        if record.kind is EffectKind.OPERATOR_COMMENT:
            return record.stage is not Stage.OBSERVED
        if record.kind in (EffectKind.ACCEPTANCE_COMMENT, EffectKind.PR_BODY_UPDATE):
            if record.stage is Stage.CONFLICT:
                return True
            if record.stage is Stage.INTENDED and not record.authorized:
                return True
        if record.kind is EffectKind.ACCEPTANCE_COMMENT:
            return self.issue_held(record) is True
        if record.kind is EffectKind.PR_BODY_UPDATE and record.stage is Stage.OBSERVED:
            return self.k12_edited(record) is True
        return False

    def operator_steps(self) -> bool:
        """The steps of the plan's first wait for the operator; whether the plan waits.

        A plan is driven in order, and an ``unblock`` that is applied leaves
        BLOCKED at once: a second ``unblock`` is refused, and so is any
        command named for a later stop. So the steps are one sequence, for the
        first record that waits (every pending operator action with it, since
        FIX verifies them together, and the bindings in one ``unblock``), up to
        the ``resume`` that continues the run; a record that waits after it is
        the next stop's, which ``status`` then shows (PR #470 R1-F2). Every
        waiting record still gets its forbidden claims.
        """
        waiting = [r for r in self.records if self.waits(r)]
        if not waiting:
            return False
        for record in waiting:
            self.forbid_for(record)
        first = waiting[0]
        if first.kind is EffectKind.OPERATOR_COMMENT:
            group = [r for r in waiting if r.kind is EffectKind.OPERATOR_COMMENT]
            self.operator_action_steps(group)
        elif first.kind is EffectKind.ACCEPTANCE_COMMENT:
            group = [first]
            self.acceptance_steps(first)
        else:
            group = [first]
            self.pr_body_steps(first)
        later = [r.action_id for r in waiting if r.position not in {g.position for g in group}]
        if later:
            self.steps.append(
                Step(
                    self.cli("status"),
                    f"then, if the run stops again on {', '.join(later)}, which wait after "
                    "these, read that stop's own steps here: none of its commands applies "
                    "before",
                )
            )
        return True

    def forbid_for(self, record: EffectRecord) -> None:
        action = record.action_id
        if record.kind is EffectKind.OPERATOR_COMMENT:
            self.forbidden.append(
                self.snap(
                    f"approve-{action}",
                    f"'unblock --approve-action {action}': the operator performs an "
                    "operator action, and nothing approves it",
                )
            )
            if record.stage is Stage.CONFLICT:
                self.forbidden.append(
                    self.snap(
                        f"bind-{action}",
                        f"'unblock --bind-evidence {action}': it is in conflict, which is "
                        "repaired, never bound over",
                    )
                )
            return
        if record.stage is Stage.INTENDED and not record.authorized:
            self.forbidden.append(
                self.snap(
                    f"stale-{action}",
                    f"an approval of any id but {action}: an approval names exactly this "
                    "record's id, and an id the record does not hold is refused",
                )
            )
        approvable = (
            (Stage.INTENDED, Stage.CONFLICT)
            if record.kind is EffectKind.PR_BODY_UPDATE
            else (Stage.INTENDED,)
        )
        if (
            not record.authorized
            and record.stage in approvable
            and not self.approvals_allowed(record)
        ):
            # 'unblock' refuses the approval under 'off' (PR #470 R2-F2, R3-F1).
            what = (
                "a PR description update"
                if record.kind is EffectKind.PR_BODY_UPDATE
                else "an acceptance action"
            )
            self.forbidden.append(
                self.conf(
                    f"approve-{action}",
                    f"'unblock --approve-action {action}': {self.approval_setting(record)} is "
                    f"off, and 'unblock' records no approval of {what} while it is",
                )
            )
        if self.issue_held(record) is True:
            # Authorized: 'unblock' finds no acceptance action awaiting the
            # operator, and refuses an approval or a decline of it (PR #470 R3-F3).
            for verb in ("approve", "decline"):
                self.forbidden.append(
                    self.snap(
                        f"{verb}-{action}",
                        f"'unblock --{verb}-action {action}': it needs {_granted(record)}, so "
                        "'unblock' finds no acceptance action awaiting the operator and refuses "
                        "it",
                    )
                )
        if record.kind is EffectKind.PR_BODY_UPDATE:
            refusal = self.pr_body_decline_refusal(record)
            if refusal:
                self.forbidden.append(
                    self.snap(f"decline-{action}", f"'unblock --decline-action {action}' {refusal}")
                )

    def approvals_allowed(self, record: EffectRecord) -> bool:
        """Whether ``unblock`` records an approval of ``record``'s kind under this configuration."""
        if record.kind is EffectKind.PR_BODY_UPDATE:
            return self.policy.pr_body_approvals
        return self.policy.acceptance_approvals

    @staticmethod
    def approval_setting(record: EffectRecord) -> str:
        """The configuration key that gates an approval of ``record``'s kind."""
        if record.kind is EffectKind.PR_BODY_UPDATE:
            return "safety.pr_body_updates"
        return "safety.acceptance_actions"

    def declines_left(self) -> int:
        """How many more declines ``unblock`` records in the round: 0 when none.

        Every id one ``unblock --decline-action`` names counts, and a command
        naming more than this is refused whole (PR #470 R5-F1).
        """
        return self.state.decline_room()

    def pr_body_decline_refusal(self, record: EffectRecord) -> str:
        """Why ``unblock`` refuses to decline ``record`` now, or "" (#423, PR #467)."""
        ahead = ", ".join(r.action_id for r in unverified_before(self.records, record))
        if ahead:
            return f"until {ahead} is verified: it is refused"
        if record.stage is Stage.OBSERVED and any(
            r.attempts or r.stage is not Stage.INTENDED for r in self.records[record.position + 1 :]
        ):
            return (
                "while a later write of its plan is out: it is refused, since dropping the "
                "plan would abandon that write"
            )
        if not self.declines_left():
            return f"while {self.declines_full()}: it is refused"
        return ""

    def declines_full(self) -> str:
        """That the round being fixed holds as many declines as ``unblock`` records."""
        return (
            f"review round {self.state.review_round} already records "
            f"{self.state.round_declines()} declined actions (acceptance, operator and PR "
            "description actions together), the most the controller keeps for one round"
        )

    def operator_action_steps(self, records: list[EffectRecord]) -> None:
        """K10: post (or bind) every pending action, then one unblock (PR #470 R1-F2).

        A ``--bind-evidence`` that is applied re-enters FIX at once, and FIX
        verifies every pending action then: the bound ones by their binding,
        the posted ones on their targets. So the bindings go in one command, in
        place of the plain unblock, after every other action is posted; one
        bind per command would leave the second refused.
        """
        self.guide = GUIDE_WAITS
        # A comment already bound, and not found wrong by FIX, is left in place.
        bindable = [
            r for r in records if r.stage is Stage.INTENDED and (r.binding is None or r.reason)
        ]
        for record in records:
            action = record.action_id
            target = record.target["issue_url"]
            read = self.cli("status", "--action", action)
            self.steps.append(Step(read, f"read the exact payload of {action}"))
            if record.stage is Stage.CONFLICT:
                self.steps.append(
                    Step(
                        "",
                        f"repair the comment(s) on {target} its conflict names, so that at most "
                        f"one carries its marker and that one holds exactly the payload "
                        f"({_clip(record.reason)})",
                    )
                )
                continue
            if record.binding is not None and not record.reason:
                self.steps.append(
                    Step(
                        "",
                        f"leave the comment bound as its evidence in place and unchanged "
                        f"({record.binding['comment_url']}); FIX verifies it",
                    )
                )
                continue
            self.steps.append(
                Step(
                    f"{read} | gh issue comment {target} --body-file -",
                    f"post it on {target} yourself (the controller never does), unless you "
                    "bind an earlier comment as its evidence in the unblock below",
                )
            )
        self.steps.append(
            Step(
                self.plain_unblock(),
                self.unblock_text(
                    "once every action above is posted (or its bound comment is in place): "
                    "FIX then verifies each on GitHub and completes the plan"
                ),
            )
        )
        if bindable:
            pairs = "".join(f" --bind-evidence {r.action_id} <comment URL>" for r in bindable)
            self.steps.append(
                Step(
                    f"{self.cli('unblock')}{pairs} --reason {_WHY}",
                    self.unblock_text(
                        "or, in place of that unblock, bind comments already on the targets "
                        "as the evidence of the actions you did not post, all in this one "
                        "command (drop the pair of each action you posted): a bind that is "
                        "applied leaves BLOCKED at once, so a second unblock would be refused"
                    ),
                    alternative=True,
                )
            )
        self.steps.append(self.resume_step())
        conflicts = [r.action_id for r in records if r.stage is Stage.CONFLICT]
        if conflicts:
            # 'unblock' refuses every decline of the plan's operator actions while
            # one is in conflict, repaired on GitHub or not (PR #470 R3-F2).
            names = ", ".join(conflicts)
            self.forbidden.append(
                self.snap(
                    "decline-operator-actions",
                    f"'unblock --decline-action' of any operator action of the plan: {names} "
                    "is in conflict, which is repaired, never declined; 'unblock' refuses "
                    "every decline while the saved record is in conflict, even once its comment "
                    "is repaired or removed. The plain unblock of the next steps clears that "
                    "record once the conflict no longer reproduces, and a later stop on these "
                    "actions offers the decline again",
                )
            )
        elif not self.declines_left():
            self.forbidden.append(
                self.snap(
                    "decline-operator-actions",
                    f"'unblock --decline-action' of any operator action of the plan: "
                    f"{self.declines_full()}, so 'unblock' refuses every decline; post the "
                    "payloads or bind evidence instead",
                )
            )
        else:
            # Each id named counts against the round's bound, and the pending
            # actions not named are withdrawn with them, uncounted: so name no
            # more than the round has room for (PR #470 R5-F1).
            room = self.declines_left()
            named, withdrawn = records[:room], records[room:]
            declines = [a for r in named for a in ("--decline-action", r.action_id)]
            how = "FIX runs the fixer again; then 'resume'"
            if withdrawn:
                how = (
                    f"review round {self.state.review_round} records "
                    f"{self.state.round_declines()} declined actions and 'unblock' records at "
                    f"most {MAX_DECLINES_PER_ROUND}, so this declines only "
                    f"{', '.join(r.action_id for r in named)} and withdraws "
                    f"{', '.join(r.action_id for r in withdrawn)} with it, uncounted and not "
                    f"declined (the fixer may ask for a withdrawn action again); {how}"
                )
            self.steps.append(
                Step(
                    f"{self.cli('unblock', *declines, '--reason')} {_WHY}",
                    self.unblock_text(f"or withdraw them all in place of the steps above: {how}"),
                    alternative=True,
                )
            )

    def approval_steps(self, record: EffectRecord, do_it_yourself: str, by_hand: str = "") -> None:
        """An approval of exactly ``record``'s id, or ``do_it_yourself`` and a plain unblock.

        ``by_hand`` is the command that does it yourself, "" when none is
        exact. Under ``off`` the approval is neither named nor possible
        (PR #470 R2-F2, R3-F1): doing it yourself is the way on, and the
        configuration change that makes the approval possible again is the
        alternative, which names no approval before ``status`` can.
        """
        action = record.action_id
        read = self.cli("status", "--action", action)
        self.steps.append(Step(read, f"read the exact payload of {action}"))
        setting = self.approval_setting(record)
        if not self.approvals_allowed(record):
            self.steps.append(
                Step(
                    by_hand,
                    f"{do_it_yourself} yourself: {setting} is off, so it cannot be approved",
                )
            )
            self.steps.append(
                Step(
                    self.plain_unblock(),
                    self.unblock_text(
                        "then a plain unblock: FIX adopts it and completes the plan with no "
                        "fixer launched"
                    ),
                )
            )
            self.steps.append(self.resume_step())
            self.steps.append(
                Step(
                    self.cli("status"),
                    f"or, in place of the steps above, set {setting} to 'approve' in the "
                    f"configuration first: 'status' then names the approval of exactly {action}",
                    alternative=True,
                )
            )
            return
        eligible = (
            f", while {record.target.get('issue_url', '-')} is open in the run's repository "
            "('unblock' refuses the approval otherwise)"
            if record.kind is EffectKind.ACCEPTANCE_COMMENT
            else ""
        )
        self.steps.append(
            Step(
                f"{self.cli('unblock', '--approve-action', action, '--reason')} {_WHY}",
                self.unblock_text(
                    f"approve exactly this action{eligible}; 'resume' then publishes it"
                ),
            )
        )
        self.steps.append(
            Step(
                self.plain_unblock(),
                self.unblock_text(
                    f"or {do_it_yourself} yourself first, then this plain unblock in place of "
                    "the approval"
                ),
                alternative=True,
            )
        )
        self.steps.append(self.resume_step())

    def acceptance_steps(self, record: EffectRecord) -> None:
        self.guide = GUIDE_WAITS
        if record.stage is Stage.CONFLICT:
            self.steps.append(
                Step(
                    "",
                    f"repair or remove the comment(s) the conflict names: {_clip(record.reason)}",
                )
            )
            self.steps.append(Step(self.plain_unblock(), self.unblock_text("then a plain unblock")))
            self.steps.append(self.resume_step())
            return
        if record.authorized:
            self.issue_hold_steps(record)
            return
        issue = record.target["issue_url"]
        self.approval_steps(
            record,
            f"post exactly that payload on {issue}",
            f"{self.cli('status', '--action', record.action_id)} | gh issue comment {issue} "
            "--body-file -",
        )
        if self.declines_left():
            self.steps.append(
                Step(
                    f"{self.cli('unblock', '--decline-action', record.action_id, '--reason')} "
                    f"{_WHY}",
                    self.unblock_text(
                        "or decline it in place of the steps above: FIX runs the fixer again; "
                        "then 'resume'"
                    ),
                    alternative=True,
                )
            )

    def eligibility_text(self, record: EffectRecord) -> str:
        """What makes the run's issue qualify for ``record`` again, and why it must."""
        issue = record.target["issue_url"]
        repository = self.state.repository or "the run's repository"
        return (
            f"reopen {issue} if it is closed, or move it back into {repository} if it left "
            f"it (the reason says which): FIX publishes {record.action_id}'s comment, or "
            "adopts its exact payload already there, only while the issue is open in "
            f"{repository}"
        )

    def issue_hold_steps(self, record: EffectRecord) -> None:
        """An authorized K9 held by its issue's eligibility (PR #470 R3-F3).

        Nothing of the operator's authorization is missing, and nothing
        approves or declines it: what is missing is the issue's eligibility,
        and a plain unblock before the issue qualifies again re-enters FIX,
        which stops on the same hold. Neither the snapshot nor the live
        preview (which re-enters FIX on the saved plan without reading the
        issue) says whether it qualifies now, so that is unknown.
        """
        action = record.action_id
        issue = record.target["issue_url"]
        repository = self.state.repository or "the run's repository"
        self.proven.append(
            self.snap(
                f"held-{action}",
                f"the run stopped on {action}, which needs {_granted(record)}; FIX holds an "
                f"authorized acceptance comment only while the run's issue {issue} is closed "
                f"or not in {repository}",
            )
        )
        self.unknown.append(
            Claim(
                f"eligible-{action}",
                f"whether {issue} is open in {repository} now: the state records no typed "
                "reason for which condition held it, and 'status --live' previews 'unblock', "
                "which re-enters FIX on the saved plan without reading the issue",
                Freshness.UNKNOWN,
                None,
            )
        )
        self.steps.append(Step("", self.eligibility_text(record)))
        self.steps.append(
            Step(
                self.plain_unblock(),
                self.unblock_text(
                    f"once {issue} is open in {repository} again: FIX publishes or adopts the "
                    "comment and completes the plan with no fixer launched; before that, the "
                    "FIX it re-enters stops again on the same hold"
                ),
            )
        )
        self.steps.append(self.resume_step())

    def issue_hold_maybe_step(self) -> None:
        """An authorized K9 first in the plan, a stop saved with no code: maybe its issue."""
        record = self.held_acceptance(None)
        assert record is not None
        issue = record.target["issue_url"]
        self.steps.append(
            Step(
                "",
                f"no code says why the run stopped; if the reason says {issue} is closed or "
                f"not in the run's repository, {record.action_id} is authorized "
                f"and held by that alone: {self.eligibility_text(record)}, before the "
                "unblock below (a FIX it re-enters before stops again on the same hold). "
                "Otherwise read the reason and the run's log",
            )
        )

    def pr_body_steps(self, record: EffectRecord) -> None:
        action = record.action_id
        self.guide = GUIDE_PR_BODY
        payload = self.cli("status", "--action", action)
        if record.stage is Stage.OBSERVED:
            # PR #470 R1-F5: verified, then edited; FIX never writes over the edit.
            digest = (record.observed or {}).get("body_sha256", "-")
            verified = (
                f"which the controller verified as the PR's description (sha256 {digest})"
                if "body" in record.payload
                else "the title the controller verified on the PR, its description then at "
                f"sha256 {digest},"
            )
            self.steps.append(
                Step(payload, f"read the payload of {action}, {verified} before it was edited")
            )
            self.steps.append(
                Step(
                    "",
                    f"{pr_update_set_text(record, back=True)} (GitHub keeps the edit in its "
                    "history)",
                )
            )
            self.steps.append(
                Step(
                    self.plain_unblock(),
                    self.unblock_text("FIX then completes the plan with no fixer launched"),
                )
            )
            self.steps.append(self.resume_step())
        elif record.stage is Stage.CONFLICT and record.authorized:
            self.steps.append(Step(payload, f"read the exact payload of {action}"))
            self.steps.append(
                Step(
                    "",
                    f"put {k12_base_text(record)}, or {pr_update_set_text(record)}",
                )
            )
            self.steps.append(Step(self.plain_unblock(), self.unblock_text("then a plain unblock")))
            self.steps.append(self.resume_step())
        elif record.stage is Stage.CONFLICT:
            self.unapproved_conflict_steps(record)
        else:
            self.approval_steps(record, pr_update_set_text(record))
        if not self.pr_body_decline_refusal(record):
            self.steps.append(
                Step(
                    f"{self.cli('unblock', '--decline-action', action, '--reason')} {_WHY}",
                    self.unblock_text(
                        f"or keep {pr_update_words(record).as_is} and decline the update in "
                        "place of the steps above: FIX runs the fixer again over the PR; then "
                        "'resume'"
                    ),
                    alternative=True,
                )
            )

    def unapproved_conflict_steps(self, record: EffectRecord) -> None:
        """K12 in conflict before any approval of it was recorded (PR #470 R2-F2).

        A description put back to the plan's base leaves the update awaiting
        approval, which a plain ``unblock`` refuses: only the exact payload is
        adopted without one. So the plain path is the payload's, and the base's
        is the approval of exactly this id, offered only where ``unblock``
        records one (not under ``safety.pr_body_updates: off``).
        """
        action = record.action_id
        base = k12_base_text(record)
        self.steps.append(
            Step(self.cli("status", "--action", action), f"read the exact payload of {action}")
        )
        self.steps.append(Step("", pr_update_set_text(record)))
        self.steps.append(
            Step(
                self.plain_unblock(),
                self.unblock_text(
                    "then a plain unblock: FIX adopts it and completes the plan with no fixer "
                    "launched (over any other description it stays BLOCKED: the update was "
                    "never approved)"
                ),
            )
        )
        self.steps.append(self.resume_step())
        if not self.policy.pr_body_approvals:
            self.steps.append(
                Step(
                    self.cli("status"),
                    "or, in place of the steps above, set safety.pr_body_updates to 'approve' in "
                    "the configuration first: 'status' then names the approval of exactly "
                    f"{action}, to give once you put {base}",
                    alternative=True,
                )
            )
            return
        self.steps.append(
            Step(
                f"{self.cli('unblock', '--approve-action', action, '--reason')} {_WHY}",
                self.unblock_text(
                    f"or, in place of the steps above, put {base} and then approve exactly "
                    "this action: FIX writes the payload over that base and completes the plan; "
                    "then 'resume'"
                ),
                alternative=True,
            )
        )

    def k12_maybe_edited_step(self) -> None:
        """A verified update, a stop saved with no code: what a live read would tell."""
        record = self.observed_update()
        assert record is not None
        action = record.action_id
        decline = (
            ""
            if self.pr_body_decline_refusal(record)
            else (
                f", or keep the edit and decline it ("
                f"{_command_line(self.cli('unblock', '--decline-action', action, '--reason'))} "
                f"{_WHY})"
            )
        )
        # The commands are in the text, which the human block puts on one line:
        # spelled as a step's command is, so their bytes survive (PR #470 R5-F2).
        payload = _command_line(self.cli("status", "--action", action))
        self.steps.append(
            Step(
                "",
                f"no code says why the run stopped; if 'status --live' says "
                f"{pr_update_words(record).changed} changed after the controller verified "
                f"{action}: "
                f"{pr_update_set_text(record, f'its payload ({payload})', back=True)} and unblock"
                f"{decline}. "
                "Otherwise read the reason and the run's log",
            )
        )

    def failed(self) -> None:
        self.guide = GUIDE_STOPPED
        self.forbidden.append(
            self.snap(
                "unblock",
                "'unblock' and 'resume': FAILED has no outgoing edge; 'unblock' refuses every "
                "phase but BLOCKED",
            )
        )
        self.pending_actions()
        self.plan_preservation()
        self.worktree_note()
        self.steps.append(Step("", diagnosis_in(self.stop.code, self.state).remedy))
        self.new_run_steps(failed=True)

    def in_progress(self) -> None:
        s = self.state
        self.guide = GUIDE_RESUME
        self.not_unblockable()
        self.pending_actions()
        self.plan_preservation()
        if s.phase not in (Phase.INITIALIZING, Phase.READY_FOR_MERGE):
            self.worktree_note()
        budget = step_budget_reason(s.step_count, self.policy.max_total_steps)
        text = (
            f"re-enters {s.phase.value}: its entry reconciles with GitHub before any agent "
            "is launched"
        )
        if self.records:
            text += (
                ", and a record whose outcome is not known is reconciled by its identity "
                "before anything is sent again"
            )
        if s.phase is Phase.MERGE:
            text += "; MERGE runs only with safety.allow_merge: true and --allow-merge"
        if budget:
            text += f"; but the step budget is spent ({budget}), so the next step blocks"
        self.steps.append(self.resume_step(text))

    def ready_for_merge(self) -> None:
        s = self.state
        self.guide = GUIDE_READY
        self.not_unblockable()
        self.steps.append(
            Step(
                "",
                f"merge {s.current_pr_url or 'the PR'} by hand on GitHub (and close its issue "
                "if the merge does not)",
            )
        )
        # 'resume' refuses a run pinned to a removed mode, so only the hand merge stands.
        if self.scheduler is False and not self.stop.abandoned:
            gate = "true" if self.policy.allow_merge else "false"
            self.steps.append(
                Step(
                    self.cli("resume", "--allow-merge"),
                    "or let the controller merge after its own pre-merge verification: only "
                    f"with safety.allow_merge: true (the configuration loaded says {gate})",
                    alternative=True,
                )
            )

    def handoff(self) -> None:
        s = self.state
        self.guide = GUIDE_SCHEDULER
        self.not_unblockable()
        number = s.current_issue_url.rstrip("/").rsplit("/", 1)[-1]
        self.steps.append(
            Step(
                self.commands.scheduler("epic", "resume", s.epic_url),
                f"the scheduler continues {s.phase.value} (its workers never execute it)",
            )
        )
        self.steps.append(
            Step(
                self.commands.scheduler("epic", "archive", s.epic_url, number),
                "or release the issue for a fresh admission",
                alternative=True,
            )
        )
