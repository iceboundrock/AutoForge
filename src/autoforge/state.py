"""Persistent controller state with atomic file persistence.

State file:  ``<state_dir>/state.json``      (default ``.autoforge/state.json``)
Run logs:    ``<state_dir>/logs/<run-id>/``
Lock file:   ``<git common dir>/autoforge/controller.lock`` -- keyed by the
             repository, not by ``state_dir``; see :mod:`autoforge.locking`

Saves are atomic (temp file in the same directory + fsync + os.replace) so
a crash mid-write never leaves a half-written JSON file.  A corrupted state
file (unparseable, wrong protocol, invalid UTF-8, a dangling symlink, or a
non-regular entry such as a FIFO, socket, device or directory) raises
StateError with a meaningful message and is never silently overwritten with
a fresh state: ``run`` refuses (exit 2) unless ``--force`` is given, and
even then the unreadable entry is moved aside as
``state.json.corrupt-<timestamp>`` by :func:`quarantine_state_file` rather
than deleted (a directory entry cannot be archived automatically and stays
put with an error).  The archive name is reserved by ``link(2)``, or by an
exclusive create / ``symlink(2)`` where the filesystem has no hard links,
and the original is unlinked only afterwards; a crash between the two
leaves ``state.json`` in place beside its archive, and the next
``run --force`` archives it again under a new name -- a duplicate copy,
never a lost one.  The entry is inspected with ``lstat``/``fstat`` and
opened non-blocking before it is read, so a FIFO without a writer fails
loudly instead of hanging the command.  ``run`` inspects, decides, quarantines, writes the first
state and executes it under one continuous controller lock (``step`` and
``resume`` load and execute under it likewise), so the verdict on an
existing entry is never taken from a view another controller may have
changed since, and no second controller can take over between the first
save and the execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

from . import __prompt_version__, __protocol_version__, __version__
from .auto_recovery import RecoveryJournal
from .config_fingerprint import RecordedConfiguration
from .delivered_result import KeptReply
from .effects import (
    ACTION_ID_RE,
    EVIDENCE_CLASSES,
    LABEL_NONE,
    LAUNCH_LABELS,
    MAX_CONFLICT_REASON_CHARS,
    MAX_STORED_RATIONALE_CHARS,
    OPERATOR_ACTION_ID_RE,
    PR_BODY_ACTION_ID_RE,
    Binding,
    PhaseEffects,
    load_phase_effects,
)
from .errors import ConfigurationError, StateError, StateProtocolError
from .evidence import EvidenceFields, RecordView, check_evidence
from .loop_guard import root_cause_fields_problem, validate_review_history
from .provenance import (
    ControllerIdentity,
    older_run_advice,
    protocol_ranges,
    shown,
    shown_path,
)
from .result_parser import (
    FINDING_ID_RE,
    MAX_FINDING_ID_CHARS,
    MAX_FINDINGS_PER_REVIEW,
    MAX_OPERATOR_ACTIONS_PER_FIX,
)
from .runlog import RUN_ID_RE, validate_run_id
from .safefs import HardLinksUnavailable, ReadLimitExceeded, SafeRoot, entry_kind
from .sandbox_pin import SandboxPin
from .transitions import Phase, WorkflowMode
from .validation import parse_comment_url, parse_issue_url, parse_pr_url, same_pr_url

STATE_FILENAME = "state.json"
LOGS_DIRNAME = "logs"
CORRUPT_SUFFIX = ".corrupt-"
# What :func:`archive_state_file` appends to ``state.json`` when an operator
# retires a scheduler namespace's run (``epic archive``, ADR 0008 D17.4).
ARCHIVED_SUFFIX = ".archived-"
# Prefix/suffix of the temporary file :func:`save_state` renames into place.
TMP_PREFIX = ".state-"
TMP_SUFFIX = ".tmp"
# The most a state file may be before :func:`load_state` refuses it as
# corrupt without reading it.  Everything the controller persists is bounded
# (findings per round, resolution text, digests, verification failures), and
# a real state file is a few tens of kilobytes; the budget is generous so a
# controller upgrade never trips it, and finite so an oversized or sparse
# ``state.json`` -- a same-user process can plant either -- is refused
# rather than materialised into memory.
MAX_STATE_FILE_BYTES = 64 * 1024 * 1024
# Bound on the persisted ``block_reason`` (#88), applied by
# :func:`bound_block_reason` at every engine writer of the field, after
# redaction.  The reason is operator diagnostics -- what ``status`` prints and
# what a human reads before deciding -- not work a later phase acts on, so it
# may be clipped, unlike a finding or a resolution (rejected at the parser,
# never clipped).  Without a bound it was the one agent-derived field with no
# bound of its own: an agent's ``status: blocked`` ``message`` is bounded only
# by the whole CONTROL_RESULT block (1 MiB), and it would be carried by every
# later load and rewrite of ``state.json`` and printed whole by ``status``.
# The bound keeps the head and tail of the reason; what it drops is still in
# the run log's ``stdout.log``.
MAX_BLOCK_REASON_CHARS = 8000
# What :func:`bound_block_reason` keeps from the *end* of an over-long reason:
# the controller composes its reasons as ``<what happened> (<detail>). <what
# stays where, what a human must do>``, and the detail is the part that
# grows, so the head and the tail are the parts that tell the operator what
# to do and the middle is what is dropped.
BLOCK_REASON_TAIL_CHARS = 1000
# Room reserved for the omission marker between the head and the tail.  The
# marker names the count omitted, so its length varies; the reserve covers
# the longest rendering (a count of at most the state file's own byte bound)
# and :func:`bound_block_reason` keeps the total at or under
# ``MAX_BLOCK_REASON_CHARS`` whatever the input.
_BLOCK_REASON_MARKER_RESERVE = 200


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


def bound_block_reason(reason: str) -> str:
    """``reason`` at or under :data:`MAX_BLOCK_REASON_CHARS`, head and tail kept.

    A reason within the bound is returned unchanged.  A longer one keeps its
    head, then a marker naming how many characters were omitted, then its
    last :data:`BLOCK_REASON_TAIL_CHARS` characters, so the sentence that
    says what happened and the sentence that says what the operator must do
    both survive and only the middle -- the concatenated detail -- is
    dropped.  Call it on *redacted* text: it clips by character count and
    knows nothing about secrets, so a secret cut in half by the clip would
    no longer match its redaction pattern.  The engine's writers redact
    first, then bound (:meth:`autoforge.engine.ControllerEngine._block` and
    the two agent-message writers); ``status`` redacts what it prints on top
    of that, as it does for every state field.
    """
    if len(reason) <= MAX_BLOCK_REASON_CHARS:
        return reason
    head_len = MAX_BLOCK_REASON_CHARS - BLOCK_REASON_TAIL_CHARS - _BLOCK_REASON_MARKER_RESERVE
    head = reason[:head_len]
    tail = reason[-BLOCK_REASON_TAIL_CHARS:]
    omitted = len(reason) - len(head) - len(tail)
    marker = (
        f" [autoforge: {omitted} characters of the block reason omitted; the bound is "
        f"{MAX_BLOCK_REASON_CHARS} characters, the first {len(head)} and last {len(tail)} "
        "were kept] "
    )
    bounded = head + marker + tail
    if len(bounded) > MAX_BLOCK_REASON_CHARS:
        # Unreachable while the reserve covers the marker; fail loudly rather
        # than persist an over-long reason if a wording change outgrows it.
        raise StateError(
            f"bounded block reason is {len(bounded)} characters, over the "
            f"{MAX_BLOCK_REASON_CHARS} bound: the omission marker outgrew its reserve"
        )
    return bounded


def _validate_findings_field(name: str, findings: object) -> None:
    """Refuse a persisted findings list (open or prior) that is not one.

    A persisted finding's id is rendered into controller syntax (the
    follow-up marker of the FIX prompt, the prior-findings block of the
    REVIEW prompt), so the id is held to the parser's rule on load rather
    than crashing the renderer.
    """
    if not isinstance(findings, list) or not all(isinstance(f, dict) for f in findings):
        raise StateError(f"state field {name!r} must be a list of objects")
    for finding in findings:
        fid = finding.get("id")
        if (
            not isinstance(fid, str)
            or len(fid) > MAX_FINDING_ID_CHARS
            or FINDING_ID_RE.match(fid) is None
        ):
            raise StateError(
                f"state field {name!r} holds an entry whose 'id' is not a finding id "
                "of the form R<round>-F<n>"
            )
        problem = root_cause_fields_problem(finding)
        if problem:
            raise StateError(f"state field {name!r} holds finding {fid}: {problem}")


# Protocol 23 is a baseline (#637): this controller reads the label it
# writes and no other. The labels an earlier AutoForge wrote are listed only
# to be refused as what they are, a real run's file that the version that
# wrote it finishes or retires (``ProtocolSupport.OLDER``), and never to be
# migrated: 1 to 22 without 6, which #23 skipped for good and no controller
# ever wrote. The set is fixed by the baseline, not by the current label: a
# later protocol decides for itself what it does with a protocol-23 file.
# Protocol 24 (#651) refuses one as older: a REVIEW plan of 23 holds K4 alone
# and its review_history names no inline review, so nothing of it is migrated.
# Protocol 25 (#643) refuses a 24 file as older: its K12 record, receipt and
# outcome hold no title digest, so nothing of it is migrated.
_BASELINE_PROTOCOL = 23
_NEVER_ISSUED_PROTOCOLS = frozenset({"6"})
OLDER_PROTOCOLS: frozenset[str] = (
    frozenset(str(n) for n in range(1, _BASELINE_PROTOCOL)) - _NEVER_ISSUED_PROTOCOLS
) | frozenset({"23", "24"})
# Every label :meth:`AutoForgeState.from_dict` loads: the current one. Any
# other label is refused by :func:`protocol_support`'s classification before
# the file's phase or fields are read (#265).
SUPPORTED_PROTOCOLS: frozenset[str] = frozenset({__protocol_version__})
# The highest launch ordinal a state holds (``launch_seq``): the loader's
# bound and the launch-intent save's. A run at it has spent its last ordinal,
# and its next launch is refused before anything of it is written or saved.
MAX_LAUNCH_SEQ = 2**63 - 1
# A label as every controller writes it: a decimal number without a sign or
# a leading zero. Nine digits bound the conversion; a longer one is no label
# the numbering rule (#23) will reach, and is unknown.
_CANONICAL_LABEL_RE = re.compile(r"[1-9][0-9]{0,8}")
# The persisted label, its writer's version and its run id are shown in a
# protocol refusal only this far, and only in the shape a controller writes.
_MAX_SHOWN_LABEL_CHARS = 64
_WRITER_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+!_-]{0,63}")
_PARTIAL_FIX_KEYS = (
    "round",
    "pr_url",
    "reviewed_head_sha",
    "candidate_sha",
    "published_by",
    "resolved",
    "unresolved",
)
# Who put the candidate on the PR branch: the controller's push, or a push it
# found there already, at exactly the candidate, before it sent its own.
PARTIAL_FIX_PUBLISHERS = ("controller", "external")
# A persisted code's shape: a code is lower-case words joined by hyphens. Its
# vocabulary is the classification's, which reads it (an unknown one
# classifies ``unknown``, never another code); the state only bounds it.
_STOP_CODE_RE = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_MAX_STOP_CODE_CHARS = 64
# How much of a refused code its refusal quotes: its ``repr``, redacted whole
# first and only then cut (:func:`autoforge.provenance.shown`), so a credential
# planted in the field and crossing the cut is still recognised (PR #470 R2-F1).
_MAX_SHOWN_STOP_CODE_CHARS = 80
# ``acceptance_outcomes`` (#211): what became of each acceptance action of
# the current PR. Bounded: at most one action is requested per FIX result,
# and the writer drops the oldest entries past the bound
# (:meth:`AutoForgeState.bound_acceptance_outcomes`), but never a decline of
# the round being fixed. That decline is what refuses the same action again,
# and a decline re-enters FIX without advancing the round, so dropping one
# would let the action through unchanged (PR #221 R3-F1). The round's
# declines are bounded instead, below the history's bound: once a round
# holds MAX_DECLINES_PER_ROUND, FIX refuses any further acceptance action of
# that round, so there is never one more to decline.
ACCEPTANCE_OUTCOMES = ("verified", "declined", "stale")
MAX_ACCEPTANCE_OUTCOMES = 64
MAX_DECLINES_PER_ROUND = 16
_ACCEPTANCE_OUTCOME_KEYS = (
    "action_id",
    "round",
    "finding_id",
    "outcome",
    "at",
    "comment_url",
    "reason",
)
# ``operator_comment_outcomes`` (#243): what became of each operator action
# (K10) of the current PR. ``verified`` is an observed comment (``exact`` or
# ``bound`` evidence), ``declined`` an action the operator declined,
# ``withdrawn`` a pending action dropped with a decline (it may be requested
# again), ``stale`` one the PR's revision left behind. Bounded like
# ``acceptance_outcomes``, never dropping an entry of the round being fixed:
# one round holds at most MAX_DECLINES_PER_ROUND decline cycles of at most
# MAX_OPERATOR_ACTIONS_PER_FIX entries each, plus the round's completion or
# drift, so the bound below that product (68) is what always fits one round.
OPERATOR_COMMENT_OUTCOMES = ("verified", "declined", "withdrawn", "stale")
MAX_OPERATOR_COMMENT_OUTCOMES = 80
MIN_OPERATOR_COMMENT_OUTCOMES = (MAX_DECLINES_PER_ROUND + 1) * MAX_OPERATOR_ACTIONS_PER_FIX
assert MAX_OPERATOR_COMMENT_OUTCOMES >= MIN_OPERATOR_COMMENT_OUTCOMES
_OPERATOR_OUTCOME_KEYS = (
    "action_id",
    "round",
    "finding_id",
    "target",
    "outcome",
    "evidence",
    "comment_url",
    "body_sha256",
    "payload_sha256",
    "at",
    "reason",
)
_OPERATOR_EVIDENCE_KEYS = (
    "action_id",
    "target",
    "comment_url",
    "evidence",
    "body_sha256",
    "payload_sha256",
)
# ``pr_body_outcomes`` (#423): what became of each K12 update of the current
# PR. ``verified`` is a body read back byte for byte (``changed`` says whether
# the plan differed from the body it found), ``declined`` an update the
# operator declined, ``stale`` one the PR's revision left behind. Bounded like
# ``acceptance_outcomes``, never dropping a decline of the round being fixed.
PR_BODY_OUTCOMES = ("verified", "declined", "stale")
MAX_PR_BODY_OUTCOMES = 64
_PR_BODY_OUTCOME_KEYS = (
    "action_id",
    "round",
    "finding_ids",
    "outcome",
    "at",
    "base_sha256",
    "body_sha256",
    "base_title_sha256",
    "title_sha256",
    "changed",
    "reason",
)
# A ``last_fix_resolutions`` entry's ``pr_body_update``: the receipt the next
# reviewer is handed, what the controller verified and never a judgement of
# the text. ``null`` on every other resolution. The title's two digests are
# both "" when the update left the title alone (#643).
_PR_BODY_RECEIPT_KEYS = (
    "action_id",
    "pr_url",
    "base_sha256",
    "body_sha256",
    "base_title_sha256",
    "title_sha256",
    "reviewed_head_sha",
    "changed",
)
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
# A persisted commit id is a full lower-case SHA or empty (nothing bound).
# Matched with ``fullmatch``: ``$`` alone would accept a trailing newline.
_SHA40_RE = re.compile(r"[0-9a-f]{40}")


class ProtocolSupport(Enum):
    """How this controller stands to a state file's ``protocol_version`` (#265, #637).

    Decided by the label alone (:func:`protocol_support`), before anything
    else of the file is read, its mode included. Only ``CURRENT`` is admitted, and
    that is only admission to the loader's own rules: the file is still held
    to every field check. Every other class is refused, the file unchanged,
    and never reinterpreted or migrated.
    """

    #: The protocol this controller writes, and the only one it reads.
    CURRENT = "supported-current"
    #: A label an earlier AutoForge wrote (:data:`OLDER_PROTOCOLS`): a real
    #: run's file, which the version that wrote it finishes or retires.
    OLDER = "unsupported-older"
    #: A decimal label above this controller's: a newer controller's file.
    NEWER = "unsupported-newer"
    #: Any other label (6, which is skipped for good, 0, a non-decimal or
    #: non-string one): no controller writes it.
    UNKNOWN = "unsupported-unknown"

    @property
    def supported(self) -> bool:
        return self is ProtocolSupport.CURRENT


def protocol_support(label: object) -> ProtocolSupport:
    """Classify a persisted ``protocol_version`` against this controller; pure."""
    if not isinstance(label, str):
        return ProtocolSupport.UNKNOWN
    if label in SUPPORTED_PROTOCOLS:
        return ProtocolSupport.CURRENT
    if label in OLDER_PROTOCOLS:
        return ProtocolSupport.OLDER
    if _CANONICAL_LABEL_RE.fullmatch(label) and int(label) > int(__protocol_version__):
        return ProtocolSupport.NEWER
    return ProtocolSupport.UNKNOWN


def _shown_label(label: object) -> str:
    """The persisted label as a protocol refusal quotes it: its ``repr``, redacted, bounded.

    Redacted whole before it is cut (:func:`autoforge.provenance.shown`), so
    a credential that crosses the cut is still recognised and none of it is
    quoted (#265 R1-F2).
    """
    return shown(repr(label), _MAX_SHOWN_LABEL_CHARS)


def _recorded(value: object, pattern: re.Pattern[str]) -> str:
    """A field of an unloaded file, kept only in the shape a controller writes, else ``""``."""
    return value if isinstance(value, str) and pattern.fullmatch(value) else ""


def _protocol_refusal(data: dict, label: object) -> StateProtocolError:
    """Why ``data``'s label is refused, naming this controller (#265, #637).

    The message keeps the loader's first words, ``unsupported
    protocol_version <label> (controller speaks <protocol>)``, and adds the
    running controller's identity
    (:meth:`autoforge.provenance.ControllerIdentity.summary`), so every path
    that shows a state refusal by its text alone (a scheduler namespace's
    ``uncertain`` detail, the reverse guard's problem, a worker's error)
    names the code that refused it. An older label's refusal also says what
    the operator does next, in the one sentence every report of it uses
    (:func:`autoforge.provenance.older_run_advice`). The run id and the
    writer's version are carried only in the shape a controller writes them:
    the file was not loaded, so nothing else of it is vouched for.
    """
    support = protocol_support(label)
    assert not support.supported, label
    shown = _shown_label(label)
    identity = ControllerIdentity.current()
    reads = protocol_ranges(SUPPORTED_PROTOCOLS)
    older = label if support is ProtocolSupport.OLDER and isinstance(label, str) else ""
    then = ""
    if support is ProtocolSupport.OLDER:
        why = "an older AutoForge wrote it"
        then = f" and migrates nothing; {older_run_advice()}"
    elif support is ProtocolSupport.NEWER:
        why = "a newer AutoForge wrote it"
    else:
        why = "no AutoForge protocol has that label"
    headline = (
        f"unsupported protocol_version {shown} (controller speaks {__protocol_version__!r}): {why}"
    )
    reason = (
        f"{headline}, and this controller, {identity.summary()}, reads protocol {reads}{then}; "
        "it is refused and left unchanged"
    )
    return StateProtocolError(
        reason,
        headline=headline,
        label=shown,
        support=support.value,
        newer=label if support is ProtocolSupport.NEWER and isinstance(label, str) else "",
        older=older,
        run_id=_recorded(data.get("run_id"), RUN_ID_RE),
        written_by=_recorded(data.get("controller_version"), _WRITER_VERSION_RE),
    )


@dataclass
class AutoForgeState:
    protocol_version: str = __protocol_version__
    controller_version: str = __version__
    prompt_version: str = __prompt_version__

    run_id: str = ""

    # Which workflow this run executes: always REMOTE, the one there is.
    # Every save writes it; any other value is refused (see from_dict).
    mode: WorkflowMode = WorkflowMode.REMOTE

    repository: str = ""
    epic_url: str = ""

    current_issue_url: str = ""
    current_pr_url: str = ""
    current_branch: str = ""

    phase: Phase = Phase.INITIALIZING

    # Completed review rounds for the current PR; the upcoming round is +1.
    review_round: int = 0

    # The revision the last completed review is bound to: the PR it was
    # posted on (canonical URL), the HEAD the reviewer saw, the base branch
    # the reviewed diff was against and the merge base that diff was
    # computed from. The four are written together by the review and read
    # together by the merge gate: a clean review is a decision about one
    # PR's diff against one base at one commit, so before MERGE the run's
    # ``current_pr_url`` must be this PR by identity and the PR GitHub
    # returns for it must still have this HEAD, this base and this merge
    # base. A substituted ``current_pr_url`` (a same-repository PR at the
    # same HEAD on the same branch against another base, say), a retargeted
    # base, or a base rewritten under the same name (force-push, reset; the
    # merge base moves, the name and HEAD do not, #96) is therefore never
    # merged on the strength of a review it did not receive. Ordinary
    # commits landing on the base leave the merge base where it was.
    reviewed_pr_url: str = ""
    reviewed_head_sha: str = ""
    reviewed_base_ref: str = ""
    reviewed_merge_base_sha: str = ""
    # Latest PR HEAD, base branch and merge base the controller observed
    # through `gh`; all are re-bound right before a review, and the
    # post-review read must find them unchanged for the round to be current
    # rather than stale.
    current_head_sha: str = ""
    current_base_ref: str = ""
    current_merge_base_sha: str = ""

    last_review_comment_url: str = ""
    last_review_result: str = ""  # "needs_fix" | "clean" | "stale" | ""
    last_review_needs_fix: bool | None = None
    # Findings from the last review that still require a FIX round
    # (each: {"id","classification","required_resolution",...}).
    open_findings: list[dict] = field(default_factory=list)
    # Findings of the latest review of this PR that no FIX round resolved
    # because the PR's revision moved out from under them: the round went
    # stale while the reviewer worked, or the HEAD was already past the
    # reviewed one when FIX was entered; or because the operator gave up
    # the round's FIX with `unblock --rereview` at the same revision (#428;
    # its `unblock_history` entry says so). Same shape as `open_findings`, but
    # no fixer is asked to resolve them; they are handed to the next REVIEW
    # as findings to re-check at the actual HEAD (`PRIOR_FINDINGS`). When
    # non-empty they are the findings of round `review_round` at
    # `reviewed_head_sha`, published in `last_review_comment_url`. Replaced
    # by every later stale round (a stale clean round leaves none), cleared
    # by the next completed round of the actual revision, and per PR.
    prior_findings: list[dict] = field(default_factory=list)
    # Resolutions reported by the last FIX round (verified by the controller).
    # A REMOTE entry also carries ``acceptance_comment_url``: the comment
    # the controller verified for an ``acceptance_action`` resolution, else
    # "" (#211); ``operator_evidence``: the operator comments verified for the
    # finding in this round (#243), ``[]`` when none; and ``pr_body_update``:
    # the receipt of the K12 update that resolved it (#423), else null.
    last_fix_resolutions: list[dict] = field(default_factory=list)
    # The partial fix a blocked FIX of round ``review_round`` published (#433),
    # ``{}`` when none: ``round``, ``pr_url``, ``reviewed_head_sha`` (the HEAD
    # its findings are bound to), ``candidate_sha`` (the commit read back as
    # the PR head), ``published_by`` (``controller`` for the controller's push,
    # ``external`` when GitHub already held exactly that commit before the
    # controller sent anything), ``resolved`` (the ids its resolutions claim,
    # at least one ``fixed``; those resolutions are ``last_fix_resolutions``) and
    # ``unresolved`` (``finding_id`` and the fixer's redacted ``reason`` for
    # every other finding of the round). Nothing of it marks a finding
    # resolved: the round's findings stay open, then carried to the next
    # REVIEW, whose prompt says which were claimed resolved. Cleared when that
    # review completes a round, when a FIX of the round is recorded or
    # dropped, and per PR.
    partial_fix: dict = field(default_factory=dict)
    # The automatic-recovery journal (#434,
    # :class:`autoforge.auto_recovery.RecoveryJournal`), ``{}`` until the
    # rule's first decision: the step its allowance and failure counters
    # belong to, the step's automatic relaunches (at most one), the run's last
    # decision number, and the decisions of that step (and of an earlier step
    # until it is settled), each with its K13 audit record and its run log
    # progress. Written by the engine's recovery path (and by an applied
    # ``unblock``, which has a conflicting audit reconciled again) and read
    # only by it and by ``status``; never cleared by a phase change, which
    # only moves ``step`` on. Its run log record and its comment are audit
    # sinks, never inputs.
    auto_recovery: dict = field(default_factory=dict)
    # The reply the current phase entry's last launch delivered before it
    # timed out or exited badly, once the checks of a clean exit's reply let
    # it through (#479, R1-F1 of PR #481;
    # :class:`autoforge.delivered_result.KeptReply`), ``{}`` when none is:
    # the validated, redacted ``CONTROL_RESULT`` object, its digest, and its
    # binding (phase, attempt, launch label, issue, PR, review round, the
    # candidate the checks read, the revision the run was bound to: the PR's
    # HEAD, base and merge base, how the launch ended, its run log step), and
    # ``applied``: the step's verification saved the plan it turned the reply
    # into, set in that save (R3-F2 of PR #481).
    # Saved before the step goes on from it, so a crash or a restart before
    # the step concludes re-checks it and launches no agent; dropped by a
    # save in another phase or after another launch
    # (:meth:`settle_delivered_reply`), and by the step when its own checks
    # refuse it before its plan. Read only by the engine: its launch path
    # re-checks one not applied exactly as a fresh reply before anything
    # follows from it, and the step that finds one settles it, an applied
    # one as accepted while it completes the plan from the journal.
    delivered_reply: dict = field(default_factory=dict)
    # The outcomes of the current PR's acceptance actions (#211), oldest
    # first: ``action_id``, ``round``, ``finding_id``, ``outcome``
    # (verified | declined | stale), ``at``, ``comment_url`` (the verified
    # comment, else "") and ``reason`` (the operator's, redacted, for a
    # decline; the drift for a stale action). Read by ``status``, by the FIX
    # prompt and by the FIX result check (a declined action is not
    # requested again in its round). Per PR, REMOTE only.
    acceptance_outcomes: list[dict] = field(default_factory=list)
    # The outcomes of the current PR's K12 updates (#423), oldest first:
    # ``action_id``, ``round``, ``finding_ids``, ``outcome`` (verified |
    # declined | stale), ``at``, ``base_sha256``, ``body_sha256`` (the payload),
    # ``changed`` and ``reason``. Read by ``status``, by the FIX prompt and by
    # the FIX result check (a declined update is not requested again in its
    # round). Per PR.
    pr_body_outcomes: list[dict] = field(default_factory=list)
    # The outcomes of the current PR's operator actions (K10, #243), oldest
    # first: ``action_id``, ``round``, ``finding_id``, ``target`` (the issue
    # the comment is for), ``outcome`` (verified | declined | withdrawn |
    # stale), ``evidence`` (exact | bound for a verified one, else ""),
    # ``comment_url`` and ``body_sha256`` (the verified comment, else ""),
    # ``payload_sha256`` (the requested text's rendering), ``at`` and
    # ``reason``. Read by ``status``, the FIX prompt and result check and
    # REVIEW's ``operator-evidence.md``. Per PR, REMOTE only.
    operator_comment_outcomes: list[dict] = field(default_factory=list)
    # One entry per completed review round of the current PR (see
    # loop_guard.review_record): round, reviewed_head_sha, result
    # (needs_fix | clean | stale), finding_count, fingerprint (digest of the
    # round's normalised required_resolution texts), resolutions (one digest
    # per distinct non-empty normalised required_resolution, clipped to
    # loop_guard.MAX_PERSISTED_RESOLUTION_DIGESTS) and resolutions_truncated
    # (True when that clip dropped digests). No review text is persisted.
    # An entry without one of them, or with a malformed one, is corruption
    # and fails loudly on load.
    # Drives the review-round cap and stagnation detection; cleared per PR.
    review_history: list[dict] = field(default_factory=list)
    # Bounded controller-side verification failures relevant to this issue;
    # supplied to a fresh reimplementation as constraints, not prompt policy.
    verification_failures: list[str] = field(default_factory=list)

    # Per-issue implementation lifecycle. The original attempt is 1; only a
    # verified replacement increments it.
    execution_attempt: int = 1
    escalation_count: int = 0
    superseded_prs: list[dict] = field(default_factory=list)
    # Durable REPLAN_REEXECUTE transaction (see autoforge.replan_txn). Empty
    # when no replan is in flight; a serialised ``ReplanTransaction`` while
    # one is. It is the controller's intent record: recovery replays it
    # rather than re-deriving what the safe disposition should have been.
    replan_transaction: dict = field(default_factory=dict)

    # The HEAD (and the exact command list) that ``merge.verification_commands``
    # last passed on, so MERGE does not repeat what READY_FOR_MERGE proved
    # for the same commit. Either differing means the commands run again.
    premerge_verified_head_sha: str = ""
    premerge_verified_commands: list[list[str]] = field(default_factory=list)

    merged_since_epic_update: int = 0
    counted_merged_prs: list[str] = field(default_factory=list)
    # Reasons the controller rejected the UPDATE_EPIC agent's next_issue_url
    # (bounded; the last one is rendered into the retry prompt). Cleared once
    # a next issue verified or the EPIC completed.
    next_issue_rejections: list[str] = field(default_factory=list)

    # -- controller-owned external effects (ADR 0004, #160) ---------------
    # The external writes of the current phase entry that the controller
    # performs itself, one record each, in plan order (see
    # :class:`autoforge.effects.EffectRecord`): written as ``intended`` in
    # the same save as the completion context, before the first write, and
    # advanced to ``attempted`` before each issue (D4.1) and to ``observed``
    # or ``conflict`` after its read-back. The phase advances only when every
    # record is observed.
    effect_records: list[dict] = field(default_factory=list)
    # What the phase read before its first launch (refs, base, the objects
    # carrying its identities; D4.4), persisted in the pre-launch save. Empty
    # until a phase records one.
    entry_observation: dict = field(default_factory=dict)
    # The validated result data the phase consumes once its records are
    # observed (D4.6), in the closed schema of the phase it names. Recovery
    # completes from it, never from a rendered payload or the run log.
    # Records, observation and context belong to one phase entry: the save
    # that commits the phase drops all three (D2.4).
    completion_context: dict = field(default_factory=dict)
    # The contract the current entry's last launch ran under (D13.3):
    # ``controller_publishes``, the controller performs the phase's writes,
    # or "" before a launch. Every pre-launch save records it; it is read
    # only while ``attempt >= 1``.
    launch_label: str = ""

    # Agent invocations attempted for the current phase (reset on transition).
    attempt: int = 0
    # Total executed steps across the run (never reset).
    step_count: int = 0
    # Human-readable reason when phase is BLOCKED/FAILED. Redacted and then
    # bounded to ``MAX_BLOCK_REASON_CHARS`` by every engine writer (#88); a
    # longer value in a file is accepted on load and is never rewritten by
    # the load.
    block_reason: str = ""
    # The reason code the sink that entered BLOCKED or FAILED named (#374,
    # ADR 0011 D5 as amended): a ``StopReasonCode`` value, ``unknown`` when
    # the sink named none, ``""`` in every other phase and for a stop no
    # code was saved with. Written with the phase by the engine's two stop
    # sinks and cleared by ``unblock``; read only to classify the stop for
    # ``status`` (advice, never a decision: nothing that decides a phase, a
    # write or a permission reads it).
    stop_code: str = ""
    # The operator's explicit exits from BLOCKED (``autoforge unblock``), oldest
    # first, one object per unblock that was applied: ``at`` (UTC timestamp),
    # ``reason`` (the operator's text), ``block_reason`` (the reason that was
    # cleared), ``phase`` (the phase re-entered) and ``detail`` (why the
    # controller chose it). A refused unblock is not recorded here -- nothing
    # changed -- but in the run log. Kept across issues: it is the run's audit
    # trail, not per-PR bookkeeping.
    unblock_history: list[dict] = field(default_factory=list)
    # The configuration a REMOTE run was recorded under (#219): per-profile
    # provider, model, effort and limits, the agent worktree root, the
    # ``--config`` file and how it was recorded, in the closed form of
    # :class:`autoforge.config_fingerprint.RecordedConfiguration`. Written
    # when the run is created; ``resume``, ``step`` and ``unblock`` refuse a
    # configuration that differs from it unless the operator accepts the
    # change, which replaces it. ``{}`` for a run created before the field
    # existed (not checked; the next command records one). Kept across issues.
    config_fingerprint: dict = field(default_factory=dict)
    # The sandbox mode the run is pinned to (#280): the mode, how and when
    # it was pinned, in the closed form of
    # :class:`autoforge.sandbox_pin.SandboxPin`. Written when the run is
    # created; ``resume``, ``step`` and ``unblock`` refuse a weaker mode
    # unless the operator accepts the change, and pin a stronger one. ``{}``
    # for a run created before the field existed (not checked; the next
    # command pins one). Kept across issues.
    sandbox_pin: dict = field(default_factory=dict)

    # -- candidate validation evidence (ADR 0006, #172) -------------------
    # Every field below is strictly parsed, bounded (D10.3), digest-checked
    # and checked for referential integrity on load
    # (:func:`autoforge.evidence.check_evidence`), and cleared when the run
    # moves to the next issue. #173 writes the binding, the counter and the
    # watermark; #174 the certificate.
    #
    # What the controller observed running one trusted definition against
    # one exact candidate under one policy, oldest first, at most 64; the
    # records the binding, the certificate or the counter name are never
    # evicted (D11.4).
    validation_records: list[dict] = field(default_factory=list)
    # The marker written immediately before a validator's launch and cleared
    # in the save that appends its record (D11.2). One left by a crash is
    # turned into an ``INTERRUPTED`` record by the next ``step``/``resume``
    # under the lock, never by a load.
    validation_attempt: dict = field(default_factory=dict)
    # The set and the records a reviewer was presented (D11.2; #173 writes it).
    review_evidence: dict = field(default_factory=dict)
    # The controller's review certificate (D12.1; #174 issues it).
    review_certificate: dict = field(default_factory=dict)
    # A REMOTE producer's validation failures in its current phase entry
    # (D5.2; #173): cleared by every save in another phase.
    producer_validation_failure: dict = field(default_factory=dict)
    # The operator's override watermark (D14.2; #173 writes it): None until
    # an explicit REMOTE unblock sets it, 0 for an unblock that found no
    # record; automatic recovery never does.
    validation_override_seq: int | None = None

    created_at: str = ""
    updated_at: str = ""

    # -- serialization -------------------------------------------------
    # The launch ordinal (ADR 0015 D19): incremented by the launch-intent
    # save and never reset by a retry, a resume, an unblock or a change of
    # issue, bounded by :data:`MAX_LAUNCH_SEQ`. An ordinal is not a launch
    # receipt. #622's AttemptID is ``(run_id, launch_seq)``.
    launch_seq: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["phase"] = self.phase.value
        d["mode"] = self.mode.value
        return d

    @classmethod
    def from_dict(cls, data: dict) -> AutoForgeState:
        if not isinstance(data, dict):
            raise StateError("state file must contain a JSON object")
        # A label this controller does not read first, before the mode and
        # every field (#265, #637, PR #639 R1-F1). It is refused by its class
        # (:func:`protocol_support`), unchanged and never reinterpreted: an
        # older AutoForge's file is not migrated, a newer one's is not
        # guessed at, and a label no protocol has is no controller's. Each is
        # reported as what it is, never as an unknown mode, an unknown phase
        # or a pile of unknown or missing fields. The order matters for an
        # older label above all: what keeps an older run's state and claim
        # where they are (``run --force``, ``epic archive``, the scheduler's
        # holds) knows it only by this refusal, so a file an older AutoForge
        # wrote is one whatever its mode says, ``"LOCAL"`` included.
        has_label = "protocol_version" in data
        raw_protocol = data.get("protocol_version")
        if has_label and not protocol_support(raw_protocol).supported:
            raise _protocol_refusal(data, raw_protocol)
        # Then the mode (ADR 0009 D4, D8 step 1): any value but "REMOTE" is
        # refused before anything else of the file is read, so a LOCAL file
        # labelled with this protocol, or with none, is an unknown mode.
        # An absent mode is not judged here: a protocol-23 file without one
        # is refused by the missing-field check below.
        raw_mode = data.get("mode", WorkflowMode.REMOTE.value)
        if isinstance(raw_mode, WorkflowMode):
            mode = raw_mode
        else:
            try:
                mode = WorkflowMode(raw_mode)
            except ValueError:
                raise StateError(f"state file has unknown mode {raw_mode!r}") from None
        # A file without a label is not read as this protocol: every save
        # writes the label, so its absence is corruption, and what the file
        # holds cannot be vouched for.
        if not has_label:
            raise StateError(
                "state file is missing required field 'protocol_version'; refusing to load "
                "-- every save writes the label, so a file without one is corruption, and "
                "it is not read as this controller's protocol"
            )
        # Protocol 23 is a baseline (#637): the loader reads this label
        # alone, and a save of it writes every field of the dataclass, each
        # at its empty value when it holds nothing. So an absent field is a
        # truncation or a hand edit, never "its default": a missing
        # ``effect_records`` read as empty would let a phase complete with a
        # pending effect never performed, a missing ``auto_recovery`` would
        # refill an allowance a decision already spent, and a missing
        # ``review_round`` would hand the run its round budget again.
        known = {f for f in cls.__dataclass_fields__}
        missing = sorted(known - set(data))
        if missing:
            raise StateError(
                f"state file is labelled protocol_version {__protocol_version__!r} but is "
                f"missing required field(s) {', '.join(repr(n) for n in missing)}; refusing "
                "to load -- every save of this protocol writes every field, so an absent "
                "one is corruption, never its default"
            )
        # Unknown fields are corruption, not forward compatibility: at this
        # protocol version the controller knows every field it writes, so an
        # unexpected key is a hand edit, a truncated merge or a foreign file.
        # Dropping it silently would let `review_rounds` (say) sit next to a
        # `review_round` the file also carries, and nothing would say which
        # the writer meant. A field an older protocol wrote and this one
        # removed (LOCAL mode's twelve, ``issue_memory``) is unknown too.
        unknown = sorted(set(data) - known)
        if unknown:
            raise StateError(
                "state file has unknown field(s) "
                + ", ".join(repr(u) for u in unknown)
                + f" for protocol_version {__protocol_version__!r}; refusing to load — "
                "a field the controller does not know is corruption, not state"
            )
        try:
            phase = Phase(data["phase"])
        except ValueError:
            raise StateError(f"state file has unknown phase {data.get('phase')!r}") from None
        kwargs = dict(data)
        kwargs["phase"] = phase
        kwargs["mode"] = mode
        try:
            state = cls(**kwargs)
        except TypeError as exc:
            raise StateError(f"state file has invalid fields: {exc}") from exc
        # Required-field sanity.
        required = ["run_id", "created_at", "updated_at", "repository", "epic_url"]
        for req in required:
            if not getattr(state, req, None):
                raise StateError(f"state file missing required field {req!r}")
        # `run_id` is not just an identifier: it names `<state_dir>/logs/<run_id>`,
        # the directory every artifact of the run is written into. A hand-edited
        # or truncated state carrying "../escape" (or an absolute path) would
        # redirect those writes out of the state directory entirely, so the
        # shape is checked here — corruption fails on load, naming the state
        # file, rather than at the first log write.
        validate_run_id(state.run_id)
        # Types come from the dataclass, not from a list maintained by hand.
        # A `str` field that arrives as `null`, a list or a number is
        # corruption for the same reason whichever field it is, and a
        # hand-written enumeration only closes the fields somebody thought of:
        # a fingerprint field arriving as `null` once loaded cleanly and
        # reached the review binding as a value no reviewer's could equal.
        # Declaring the type *is* declaring the contract, so the declaration
        # is what gets checked.
        for name, annotation in _SCALAR_FIELDS.items():
            value = getattr(state, name)
            # `bool` is an `int` in Python and would sail through as 0 or 1.
            if not isinstance(value, annotation) or isinstance(value, bool):
                raise StateError(f"state field {name!r} must be {annotation.__name__}")
        # Range, not just type: `review_round: -1` would sail past the
        # review-round cap and buy the run unlimited extra rounds, and a
        # negative `step_count` does the same to the cumulative step budget.
        # A counter that cannot be trusted is not a counter.
        for name in _NON_NEGATIVE_FIELDS:
            if getattr(state, name) < 0:
                raise StateError(f"state field {name!r} must be a non-negative integer")
        if not isinstance(state.counted_merged_prs, list) or not all(
            isinstance(url, str) for url in state.counted_merged_prs
        ):
            raise StateError("state field 'counted_merged_prs' must be a list of strings")
        if not isinstance(state.premerge_verified_commands, list) or not all(
            isinstance(argv, list) and all(isinstance(arg, str) for arg in argv)
            for argv in state.premerge_verified_commands
        ):
            raise StateError(
                "state field 'premerge_verified_commands' must be a list of string lists"
            )
        _validate_findings_field("open_findings", state.open_findings)
        _validate_findings_field("prior_findings", state.prior_findings)
        if not isinstance(state.last_fix_resolutions, list) or not all(
            isinstance(resolution, dict) for resolution in state.last_fix_resolutions
        ):
            raise StateError("state field 'last_fix_resolutions' must be a list of objects")
        if not isinstance(state.next_issue_rejections, list) or not all(
            isinstance(reason, str) for reason in state.next_issue_rejections
        ):
            raise StateError("state field 'next_issue_rejections' must be a list of strings")
        try:
            validate_review_history(state.review_history)
        except StateError as exc:
            raise StateError(f"state field {exc}") from None
        if not isinstance(state.verification_failures, list) or not all(
            isinstance(reason, str) for reason in state.verification_failures
        ):
            raise StateError("state field 'verification_failures' must be a list of strings")
        if not isinstance(state.superseded_prs, list) or not all(
            isinstance(item, dict) for item in state.superseded_prs
        ):
            raise StateError("state field 'superseded_prs' must be a list of objects")
        if not isinstance(state.replan_transaction, dict):
            raise StateError("state field 'replan_transaction' must be an object")
        _validate_unblock_history(state.unblock_history)
        # After the shapes it reads (last_fix_resolutions, unblock_history).
        _validate_acceptance_state(state)
        _validate_pr_body_state(state)
        _validate_stop_code(state)
        _validate_partial_fix(state)
        _validate_auto_recovery(state)
        _validate_delivered_reply(state)
        if not 0 <= state.launch_seq <= MAX_LAUNCH_SEQ:
            raise StateError("state field 'launch_seq' is out of range")
        _validate_operator_state(state)
        _validate_config_fingerprint(state)
        _validate_sandbox_pin(state)
        for name in _MINIMUM_ONE_FIELDS:
            if getattr(state, name) < 1:
                raise StateError(f"state field {name!r} must be a valid integer")
        if state.last_review_needs_fix is not None and not isinstance(
            state.last_review_needs_fix, bool
        ):
            raise StateError("state field 'last_review_needs_fix' must be a boolean or null")
        # The reviewed PR is compared by GitHub identity at the merge gate,
        # so it must parse as a PR URL of the run's repository whenever it is
        # set; a value the gate could not parse would otherwise surface as a
        # refusal to merge that names no cause. (Empty is "no review bound",
        # which the gate refuses on its own, exactly as for the HEAD.)
        if state.reviewed_pr_url:
            try:
                reviewed = parse_pr_url(state.reviewed_pr_url)
            except ConfigurationError as exc:
                raise StateError(f"state field 'reviewed_pr_url': {exc}") from None
            if state.repository and not reviewed.same_repository(state.repository):
                raise StateError(
                    f"state field 'reviewed_pr_url' names PR {state.reviewed_pr_url}, which "
                    f"is not in repository {state.repository!r}"
                )
        # The merge bases are compared for equality with the one GitHub
        # reports (a lower-case full SHA), so a value of any other shape
        # could only ever differ from it and would send every merge back to
        # REVIEW without naming a cause. (Empty is "nothing bound".)
        for name in ("reviewed_merge_base_sha", "current_merge_base_sha"):
            value = getattr(state, name)
            if value and not _SHA40_RE.fullmatch(value):
                raise StateError(
                    f"state field {name!r} must be a full lower-case commit SHA or empty, "
                    f"got {value!r:.60}"
                )
        state.validation_evidence()
        state.phase_effects()
        return state

    # -- candidate validation evidence (ADR 0006) --------------------------
    def validation_evidence(self) -> list[RecordView]:
        """The six evidence fields, checked together; the records, parsed (D11.1).

        Read-only (D11.3): a leftover marker is reported and validated here,
        never converted or cleared.
        """
        return check_evidence(
            EvidenceFields(
                validation_records=self.validation_records,
                validation_attempt=self.validation_attempt,
                review_evidence=self.review_evidence,
                review_certificate=self.review_certificate,
                producer_validation_failure=self.producer_validation_failure,
                validation_override_seq=self.validation_override_seq,
            ),
            repository=self.repository,
            run_id=self.run_id,
        )

    def clear_validation_evidence(self) -> None:
        """All six fields, empty (D11.4): the next issue starts with none."""
        self.validation_records = []
        self.validation_attempt = {}
        self.review_evidence = {}
        self.review_certificate = {}
        self.producer_validation_failure = {}
        self.validation_override_seq = None

    # -- controller-owned effects (ADR 0004) -------------------------------
    def effect_binding(self) -> Binding:
        """What this state's effect records, observation and context must agree with."""
        txn = self.replan_transaction.get("transaction_id", "")
        return Binding(
            run_id=self.run_id,
            phase=self.phase,
            issue_url=self.current_issue_url,
            pr_url=self.current_pr_url,
            review_round=self.review_round,
            transaction_id=txn if isinstance(txn, str) else "",
            open_finding_ids=tuple(
                str(f.get("id", "")) for f in self.open_findings if isinstance(f, dict)
            ),
        )

    def phase_effects(self) -> PhaseEffects:
        """The persisted effect state of the current phase entry, strictly validated.

        Every value is checked against the state it is loaded with (the
        phase, issue, PR, round, open findings and replan transaction it is
        bound to; D4.6) and against the others (one phase, the context saved
        with the records, D2.4's bounds). A value that fails is corruption
        and raises :class:`StateError`.
        """
        if not isinstance(self.launch_label, str) or self.launch_label not in LAUNCH_LABELS:
            raise StateError(
                f"state field 'launch_label' must be one of {sorted(LAUNCH_LABELS)}, got "
                f"{self.launch_label!r:.60}"
            )
        return load_phase_effects(
            self.effect_records,
            self.entry_observation,
            self.completion_context,
            self.effect_binding(),
        )

    def bound_acceptance_outcomes(self) -> None:
        """Drop the oldest ``acceptance_outcomes`` past the bound, never an active decline.

        A decline of the round being fixed refuses its action again for as
        long as the round lasts, so it is kept (PR #221 R3-F1); the entries
        dropped are earlier rounds' and the round's verified or stale ones.
        The round's declines are at most :data:`MAX_DECLINES_PER_ROUND`,
        below :data:`MAX_ACCEPTANCE_OUTCOMES`, so the bound always holds.
        """
        excess = len(self.acceptance_outcomes) - MAX_ACCEPTANCE_OUTCOMES
        kept: list[dict] = []
        for outcome in self.acceptance_outcomes:
            active = outcome["outcome"] == "declined" and outcome["round"] == self.review_round
            if excess > 0 and not active:
                excess -= 1
                continue
            kept.append(outcome)
        self.acceptance_outcomes = kept

    def bound_pr_body_outcomes(self) -> None:
        """Drop the oldest ``pr_body_outcomes`` past the bound, never an active decline (#423).

        As :meth:`bound_acceptance_outcomes`: the round's declines are at most
        :data:`MAX_DECLINES_PER_ROUND`, below the bound, so the bound holds.
        """
        excess = len(self.pr_body_outcomes) - MAX_PR_BODY_OUTCOMES
        kept: list[dict] = []
        for outcome in self.pr_body_outcomes:
            active = outcome["outcome"] == "declined" and outcome["round"] == self.review_round
            if excess > 0 and not active:
                excess -= 1
                continue
            kept.append(outcome)
        self.pr_body_outcomes = kept

    def round_declines(self) -> int:
        """Declines of the round being fixed, K9's, K10's and K12's together (#243, #423).

        The one bound on decline-driven relaunches
        (:data:`MAX_DECLINES_PER_ROUND`) is shared by the three kinds; a
        withdrawal is not a decline and is not counted.
        """
        return sum(
            1
            for outcomes in (
                self.acceptance_outcomes,
                self.operator_comment_outcomes,
                self.pr_body_outcomes,
            )
            for o in outcomes
            if o["outcome"] == "declined" and o["round"] == self.review_round
        )

    def decline_room(self) -> int:
        """How many more declines ``unblock`` records in the round being fixed (PR #470 R5-F1).

        :data:`MAX_DECLINES_PER_ROUND` less :meth:`round_declines`, never
        below 0. Each action an ``unblock --decline-action`` names counts, so
        a command naming more ids than this is refused whole.
        """
        return max(0, MAX_DECLINES_PER_ROUND - self.round_declines())

    def bound_operator_comment_outcomes(self) -> None:
        """Drop the oldest ``operator_comment_outcomes`` past the bound, never this round's.

        An entry of the round being fixed is what refuses a declined
        request again, and what tells the fixer and REVIEW what was
        verified, so it is kept (#243). One round fits the bound
        (:data:`MIN_OPERATOR_COMMENT_OUTCOMES`), so the bound always holds.
        """
        excess = len(self.operator_comment_outcomes) - MAX_OPERATOR_COMMENT_OUTCOMES
        kept: list[dict] = []
        for outcome in self.operator_comment_outcomes:
            if excess > 0 and outcome["round"] != self.review_round:
                excess -= 1
                continue
            kept.append(outcome)
        self.operator_comment_outcomes = kept

    def drop_phase_effects(self) -> None:
        """Forget the current entry's effect state: the save that commits the phase (D2.4)."""
        self.effect_records = []
        self.entry_observation = {}
        self.completion_context = {}
        self.launch_label = LABEL_NONE

    def settle_phase_effects(self) -> None:
        """D2.4 at every save: a phase entry's effect state does not outlive it.

        Records, observation and context name the phase they belong to; a
        save in another phase (the transition out of it) drops them, unless
        the run is ``BLOCKED`` or ``FAILED`` in that phase, which keeps them
        for the operator and for ``unblock`` back into it. The launch label
        describes the launches of the current entry, so it is dropped while
        none has been made (``attempt`` is reset on every transition).
        """
        if self.phase in (Phase.BLOCKED, Phase.FAILED):
            return
        named = {
            piece.get("phase")
            for piece in (self.completion_context, self.entry_observation)
            if isinstance(piece, dict) and piece
        }
        for record in self.effect_records if isinstance(self.effect_records, list) else ():
            owner = record.get("owner") if isinstance(record, dict) else None
            if isinstance(owner, dict):
                named.add(owner.get("phase"))
        if named and named != {self.phase.value}:
            self.drop_phase_effects()
        elif self.attempt == 0:
            self.launch_label = LABEL_NONE

    def settle_delivered_reply(self) -> None:
        """#479 at every save: a kept reply belongs to the launch that delivered it.

        A save in another phase (the transition out of it, ``BLOCKED`` and
        ``FAILED`` included: ``unblock`` launches afresh) or after another
        launch (a new attempt, or the reset of a transition) drops it.
        """
        kept = self.delivered_reply
        if (
            isinstance(kept, dict)
            and kept
            and (kept.get("phase"), kept.get("attempt")) != (self.phase.value, self.attempt)
        ):
            self.delivered_reply = {}

    def settle_validation_failure(self) -> None:
        """ADR 0006 D5.2 at every save: a producer's failure counter is its phase's.

        Counted per phase entry, so the write that changes the phase (to
        the next phase, or to ``BLOCKED``) clears it, and the next entry of
        the phase counts from nothing.
        """
        counter = self.producer_validation_failure
        if isinstance(counter, dict) and counter and counter.get("phase") != self.phase.value:
            self.producer_validation_failure = {}

    def touch(self) -> None:
        self.updated_at = utcnow_iso()

    # -- merge accounting (idempotent) ----------------------------------
    def record_merge(self, pr_url: str) -> bool:
        """Record a merged PR. Returns True if newly counted.

        Idempotent: recording the same ``pr_url`` twice only counts once, so
        a retried MERGE step after a crash can never double-count.
        """
        if pr_url and pr_url not in self.counted_merged_prs:
            self.counted_merged_prs.append(pr_url)
            self.merged_since_epic_update += 1
            return True
        return False

    def record_epic_update(self) -> None:
        self.merged_since_epic_update = 0

    # -- per-issue bookkeeping ------------------------------------------
    def reset_for_new_issue(self, issue_url: str) -> None:
        """Clear all PR/review bookkeeping when moving to another issue.

        ``step_count`` is deliberately kept: it is the run's cumulative step
        budget and must survive issue switches and ``resume`` alike.
        """
        self.current_issue_url = issue_url
        self.current_pr_url = ""
        self.current_branch = ""
        self.current_head_sha = ""
        self.current_base_ref = ""
        self.current_merge_base_sha = ""
        self.reviewed_pr_url = ""
        self.reviewed_head_sha = ""
        self.reviewed_base_ref = ""
        self.reviewed_merge_base_sha = ""
        self.review_round = 0
        self.last_review_result = ""
        self.last_review_needs_fix = None
        self.last_review_comment_url = ""
        self.open_findings = []
        self.prior_findings = []
        self.last_fix_resolutions = []
        self.partial_fix = {}
        self.acceptance_outcomes = []
        self.pr_body_outcomes = []
        self.operator_comment_outcomes = []
        self.review_history = []
        self.verification_failures = []
        self.premerge_verified_head_sha = ""
        self.premerge_verified_commands = []
        self.clear_validation_evidence()
        self.execution_attempt = 1
        self.escalation_count = 0
        self.superseded_prs = []
        self.replan_transaction = {}
        self.next_issue_rejections = []
        self.drop_phase_effects()
        self.attempt = 0

    @property
    def last_review_round(self) -> int:
        return self.review_round


_UNBLOCK_ENTRY_FIELDS = ("at", "reason", "block_reason", "phase", "detail")


def _validate_stop_code(state: AutoForgeState) -> None:
    """``stop_code`` (#374): a code's shape, and only with the stop it was saved with.

    A code is saved by the sink that entered ``BLOCKED`` or ``FAILED`` and
    cleared when ``unblock`` leaves it, so one beside any other phase is not
    a stop's. Which codes exist is the classification's to say: one it does
    not know classifies ``unknown`` there, never another code.

    A refusal quotes the code only through :func:`autoforge.provenance.shown`:
    redacted whole, then bounded (PR #470 R2-F1). Cutting the ``repr`` first
    would leave a fixed-length credential planted in the field unrecognised
    by every later redaction, its prefix printed by ``status``.
    """
    code = state.stop_code
    if not code:
        return
    if len(code) > _MAX_STOP_CODE_CHARS or not _STOP_CODE_RE.fullmatch(code):
        raise StateError(
            f"state field 'stop_code' must be a reason code (lower-case words joined by "
            f"hyphens, at most {_MAX_STOP_CODE_CHARS} characters) or empty, got "
            f"{shown(repr(code), _MAX_SHOWN_STOP_CODE_CHARS)}"
        )
    if state.phase not in (Phase.BLOCKED, Phase.FAILED):
        raise StateError(
            f"state field 'stop_code' is {shown(repr(code), _MAX_SHOWN_STOP_CODE_CHARS)} in "
            f"phase {state.phase.value}: a stop code is saved only with BLOCKED or FAILED and "
            "cleared when the run leaves it"
        )


def _validate_delivered_reply(state: AutoForgeState) -> None:
    """``delivered_reply`` (#479): its whole shape, bound to the state's phase entry.

    Every save drops a kept reply whose phase or attempt is no longer the
    state's (:meth:`AutoForgeState.settle_delivered_reply`), so one that
    names another phase, attempt or launch label is a hand edit or a foreign
    file, and is refused rather than re-checked as this entry's.
    """
    if not state.delivered_reply:
        if not isinstance(state.delivered_reply, dict):
            raise StateError("state field 'delivered_reply' is not an object")
        return
    kept = KeptReply.from_dict(state.delivered_reply)
    if (kept.phase, kept.attempt, kept.launch_label) != (
        state.phase.value,
        state.attempt,
        state.launch_label,
    ):
        raise StateError(
            "state field 'delivered_reply' is bound to "
            f"{kept.phase} attempt {kept.attempt} ({kept.launch_label}), not to the state's "
            f"{state.phase.value} attempt {state.attempt} ({state.launch_label or 'no launch'})"
        )


def _validate_auto_recovery(state: AutoForgeState) -> None:
    """``auto_recovery`` (#434): the journal's whole shape, bound to the state's run."""
    RecoveryJournal.from_dict(state.auto_recovery, state.run_id)


def _validate_partial_fix(state: AutoForgeState) -> None:
    """``partial_fix`` (#433): its shape, and the round, PR and HEAD it is bound to.

    The record describes the partial fix of the round the state is in, so it
    names that round, the current PR and the reviewed HEAD the round's
    findings are bound to, and a candidate that descends from it (another
    SHA; the descent was proven before the push). It is kept only while that
    round's findings are open or carried to the next review, and in the
    phases that hold them: ``BLOCKED`` (where the partial fix stops),
    ``REVIEW`` (the review an unblock enters), ``FIX`` (a fixer relaunched at
    the reviewed HEAD after the PR was put back there) and ``FAILED``. Its
    ids are each once, resolved or unresolved, and every one is a finding of the
    round. Agent text (``reason``) is bounded and never quoted here.
    """
    record = state.partial_fix
    if not isinstance(record, dict):
        raise StateError("state field 'partial_fix' must be an object")
    if not record:
        return
    what = "state field 'partial_fix'"
    keys = set(record)
    if keys != set(_PARTIAL_FIX_KEYS):
        raise StateError(f"{what} must hold exactly the keys {list(_PARTIAL_FIX_KEYS)}")
    if state.phase not in (Phase.BLOCKED, Phase.REVIEW, Phase.FIX, Phase.FAILED):
        raise StateError(
            f"{what} is set in phase {state.phase.value}: a partial fix is kept only while "
            "its round's findings are open or carried (BLOCKED, REVIEW, FIX or FAILED)"
        )
    round_ = record["round"]
    if not isinstance(round_, int) or isinstance(round_, bool) or round_ != state.review_round:
        raise StateError(f"{what}.round must be the round being fixed, {state.review_round}")
    if not (
        isinstance(record["pr_url"], str)
        and state.current_pr_url
        and same_pr_url(record["pr_url"], state.current_pr_url)
    ):
        raise StateError(f"{what}.pr_url must be the state's current PR")
    reviewed = record["reviewed_head_sha"]
    if not isinstance(reviewed, str) or reviewed.lower() != state.reviewed_head_sha.lower():
        raise StateError(f"{what}.reviewed_head_sha must be the state's reviewed HEAD")
    candidate = record["candidate_sha"]
    if (
        not isinstance(candidate, str)
        or not _SHA40_RE.fullmatch(candidate)
        or candidate.lower() == reviewed.lower()
    ):
        raise StateError(f"{what}.candidate_sha must be a full SHA other than the reviewed HEAD")
    if record["published_by"] not in PARTIAL_FIX_PUBLISHERS:
        raise StateError(f"{what}.published_by must be one of {list(PARTIAL_FIX_PUBLISHERS)}")
    resolved = record["resolved"]
    if (
        not isinstance(resolved, list)
        or not resolved
        or not all(isinstance(fid, str) and FINDING_ID_RE.match(fid) for fid in resolved)
    ):
        raise StateError(f"{what}.resolved must be a non-empty list of finding ids")
    unresolved = record["unresolved"]
    if not isinstance(unresolved, list) or not unresolved:
        raise StateError(f"{what}.unresolved must be a non-empty list")
    left: list[str] = []
    for i, item in enumerate(unresolved):
        if not isinstance(item, dict) or set(item) != {"finding_id", "reason"}:
            raise StateError(f"{what}.unresolved[{i}] must be exactly a finding_id and a reason")
        fid, reason = item["finding_id"], item["reason"]
        if not isinstance(fid, str) or not FINDING_ID_RE.match(fid):
            raise StateError(f"{what}.unresolved[{i}].finding_id must be a finding id")
        if (
            not isinstance(reason, str)
            or not reason.strip()
            or len(reason) > MAX_STORED_RATIONALE_CHARS
        ):
            raise StateError(
                f"{what}.unresolved[{i}].reason must be a non-blank string of at most "
                f"{MAX_STORED_RATIONALE_CHARS} characters"
            )
        left.append(fid)
    ids = resolved + left
    if len(set(ids)) != len(ids):
        raise StateError(f"{what} names a finding twice")
    held = state.open_findings or state.prior_findings
    if sorted(ids) != sorted(str(f.get("id", "")) for f in held):
        raise StateError(
            f"{what} must name exactly the findings of round {state.review_round}, which "
            "the state holds open or carried"
        )


def _validate_config_fingerprint(state: AutoForgeState) -> None:
    """``config_fingerprint`` (#219): ``{}`` or a whole recorded configuration.

    A record that does not parse is corruption, never "not recorded": read
    as none, it would switch the check off.
    """
    recorded = state.config_fingerprint
    if not isinstance(recorded, dict):
        raise StateError("state field 'config_fingerprint' must be an object")
    if not recorded:
        return
    try:
        RecordedConfiguration.from_dict(recorded)
    except StateError as exc:
        raise StateError(f"state field 'config_fingerprint': {exc}") from None


def _validate_sandbox_pin(state: AutoForgeState) -> None:
    """``sandbox_pin`` (#280): ``{}`` or a whole pin.

    A pin that does not parse is corruption, never "not pinned": read as
    none, it would switch the check off.
    """
    pin = state.sandbox_pin
    if not isinstance(pin, dict):
        raise StateError("state field 'sandbox_pin' must be an object")
    if not pin:
        return
    try:
        SandboxPin.from_dict(pin)
    except StateError as exc:
        raise StateError(f"state field 'sandbox_pin': {exc}") from None


def _validate_acceptance_state(state: AutoForgeState) -> None:
    """``acceptance_outcomes`` and ``acceptance_comment_url`` (#211), strictly.

    A ``last_fix_resolutions`` entry carries the URL of
    the comment the controller verified for an ``acceptance_action``
    resolution, and "" for any other.
    """
    outcomes = state.acceptance_outcomes
    if not isinstance(outcomes, list) or not all(isinstance(o, dict) for o in outcomes):
        raise StateError("state field 'acceptance_outcomes' must be a list of objects")
    if len(outcomes) > MAX_ACCEPTANCE_OUTCOMES:
        raise StateError(
            f"state field 'acceptance_outcomes' holds {len(outcomes)} entries, over "
            f"{MAX_ACCEPTANCE_OUTCOMES}"
        )
    declines: dict[int, int] = {}
    for i, entry in enumerate(outcomes):
        what = f"state field 'acceptance_outcomes'[{i}]"
        if sorted(entry) != sorted(_ACCEPTANCE_OUTCOME_KEYS):
            raise StateError(f"{what} must hold exactly {', '.join(_ACCEPTANCE_OUTCOME_KEYS)}")
        if not isinstance(entry["action_id"], str) or not ACTION_ID_RE.match(entry["action_id"]):
            raise StateError(f"{what}.action_id must be an action id of the form A-<16 hex>")
        round_ = entry["round"]
        if not isinstance(round_, int) or isinstance(round_, bool) or round_ < 1:
            raise StateError(f"{what}.round must be an integer >= 1")
        fid = entry["finding_id"]
        match = (
            FINDING_ID_RE.match(fid)
            if isinstance(fid, str) and len(fid) <= MAX_FINDING_ID_CHARS
            else None
        )
        if match is None or int(match.group("round")) != round_:
            raise StateError(f"{what}.finding_id must be a finding id of its round")
        if entry["outcome"] not in ACCEPTANCE_OUTCOMES:
            raise StateError(f"{what}.outcome must be one of {ACCEPTANCE_OUTCOMES}")
        if not isinstance(entry["at"], str) or not entry["at"]:
            raise StateError(f"{what}.at must be a non-empty timestamp")
        reason = entry["reason"]
        if not isinstance(reason, str) or len(reason) > MAX_CONFLICT_REASON_CHARS:
            raise StateError(
                f"{what}.reason must be a string of at most {MAX_CONFLICT_REASON_CHARS} characters"
            )
        _comment_url_field(
            state, entry["comment_url"], f"{what}.comment_url", entry["outcome"] == "verified"
        )
        if entry["outcome"] == "declined":
            declines[round_] = declines.get(round_, 0) + 1
    for round_, count in declines.items():
        if count > MAX_DECLINES_PER_ROUND:
            raise StateError(
                f"state field 'acceptance_outcomes' holds {count} declines of review round "
                f"{round_}, over {MAX_DECLINES_PER_ROUND}, the most one round records"
            )
    for i, entry in enumerate(state.last_fix_resolutions):
        what = f"state field 'last_fix_resolutions'[{i}].acceptance_comment_url"
        if "acceptance_comment_url" not in entry:
            raise StateError(f"{what} is missing")
        _comment_url_field(
            state,
            entry["acceptance_comment_url"],
            what,
            entry.get("resolution") == "acceptance_action",
        )


def _operator_target_field(state: AutoForgeState, value: object, what: str) -> str:
    """``value`` is the canonical URL of another issue of the run's repository (#243)."""
    if not isinstance(value, str):
        raise StateError(f"{what} must be an issue URL string")
    try:
        target = parse_issue_url(value)
    except ConfigurationError as exc:
        raise StateError(f"{what}: {exc}") from None
    if target.canonical != value:
        raise StateError(f"{what} must be stored in its canonical form")
    if state.repository and not target.same_repository(state.repository):
        raise StateError(f"{what} is not an issue of repository {state.repository!r}")
    try:
        own = parse_issue_url(state.current_issue_url) if state.current_issue_url else None
    except ConfigurationError as exc:
        raise StateError(f"{what}: the run's issue URL is malformed ({exc})") from None
    if own is not None and target.same_target(own):
        raise StateError(f"{what} is the run's own issue, which an operator action never targets")
    return value


def _operator_comment_field(value: object, target: str, what: str, required: bool) -> None:
    """``value`` is a comment URL on ``target`` when ``required``, else ""."""
    if not isinstance(value, str):
        raise StateError(f"{what} must be a string")
    if not required:
        if value:
            raise StateError(f"{what} must be empty: no operator comment was verified")
        return
    try:
        comment = parse_comment_url(value)
    except ConfigurationError as exc:
        raise StateError(f"{what}: {exc}") from None
    if comment.canonical != value or not comment.on(parse_issue_url(target)):
        raise StateError(f"{what} is not a canonical comment URL on its target {target}")


def _digest_field(value: object, what: str, required: bool) -> None:
    if not isinstance(value, str) or not (
        _HEX64_RE.fullmatch(value) if required else value in ("",)
    ):
        raise StateError(
            f"{what} must be a 64-character lowercase SHA-256 hex digest"
            if required
            else f"{what} must be empty"
        )


def _validate_operator_evidence(state: AutoForgeState, value: object, what: str) -> None:
    """One ``last_fix_resolutions`` entry's ``operator_evidence`` (#243)."""
    if not isinstance(value, list) or len(value) > MAX_OPERATOR_COMMENT_OUTCOMES:
        raise StateError(
            f"{what} must be a list of at most {MAX_OPERATOR_COMMENT_OUTCOMES} objects"
        )
    for j, item in enumerate(value):
        where = f"{what}[{j}]"
        if not isinstance(item, dict) or sorted(item) != sorted(_OPERATOR_EVIDENCE_KEYS):
            raise StateError(f"{where} must hold exactly {', '.join(_OPERATOR_EVIDENCE_KEYS)}")
        action_id = item["action_id"]
        if not isinstance(action_id, str) or not OPERATOR_ACTION_ID_RE.match(action_id):
            raise StateError(f"{where}.action_id must be an action id of the form X-<16 hex>")
        target = _operator_target_field(state, item["target"], f"{where}.target")
        _operator_comment_field(item["comment_url"], target, f"{where}.comment_url", True)
        if item["evidence"] not in EVIDENCE_CLASSES:
            raise StateError(f"{where}.evidence must be one of {EVIDENCE_CLASSES}")
        _digest_field(item["body_sha256"], f"{where}.body_sha256", True)
        _digest_field(item["payload_sha256"], f"{where}.payload_sha256", True)


def _validate_operator_state(state: AutoForgeState) -> None:
    """``operator_comment_outcomes`` and ``operator_evidence`` (#243), strictly.

    A ``last_fix_resolutions`` entry carries the operator
    comments verified for its finding, ``[]`` when none. A ``verified``
    outcome is unique per (action id, comment), and the round's declines,
    K9's and K10's together, stay within :data:`MAX_DECLINES_PER_ROUND`.
    """
    outcomes = state.operator_comment_outcomes
    if not isinstance(outcomes, list) or not all(isinstance(o, dict) for o in outcomes):
        raise StateError("state field 'operator_comment_outcomes' must be a list of objects")
    if len(outcomes) > MAX_OPERATOR_COMMENT_OUTCOMES:
        raise StateError(
            f"state field 'operator_comment_outcomes' holds {len(outcomes)} entries, over "
            f"{MAX_OPERATOR_COMMENT_OUTCOMES}"
        )
    verified: set[tuple[str, int]] = set()
    for i, entry in enumerate(outcomes):
        what = f"state field 'operator_comment_outcomes'[{i}]"
        if sorted(entry) != sorted(_OPERATOR_OUTCOME_KEYS):
            raise StateError(f"{what} must hold exactly {', '.join(_OPERATOR_OUTCOME_KEYS)}")
        action_id = entry["action_id"]
        if not isinstance(action_id, str) or not OPERATOR_ACTION_ID_RE.match(action_id):
            raise StateError(f"{what}.action_id must be an action id of the form X-<16 hex>")
        round_ = entry["round"]
        if not isinstance(round_, int) or isinstance(round_, bool) or round_ < 1:
            raise StateError(f"{what}.round must be an integer >= 1")
        fid = entry["finding_id"]
        match = (
            FINDING_ID_RE.match(fid)
            if isinstance(fid, str) and len(fid) <= MAX_FINDING_ID_CHARS
            else None
        )
        if match is None or int(match.group("round")) != round_:
            raise StateError(f"{what}.finding_id must be a finding id of its round")
        target = _operator_target_field(state, entry["target"], f"{what}.target")
        outcome = entry["outcome"]
        if outcome not in OPERATOR_COMMENT_OUTCOMES:
            raise StateError(f"{what}.outcome must be one of {OPERATOR_COMMENT_OUTCOMES}")
        is_verified = outcome == "verified"
        if is_verified:
            if entry["evidence"] not in EVIDENCE_CLASSES:
                raise StateError(f"{what}.evidence must be one of {EVIDENCE_CLASSES}")
        elif entry["evidence"] != "":
            raise StateError(f"{what}.evidence must be empty for a {outcome} action")
        _operator_comment_field(entry["comment_url"], target, f"{what}.comment_url", is_verified)
        _digest_field(entry["body_sha256"], f"{what}.body_sha256", is_verified)
        _digest_field(entry["payload_sha256"], f"{what}.payload_sha256", True)
        if not isinstance(entry["at"], str) or not entry["at"]:
            raise StateError(f"{what}.at must be a non-empty timestamp")
        reason = entry["reason"]
        if not isinstance(reason, str) or len(reason) > MAX_CONFLICT_REASON_CHARS:
            raise StateError(
                f"{what}.reason must be a string of at most {MAX_CONFLICT_REASON_CHARS} characters"
            )
        if is_verified:
            key = (action_id, parse_comment_url(entry["comment_url"]).comment_id)
            if key in verified:
                raise StateError(f"{what} verifies action {action_id} on one comment twice")
            verified.add(key)
    declines: dict[int, int] = {}
    for entry in (*state.acceptance_outcomes, *state.pr_body_outcomes, *outcomes):
        if entry["outcome"] == "declined":
            declines[entry["round"]] = declines.get(entry["round"], 0) + 1
    for round_, count in declines.items():
        if count > MAX_DECLINES_PER_ROUND:
            raise StateError(
                f"state fields 'acceptance_outcomes' and 'operator_comment_outcomes' hold "
                f"{count} declines of review round {round_}, over {MAX_DECLINES_PER_ROUND}, the "
                "most one round records"
            )
    for i, entry in enumerate(state.last_fix_resolutions):
        what = f"state field 'last_fix_resolutions'[{i}].operator_evidence"
        if "operator_evidence" not in entry:
            raise StateError(f"{what} is missing")
        _validate_operator_evidence(state, entry["operator_evidence"], what)


def _validate_pr_body_state(state: AutoForgeState) -> None:
    """``pr_body_outcomes`` and ``pr_body_update`` (#423), strictly."""
    outcomes = state.pr_body_outcomes
    if not isinstance(outcomes, list) or not all(isinstance(o, dict) for o in outcomes):
        raise StateError("state field 'pr_body_outcomes' must be a list of objects")
    if len(outcomes) > MAX_PR_BODY_OUTCOMES:
        raise StateError(
            f"state field 'pr_body_outcomes' holds {len(outcomes)} entries, over "
            f"{MAX_PR_BODY_OUTCOMES}"
        )
    for i, entry in enumerate(outcomes):
        what = f"state field 'pr_body_outcomes'[{i}]"
        if sorted(entry) != sorted(_PR_BODY_OUTCOME_KEYS):
            raise StateError(f"{what} must hold exactly {', '.join(_PR_BODY_OUTCOME_KEYS)}")
        _pr_body_action_id_field(entry["action_id"], f"{what}.action_id")
        round_ = entry["round"]
        if not isinstance(round_, int) or isinstance(round_, bool) or round_ < 1:
            raise StateError(f"{what}.round must be an integer >= 1")
        ids = entry["finding_ids"]
        if not isinstance(ids, list) or not ids or len(ids) > MAX_FINDINGS_PER_REVIEW:
            raise StateError(
                f"{what}.finding_ids must name 1 to {MAX_FINDINGS_PER_REVIEW} findings"
            )
        for fid in ids:
            match = (
                FINDING_ID_RE.match(fid)
                if isinstance(fid, str) and len(fid) <= MAX_FINDING_ID_CHARS
                else None
            )
            if match is None or int(match.group("round")) != round_:
                raise StateError(f"{what}.finding_ids must hold finding ids of its round")
        if entry["outcome"] not in PR_BODY_OUTCOMES:
            raise StateError(f"{what}.outcome must be one of {PR_BODY_OUTCOMES}")
        if not isinstance(entry["at"], str) or not entry["at"]:
            raise StateError(f"{what}.at must be a non-empty timestamp")
        _digest_field(entry["base_sha256"], f"{what}.base_sha256", True)
        _digest_field(entry["body_sha256"], f"{what}.body_sha256", True)
        _pr_title_digests(entry, what)
        reason = entry["reason"]
        if not isinstance(reason, str) or len(reason) > MAX_CONFLICT_REASON_CHARS:
            raise StateError(
                f"{what}.reason must be a string of at most {MAX_CONFLICT_REASON_CHARS} characters"
            )
    for i, entry in enumerate(state.last_fix_resolutions):
        what = f"state field 'last_fix_resolutions'[{i}].pr_body_update"
        if "pr_body_update" not in entry:
            raise StateError(f"{what} is missing")
        receipt = entry["pr_body_update"]
        if (entry.get("resolution") == "pr_body_update") != (receipt is not None):
            raise StateError(
                f"{what} is set exactly when the finding is resolved by a PR body update"
            )
        if receipt is None:
            continue
        if not isinstance(receipt, dict) or sorted(receipt) != sorted(_PR_BODY_RECEIPT_KEYS):
            raise StateError(f"{what} must hold exactly {', '.join(_PR_BODY_RECEIPT_KEYS)}")
        _pr_body_action_id_field(receipt["action_id"], f"{what}.action_id")
        _digest_field(receipt["base_sha256"], f"{what}.base_sha256", True)
        _digest_field(receipt["body_sha256"], f"{what}.body_sha256", True)
        _pr_title_digests(receipt, what)
        if not isinstance(receipt["reviewed_head_sha"], str) or not re.fullmatch(
            r"[0-9a-f]{40}", receipt["reviewed_head_sha"]
        ):
            raise StateError(f"{what}.reviewed_head_sha must be a full commit SHA")
        if not isinstance(receipt["pr_url"], str) or not same_pr_url(
            receipt["pr_url"], state.current_pr_url
        ):
            raise StateError(f"{what}.pr_url must be the current PR")


def _pr_title_digests(entry: dict, what: str) -> None:
    """A K12 outcome's or receipt's title digests and ``changed`` (#643).

    The two title digests are both set, when the update replaced the title, or
    both "", when it left the title alone; ``changed`` says whether the body's
    digests or the title's differ.
    """
    replaced = entry["base_title_sha256"] != "" or entry["title_sha256"] != ""
    _digest_field(entry["base_title_sha256"], f"{what}.base_title_sha256", replaced)
    _digest_field(entry["title_sha256"], f"{what}.title_sha256", replaced)
    differs = (
        entry["base_sha256"] != entry["body_sha256"]
        or entry["base_title_sha256"] != entry["title_sha256"]
    )
    if entry["changed"] is not differs:
        raise StateError(f"{what}.changed must say whether the body's or title's digests differ")


def _pr_body_action_id_field(value: object, what: str) -> None:
    if not isinstance(value, str) or not PR_BODY_ACTION_ID_RE.match(value):
        raise StateError(f"{what} must be an action id of the form B-<16 hex>")


def _comment_url_field(state: AutoForgeState, value: object, what: str, required: bool) -> None:
    """``value`` is a comment URL on the current issue when ``required``, else ""."""
    if not isinstance(value, str):
        raise StateError(f"{what} must be a string")
    if not required:
        if value:
            raise StateError(f"{what} must be empty: no acceptance comment was verified")
        return
    try:
        comment = parse_comment_url(value)
        issue = parse_issue_url(state.current_issue_url)
    except ConfigurationError as exc:
        raise StateError(f"{what}: {exc}") from None
    if not comment.on(issue):
        raise StateError(f"{what} is not a comment on the current issue")


def _validate_unblock_history(history: object) -> None:
    """``unblock_history`` is a list of complete, string-valued entries.

    Each entry names the phase the operator re-entered, so a value that is
    not a phase (or an entry missing a field) is corruption: the trail would
    otherwise claim a transition the topology has no name for.
    """
    if not isinstance(history, list):
        raise StateError("state field 'unblock_history' must be a list of objects")
    for entry in history:
        if not isinstance(entry, dict):
            raise StateError("state field 'unblock_history' must be a list of objects")
        for key in _UNBLOCK_ENTRY_FIELDS:
            if not isinstance(entry.get(key), str):
                raise StateError(
                    f"state field 'unblock_history': every entry needs a string {key!r}"
                )
        if not entry["at"] or not entry["phase"]:
            raise StateError("state field 'unblock_history': 'at' and 'phase' must be non-empty")
        if "action" in entry and (not isinstance(entry["action"], str) or not entry["action"]):
            # #211: the acceptance action an unblock approved or declined.
            raise StateError("state field 'unblock_history': 'action' must be a non-empty string")
        try:
            Phase(entry["phase"])
        except ValueError:
            raise StateError(
                f"state field 'unblock_history': {entry['phase']!r} is not a phase"
            ) from None


# Every field the dataclass declares as a plain `str` or `int`, derived from
# the declaration itself so that adding a field cannot forget to validate it.
# Fields with richer types (the enums, the lists, the dicts) are checked
# individually in `from_dict`, because "is a list" is rarely the whole
# contract for them.
_SCALAR_FIELDS: dict[str, type] = {
    f.name: {"str": str, "int": int}[f.type]
    for f in fields(AutoForgeState)
    if f.type in ("str", "int")
}

# The counters that bound the run. A negative one does not merely look wrong:
# it disables the bound it is compared against.
_NON_NEGATIVE_FIELDS = (
    "step_count",
    "review_round",
    "attempt",
    "merged_since_epic_update",
    "escalation_count",
)

# `execution_attempt` counts from one: attempt zero never happened.
_MINIMUM_ONE_FIELDS = ("execution_attempt",)


# -- paths ---------------------------------------------------------------
@dataclass(frozen=True)
class StatePaths:
    """Where a run's state and logs live, and the directory they are reached from.

    ``anchor`` is the one directory in the chain that AutoForge did not
    create and therefore resolves by pathname; ``relative`` is the path from
    it to the state directory, and every component of it is opened
    descriptor-relative with ``O_NOFOLLOW`` (see :mod:`autoforge.safefs`).
    That split is the whole of the trust statement: when the anchor is a
    directory AutoForge did not create and the components below it are
    AutoForge's own, replacing one of them with a symbolic link cannot move a
    controller write.

    The controller lock is *not* here: it is keyed by the repository
    identity, not by the caller-selectable state directory (see
    :func:`autoforge.locking.repository_lock_path`).
    """

    state_dir: Path
    state_file: Path
    logs_dir: Path
    anchor: Path
    relative: tuple[str, ...]

    @classmethod
    def from_state_dir(
        cls, state_dir: str | Path, *, anchor: str | Path | None = None
    ) -> StatePaths:
        d = Path(state_dir)
        absolute = Path(os.path.abspath(d))
        if anchor is None:
            anchor_path = absolute.parent
            relative: tuple[str, ...] = (absolute.name,)
        else:
            anchor_path = Path(os.path.abspath(anchor))
            try:
                relative = absolute.relative_to(anchor_path).parts
            except ValueError:
                raise StateError(
                    f"state directory {absolute} is not inside its anchor {anchor_path}"
                ) from None
        return cls(
            state_dir=d,
            state_file=d / STATE_FILENAME,
            logs_dir=d / LOGS_DIRNAME,
            anchor=anchor_path,
            relative=tuple(relative),
        )

    def open_root(self, *, create: bool = True) -> SafeRoot:
        """Open the state directory as a capability (the caller closes it).

        This is a *pathname* operation and is therefore performed once per
        run by the engine, which then holds the capability for its lifetime
        (see ``Engine.state_root``): every later write goes through the held
        descriptor and ``SafeRoot.verify_identity`` proves the pathname still
        names it. Opening a second time would bind whatever the pathname
        names *now*, which is the rebinding the held capability exists to
        prevent, so nothing in the controller calls this twice for one run.
        """
        root = SafeRoot.open(self.anchor, create=create)
        if not self.relative:
            return root
        try:
            return root.subroot("/".join(self.relative), create=create)
        finally:
            root.close()


# -- persistence ----------------------------------------------------------
def _root_for(
    path: Path, root: SafeRoot | None, *, create: bool = True
) -> tuple[SafeRoot, str, bool]:
    """The capability a state-file operation runs through, and the entry name.

    Callers that already hold a root (the engine does, for the whole run)
    pass it and keep the stronger anchor described on :class:`StatePaths`.
    Callers with only a pathname get a root on the file's own directory:
    weaker in that the directory itself is resolved by pathname, identical in
    every other respect -- the entry, its temporary and the rename that
    publishes it are all named relative to one descriptor.

    ``create`` is false for reads: looking for state must never bring the
    directory that would hold it into existence.
    """
    if root is not None:
        return root, Path(path).name, False
    dest = Path(os.path.abspath(path))
    return SafeRoot.open(dest.parent, create=create), dest.name, True


def save_state(state: AutoForgeState, path: str | Path, *, root: SafeRoot | None = None) -> None:
    """Atomically persist state: temp file + fsync + atomic replace + fsync dir.

    The replace publishes a *name*, never a truncation of whatever inode the
    name happened to reach, so a hard link planted at ``state.json`` keeps its
    contents and a concurrent reader sees one whole version or the other.
    """
    state.touch()
    payload = json.dumps(state.to_dict(), indent=2, sort_keys=True) + "\n"
    fs, name, owned = _root_for(Path(path), root)
    try:
        fs.write_bytes(name, payload.encode("utf-8"), mode=0o600)
    finally:
        if owned:
            fs.close()


def _not_regular(p: Path, kind: str) -> StateError:
    """The state file's name holds something the controller did not write.

    ``kind`` comes from ``lstat``, so a symbolic link is reported as a
    symbolic link and never resolved.  What it points at is deliberately not
    part of the message: the controller refuses the link itself, dangling or
    not, so classifying the target would only invite the reader to think some
    targets would have been acceptable.
    """
    # A directory cannot be archived by quarantine_state_file (no hard links
    # to directories), so 'run --force' is no way out of it.
    hint = (
        "move it out of the way by hand"
        if kind == "directory"
        else "move it aside or use 'run --force'"
    )
    return StateError(
        f"corrupted state file {p}: it is a {kind}, not a regular file; "
        f"refusing to overwrite — {hint}"
    )


def no_state_error(path: str | Path) -> StateError:
    """There is no run at ``path`` (and a read never creates one)."""
    return StateError(
        f"no state file at {Path(path)} — run 'autoforge run --epic ... --issue ...' first; "
        "'resume' never creates a new run silently"
    )


def load_state(path: str | Path, *, root: SafeRoot | None = None) -> AutoForgeState:
    """Load state; raises StateError (never silently re-inits) on problems."""
    return load_state_and_digest(path, root=root)[0]


def load_state_and_digest(
    path: str | Path, *, root: SafeRoot | None = None
) -> tuple[AutoForgeState, str]:
    """:func:`load_state`, and the SHA-256 of the very bytes it was loaded from (#663).

    The digest is part of a stop's identity (ADR 0012 D13.7); a second read
    of the file could be of another save.
    """
    p = Path(path)
    missing = no_state_error(p)
    try:
        fs, name, owned = _root_for(p, root, create=False)
    except FileNotFoundError:
        raise missing from None
    try:
        st = fs.lstat(name)
        if st is None:
            raise missing
        kind = entry_kind(st.st_mode)
        if kind is not None:
            # A symbolic link is refused as such, dangling or not: the
            # controller reads and replaces its own regular file, and
            # following a link would put state where the operator is not
            # looking for it.
            raise _not_regular(p, kind)
        try:
            raw_bytes = fs.read_bytes(name, limit=MAX_STATE_FILE_BYTES)
        except ReadLimitExceeded as exc:
            # Refused before it is held: the bounded read stops one byte past
            # the limit, so a sparse or oversized file costs at most that.
            raise StateError(
                f"corrupted state file {p}: larger than {MAX_STATE_FILE_BYTES} bytes, "
                "which no controller state can be; "
                "refusing to overwrite — restore from backup or re-run"
            ) from exc
        except OSError as exc:
            raise StateError(f"cannot read state file {p}: {exc}") from exc
        if raw_bytes is None:  # pragma: no cover - lstat above just found it
            raise StateError(f"no state file at {p}")
    finally:
        if owned:
            fs.close()
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        # Invalid UTF-8 is a corrupt file, not a read failure: it must take
        # the same fail-loud / quarantine path as unparseable JSON.
        raise StateError(
            f"corrupted state file {p}: not valid UTF-8 ({exc}); "
            "refusing to overwrite — restore from backup or re-run"
        ) from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise StateError(
            f"corrupted state file {p}: invalid JSON ({exc}); "
            "refusing to overwrite — restore from backup or re-run"
        ) from exc
    except (ValueError, RecursionError) as exc:
        # The decoder's own limits, which are not JSONDecodeError: an integer
        # past ``sys.get_int_max_str_digits()`` and nesting past the recursion
        # limit or the C stack, both inside MAX_STATE_FILE_BYTES. Corrupt like
        # unparseable JSON, reported by type only; an interrupt still propagates.
        raise StateError(
            f"corrupted state file {p}: exceeds the JSON decoder's integer or nesting "
            f"limit ({type(exc).__name__}); "
            "refusing to overwrite — restore from backup or re-run"
        ) from exc
    try:
        return AutoForgeState.from_dict(data), hashlib.sha256(raw_bytes).hexdigest()
    except StateProtocolError as exc:
        # The same refusal, naming the file: what the CLI's diagnostic and
        # every text-only report of it show the operator (#265). The text
        # names it as shown_path shows it, one redacted and bounded line,
        # since a scheduler's or a worker's report prints that text as is.
        where = os.path.abspath(p)
        raise exc.at(where, shown=shown_path(where)) from None


_QUARANTINE_MAX_ATTEMPTS = 1000


def quarantine_state_file(
    path: str | Path, *, root: SafeRoot | None = None, what: str = "corrupted state file"
) -> Path:
    """Move an unreadable state file aside instead of deleting it.

    Renames ``<path>`` to ``<path>.corrupt-<UTC timestamp>`` (a numeric
    suffix is appended if that name is already taken) and returns the new
    path.  Never overwrites an existing file: the destination is reserved
    with :meth:`~autoforge.safefs.SafeRoot.link`, which fails atomically with
    ``EEXIST`` when the name is already taken (a plain rename would silently
    replace a file created between the existence check and the move).  The
    directory entry itself is moved: a symbolic link (dangling or not) is
    archived as a link and the file it points to is never followed, modified
    or removed; a FIFO, socket or device entry is archived as that entry
    without being opened.  A directory cannot be hard-linked and is refused:
    it stays untouched and must be moved aside by hand.  Raises StateError
    when the move fails; the original entry is left untouched in that case.

    Where the filesystem makes no hard links (vfat/exFAT, some FUSE, SMB and
    overlay mounts; :class:`~autoforge.safefs.HardLinksUnavailable`) the
    name is reserved with
    :meth:`~autoforge.safefs.SafeRoot.copy_entry_exclusive` instead, which
    keeps the no-replace guarantee: a regular file is copied into a name
    created ``O_CREAT | O_EXCL`` and fsynced, a symbolic link is recreated
    with ``symlink(2)``.  A FIFO, socket or device cannot be reproduced that
    way and is refused there, untouched, like a directory is everywhere.

    Reservation and removal of the source are two syscalls on either path.
    A crash between them leaves ``path`` in place beside a complete archive
    of it; the next ``run --force`` archives it again under a new name, so
    the outcome is a duplicate copy and never a lost one.  (On the copy path
    a crash *during* the copy leaves a partial archive under a name later
    reservations will not reuse, beside the untouched source.)  The caller
    must hold the controller lock (the CLI does, via
    ``ControllerEngine.locked()``): a writer replacing ``path`` between the
    two syscalls would see the replacement removed.

    ``what`` names the file in every refusal: the scheduler quarantines its
    own ``scheduler.json`` with this primitive (``epic run --force``, ADR
    0008 D6.3, :func:`autoforge.scheduler_state.quarantine_scheduler_state`).
    """
    return _move_state_file_aside(
        path, root=root, suffix=CORRUPT_SUFFIX, what=what, verb="quarantined"
    )


def archive_state_file(
    path: str | Path, *, root: SafeRoot | None = None, what: str = "state file"
) -> Path:
    """Move a *readable* state file aside as ``<path>.archived-<UTC timestamp>``.

    The same primitive as :func:`quarantine_state_file`, with its own
    suffix: the name is reserved by ``link(2)`` (or an exclusive copy where
    the filesystem makes no hard links) and only then is ``path`` unlinked,
    so a crash between the two leaves both names and a re-run moves
    ``path`` aside again, under a new name; a state is never lost. Used by a
    scheduler namespace's archive (ADR 0008 D17.4,
    :func:`autoforge.run_namespace.archive_issue_state`), whose caller holds
    the issue's exclusive authority as quarantining's holds the controller
    lock. Raises StateError when there is nothing at ``path`` or the move
    fails; the original entry is left untouched in that case. ``what`` names
    the file in every refusal: ``epic archive`` moves a corrupt ``claim.json``
    aside with this primitive (:func:`autoforge.scheduler_state.archive_claim`).
    """
    return _move_state_file_aside(
        path, root=root, suffix=ARCHIVED_SUFFIX, what=what, verb="archived"
    )


def set_aside_state_directory(path: str | Path, *, root: SafeRoot) -> str:
    """Rename a directory found at the state file's name aside; the note saying so, or "".

    A save replaces whatever entry has the state file's name except a
    directory, which it refuses. That refusal is right wherever nobody knows
    what the directory is. It is wrong for the stop owed because an agent put
    one there while the controller held the state (#682): the held state would
    be lost with the process. The directory keeps its content, under
    :func:`quarantine_state_file`'s suffix; that primitive links, which no
    directory can be. A plain rename suffices here, since ``rename(2)`` never
    puts a directory over a file or over a directory that holds anything.
    """
    src = Path(path)
    st = root.lstat(src.name)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return ""
    aside = f"{src.name}{CORRUPT_SUFFIX}{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    root.rename(src.name, aside)
    return f"The directory found at {src} was moved, as it was, to {src.with_name(aside)}."


def _move_state_file_aside(
    path: str | Path, *, root: SafeRoot | None, suffix: str, what: str, verb: str
) -> Path:
    """Rename ``path`` to ``<path><suffix><UTC timestamp>`` without replacing anything.

    The link-then-unlink primitive behind :func:`quarantine_state_file` (its
    docstring is the contract) and :func:`archive_state_file`. ``what`` names
    the file and ``verb`` the operation in every refusal.
    """
    src = Path(path)
    fs, name, owned = _root_for(src, root)
    try:
        st = fs.lstat(name)
        if st is None:
            raise StateError(f"cannot move {what} {src} aside: it is gone")
        if stat.S_ISDIR(st.st_mode):
            raise StateError(
                f"cannot move {what} {src} aside: it is a directory; "
                "move it out of the way by hand and re-run"
            )
        source_identity = (st.st_dev, st.st_ino, st.st_mode)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        base = f"{name}{suffix}{stamp}"
        candidate = base
        hard_links = True

        def reserve(candidate: str) -> None:
            # link(2) reserves the name and the bytes in one syscall.  Where
            # the filesystem has none, the entry is reproduced under a name
            # created O_EXCL (or by symlink(2)), which is equally no-replace;
            # once that has been learned, later attempts skip the link.
            nonlocal hard_links
            if hard_links:
                try:
                    fs.link(name, candidate)
                    return
                except HardLinksUnavailable:
                    hard_links = False
            fs.copy_entry_exclusive(name, candidate)

        for n in range(1, _QUARANTINE_MAX_ATTEMPTS + 1):
            try:
                reserve(candidate)
            except FileExistsError:
                candidate = f"{base}.{n}"
                continue
            except StateError as exc:
                raise StateError(f"cannot move {what} {src} aside: {exc}") from exc
            current = fs.lstat(name)
            current_identity = (
                None if current is None else (current.st_dev, current.st_ino, current.st_mode)
            )
            if current_identity != source_identity:
                try:
                    fs.unlink(candidate)
                except StateError:  # pragma: no cover - cleanup best effort
                    pass
                raise StateError(
                    f"cannot move {what} {src} aside: it changed while being "
                    f"{verb}; refusing to remove the replacement"
                )
            try:
                fs.unlink(name)
            except StateError as exc:
                # Drop the reservation so the original is the only copy again,
                # and report the operation that failed rather than the syscall:
                # the caller asked to quarantine a file, not to unlink a name.
                try:
                    fs.unlink(candidate)
                except StateError:  # pragma: no cover - cleanup best effort
                    pass
                raise StateError(f"cannot move {what} {src} aside: {exc}") from exc
            return src.with_name(candidate)
        raise StateError(
            f"cannot move {what} {src} aside: "
            f"no free name after {_QUARANTINE_MAX_ATTEMPTS} attempts (last tried {candidate})"
        )
    finally:
        if owned:
            fs.close()
