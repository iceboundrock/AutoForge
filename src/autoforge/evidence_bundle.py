"""The bounded offline evidence bundle of a saved stop (#662, ADR 0012 D8, D13).

``status`` renders a stop for the operator of the machine it happened on: its
recovery package (:mod:`autoforge.recovery_package`) holds commands, local
paths and prose, some of which quotes GitHub, a command or an agent. This
module projects the same stop into a document that can leave that context:
typed facts only, each with a stable id, where it was read, which view it is
of, how fresh it is and whether it is there at all.

It is built from one strictly loaded state and the package made from it, and
reads nothing else. A bundle is made for a saved ``BLOCKED`` or ``FAILED``
alone (D13.3); any other state is refused, as is a package that was not built
from the state it is given with (every field of it, by digest) or whose
pending actions are not the ones that state's records give.

What may appear is an allow-list. Every value is a number, a boolean, a word
of a closed vocabulary, or an identity in its one strict shape (a SHA, a
canonical GitHub URL, a branch name of plain characters, a time). A value of
any other shape is ``withheld`` with the reason, never repaired: a clipped or
redacted identity would name something else. The one sentence a bundle holds
is the controller's own fixed text for the stop's code.

Text the state saves (``block_reason``, a finding, a conflict's reason, an
operator's reason) is left out whole, because nothing saved says who wrote
each part of it (D13.9). So ``excerpts``, the section kept apart for such
text, is always empty, and ``omissions`` counts what was left out and says
why. No reason code is ever read from a text.

The encoding is canonical (sorted keys, ASCII, no whitespace) and carries no
clock of its own, so identical inputs give identical bytes and one digest.

Evidence, never authorization: nothing that decides a phase, a write or a
permission imports this module (``tests/test_evidence_bundle.py``).

Pure: no I/O, no clock, no GitHub, no state write.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum

from .auto_recovery import RecoveryJournal
from .effects import EffectKind, EffectRecord, PhaseEffects, Stage
from .errors import ConfigurationError, StateError
from .evidence import canonical_json
from .recovery_package import (
    CLAIM_AMBIGUOUS_UNBOUND,
    REPLAN_POLICY_REFUSED,
    Claim,
    Freshness,
    Policy,
    RecoveryPackage,
    diagnosis_of,
    pending_of,
    snapshot_digest,
)
from .redaction import bounded_redacted, redact, redact_obj
from .sandbox_pin import SandboxPin
from .state import AutoForgeState
from .stop_classification import StopClassification, StopReasonCode, classify_state
from .transitions import Phase, issue_settlement
from .validation import parse_comment_url, parse_issue_url, parse_pr_url, parse_review_url

SCHEMA = "autoforge.evidence-bundle/1"

AUTHORITY = "none: evidence about a saved stop, never a permission or an instruction"

#: The longest canonical encoding of a bundle. The bounds below keep every
#: bundle under it (``tests/test_evidence_bundle.py`` builds the largest);
#: one over it is refused, never cut.
MAX_BUNDLE_CHARS = 128 * 1024
#: The longest identity (a URL, a branch name); a longer one is withheld.
MAX_IDENTITY_CHARS = 300
#: The longest fixed text; clipped after it is redacted.
MAX_TEXT_CHARS = 1000
#: The most effect records shown. Those not observed come first.
MAX_EFFECTS = 32
#: The most claim keys shown of each of the package's lists.
MAX_CLAIMS = 32
_MAX_INT = 2**63 - 1

Value = str | int | bool | tuple[str, ...] | None


class View(Enum):
    """What a fact is about: the run as saved, GitHub as read now, or the bounds in force."""

    SAVED = "saved"
    CURRENT = "current"
    CONFIGURATION = "configuration"


class Availability(Enum):
    """Whether a fact's value is there; every value but ``AVAILABLE`` has a ``reason``."""

    AVAILABLE = "available"
    #: The source was read and holds nothing.
    ABSENT = "absent"
    #: Nothing read says: the source was not read, or a typed fact leaves it open.
    UNKNOWN = "unknown"
    #: The source holds a value that is not in the fact's shape, so it is not shown.
    WITHHELD = "withheld"


@dataclass(frozen=True)
class Fact:
    """One typed fact. ``id`` is stable: the same question has the same id in every bundle."""

    id: str
    value: Value
    source: str
    view: View
    freshness: Freshness
    observed_at: str | None
    availability: Availability = Availability.AVAILABLE
    reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "value": list(self.value) if isinstance(self.value, tuple) else self.value,
            "source": self.source,
            "view": self.view.value,
            "freshness": self.freshness.value,
            "observed_at": self.observed_at,
            "availability": self.availability.value,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Omission:
    """What a source held that the bundle leaves out: how many items, and why."""

    source: str
    reason: str
    count: int

    def as_dict(self) -> dict[str, object]:
        return {"source": self.source, "reason": self.reason, "count": self.count}


@dataclass(frozen=True)
class EvidenceBundle:
    """One stop's bundle; see the module docstring."""

    facts: tuple[Fact, ...]
    omissions: tuple[Omission, ...]

    def as_dict(self) -> dict[str, object]:
        """The document, every string of it redacted once more after assembly."""
        document = redact_obj(
            {
                "schema": SCHEMA,
                "authority": AUTHORITY,
                "facts": [f.as_dict() for f in self.facts],
                # D13.9: no saved text's provenance is established, so no source exists.
                "excerpts": [],
                "omissions": [o.as_dict() for o in self.omissions],
            }
        )
        assert isinstance(document, dict)
        return document

    def canonical(self) -> str:
        """The bundle's one encoding: printable ASCII on one line."""
        return canonical_json(self.as_dict())

    @property
    def digest(self) -> str:
        """SHA-256 over :meth:`canonical`, which cannot hold it."""
        return hashlib.sha256(self.canonical().encode("ascii")).hexdigest()


# -- omission reasons ----------------------------------------------------------------------

FREE_TEXT = "free_text"  # prose whose provenance nothing saved establishes (D13.9)
RAW_OUTPUT = "raw_output"  # a command's or an agent's output
LOCAL_PATHS = "local_paths"  # names places on the operator's machine
PAYLOAD = "payload"  # the text of a write
COMMANDS = "commands"  # a command line; 'status' prints them, for its own checkout
NOT_ALLOWLISTED = "not_allowlisted"  # held by the source, no fact here
OVER_LIMIT = "over_limit"  # past the bound on how many are listed

#: The state fields a fact is made from (:class:`_Projection`).
PROJECTED_FIELDS = frozenset(
    {
        "protocol_version",
        "run_id",
        "repository",
        "epic_url",
        "current_issue_url",
        "current_pr_url",
        "current_branch",
        "phase",
        "review_round",
        "reviewed_pr_url",
        "reviewed_head_sha",
        "reviewed_base_ref",
        "reviewed_merge_base_sha",
        "current_head_sha",
        "current_base_ref",
        "current_merge_base_sha",
        "last_review_comment_url",
        "last_review_result",
        "execution_attempt",
        "step_count",
        "attempt",
        "stop_code",
        "sandbox_pin",
        "validation_attempt",
        "review_evidence",
        "review_certificate",
        "updated_at",
    }
)
#: Fields a fact is made from whose text or detail is left out as well.
PARTIAL_FIELDS: Mapping[str, str] = {
    "block_reason": FREE_TEXT,
    "open_findings": FREE_TEXT,
    "unblock_history": FREE_TEXT,
    "effect_records": PAYLOAD,
    "auto_recovery": PAYLOAD,
    "validation_records": RAW_OUTPUT,
    "replan_transaction": FREE_TEXT,
}
#: Every other field, and why no fact is made from it. A new state field is in
#: one of the three tables or a test fails.
OMITTED_FIELDS: Mapping[str, str] = {
    "controller_version": NOT_ALLOWLISTED,
    "prompt_version": NOT_ALLOWLISTED,
    "mode": NOT_ALLOWLISTED,
    "last_review_needs_fix": NOT_ALLOWLISTED,
    "prior_findings": FREE_TEXT,
    "last_fix_resolutions": FREE_TEXT,
    "partial_fix": FREE_TEXT,
    "delivered_reply": RAW_OUTPUT,
    "acceptance_outcomes": FREE_TEXT,
    "pr_body_outcomes": FREE_TEXT,
    "operator_comment_outcomes": FREE_TEXT,
    "review_history": NOT_ALLOWLISTED,
    "verification_failures": RAW_OUTPUT,
    "escalation_count": NOT_ALLOWLISTED,
    "superseded_prs": NOT_ALLOWLISTED,
    "premerge_verified_head_sha": NOT_ALLOWLISTED,
    "premerge_verified_commands": COMMANDS,
    "merged_since_epic_update": NOT_ALLOWLISTED,
    "counted_merged_prs": NOT_ALLOWLISTED,
    "next_issue_rejections": FREE_TEXT,
    "entry_observation": NOT_ALLOWLISTED,
    "completion_context": PAYLOAD,
    "launch_label": NOT_ALLOWLISTED,
    "launch_seq": NOT_ALLOWLISTED,
    "config_fingerprint": LOCAL_PATHS,
    "producer_validation_failure": NOT_ALLOWLISTED,
    "validation_override_seq": NOT_ALLOWLISTED,
    "created_at": NOT_ALLOWLISTED,
}

# -- the shapes a value may have -------------------------------------------------------------

#: A value in its shape, or ``None`` and the reason it is withheld.
Checked = tuple[Value, str]
Check = Callable[[object], Checked]

_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]*")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:\+00:00|Z)"
)
_WORD = re.compile(r"[a-z][a-z_]{0,63}")
_ACTION_ID = re.compile(r"[ABX]-[0-9a-f]{16}")

_NOT_THE_SHAPE = "not_the_expected_shape"


def _identity(found: str) -> Checked:
    if len(found) > MAX_IDENTITY_CHARS:
        return None, "too_long"
    if redact(found) != found:
        return None, "credential_shaped"
    return found, ""


def _matching(pattern: re.Pattern[str]) -> Check:
    def check(value: object) -> Checked:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return None, _NOT_THE_SHAPE
        return _identity(value)

    return check


def _one_of(words: frozenset[str]) -> Check:
    def check(value: object) -> Checked:
        return (value, "") if isinstance(value, str) and value in words else (None, _NOT_THE_SHAPE)

    return check


def _url(*parsers: Callable[[str], object]) -> Check:
    """The canonical form of a GitHub URL one of ``parsers`` reads: no user, query or port."""

    def check(value: object) -> Checked:
        for parse in parsers:
            try:
                return _identity(str(getattr(parse(str(value)), "canonical", "")))
            except ConfigurationError:
                continue
        return None, _NOT_THE_SHAPE

    return check


def _count(value: object) -> Checked:
    if isinstance(value, bool) or not isinstance(value, int):
        return None, _NOT_THE_SHAPE
    return (value, "") if 0 <= value <= _MAX_INT else (None, "out_of_range")


def _ref(value: object) -> Checked:
    """A branch name of plain characters: git admits more, and Markdown or a terminal reads it."""
    if isinstance(value, str) and ".." in value:
        return None, _NOT_THE_SHAPE
    return _matching(_REF)(value)


_sha = _matching(_SHA)
_sha256 = _matching(_SHA256)
_time = _matching(_TIME)
_word = _matching(_WORD)
_name = _matching(_NAME)
_repository = _matching(_REPOSITORY)
_action_id = _matching(_ACTION_ID)
_issue = _url(parse_issue_url)
_pr = _url(parse_pr_url)
_comment = _url(parse_comment_url)
_issue_or_pr = _url(parse_pr_url, parse_issue_url)
_object = _url(parse_comment_url, parse_review_url, parse_pr_url, parse_issue_url)
_phase = _one_of(frozenset(p.value for p in Phase))
_review_result = _one_of(frozenset({"clean", "needs_fix", "stale"}))
_pr_state = _one_of(frozenset({"OPEN", "CLOSED", "MERGED"}))
_decision = _one_of(frozenset({"would_reenter", "would_stay_blocked"}))
#: ``replan_txn.ReplanStage``'s values: the state does not validate the journal on load.
REPLAN_STAGES = frozenset(
    {
        "pending",
        "prepared",
        "verified",
        "supersede_intent",
        "compensating",
        "superseded",
        "rejected",
    }
)
_replan_stage = _one_of(REPLAN_STAGES)

#: What a record of the plan writes to, by the field that names it.
_TARGETS: tuple[tuple[str, Check], ...] = (
    ("epic_url", _issue),
    ("pr_url", _pr),
    ("issue_url", _issue),
    ("ref", _ref),
    ("repository", _repository),
)

#: The package's claim keys that are the controller's own words. A key may end
#: in an action id or a record's position; one that holds anything else (a
#: finding's id) is counted as left out.
CLAIM_KEYS = frozenset(
    {
        "decline-operator-actions",
        "journal",
        "replan-journal",
        "resume",
        "sandbox-pin",
        "standalone-commands",
        "unblock",
        "unblock-budget",
        "unblock-replan",
        "unblock-review-cap",
        "unblock-saved-plan",
        "worktree",
    }
)
_CLAIM_ON = re.compile(
    r"(?:approve|bind|decline|evidence|stale)-[ABX]-[0-9a-f]{16}|written-[0-9]{1,4}"
)

#: The phases whose agent makes a commit the controller publishes.
_PRODUCERS = frozenset({Phase.ANALYZE_EXECUTE, Phase.FIX, Phase.REPLAN_REEXECUTE})


def build_bundle(
    state: AutoForgeState,
    package: RecoveryPackage,
    *,
    policy: Policy | None = None,
    state_sha256: str | None = None,
) -> EvidenceBundle:
    """The bundle of the stop ``state`` holds, whose package is ``package``.

    ``policy`` is the one the package was built with, for its bounds, which the
    package holds only as prose. ``state_sha256`` is the digest of the state
    file's bytes as the load read them, which identifies the stop with the run,
    the phase, the unblocks and the code (D13.7); without it that fact is
    unknown. Raises :class:`~autoforge.errors.StateError` for a state that
    holds no saved stop, for a package built from another state, for one whose
    stop or pending actions are not that state's, and for a state whose
    journal or evidence does not load.
    """
    if state.phase not in (Phase.BLOCKED, Phase.FAILED):
        raise StateError(
            f"no evidence bundle: the state's phase is {state.phase.value}, and only a saved "
            "BLOCKED or FAILED is a stop the state holds by itself"
        )
    if state_sha256 is not None and not _SHA256.fullmatch(state_sha256):
        raise ValueError("state_sha256 must be the 64 hex characters of a SHA-256")
    scheduler = {"standalone": False, "scheduler": True}.get(package.view)
    stop = classify_state(state, scheduler=scheduler)
    effects = state.phase_effects()
    if (
        package.snapshot_sha256,
        package.outcome,
        package.code,
        package.view,
        package.snapshot_at,
    ) != (snapshot_digest(state), stop.outcome, stop.code, stop.view, state.updated_at or None):
        raise StateError(
            "no evidence bundle: the recovery package is not of the stop this state holds"
        )
    # Whole: a missing, added or altered action would misstate what is pending.
    if tuple(replace(p, payload_command="") for p in package.pending) != pending_of(stop, state):
        raise StateError(
            "no evidence bundle: the recovery package's pending actions are not those of the "
            "records this state holds"
        )
    projection = _Projection(state, stop, package, effects, policy, state_sha256)
    bundle = projection.bundle()
    size = len(bundle.canonical())
    if size > MAX_BUNDLE_CHARS:
        raise StateError(
            f"no evidence bundle: it would hold {size} characters, over its bound of "
            f"{MAX_BUNDLE_CHARS}"
        )
    return bundle


def write_outcome(stage: Stage) -> str:
    """What the journal says of a write: ``observed``, ``conflict`` or ``unknown``.

    ``intended`` and ``attempted`` are both ``unknown`` (ADR 0012 D13.10): only
    a read-back says whether the write is on GitHub, and an operator may have
    made one the controller never sent.
    """
    return stage.value if stage in (Stage.OBSERVED, Stage.CONFLICT) else "unknown"


class _Projection:
    """Collects one bundle's facts and omissions from its arguments; reads nothing else."""

    def __init__(
        self,
        state: AutoForgeState,
        stop: StopClassification,
        package: RecoveryPackage,
        effects: PhaseEffects,
        policy: Policy | None,
        state_sha256: str | None,
    ) -> None:
        self.state = state
        self.stop = stop
        self.package = package
        self.effects = effects
        self.policy = policy
        self.state_sha256 = state_sha256
        # The loader requires a save time and not its shape.
        at, _ = _time(state.updated_at)
        self.saved_at = at if isinstance(at, str) else None
        self.facts: list[Fact] = []
        self.omissions: list[Omission] = []

    def bundle(self) -> EvidenceBundle:
        self.stop_facts()
        self.run_facts()
        self.pr_facts()
        self.candidate_facts()
        self.review_facts()
        self.validation_facts()
        self.certificate_facts()
        self.effect_facts()
        self.recovery_audit_facts()
        self.claim_facts()
        self.omitted()
        return EvidenceBundle(tuple(self.facts), tuple(self.omissions))

    # -- one fact each ----------------------------------------------------------------------
    def saved(
        self, id_: str, field: str, value: object, check: Check, absent: str = "not_recorded"
    ) -> None:
        """A fact of the state: ``absent`` is why there is none when ``value`` is empty."""
        found: Value = None
        availability, reason = Availability.ABSENT, absent
        if value is not None and value != "":
            found, reason = check(value)
            availability = Availability.WITHHELD if reason else Availability.AVAILABLE
        self.facts.append(
            Fact(
                id_,
                found,
                f"state.{field}",
                View.SAVED,
                Freshness.SNAPSHOT,
                self.saved_at,
                availability,
                reason,
            )
        )

    def derived(self, id_: str, source: str, value: Value) -> None:
        """A saved fact the controller's own code names: nothing of it is quoted."""
        self.facts.append(Fact(id_, value, source, View.SAVED, Freshness.SNAPSHOT, self.saved_at))

    def unknown(self, id_: str, source: str, reason: str, view: View = View.SAVED) -> None:
        self.facts.append(
            Fact(id_, None, source, view, Freshness.UNKNOWN, None, Availability.UNKNOWN, reason)
        )

    def omit(self, source: str, reason: str, count: int) -> None:
        if count > 0:
            self.omissions.append(Omission(source, reason, count))

    # -- the sections -----------------------------------------------------------------------
    def stop_facts(self) -> None:
        s, stop = self.state, self.stop
        self.derived("stop.outcome", "state.phase", stop.outcome.value)
        if stop.code is StopReasonCode.UNKNOWN:
            # Which of the three it is, never which code the reason's text suggests.
            reason = {"": "no_code_saved", "unknown": "sink_named_none"}.get(
                s.stop_code, "code_not_recognised"
            )
            self.unknown("stop.code", "state.stop_code", reason)
        else:
            self.derived("stop.code", "state.stop_code", stop.code.value)
        self.derived("stop.family", "stop_classification", stop.family.value)
        self.derived("stop.source", "stop_classification", stop.source.value)
        self.derived("stop.view", "stop_classification", stop.view)
        self.derived("stop.routes", "stop_classification", tuple(r.value for r in stop.routes))
        self.meaning()
        self.derived("stop.reason_saved", "state.block_reason", bool(s.block_reason))
        self.derived("stop.unblocks", "state.unblock_history", len(s.unblock_history))
        if self.state_sha256 is None:
            self.unknown("stop.state_sha256", "load.sha256", "not_given")
        else:
            self.derived("stop.state_sha256", "load.sha256", self.state_sha256)

    def meaning(self) -> None:
        """The controller's fixed text for the code, unless this stop's is made from the state."""
        text = str(self.package.diagnosis.get("meaning", ""))
        fixed = {
            diagnosis_of(self.stop.code).meaning,
            REPLAN_POLICY_REFUSED.meaning,
            CLAIM_AMBIGUOUS_UNBOUND.meaning,
        }
        if text in fixed:
            self.derived(
                "stop.meaning", "package.diagnosis", bounded_redacted(text, MAX_TEXT_CHARS)
            )
            return
        self.facts.append(
            Fact(
                "stop.meaning",
                None,
                "package.diagnosis",
                View.SAVED,
                Freshness.SNAPSHOT,
                self.saved_at,
                Availability.WITHHELD,
                "not_a_fixed_text",
            )
        )

    def run_facts(self) -> None:
        s = self.state
        self.saved("run.id", "run_id", s.run_id, _name)
        self.saved("run.protocol", "protocol_version", s.protocol_version, _name)
        self.saved("run.saved_at", "updated_at", s.updated_at, _time)
        self.saved("run.repository", "repository", s.repository, _repository)
        self.saved("run.epic_url", "epic_url", s.epic_url, _issue)
        self.saved("run.issue_url", "current_issue_url", s.current_issue_url, _issue)
        self.derived("run.phase", "state.phase", s.phase.value)
        self.derived("run.settlement", "state.phase", issue_settlement(s).value)
        stopped = self.effects.phase
        self.saved(
            "run.stopped_phase",
            "phase_effects",
            stopped.value if stopped is not None else None,
            _phase,
            "no_entry_saved",
        )
        self.saved("run.execution_attempt", "execution_attempt", s.execution_attempt, _count)
        # Launches, and the merge gate's re-checks, which launch nothing: not a launch count.
        self.saved("run.phase_attempts", "attempt", s.attempt, _count)
        self.saved("run.steps", "step_count", s.step_count, _count)
        self.saved("run.review_rounds", "review_round", s.review_round, _count)
        for id_, key in (
            ("limit.steps", "max_total_steps"),
            ("limit.review_rounds", "max_review_rounds"),
        ):
            source = f"configuration.workflow.{key}"
            if self.policy is None:
                self.unknown(id_, source, "not_given", View.CONFIGURATION)
                continue
            value, reason = _count(getattr(self.policy, key))
            self.facts.append(
                Fact(
                    id_,
                    value,
                    source,
                    View.CONFIGURATION,
                    Freshness.CONFIGURATION,
                    None,
                    Availability.WITHHELD if reason else Availability.AVAILABLE,
                    reason,
                )
            )
        # A strict parse of what the load already accepted: "" for a run without a pin.
        pin = SandboxPin.from_dict(s.sandbox_pin) if s.sandbox_pin else None
        mode, how, at = (pin.mode, pin.source, pin.recorded_at) if pin else ("", "", "")
        self.saved("sandbox.mode", "sandbox_pin", mode, _word, "not_pinned")
        self.saved("sandbox.pinned_by", "sandbox_pin", how, _word, "not_pinned")
        self.saved("sandbox.pinned_at", "sandbox_pin", at, _time, "not_pinned")
        self.saved(
            "replan.stage",
            "replan_transaction",
            s.replan_transaction.get("stage", "missing") if s.replan_transaction else None,
            _replan_stage,
            "no_replan_recorded",
        )

    def pr_facts(self) -> None:
        """The PR as the run saved it, and as this command read it: never one for the other."""
        s = self.state
        none = "no_pr_bound" if not s.current_pr_url else "not_recorded"
        self.saved("pr.url.saved", "current_pr_url", s.current_pr_url, _pr, none)
        self.saved("pr.branch.saved", "current_branch", s.current_branch, _ref, none)
        self.saved("pr.head.saved", "current_head_sha", s.current_head_sha, _sha, none)
        self.saved("pr.base.saved", "current_base_ref", s.current_base_ref, _ref, none)
        self.saved(
            "pr.merge_base.saved", "current_merge_base_sha", s.current_merge_base_sha, _sha, none
        )
        live = self.package.live
        at = _time(live.get("observed_at"))[0]
        observed_at = at if isinstance(at, str) else None
        decision, undecided = _decision(live.get("decision"))
        why = ""
        if not live.get("applies"):
            why = "only_a_blocked_run_is_read"
        elif not live.get("requested"):
            why = "not_read"
        elif undecided:
            why = "read_not_decided"
        pr = live.get("pr")
        found: Mapping[str, object] = pr if isinstance(pr, dict) else {}
        for id_, key, check in (
            ("pr.url.current", "url", _pr),
            ("pr.state.current", "state", _pr_state),
            ("pr.head.current", "head_sha", _sha),
            ("pr.base.current", "base_ref", _ref),
        ):
            if why:
                self.unknown(id_, "package.live", why, View.CURRENT)
            else:
                self.current(id_, found.get(key) or None, check, observed_at)
        if why:
            self.unknown("unblock.preview", "package.live", why, View.CURRENT)
            self.unknown("unblock.target_phase", "package.live", why, View.CURRENT)
            return
        self.current("unblock.preview", decision, _decision, observed_at)
        self.current(
            "unblock.target_phase",
            live.get("target_phase"),
            _phase,
            observed_at,
            "would_stay_blocked",
        )

    def current(
        self,
        id_: str,
        value: object,
        check: Check,
        at: str | None,
        absent: str = "not_returned",
    ) -> None:
        found, reason = (None, absent) if value is None else check(value)
        availability = Availability.AVAILABLE
        if value is None:
            availability = Availability.ABSENT
        elif reason:
            availability = Availability.WITHHELD
        self.facts.append(
            Fact(id_, found, "package.live", View.CURRENT, Freshness.LIVE, at, availability, reason)
        )

    def candidate_facts(self) -> None:
        """The commit an agent made and the plan pushes: not the PR's HEAD until observed."""
        ids = ("candidate.sha", "candidate.ref", "candidate.push")
        source = "effect_records"
        push = next((r for r in self.effects.records if r.kind is EffectKind.PUSH), None)
        if push is not None:
            self.saved(ids[0], source, push.payload.get("sha"), _sha)
            self.saved(ids[1], source, push.target.get("ref"), _ref)
            self.derived(ids[2], f"state.{source}", write_outcome(push.stage))
            return
        context, phase = self.effects.context, self.effects.phase
        if context is not None:
            # A saved plan without a push: the phase makes no commit, or this one made none.
            absent = "plan_pushes_nothing" if phase in _PRODUCERS else "phase_makes_no_commit"
        elif phase is not None and phase not in _PRODUCERS:
            absent = "phase_makes_no_commit"
        else:
            # What the agent committed is in its worktree and in no record.
            why = "no_plan_saved" if phase is not None else "no_entry_saved"
            for id_ in ids:
                self.unknown(id_, f"state.{source}", why)
            return
        for id_ in ids:
            self.saved(id_, source, None, _sha, absent)

    def review_facts(self) -> None:
        s = self.state
        none = "not_recorded" if s.reviewed_head_sha else "no_review_recorded"
        self.saved(
            "review.result", "last_review_result", s.last_review_result, _review_result, none
        )
        self.saved("review.pr_url", "reviewed_pr_url", s.reviewed_pr_url, _pr, none)
        self.saved("review.head", "reviewed_head_sha", s.reviewed_head_sha.lower(), _sha, none)
        self.saved("review.base", "reviewed_base_ref", s.reviewed_base_ref, _ref, none)
        self.saved(
            "review.merge_base", "reviewed_merge_base_sha", s.reviewed_merge_base_sha, _sha, none
        )
        self.saved(
            "review.comment_url",
            "last_review_comment_url",
            s.last_review_comment_url,
            _comment,
            none,
        )
        # A finding is its reviewer's claim: counted, and nothing of it shown.
        self.derived("review.open_findings", "state.open_findings", len(s.open_findings))

    def validation_facts(self) -> None:
        s = self.state
        records = s.validation_evidence()
        last = records[-1] if records else None
        none = "no_validation_record"
        source = "validation_records"
        self.saved("validation.records", source, len(records) or None, _count, none)
        self.saved("validation.last.seq", source, last.seq if last else None, _count, none)
        self.saved(
            "validation.last.commit", source, last.candidate.commit if last else None, _sha, none
        )
        # One word of a closed enum, or a boolean the parse checked.
        if last is None:
            self.saved("validation.last.outcome", source, None, _word, none)
            self.saved("validation.last.enforced", source, None, _word, none)
        else:
            self.derived("validation.last.outcome", f"state.{source}", last.outcome.value)
            self.derived("validation.last.enforced", f"state.{source}", last.enforced)
        self.derived(
            "validation.attempt_pending", "state.validation_attempt", bool(s.validation_attempt)
        )
        bound = s.review_evidence.get("records") if s.review_evidence else None
        self.saved(
            "validation.presented_to_review",
            "review_evidence",
            len(bound) if isinstance(bound, list) else None,
            _count,
            "no_review_evidence",
        )

    def certificate_facts(self) -> None:
        """The certificate beside what it certifies; whether it still applies is the gate's."""
        cert = self.state.review_certificate
        source, none = "review_certificate", "no_certificate"
        self.saved("certificate.round", source, cert.get("review_round"), _count, none)
        self.saved("certificate.head", source, cert.get("reviewed_head_sha"), _sha, none)
        self.saved("certificate.issued_at", source, cert.get("issued_at"), _time, none)
        if not cert:
            self.saved("certificate.standing", source, None, _word, none)
            self.saved("certificate.mismatches", source, None, _word, none)
            return
        mismatches = self.certificate_mismatches(cert)
        standing = "stale" if mismatches else "matches_saved_state"
        self.derived("certificate.standing", f"state.{source}", standing)
        self.derived("certificate.mismatches", f"state.{source}", mismatches)

    def certificate_mismatches(self, cert: Mapping[str, object]) -> tuple[str, ...]:
        """What the run saved that the certificate is not of, by name.

        The state's part of :func:`autoforge.certificate.certificate_problem`,
        and the PR's saved revision: it leaves out the configuration in force
        and GitHub, which only the merge gate compares.
        """
        s = self.state
        comment = cert.get("comment")
        pairs: tuple[tuple[str, object, object], ...] = (
            ("review_round", cert.get("review_round"), s.review_round),
            ("last_review_result", "clean", s.last_review_result),
            ("reviewed_pr_url", cert.get("reviewed_pr_url"), s.reviewed_pr_url),
            ("reviewed_head_sha", cert.get("reviewed_head_sha"), s.reviewed_head_sha.lower()),
            ("reviewed_base_ref", cert.get("reviewed_base_ref"), s.reviewed_base_ref),
            (
                "reviewed_merge_base_sha",
                cert.get("reviewed_merge_base_sha"),
                s.reviewed_merge_base_sha,
            ),
            (
                "last_review_comment_url",
                comment.get("url") if isinstance(comment, dict) else None,
                s.last_review_comment_url,
            ),
            ("current_pr_url", cert.get("reviewed_pr_url"), s.current_pr_url),
            ("current_head_sha", cert.get("reviewed_head_sha"), s.current_head_sha.lower()),
            ("current_base_ref", cert.get("reviewed_base_ref"), s.current_base_ref),
            (
                "current_merge_base_sha",
                cert.get("reviewed_merge_base_sha"),
                s.current_merge_base_sha,
            ),
        )
        return tuple(name for name, certified, held in pairs if certified != held)

    def effect_facts(self) -> None:
        records = self.effects.records
        source = "effect_records"
        plan = self.effects.context is not None
        why = "no_plan_saved" if self.effects.phase is not None else "no_entry_saved"
        open_ = [r for r in records if r.stage is not Stage.OBSERVED]
        self.saved("journal.records", source, len(records) if plan else None, _count, why)
        self.saved("journal.not_observed", source, len(open_) if plan else None, _count, why)
        done = [r for r in records if r.stage is Stage.OBSERVED]
        shown = sorted([*open_, *done][:MAX_EFFECTS], key=lambda r: r.position)
        self.omit("state.effect_records", OVER_LIMIT, len(records) - len(shown))
        states = {p.position: p.state for p in self.package.pending}
        for record in shown:
            at = f"effect.{record.position}"
            self.write_facts(at, source, record)
            self.derived(
                f"{at}.performer",
                f"state.{source}",
                "operator" if record.operator_performed else "controller",
            )
            for key, check in _TARGETS:
                if record.target.get(key):
                    self.saved(f"{at}.target", source, record.target[key], check)
                    break
            if record.action_id:
                self.saved(f"{at}.action_id", source, record.action_id, _action_id)
                # The package's word for where the action stands ('awaiting_approval', ...),
                # which :func:`build_bundle` has held to the record and the stop.
                if record.position in states:
                    self.derived(f"{at}.state", "package.pending", states[record.position])
            self.observed_url(at, source, record)

    def write_facts(self, at: str, source: str, record: EffectRecord) -> None:
        """What every journaled write has, whichever journal holds it."""
        self.derived(f"{at}.kind", f"state.{source}", record.kind.value)
        self.derived(f"{at}.stage", f"state.{source}", record.stage.value)
        self.derived(f"{at}.outcome", f"state.{source}", write_outcome(record.stage))
        self.derived(f"{at}.attempts", f"state.{source}", record.attempts)

    def observed_url(self, at: str, source: str, record: EffectRecord) -> None:
        url = (record.observed or {}).get("url")
        if url:
            self.saved(f"{at}.observed_url", source, url, _object)

    def recovery_audit_facts(self) -> None:
        """The audit comments (K13) of the automatic-recovery journal, by decision number.

        Writes of the run that are in no phase plan (ADR 0012 D11): a stop can
        leave one unknown or in conflict while the plan is empty. The journal's
        own bound (``MAX_RECOVERY_DECISIONS``) is the bound on these.
        """
        source = "auto_recovery"
        decisions = RecoveryJournal.from_dict(self.state.auto_recovery, self.state.run_id).decisions
        open_ = sum(1 for d in decisions if d.audit.stage is not Stage.OBSERVED)
        none = "no_decision_held"
        self.saved("recovery_audit.records", source, len(decisions) or None, _count, none)
        self.saved(
            "recovery_audit.not_observed", source, open_ if decisions else None, _count, none
        )
        for decision in decisions:
            at, audit = f"recovery_audit.{decision.seq}", decision.audit
            self.write_facts(at, source, audit)
            self.saved(f"{at}.target", source, audit.target.get("target_url"), _issue_or_pr)
            self.observed_url(at, source, audit)

    def claim_facts(self) -> None:
        """What the package forbids and protects, by its own keys; never the prose."""
        self.claims("forbidden", self.package.forbidden)
        self.claims("preserve", self.package.preserve)

    def claims(self, name: str, claims: Sequence[Claim]) -> None:
        known: dict[str, Claim] = {}
        for claim in claims:
            if claim.key in CLAIM_KEYS or _CLAIM_ON.fullmatch(claim.key):
                known.setdefault(claim.key, claim)
        listed = list(known.values())[:MAX_CLAIMS]
        for claim in listed:
            configured = claim.freshness is Freshness.CONFIGURATION
            self.facts.append(
                Fact(
                    f"{name}.{claim.key}",
                    True,
                    f"package.{name}",
                    View.CONFIGURATION if configured else View.SAVED,
                    claim.freshness,
                    None if configured else self.saved_at,
                )
            )
        self.omit(f"package.{name}", OVER_LIMIT, len(known) - len(listed))
        unlisted = {c.key for c in claims} - set(known)
        self.omit(f"package.{name}", NOT_ALLOWLISTED, len(unlisted))

    def omitted(self) -> None:
        """What the state and the package held that no fact carries."""
        for name, reason in sorted({**PARTIAL_FIELDS, **OMITTED_FIELDS}.items()):
            value = getattr(self.state, name)
            count = len(value) if isinstance(value, list) else int(bool(value))
            self.omit(f"state.{name}", reason, count)
        live = self.package.live
        self.omit("package.next", COMMANDS, len(self.package.next))
        self.omit("package.diagnosis.remedy", COMMANDS, int(bool(self.package.diagnosis)))
        for key in ("detail", "problem", "configuration"):
            self.omit(
                f"package.live.{key}", FREE_TEXT, int(bool(live.get("requested") and live.get(key)))
            )
