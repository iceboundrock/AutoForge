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

import json
import os
import re
import stat
from collections.abc import Iterator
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
    LABEL_AGENT_PUBLISHES,
    LABEL_NONE,
    LAUNCH_LABELS,
    MAX_CONFLICT_REASON_CHARS,
    MAX_STORED_RATIONALE_CHARS,
    OPERATOR_ACTION_ID_RE,
    PR_BODY_ACTION_ID_RE,
    PUBLISHING_PHASES,
    Binding,
    EffectKind,
    PhaseEffects,
    load_phase_effects,
)
from .errors import ConfigurationError, StateError, StateProtocolError
from .evidence import EvidenceFields, RecordView, check_evidence
from .loop_guard import RESULT_NEEDS_FIX, root_cause_fields_problem, validate_review_history
from .memory import MAX_LAUNCH_SEQ, MemoryStore
from .memory import summarize as summarize_memory
from .provenance import ControllerIdentity, protocol_ranges, shown, shown_path
from .replan_txn import LEGACY_JOURNAL_PROTOCOLS, legacy_journal_refusal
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


# Protocol labels an older controller wrote that this one can still read,
# each subject to the boundary rules its successors introduced (see
# :meth:`AutoForgeState.from_dict`). Protocols 1-4 changed the replan
# journal, so those are the journal's; protocols 2 and 3 also changed the
# review binding (``_REVIEW_BINDING_GAPS``), protocol 4 only the journal.
# Protocol 5 is the last label before the controller owned external effects
# (ADR 0004 D13.1, #160): it is the immediate predecessor of protocol 7 (6 is
# skipped for good, never written) and is loaded under D13.2.
_LEGACY_PROTOCOLS = LEGACY_JOURNAL_PROTOCOLS | {"5"}
# The label before the controller could publish an acceptance comment
# (#211). A protocol-7 file is protocol 8's shape without the acceptance
# state: it carries the effect fields and is loaded with them, in every
# phase, and relabelled.
_PRE_ACCEPTANCE_PROTOCOL = "7"
# The label before a REMOTE run recorded its configuration (#219). A
# protocol-8 file is protocol 9's shape without ``config_fingerprint``: it
# is loaded in every phase with none, which is "not checked", and
# relabelled.
_PRE_CONFIG_PROTOCOL = "8"
# The label before candidate validation evidence (#172, ADR 0006 D15.1). A
# protocol-9 file is protocol 10's shape without the six Wave 2B fields: it
# is loaded in every phase with them empty (D15.4), and relabelled.
_PRE_VALIDATION_PROTOCOL = "9"
# The label before operator acceptance actions (#243, ADR 0004 D13.10). A
# protocol-10 file is protocol 11's shape without the operator-action
# state: it is loaded in every phase with ``operator_comment_outcomes: []``,
# no ``operator_targets``, ``operator_sources: null`` and
# ``operator_evidence: []``, and relabelled.
_PRE_OPERATOR_PROTOCOL = "10"
# The label before a run pinned its sandbox mode (#280). A protocol-11 file
# is protocol 12's shape without ``sandbox_pin``: it is loaded in every
# phase with none, which is "not checked", and relabelled.
_PRE_PIN_PROTOCOL = "11"
# The label before LOCAL mode's removal (#388, ADR 0009 D8). A protocol-12
# file is protocol 13's shape with the twelve fields of
# :data:`_LOCAL_FIELDS` beside it, each at its empty value in every REMOTE
# save: it is loaded in every phase with them dropped, and relabelled.
_PRE_LOCAL_REMOVAL_PROTOCOL = "12"
# The label before the operator's takeover effect (K11, #414, ADR 0004
# D9.4a). A protocol-13 file is protocol 14's shape: no field changed, and
# its effect records hold no K11, which its controller could not plan. It is
# loaded in every phase as it is, and relabelled; one that holds a K11
# record is refused (:func:`_refuse_takeover_records`).
_PRE_TAKEOVER_PROTOCOL = "13"
# The label before a FIX could replace its own PR's description (K12, #423,
# ADR 0004 D13.12). A protocol-14 file is this protocol's shape without the
# PR body state: it is loaded in every phase with ``pr_body_outcomes: []``,
# ``pr_body_source: null`` and ``pr_body_update: null``, and relabelled. An
# older file that carries any of it is refused (:func:`_refuse_pr_body_state`).
_PRE_PR_BODY_PROTOCOL = "14"
# The label before a stop's reason code was saved with it (#374, ADR 0011 D5
# as amended). A protocol-15 file is this protocol's shape without
# ``stop_code``: it is loaded in every phase with ``stop_code: ""`` (a stop
# saved with no code, which classifies ``unknown`` exactly as it did), and
# relabelled. An older file that carries the field is refused
# (:func:`_refuse_stop_code`).
_PRE_STOP_CODE_PROTOCOL = "15"
# The label before a blocked FIX could publish the commits it made (#433). A
# protocol-16 file is this protocol's shape without the partial fix state: it
# is loaded in every phase with ``partial_fix: {}`` and a FIX completion
# context gains ``unresolved: []`` and ``message: ""``, and relabelled. An
# older file that carries any of it is refused (:func:`_refuse_partial_fix_state`).
_PRE_PARTIAL_FIX_PROTOCOL = "16"
# The label before the automatic-recovery journal (#434). A protocol-17 file
# is protocol 18's shape without ``auto_recovery``: it is loaded in every
# phase with ``auto_recovery: {}`` (no decision taken, the allowance of every
# step unspent), and relabelled. An older file that carries the field is
# refused (:func:`_refuse_auto_recovery_state`).
_PRE_AUTO_RECOVERY_PROTOCOL = "17"
# The label before a reply delivered before a failed launch end was kept in
# the state (#479, R1-F1 of PR #481). A protocol-18 file is this protocol's
# shape without ``delivered_reply``: it is loaded in every phase with
# ``delivered_reply: {}`` (no reply kept, which is all an older controller
# could leave: it held such a reply in memory only), and relabelled. An older
# file that carries the field is refused (:func:`_refuse_delivered_reply`).
_PRE_DELIVERED_REPLY_PROTOCOL = "18"
# The label before Issue Working Memory (#317). A protocol-19 file is
# protocol 20's shape without ``issue_memory`` and ``launch_seq``: it is
# loaded in every phase with Memory off and the ordinal at ``step_count``,
# and relabelled. An older file that carries either is refused.
_PRE_MEMORY_PROTOCOL = "19"
# The label before a REVIEW finding could carry the reviewer's root-cause
# links and criterion label (#452). A protocol-20 file is this protocol's
# shape: no field changed, and no finding it holds carries
# ``same_root_cause_as`` or ``criterion``, which its controller never wrote.
# It is loaded in every phase as it is, and relabelled; one whose findings
# carry either key is refused (:func:`_refuse_root_cause_fields`).
_PRE_ROOT_CAUSE_PROTOCOL = "20"
# The label before a review round's entry kept the resolutions its FIX
# reported (#453). A protocol-21 file is this protocol's shape but for them:
# it is loaded in every phase, each ``needs_fix`` round of its
# ``review_history`` marked ``fix_resolutions_unknown`` (its FIX may have
# claimed anything; only ``last_fix_resolutions`` held the last one), and
# relabelled. An older file whose history carries any of the FIX keys is
# refused (:func:`_refuse_fix_history_fields`).
_PREVIOUS_PROTOCOL = "21"
# Every label :meth:`AutoForgeState.from_dict` has a rule for: the current
# one and each older one it migrates or refuses by its own rule. Any other
# label is refused by :func:`protocol_support`'s classification before the
# file's phase or fields are read (#265).
SUPPORTED_PROTOCOLS: frozenset[str] = frozenset(
    _LEGACY_PROTOCOLS
    | {
        _PRE_ACCEPTANCE_PROTOCOL,
        _PRE_CONFIG_PROTOCOL,
        _PRE_VALIDATION_PROTOCOL,
        _PRE_OPERATOR_PROTOCOL,
        _PRE_PIN_PROTOCOL,
        _PRE_LOCAL_REMOVAL_PROTOCOL,
        _PRE_TAKEOVER_PROTOCOL,
        _PRE_PR_BODY_PROTOCOL,
        _PRE_STOP_CODE_PROTOCOL,
        _PRE_PARTIAL_FIX_PROTOCOL,
        _PRE_AUTO_RECOVERY_PROTOCOL,
        _PRE_DELIVERED_REPLY_PROTOCOL,
        _PRE_MEMORY_PROTOCOL,
        _PRE_ROOT_CAUSE_PROTOCOL,
        _PREVIOUS_PROTOCOL,
        __protocol_version__,
    }
)
# A label as every controller writes it: a decimal number without a sign or
# a leading zero. Nine digits bound the conversion; a longer one is no label
# the numbering rule (#23) will reach, and is unknown.
_CANONICAL_LABEL_RE = re.compile(r"[1-9][0-9]{0,8}")
# The persisted label, its writer's version and its run id are shown in a
# protocol refusal only this far, and only in the shape a controller writes.
_MAX_SHOWN_LABEL_CHARS = 64
_WRITER_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+!_-]{0,63}")
# The fields protocol 7 added (#160): the effect records, the entry
# observation and the completion context of the current phase entry, and the
# launch label. A legacy file never carries one; one that does is a hand edit
# or a foreign file, not an older controller's state.
_EFFECT_FIELDS = ("effect_records", "entry_observation", "completion_context", "launch_label")
# The field protocol 8 added (#211): the outcomes of this PR's acceptance
# actions. Protocol 8 also added a K9 effect kind, an ``acceptance_source``
# to each FIX context resolution, an ``acceptance_comment_url`` to each
# REMOTE ``last_fix_resolutions`` entry and an optional ``action`` to an
# ``unblock_history`` entry (:func:`_acceptance_state_in`).
_ACCEPTANCE_FIELDS = ("acceptance_outcomes",)
# The field protocol 9 added (#219): the configuration a REMOTE run was
# recorded under (:mod:`autoforge.config_fingerprint`), ``{}`` when none is.
_CONFIG_FIELDS = ("config_fingerprint",)
# The fields protocol 10 added (#172, ADR 0006 D11.2): the validation
# records, the attempt marker, the REVIEW evidence binding, the review
# certificate, the producer failure counter and the override watermark
# (:mod:`autoforge.evidence`). An older file never carries one.
_VALIDATION_FIELDS = (
    "validation_records",
    "validation_attempt",
    "review_evidence",
    "review_certificate",
    "producer_validation_failure",
    "validation_override_seq",
)
# The field protocol 11 added (#243): the outcomes of this PR's operator
# actions. Protocol 11 also added the K10 effect kind, a FIX entry
# observation's ``operator_targets``, a FIX context resolution's
# ``operator_sources`` and a REMOTE ``last_fix_resolutions`` entry's
# ``operator_evidence`` (:func:`_operator_state_in`).
_OPERATOR_FIELDS = ("operator_comment_outcomes",)
# The field protocol 12 added (#280): the sandbox mode the run is pinned to
# (:mod:`autoforge.sandbox_pin`), ``{}`` when none is.
_PIN_FIELDS = ("sandbox_pin",)
# The field protocol 15 added (#423): the outcomes of this PR's K12 updates.
# Protocol 15 also added the K12 effect kind, a FIX entry observation's
# ``pr_body_sha256``, a FIX context resolution's ``pr_body_source`` and a
# ``last_fix_resolutions`` entry's ``pr_body_update`` (:func:`_pr_body_state_in`).
_PR_BODY_FIELDS = ("pr_body_outcomes",)
# The field protocol 16 added (#374): the reason code the sink that entered
# BLOCKED or FAILED named (``stop_classification.StopReasonCode``'s value),
# ``""`` in every other phase and for a stop saved before it.
_STOP_FIELDS = ("stop_code",)
# The field protocol 17 added (#433): the partial fix a blocked FIX published,
# ``{}`` when none. Protocol 17 also added a FIX completion context's
# ``unresolved`` and ``message`` (:func:`_partial_fix_state_in`).
_PARTIAL_FIX_FIELDS = ("partial_fix",)
# The field protocol 18 added (#434): the automatic-recovery journal
# (:class:`autoforge.auto_recovery.RecoveryJournal`), ``{}`` when no decision
# was ever taken.
_AUTO_RECOVERY_FIELDS = ("auto_recovery",)
# The field protocol 19 added (#479, R1-F1 of PR #481): the reply a launch
# delivered before it timed out or exited badly, kept with its binding while
# the step's checks decide on it, ``{}`` when none is.
_DELIVERED_REPLY_FIELDS = ("delivered_reply",)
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
# The twelve fields LOCAL mode wrote into every state file (ADR 0009 C2),
# each with the value every REMOTE save wrote. Protocol 13 removed them with
# LOCAL (#388, ADR 0009 D8): a file labelled 12 or older loads with each one
# dropped when it is absent or at that value, and is refused when one holds
# anything else, since only LOCAL code ever wrote one. A protocol-13 file
# never carries one, so one that does is refused as an unknown field.
_LOCAL_FIELDS: dict[str, object] = {
    "feature_spec_path": "",
    "feature_spec_sha256": "",
    "base_head_sha": "",
    "base_branch": "",
    "local_run_contract": {},
    "workspace_fingerprint": "",
    "reviewed_workspace_fingerprint": "",
    "local_fix_rounds": 0,
    "local_pending_phase": "",
    "local_pending_fingerprint": "",
    "local_pending_attempts": 0,
    "baseline_dirty_paths": [],
}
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
    "changed",
    "reason",
)
# A ``last_fix_resolutions`` entry's ``pr_body_update``: the receipt the next
# reviewer is handed, what the controller verified and never a judgement of
# the text. ``null`` on every other resolution.
_PR_BODY_RECEIPT_KEYS = (
    "action_id",
    "pr_url",
    "base_sha256",
    "body_sha256",
    "reviewed_head_sha",
    "changed",
)
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
# The phases in which the persisted clean review is consumed by the merge
# gate, and so the phases a state without the review's full binding cannot
# be loaded in.
_MERGE_PHASES = (Phase.READY_FOR_MERGE, Phase.MERGE)
# What each pre-protocol-4 label failed to record about the completed
# review, for the refusal text: the binding the merge gate requires that
# the file cannot supply. A legacy label absent here (protocol 4) recorded
# the review whole; only its replan journal is subject to a boundary rule.
_REVIEW_BINDING_GAPS = {
    "1": "which PR and base branch that review was posted on",
    "2": "which PR and base branch that review was posted on",
    "3": "which merge base that review's diff was computed from",
}
# A persisted commit id is a full lower-case SHA or empty (nothing bound).
# Matched with ``fullmatch``: ``$`` alone would accept a trailing newline.
_SHA40_RE = re.compile(r"[0-9a-f]{40}")


def _legacy_review_binding_refusal(
    data: dict, phase: Phase, *, protocol: str, written_by: str
) -> str:
    """Why a pre-protocol-4 state cannot be loaded, or ``""`` when it can.

    Protocol 3 added ``reviewed_pr_url`` and ``reviewed_base_ref`` next to
    ``reviewed_head_sha``, protocol 4 added ``reviewed_merge_base_sha``
    (#96), and the merge gate refuses a clean review that lacks any of
    them. A file in any phase but READY_FOR_MERGE or MERGE is loaded as is:
    nothing in it consumes the binding before the next completed review
    writes it. A file parked in one of the merge phases holds a clean
    review that the gate could only accept by binding it, now, to the run's
    current PR, base and merge base -- and a binding reconstructed from the
    very fields it exists to check is no binding. It is refused at the
    boundary, with the PR and HEAD named so the operator can decide on
    GitHub whether the PR is done, and never read as corruption: it was
    written whole.

    ``data`` is read defensively: this runs before any schema check.
    """
    if phase not in _MERGE_PHASES or protocol not in _REVIEW_BINDING_GAPS:
        return ""

    def _text(name: str) -> str:
        value = data.get(name)
        return value if isinstance(value, str) and value else "(none)"

    return (
        f"state file was written by controller {written_by or '(unknown)'} under "
        f"protocol_version {protocol!r} and is in phase {phase.value} with a clean review of "
        f"PR {_text('current_pr_url')} at HEAD {_text('reviewed_head_sha')}; protocol "
        f"{protocol!r} did not record {_REVIEW_BINDING_GAPS[protocol]}, and this controller "
        "does not bind it to the run's current PR, base and merge base after the fact. "
        "Nothing was merged or counted by this controller. Check the PR on GitHub: if "
        "it is already MERGED the issue is done and the run should continue from the next "
        "issue; if it is OPEN, start a new run for the issue, which adopts the PR and "
        "reviews it again. The state file was left unchanged"
    )


class ProtocolSupport(Enum):
    """How this controller stands to a state file's ``protocol_version`` (#265).

    Decided by the label alone (:func:`protocol_support`), before anything
    else of the file but its mode is read. A supported label is only
    admission to the loader's own rules: a ``CURRENT`` file is still held to
    every field check, and a ``LEGACY`` one to its label's migration and
    refusals. An unsupported label is refused, never reinterpreted.
    """

    #: The protocol this controller writes (an unlabelled file is read as it).
    CURRENT = "supported-current"
    #: An older label the loader migrates, or refuses by its own rule.
    LEGACY = "supported-legacy"
    #: A decimal label above this controller's: a newer controller's file.
    NEWER = "unsupported-newer"
    #: Any other label (6, which is skipped for good, 0, a non-decimal or
    #: non-string one): no controller writes it.
    UNKNOWN = "unsupported-unknown"

    @property
    def supported(self) -> bool:
        return self in (ProtocolSupport.CURRENT, ProtocolSupport.LEGACY)


def protocol_support(label: object) -> ProtocolSupport:
    """Classify a persisted ``protocol_version`` against this controller; pure."""
    if not isinstance(label, str):
        return ProtocolSupport.UNKNOWN
    if label == __protocol_version__:
        return ProtocolSupport.CURRENT
    if label in SUPPORTED_PROTOCOLS:
        return ProtocolSupport.LEGACY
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
    """Why ``data``'s label is refused, naming this controller (#265).

    The message keeps the loader's first words, ``unsupported
    protocol_version <label> (controller speaks <protocol>)``, and adds the
    running controller's identity
    (:meth:`autoforge.provenance.ControllerIdentity.summary`), so every path
    that shows a state refusal by its text alone (a scheduler namespace's
    ``uncertain`` detail, the reverse guard's problem, a worker's error)
    names the code that refused it. The run id and the writer's version are
    carried only in the shape a controller writes them: the file was not
    loaded, so nothing else of it is vouched for.
    """
    support = protocol_support(label)
    assert not support.supported, label
    shown = _shown_label(label)
    identity = ControllerIdentity.current()
    reads = protocol_ranges(SUPPORTED_PROTOCOLS)
    if support is ProtocolSupport.NEWER:
        why = "a newer AutoForge wrote it"
    else:
        why = "no AutoForge protocol has that label"
    headline = (
        f"unsupported protocol_version {shown} (controller speaks {__protocol_version__!r}): {why}"
    )
    reason = (
        f"{headline}, and this controller, {identity.summary()}, reads protocols {reads}; "
        "it is refused and left unchanged"
    )
    return StateProtocolError(
        reason,
        headline=headline,
        label=shown,
        support=support.value,
        newer=label if support is ProtocolSupport.NEWER and isinstance(label, str) else "",
        run_id=_recorded(data.get("run_id"), RUN_ID_RE),
        written_by=_recorded(data.get("controller_version"), _WRITER_VERSION_RE),
    )


def _drop_local_fields(kwargs: dict, protocol: str) -> None:
    """ADR 0009 D8's step 3: drop the empty LOCAL fields of an older file, or refuse it.

    ``protocol`` is the file's label, one this controller loads and older
    than its own. A field absent or at the value every REMOTE save wrote
    (``""``, ``0``, ``{}``, ``[]``, matched by type as well) is dropped. A
    field holding anything else is refused: only LOCAL code ever wrote one,
    so in a file whose mode is REMOTE it is a hand edit or a foreign file,
    and dropping it would discard what the label cannot explain. Nothing is
    migrated from it.
    """
    held = sorted(
        name
        for name, empty in _LOCAL_FIELDS.items()
        if name in kwargs and not (type(kwargs[name]) is type(empty) and kwargs[name] == empty)
    )
    if held:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r} and carries LOCAL mode's "
            f"{', '.join(repr(n) for n in held)} with a value; LOCAL mode is removed and "
            "only it ever wrote one, so the file is a hand edit or a foreign file, not REMOTE "
            "state, and it is not migrated; refusing to load"
        )
    for name in _LOCAL_FIELDS:
        kwargs.pop(name, None)


@dataclass
class AutoForgeState:
    protocol_version: str = __protocol_version__
    controller_version: str = __version__
    prompt_version: str = __prompt_version__

    run_id: str = ""

    # Which workflow this run executes: always REMOTE, the one there is. A
    # state file written before LOCAL mode existed has no 'mode' key and
    # loads as REMOTE; any other value is refused (see from_dict).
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
    # An entry written before per-finding digests existed has no
    # 'resolutions' key at all and keeps the count-only stagnation rule; a
    # present but malformed field is corruption and fails loudly on load.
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
    # ``agent_publishes`` when the agent was told to perform the phase's
    # writes, ``controller_publishes`` when the controller performs them, ""
    # before a launch. Every pre-launch save records it; it is read only while
    # ``attempt >= 1``.
    launch_label: str = ""

    # Agent invocations attempted for the current phase (reset on transition).
    attempt: int = 0
    # Total executed steps across the run (never reset).
    step_count: int = 0
    # Human-readable reason when phase is BLOCKED/FAILED. Redacted and then
    # bounded to ``MAX_BLOCK_REASON_CHARS`` by every engine writer (#88); a
    # longer value in a file is accepted on load (an older controller wrote
    # it) and is never rewritten by the load.
    block_reason: str = ""
    # The reason code the sink that entered BLOCKED or FAILED named (#374,
    # ADR 0011 D5 as amended): a ``StopReasonCode`` value, ``unknown`` when
    # the sink named none, ``""`` in every other phase and for a stop saved
    # before protocol 16. Written with the phase by the engine's two stop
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
    # ADR 0015 D19: advisory store and monotonic launch-intent identity.
    issue_memory: dict = field(default_factory=dict)
    launch_seq: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["phase"] = self.phase.value
        d["mode"] = self.mode.value
        return d

    def memory(self) -> MemoryStore:
        return MemoryStore(self.repository, self.run_id, self.launch_seq, self.issue_memory)

    def memory_summary(self) -> dict:
        """``status``'s Memory summary: the current issue's records by status.

        An empty store (Memory off, a migrated checkpoint) is summarized
        without Memory's scope validation (:func:`autoforge.memory.summarize`).
        """
        return summarize_memory(
            self.repository,
            self.run_id,
            self.launch_seq,
            self.issue_memory,
            self.current_issue_url,
        )

    def memory_setting(self, enabled: bool) -> dict:
        """The validated checkpoint value with a new opt-in setting, without a write."""
        if not enabled and not self.issue_memory:
            return {}
        raw = self.issue_memory or {"run_id": self.run_id, "events": [], "texts": {}, "refusals": 0}
        raw = {**raw, "enabled": enabled}
        return MemoryStore(self.repository, self.run_id, self.launch_seq, raw).encode()

    @classmethod
    def from_dict(cls, data: dict) -> AutoForgeState:
        if not isinstance(data, dict):
            raise StateError("state file must contain a JSON object")
        # A state file written before LOCAL mode existed carries no 'mode'
        # key; it is a REMOTE run and must keep loading unchanged. Every
        # other value but "REMOTE" is refused here, "LOCAL" included (ADR
        # 0009 D4, D8 step 1): under every label, before anything else of
        # the file is read, so a LOCAL file never reaches the steps below.
        raw_mode = data.get("mode", WorkflowMode.REMOTE.value)
        if isinstance(raw_mode, WorkflowMode):
            mode = raw_mode
        else:
            try:
                mode = WorkflowMode(raw_mode)
            except ValueError:
                raise StateError(f"state file has unknown mode {raw_mode!r}") from None
        # Then the label, before the phase and every field (#265): a newer
        # controller may have added a phase or a field, and its file must be
        # reported as a newer protocol, naming the controller that refused
        # it, never as an unknown phase or a pile of unknown fields. A label
        # this controller has no rule for is refused here, unchanged and
        # never reinterpreted (:func:`protocol_support`); a supported one
        # only reaches the per-label rules below.
        raw_protocol = data.get("protocol_version", __protocol_version__)
        if not protocol_support(raw_protocol).supported:
            raise _protocol_refusal(data, raw_protocol)
        try:
            phase = Phase(data["phase"])
        except KeyError:
            raise StateError("state file missing required field 'phase'") from None
        except ValueError:
            raise StateError(f"state file has unknown phase {data.get('phase')!r}") from None
        # The protocol version decides what "unknown field" even means, so it
        # is checked before the fields are: a file written by a newer
        # controller must be reported as an unsupported protocol, not as a
        # pile of typos.
        #
        # Each protocol step added bindings, and an old file is loaded
        # exactly when nothing in it depends on the binding it lacks:
        #
        # - 1 -> 2: the replan journal records the PR and issue its decision
        #   was made on. A protocol-1 file with no replan in flight is a
        #   protocol-2 file with an old label; one with a replan in flight is
        #   refused with the transaction described, never migrated by filling
        #   the decision from the run's current PR and issue (the rebinding
        #   the fields forbid) and never handed to the journal loader, which
        #   would call it corrupt (:func:`replan_txn.legacy_journal_refusal`).
        # - 2 -> 3: the completed review records the PR it was posted on and
        #   the base branch it was bound to, and the merge gate requires
        #   both; the replan journal records the base its decision was bound
        #   to and the base it checkpointed, and the supersede requires both.
        #   A protocol-2 file with a replan in flight is refused exactly as a
        #   protocol-1 one is, for the base instead of the PR and issue. A
        #   protocol-2 file parked in READY_FOR_MERGE or MERGE holds a clean
        #   review the gate could only accept by binding it to the run's
        #   current PR and base -- the substitution the fields exist to catch
        #   -- so it is refused with the PR and HEAD named
        #   (:func:`_legacy_review_binding_refusal`). In any other phase the
        #   next review writes the binding, and the file is loaded as is.
        # - 3 -> 4: the completed review records the merge base its diff was
        #   computed from, and the merge gate requires it; the replan journal
        #   records the merge base its decision was bound to and the one it
        #   checkpointed, and the supersede requires both (#96). A protocol-3
        #   file with a replan in flight is refused exactly as a protocol-2
        #   one is, for the merge base instead of the base, and never
        #   migrated by reading the merge base GitHub reports now (the base
        #   may have been rewritten since, which is what the field detects);
        #   one parked in READY_FOR_MERGE or MERGE is refused exactly as a
        #   protocol-2 one is, for the merge base instead of the PR and base;
        #   in any other phase the next review writes the binding and the
        #   file is loaded as is.
        # - 4 -> 5: the replan journal records, with the close intent, the
        #   source PR's closed issue-event count and the number of close
        #   attempts, which is what lets a resume that finds the source OPEN
        #   prove the close never ran and retry it once (#69). The review
        #   binding did not change, so a protocol-4 file is loaded in every
        #   phase; only a replan journal at SUPERSEDE_INTENT or later is
        #   refused, and never migrated by reading the count GitHub reports
        #   now (which would record the close the field exists to detect as
        #   if it predated the intent). A journal before the write is written
        #   exactly as protocol 5 writes it and is loaded as such.
        #
        # The label is rewritten on the next save. A file that is refused is
        # left unchanged (``run --force`` moves it aside like any unreadable
        # one).
        # - 5 -> 7: the controller performs a phase's external writes itself
        #   and journals each one (effect records, the entry observation, the
        #   completion context, the launch label; ADR 0004 D13.1). A legacy
        #   file has none of them and is loaded with none (D13.2): there is
        #   nothing to reconstruct, because an agent-performed write was never
        #   journaled and is classified by the next entry from GitHub (D9).
        #   Its launch label is ``agent_publishes`` when the file records a
        #   launch of a publishing phase (``attempt >= 1``), which is what
        #   lets the first re-entry of a phase this version publishes itself
        #   adopt an agent-posted object once (D13.3, D13.7). A legacy file
        #   that carries a non-empty value in any of the new fields is
        #   refused, never merged.
        # - 7 -> 8: a FIX may publish one acceptance comment on the run's
        #   issue (K9, #211), recorded in ``acceptance_outcomes``, a FIX
        #   context resolution's ``acceptance_source``, a REMOTE
        #   ``last_fix_resolutions`` entry's ``acceptance_comment_url`` and
        #   an unblock entry's ``action``. An older file carries none of them
        #   and is loaded in every phase with none: ``acceptance_source``
        #   null and ``acceptance_comment_url`` "" (nothing was published).
        #   An older file that carries any of them is refused, never merged.
        # - 8 -> 9: a REMOTE run records the configuration it was created
        #   under (``config_fingerprint``, #219), which ``resume``, ``step``
        #   and ``unblock`` compare their own with. An older file has none
        #   and is loaded in every phase with none, which is "not checked"
        #   (the next of those commands records one). It is never filled
        #   from the configuration of the moment at load: that is the
        #   rebinding the record exists to catch, and a load (``status``)
        #   runs on no configuration. An older file that carries the field,
        #   even empty, is refused, never merged.
        # - 9 -> 10: candidate validation evidence (#172, ADR 0006 D15.1):
        #   the validation records, the attempt marker, the REVIEW evidence
        #   binding, the review certificate, the producer failure counter and
        #   the override watermark. An older file has none of them and is
        #   loaded in every phase with them empty (D15.4): nothing is
        #   fabricated, and what an empty field means is the gates' to
        #   decide. An older file that carries any of them, even empty, is
        #   refused, never merged.
        # - 10 -> 11: operator acceptance actions (K10, #243): the operator
        #   posts a comment on another issue and the controller verifies it.
        #   ``operator_comment_outcomes``, a K10 effect record, a FIX entry
        #   observation's ``operator_targets``, a FIX context resolution's
        #   ``operator_sources`` and a REMOTE ``last_fix_resolutions``
        #   entry's ``operator_evidence``. An older file has none of them and
        #   is loaded in every phase with none (a FIX entry observed under
        #   protocol 10 therefore offers no operator action). An older file
        #   that carries any of them is refused, never merged.
        # - 11 -> 12: every run pins its sandbox mode (``sandbox_pin``,
        #   #280), which ``resume``, ``step`` and ``unblock`` hold their own
        #   mode against. An older file has none and is loaded in every phase
        #   with none, which is "not checked" (the next of those commands
        #   pins one). It is never filled at load from the configuration of
        #   the moment: a load (``status``) runs on no configuration, and the
        #   mode a command runs under is what the pin is compared with. An
        #   older file that carries the field, even empty, is refused, never
        #   merged.
        # - 12 -> 13: LOCAL mode is removed (#388, ADR 0009 D8), and with it
        #   the twelve fields it wrote into every file (:data:`_LOCAL_FIELDS`).
        #   After every rule above, a file labelled 12 or older is loaded with
        #   each one dropped when it is absent or at its empty value, and is
        #   refused, unchanged, when one holds anything else
        #   (:func:`_drop_local_fields`). A protocol-13 or unlabelled file
        #   carrying one, even empty, is refused by the unknown-field check.
        # - 14 -> 15: a FIX may replace the description of its own PR (K12,
        #   #423). ``pr_body_outcomes``, a K12 effect record, a FIX entry
        #   observation's ``pr_body_sha256``, a FIX context resolution's
        #   ``pr_body_source`` and a ``last_fix_resolutions`` entry's
        #   ``pr_body_update``. An older file has none of them and is loaded in
        #   every phase with none (a FIX entry observed under protocol 14
        #   therefore offers no update). An older file that carries any of
        #   them is refused, never merged.
        # - 15 -> 16: a stop's reason code is saved with it (#374, ADR 0011
        #   D5 as amended): ``stop_code``. An older file is loaded in every
        #   phase with ``""``, a stop saved with no code, which classifies
        #   ``unknown`` as it always did. An older file that carries the
        #   field, even empty, is refused, never merged.
        # - 16 -> 17: a blocked FIX may publish the commits it made (#433):
        #   ``partial_fix``, and a FIX completion context's ``unresolved`` and
        #   ``message``. An older file is loaded in every phase with
        #   ``partial_fix: {}`` and a FIX context gains ``unresolved: []`` and
        #   ``message: ""`` (a plan of a fix that resolved every finding,
        #   which is all an older controller planned). An older file that
        #   carries any of it is refused, never merged.
        # - 17 -> 18: the automatic-recovery journal (#434): ``auto_recovery``.
        #   An older file is loaded in every phase with ``{}`` (no decision
        #   taken, every step's allowance unspent). An older file that carries
        #   the field, even empty, is refused, never merged.
        # - 18 -> 19: a reply delivered before a failed launch end is kept
        #   while the step's checks decide on it (#479, R1-F1 of PR #481):
        #   ``delivered_reply``. An older file is loaded in every phase with
        #   ``{}`` (an older controller kept none). An older file that carries
        #   the field, even empty, is refused, never merged.
        written_by = str(data.get("controller_version", ""))
        legacy = isinstance(raw_protocol, str) and raw_protocol in _LEGACY_PROTOCOLS
        if legacy:
            if raw_protocol in LEGACY_JOURNAL_PROTOCOLS:
                refusal = legacy_journal_refusal(
                    data.get("replan_transaction", {}),
                    protocol=raw_protocol,
                    written_by=written_by,
                )
                if refusal:
                    raise StateError(refusal)
            refusal = _legacy_review_binding_refusal(
                data, phase, protocol=str(raw_protocol), written_by=written_by
            )
            if refusal:
                raise StateError(refusal)
            # The label decides, not the shape: a protocol-7 effect field
            # may sit in a legacy file at its empty value, but effect state
            # the labelled controller could never have written is a hand
            # edit or a foreign file, and is refused rather than merged.
            # Protocol 8's acceptance state is refused whatever its value.
            planted = sorted(
                name for name in _EFFECT_FIELDS if data.get(name, "") not in ([], {}, "")
            )
            if planted:
                raise StateError(
                    f"state file is labelled protocol_version {raw_protocol!r}, which never "
                    f"wrote {', '.join(repr(n) for n in planted)}; refusing to load a "
                    "legacy file that carries protocol-7 effect state -- it is a hand edit "
                    "or a foreign file, not an older controller's state"
                )
            _refuse_acceptance_state(data, str(raw_protocol))
            _refuse_config_fingerprint(data, str(raw_protocol))
            _refuse_validation_fields(data, str(raw_protocol))
            _refuse_operator_state(data, str(raw_protocol))
            _refuse_sandbox_pin(data, str(raw_protocol))
        elif raw_protocol == _PRE_ACCEPTANCE_PROTOCOL:
            # 7 -> 8 (#211): the same shape without the acceptance-action
            # state. Every protocol-7 save wrote the effect fields, exactly
            # as a protocol-8 one does; the acceptance state it never wrote
            # is refused, never merged, and so is a recorded configuration.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS, "effect state")
            _refuse_acceptance_state(data, raw_protocol)
            _refuse_config_fingerprint(data, raw_protocol)
            _refuse_validation_fields(data, raw_protocol)
            _refuse_operator_state(data, raw_protocol)
            _refuse_sandbox_pin(data, raw_protocol)
        elif raw_protocol == _PRE_CONFIG_PROTOCOL:
            # 8 -> 9 (#219): the same shape without the recorded
            # configuration, which it never wrote and which is refused.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS + _ACCEPTANCE_FIELDS, "effect state")
            _refuse_config_fingerprint(data, raw_protocol)
            _refuse_validation_fields(data, raw_protocol)
            _refuse_operator_state(data, raw_protocol)
            _refuse_sandbox_pin(data, raw_protocol)
        elif raw_protocol == _PRE_VALIDATION_PROTOCOL:
            # 9 -> 10 (#172): the same shape without the validation
            # evidence, which it never wrote and which is refused.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS + _ACCEPTANCE_FIELDS, "effect state")
            _require_fields(
                data,
                raw_protocol,
                _CONFIG_FIELDS,
                "recorded configuration",
                "not a run with none recorded",
            )
            _refuse_validation_fields(data, raw_protocol)
            _refuse_operator_state(data, raw_protocol)
            _refuse_sandbox_pin(data, raw_protocol)
        elif raw_protocol == _PRE_OPERATOR_PROTOCOL:
            # 10 -> 11 (#243): the same shape without the operator-action
            # state, which it never wrote and which is refused.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS + _ACCEPTANCE_FIELDS, "effect state")
            _require_fields(
                data,
                raw_protocol,
                _CONFIG_FIELDS,
                "recorded configuration",
                "not a run with none recorded",
            )
            _require_fields(
                data,
                raw_protocol,
                _VALIDATION_FIELDS,
                "validation evidence",
                "not a run with no evidence",
            )
            _refuse_operator_state(data, raw_protocol)
            _refuse_sandbox_pin(data, raw_protocol)
        elif raw_protocol == _PRE_PIN_PROTOCOL:
            # 11 -> 12 (#280): the same shape without the sandbox pin, which
            # it never wrote and which is refused.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS + _ACCEPTANCE_FIELDS, "effect state")
            _require_fields(
                data,
                raw_protocol,
                _CONFIG_FIELDS,
                "recorded configuration",
                "not a run with none recorded",
            )
            _require_fields(
                data,
                raw_protocol,
                _VALIDATION_FIELDS,
                "validation evidence",
                "not a run with no evidence",
            )
            _require_fields(
                data,
                raw_protocol,
                _OPERATOR_FIELDS,
                "operator-action outcomes",
                "not a PR with none",
            )
            _refuse_sandbox_pin(data, raw_protocol)
        elif raw_protocol not in (
            _PRE_LOCAL_REMOVAL_PROTOCOL,
            _PRE_TAKEOVER_PROTOCOL,
            _PRE_PR_BODY_PROTOCOL,
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Unreachable while SUPPORTED_PROTOCOLS names exactly the labels
            # of the branches above (pinned in tests/test_protocol_compat.py); kept so
            # a label added to the set and to no branch is still refused
            # rather than loaded as the current protocol.
            raise StateError(
                f"unsupported protocol_version {_shown_label(raw_protocol)} "
                f"(controller speaks {__protocol_version__!r})"
            )
        else:
            # Protocol 12, 13 and 14 write the same fields but LOCAL's
            # twelve, which step 3 below handles; protocol 14 adds an effect
            # kind (K11), which an older file is refused for carrying
            # (:func:`_refuse_takeover_records`), protocol 15 the PR body
            # state, protocol 16 the stop code, protocol 17 the partial fix
            # state, protocol 18 the recovery journal and protocol 19 the
            # delivered reply, each required of its own files below. Only a
            # legacy label
            # loads with no effect state (D13.2). Every
            # protocol-7 save writes all four fields, so one that is absent
            # is a truncation or a hand edit, never "nothing planned": a
            # missing ``effect_records`` read as the empty default would let
            # the phase complete from its context with a pending effect never
            # performed.
            _require_fields(data, raw_protocol, _EFFECT_FIELDS + _ACCEPTANCE_FIELDS, "effect state")
            # Every protocol-9 save writes it, ``{}`` included, so an absent
            # one is not "not recorded": read as the empty default it would
            # switch the configuration check off for the rest of the run.
            _require_fields(
                data,
                raw_protocol,
                _CONFIG_FIELDS,
                "recorded configuration",
                "not a run with none recorded",
            )
            # Every protocol-10 save writes all six, so an absent one is a
            # truncation or a hand edit: a missing ``validation_attempt``
            # read as "no marker" would hide a crash the resume path must
            # record, and a missing ``review_certificate`` would read as one
            # never issued.
            _require_fields(
                data,
                raw_protocol,
                _VALIDATION_FIELDS,
                "validation evidence",
                "not a run with no evidence",
            )
            # Every protocol-11 save writes it, ``[]`` included, so an
            # absent one is a truncation or a hand edit: read as the empty
            # default it would drop a declined action of the round and let
            # the same request through again.
            _require_fields(
                data,
                raw_protocol,
                _OPERATOR_FIELDS,
                "operator-action outcomes",
                "not a PR with none",
            )
            # Every protocol-12 save writes it, ``{}`` included, so an
            # absent one is not "not pinned": read as the empty default it
            # would switch the sandbox check off for the rest of the run.
            _require_fields(
                data,
                raw_protocol,
                _PIN_FIELDS,
                "sandbox pin",
                "not a run with none pinned",
            )
        if raw_protocol in (
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Every protocol-15 save writes it, ``[]`` included, so an absent
            # one is a truncation or a hand edit: read as the empty default it
            # would drop a declined update of the round and let it through.
            _require_fields(
                data, raw_protocol, _PR_BODY_FIELDS, "PR body update outcomes", "not a PR with none"
            )
        else:
            # 14 -> 15 (#423): K12's state is written from protocol 15 on.
            _refuse_pr_body_state(data, str(raw_protocol))
        if raw_protocol not in (
            _PRE_PR_BODY_PROTOCOL,
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # 13 -> 14 (#414): K11 is planned from protocol 14 on.
            _refuse_takeover_records(data, str(raw_protocol))
        if raw_protocol in (
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Every protocol-16 save writes it, ``""`` included, so an absent
            # one is a truncation or a hand edit, never "no code was saved".
            _require_fields(
                data, raw_protocol, _STOP_FIELDS, "stop code", "not a stop saved with none"
            )
        else:
            # 15 -> 16 (#374): the stop code is written from protocol 16 on.
            _refuse_stop_code(data, str(raw_protocol))
        if raw_protocol in (
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Every protocol-17 save writes it, ``{}`` included, so an absent
            # one is a truncation or a hand edit, never "no partial fix".
            _require_fields(
                data,
                raw_protocol,
                _PARTIAL_FIX_FIELDS,
                "partial fix",
                "not a run that published none",
            )
        else:
            # 16 -> 17 (#433): the partial fix state is written from protocol
            # 17 on.
            _refuse_partial_fix_state(data, str(raw_protocol))
        if raw_protocol in (
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Every protocol-18 save writes it, ``{}`` included, so an absent
            # one is a truncation or a hand edit: read as the empty default it
            # would refill an allowance a decision already spent.
            _require_fields(
                data,
                raw_protocol,
                _AUTO_RECOVERY_FIELDS,
                "automatic-recovery journal",
                "not a run that decided nothing",
            )
        else:
            # 17 -> 18 (#434): the recovery journal is written from protocol
            # 18 on.
            _refuse_auto_recovery_state(data, str(raw_protocol))
        if raw_protocol in (
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Every protocol-19 save writes it, ``{}`` included, so an absent
            # one is a truncation or a hand edit: read as the empty default it
            # would drop a reply the step goes on from and launch the agent
            # again (R1-F1 of PR #481).
            _require_fields(
                data,
                raw_protocol,
                _DELIVERED_REPLY_FIELDS,
                "delivered reply",
                "not a step with none kept",
            )
        else:
            # 18 -> 19 (#479): the delivered reply is written by this protocol
            # only.
            _refuse_delivered_reply(data, str(raw_protocol))
        memory_fields = ("issue_memory", "launch_seq")
        if raw_protocol in (_PRE_ROOT_CAUSE_PROTOCOL, _PREVIOUS_PROTOCOL, __protocol_version__):
            _require_fields(
                data,
                raw_protocol,
                memory_fields,
                "Issue Working Memory",
                "not a run with Memory off",
            )
        elif any(name in data for name in memory_fields):
            raise StateError(
                "older state protocol never wrote 'issue_memory' or 'launch_seq'; refusing to load"
            )
        kwargs = dict(data)
        kwargs["phase"] = phase
        kwargs["mode"] = mode
        if raw_protocol not in (_PREVIOUS_PROTOCOL, __protocol_version__):
            # 20 -> 21 (#452): a finding's root-cause links and criterion
            # are written from protocol 21 on.
            _refuse_root_cause_fields(data, str(raw_protocol))
        if raw_protocol != __protocol_version__:
            # 21 -> 22 (#453): a round's FIX resolutions are kept in its
            # review_history entry from protocol 22 on. An older file never
            # wrote them, and its needs_fix rounds are marked unknown, never
            # read as a FIX that claimed nothing.
            _refuse_fix_history_fields(data, str(raw_protocol))
            if "review_history" in data:
                kwargs["review_history"] = _fix_history_migration(data["review_history"])
        kwargs["protocol_version"] = __protocol_version__
        if raw_protocol not in (_PRE_ROOT_CAUSE_PROTOCOL, _PREVIOUS_PROTOCOL, __protocol_version__):
            kwargs["launch_seq"] = data.get("step_count", 0)
            kwargs["issue_memory"] = {}
        if raw_protocol not in (
            _PRE_CONFIG_PROTOCOL,
            _PRE_VALIDATION_PROTOCOL,
            _PRE_OPERATOR_PROTOCOL,
            _PRE_PIN_PROTOCOL,
            _PRE_LOCAL_REMOVAL_PROTOCOL,
            _PRE_TAKEOVER_PROTOCOL,
            _PRE_PR_BODY_PROTOCOL,
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 8 only: a protocol-8 file carries its own
            # acceptance state, which the migration would overwrite.
            kwargs.update(_acceptance_migration(data))
        if raw_protocol not in (
            _PRE_PIN_PROTOCOL,
            _PRE_LOCAL_REMOVAL_PROTOCOL,
            _PRE_TAKEOVER_PROTOCOL,
            _PRE_PR_BODY_PROTOCOL,
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 11 (#243): over the acceptance migration, so a
            # pre-8 file gains both.
            kwargs.update(_operator_migration(kwargs))
        if raw_protocol not in (
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 15 (#423): over the migrations above, so an older
            # file gains every field a save of this protocol writes.
            kwargs.update(_pr_body_migration(kwargs))
        if raw_protocol not in (
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 16 (#374): a stop saved with no code, which
            # classifies ``unknown`` exactly as it did before.
            kwargs["stop_code"] = ""
        if raw_protocol not in (
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 17 (#433): over the migrations above, so a FIX
            # context of any older label gains both keys.
            kwargs.update(_partial_fix_migration(kwargs))
        if raw_protocol not in (
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 18 (#434): no recovery decision was taken, so
            # every step's allowance is unspent.
            kwargs["auto_recovery"] = {}
        if raw_protocol not in (
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            # Before protocol 19 (#479): no reply was kept; an older controller
            # held one in memory only.
            kwargs["delivered_reply"] = {}
        if legacy:
            attempt = data.get("attempt", 0)
            if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt >= 1:
                kwargs["launch_label"] = (
                    LABEL_AGENT_PUBLISHES if phase in PUBLISHING_PHASES else LABEL_NONE
                )
        # ADR 0009 D8's step 3, after every per-protocol rule above: LOCAL's
        # twelve fields leave a file labelled 12 or older, or refuse it. A
        # protocol-13 to -22 file is not asked: one that carries any of them is
        # refused by the unknown-field check below.
        if raw_protocol not in (
            _PRE_TAKEOVER_PROTOCOL,
            _PRE_PR_BODY_PROTOCOL,
            _PRE_STOP_CODE_PROTOCOL,
            _PRE_PARTIAL_FIX_PROTOCOL,
            _PRE_AUTO_RECOVERY_PROTOCOL,
            _PRE_DELIVERED_REPLY_PROTOCOL,
            _PRE_MEMORY_PROTOCOL,
            _PRE_ROOT_CAUSE_PROTOCOL,
            _PREVIOUS_PROTOCOL,
            __protocol_version__,
        ):
            _drop_local_fields(kwargs, str(raw_protocol))
        # Unknown fields are corruption, not forward compatibility: at this
        # protocol version the controller knows every field it writes, so an
        # unexpected key is a hand edit, a truncated merge or a foreign file.
        # Dropping it silently would let `review_rounds` (say) sit next to a
        # `review_round` that quietly kept its dataclass default of 0 —
        # substituting a default for a bound the run had reached.
        known = {f for f in cls.__dataclass_fields__}
        unknown = sorted(set(kwargs) - known)
        if unknown:
            raise StateError(
                "state file has unknown field(s) "
                + ", ".join(repr(u) for u in unknown)
                + f" for protocol_version {__protocol_version__!r}; refusing to load — "
                "a field the controller does not know is corruption, not state"
            )
        try:
            state = cls(**{k: v for k, v in kwargs.items() if k in known})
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
        if not isinstance(state.issue_memory, dict) or state.issue_memory:
            state.memory()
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


def _require_fields(
    data: dict,
    protocol: object,
    names: tuple[str, ...],
    what: str,
    absent: str = "not an empty plan",
) -> None:
    """Refuse a file of ``protocol`` that lacks a field every save of it writes.

    ``absent`` is what the missing field must not be read as.
    """
    missing = [name for name in names if name not in data]
    if not missing:
        return
    label = (
        f"is labelled protocol_version {protocol!r}"
        if "protocol_version" in data
        else f"has no protocol_version label (read as {protocol!r})"
    )
    raise StateError(
        f"state file {label} but is missing "
        f"required field(s) {', '.join(repr(n) for n in missing)}; refusing to "
        f"load -- every save of this protocol writes the {what}, so an absent "
        f"field is corruption, {absent}"
    )


def _refuse_config_fingerprint(data: dict, protocol: str) -> None:
    """A file labelled before protocol 9 never recorded a configuration (#219).

    The label decides, not the value: ``config_fingerprint`` is protocol 9's
    own field, so an older file that carries it at all, even ``{}``, was not
    written by the controller its label names.
    """
    if "config_fingerprint" in data:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            "'config_fingerprint'; refusing to load a file that carries protocol-9 "
            "recorded configuration -- it is a hand edit or a foreign file, not an older "
            "controller's state"
        )


def _refuse_takeover_records(data: dict, protocol: str) -> None:
    """Refuse a K11 record in a file labelled before protocol 14 (#414, ADR 0004 D9.4a).

    No controller of an older protocol plans the operator's takeover, so a
    record of that kind under an older label is a hand edit or a foreign
    file, and is refused rather than relabelled.
    """
    records = data.get("effect_records")
    if not isinstance(records, list):
        return
    for raw in records:
        if isinstance(raw, dict) and raw.get("kind") == EffectKind.OWNER_TAKEOVER.value:
            raise StateError(
                f"protocol_version {protocol!r} cannot carry an "
                f"{EffectKind.OWNER_TAKEOVER.value!r} effect record, which protocol "
                f"{__protocol_version__} introduced; the file is a hand edit or not this "
                "controller's"
            )


def _refuse_sandbox_pin(data: dict, protocol: str) -> None:
    """A file labelled before protocol 12 never pinned a sandbox mode (#280).

    The label decides, not the value: ``sandbox_pin`` is protocol 12's own
    field, so an older file that carries it at all, even ``{}``, was not
    written by the controller its label names.
    """
    if "sandbox_pin" in data:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            "'sandbox_pin'; refusing to load a file that carries a protocol-12 sandbox pin "
            "-- it is a hand edit or a foreign file, not an older controller's state"
        )


def _refuse_validation_fields(data: dict, protocol: str) -> None:
    """A file labelled before protocol 10 never wrote validation evidence (#172).

    The label decides, not the value: an older file that carries one of the
    six fields at all, even empty, was not written by the controller its
    label names (ADR 0006 D15.4), and nothing it holds is merged.
    """
    planted = [name for name in _VALIDATION_FIELDS if name in data]
    if planted:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            f"{', '.join(repr(n) for n in planted)}; refusing to load a file that carries "
            "protocol-10 validation evidence -- it is a hand edit or a foreign file, not an "
            "older controller's state"
        )


def _acceptance_state_in(data: dict) -> list[str]:
    """What of protocol 8's acceptance-action state (#211) ``data`` carries, named.

    The label decides, not the value: ``acceptance_outcomes`` is protocol
    8's own field, so an older file that carries it at all, even empty, was
    not written by the controller its label names.
    """
    found: list[str] = []
    if "acceptance_outcomes" in data:
        found.append("'acceptance_outcomes'")
    records = data.get("effect_records")
    if isinstance(records, list) and any(
        isinstance(r, dict) and r.get("kind") == EffectKind.ACCEPTANCE_COMMENT.value
        for r in records
    ):
        found.append("an 'acceptance_comment' effect record")
    context = data.get("completion_context")
    resolutions = context.get("resolutions") if isinstance(context, dict) else None
    if isinstance(resolutions, list) and any(
        isinstance(r, dict) and "acceptance_source" in r for r in resolutions
    ):
        found.append("'acceptance_source' in 'completion_context'")
    last = data.get("last_fix_resolutions")
    if isinstance(last, list) and any(
        isinstance(r, dict) and "acceptance_comment_url" in r for r in last
    ):
        found.append("'acceptance_comment_url' in 'last_fix_resolutions'")
    history = data.get("unblock_history")
    if isinstance(history, list) and any(isinstance(e, dict) and "action" in e for e in history):
        found.append("an 'action' in 'unblock_history'")
    return found


def _refuse_acceptance_state(data: dict, protocol: str) -> None:
    """A file labelled before protocol 8 never wrote acceptance-action state (#211)."""
    planted = _acceptance_state_in(data)
    if planted:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            f"{', '.join(planted)}; refusing to load a file that carries protocol-8 "
            "acceptance-action state -- it is a hand edit or a foreign file, not an older "
            "controller's state"
        )


def _operator_state_in(data: dict) -> list[str]:
    """What of protocol 11's operator-action state (#243) ``data`` carries, named.

    The label decides, not the value: ``operator_comment_outcomes`` is
    protocol 11's own field, so an older file that carries it at all, even
    empty, was not written by the controller its label names.
    """
    found: list[str] = []
    if "operator_comment_outcomes" in data:
        found.append("'operator_comment_outcomes'")
    records = data.get("effect_records")
    if isinstance(records, list) and any(
        isinstance(r, dict) and r.get("kind") == EffectKind.OPERATOR_COMMENT.value for r in records
    ):
        found.append("an 'operator_comment' effect record")
    observation = data.get("entry_observation")
    if isinstance(observation, dict) and "operator_targets" in observation:
        found.append("'operator_targets' in 'entry_observation'")
    context = data.get("completion_context")
    resolutions = context.get("resolutions") if isinstance(context, dict) else None
    if isinstance(resolutions, list) and any(
        isinstance(r, dict) and "operator_sources" in r for r in resolutions
    ):
        found.append("'operator_sources' in 'completion_context'")
    last = data.get("last_fix_resolutions")
    if isinstance(last, list) and any(
        isinstance(r, dict) and "operator_evidence" in r for r in last
    ):
        found.append("'operator_evidence' in 'last_fix_resolutions'")
    return found


def _refuse_operator_state(data: dict, protocol: str) -> None:
    """A file labelled before protocol 11 never wrote operator-action state (#243)."""
    planted = _operator_state_in(data)
    if planted:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            f"{', '.join(planted)}; refusing to load a file that carries protocol-11 "
            "operator-action state -- it is a hand edit or a foreign file, not an older "
            "controller's state"
        )


def _pr_body_state_in(data: dict) -> list[str]:
    """What of protocol 15's PR body state (#423) ``data`` carries, named.

    The label decides, not the value: an older file that carries any of it at
    all, even empty, was not written by the controller its label names.
    """
    found: list[str] = []
    if "pr_body_outcomes" in data:
        found.append("'pr_body_outcomes'")
    records = data.get("effect_records")
    if isinstance(records, list) and any(
        isinstance(r, dict) and r.get("kind") == EffectKind.PR_BODY_UPDATE.value for r in records
    ):
        found.append("a 'pr_body_update' effect record")
    observation = data.get("entry_observation")
    if isinstance(observation, dict) and "pr_body_sha256" in observation:
        found.append("'pr_body_sha256' in 'entry_observation'")
    context = data.get("completion_context")
    resolutions = context.get("resolutions") if isinstance(context, dict) else None
    if isinstance(resolutions, list) and any(
        isinstance(r, dict) and "pr_body_source" in r for r in resolutions
    ):
        found.append("'pr_body_source' in 'completion_context'")
    last = data.get("last_fix_resolutions")
    if isinstance(last, list) and any(isinstance(r, dict) and "pr_body_update" in r for r in last):
        found.append("'pr_body_update' in 'last_fix_resolutions'")
    return found


def _refuse_stop_code(data: dict, protocol: str) -> None:
    """A file labelled before protocol 16 never wrote a stop code (#374)."""
    if "stop_code" in data:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            "'stop_code'; refusing to load a file that carries protocol-16 stop state -- it "
            "is a hand edit or a foreign file, not an older controller's state"
        )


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


def _partial_fix_state_in(data: dict) -> list[str]:
    """What of protocol 17's partial fix state (#433) ``data`` carries, named.

    The label decides, not the value: an older file that carries any of it at
    all, even empty, was not written by the controller its label names.
    """
    found: list[str] = []
    if "partial_fix" in data:
        found.append("'partial_fix'")
    context = data.get("completion_context")
    if isinstance(context, dict):
        for key in ("unresolved", "message"):
            if key in context:
                found.append(f"{key!r} in 'completion_context'")
    return found


def _refuse_partial_fix_state(data: dict, protocol: str) -> None:
    """A file labelled before protocol 17 never wrote partial fix state (#433)."""
    planted = _partial_fix_state_in(data)
    if planted:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            f"{', '.join(planted)}; refusing to load a file that carries protocol-17 partial "
            "fix state -- it is a hand edit or a foreign file, not an older controller's state"
        )


def _refuse_auto_recovery_state(data: dict, protocol: str) -> None:
    """A file labelled before protocol 18 never wrote the recovery journal (#434).

    The label decides, not the value: an older file that carries the field at
    all, even ``{}``, was not written by the controller its label names.
    """
    if "auto_recovery" in data:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            "'auto_recovery'; refusing to load a file that carries the protocol-18 "
            "automatic-recovery journal -- it is a hand edit or a foreign file, not an older "
            "controller's state"
        )


# The finding keys protocol 21 added (#452), and the places a finding is kept.
_ROOT_CAUSE_KEYS = ("same_root_cause_as", "criterion")


def _persisted_findings(data: dict) -> Iterator[object]:
    """Every finding a state file holds: open, prior, recorded per round, and
    those of a saved REVIEW completion context."""
    for name in ("open_findings", "prior_findings"):
        held = data.get(name)
        if isinstance(held, list):
            yield from held
    history = data.get("review_history")
    if isinstance(history, list):
        for entry in history:
            if isinstance(entry, dict) and isinstance(entry.get("findings"), list):
                yield from entry["findings"]
    context = data.get("completion_context")
    if isinstance(context, dict) and isinstance(context.get("findings"), list):
        yield from context["findings"]


# The review_history keys protocol 22 added (#453).
_FIX_HISTORY_KEYS = ("fix_resolutions", "fix_resolutions_truncated", "fix_resolutions_unknown")


def _refuse_fix_history_fields(data: dict, protocol: str) -> None:
    """A file labelled before protocol 22 never wrote a round's FIX resolutions (#453).

    The label decides, not the value, as for :func:`_refuse_root_cause_fields`.
    """
    history = data.get("review_history")
    if not isinstance(history, list):
        return
    for entry in history:
        if isinstance(entry, dict) and any(key in entry for key in _FIX_HISTORY_KEYS):
            raise StateError(
                f"state file is labelled protocol_version {protocol!r}, which never kept a "
                "round's FIX resolutions in 'review_history'; refusing to load a file that "
                "carries the protocol-22 keys -- it is a hand edit or a foreign file, not an "
                "older controller's state"
            )


def _fix_history_migration(history: object) -> object:
    """An older file's ``review_history`` with each ``needs_fix`` round marked unknown (#453).

    Such a round's FIX, if it ran, was recorded by a controller that kept
    only the last one, so what it claimed is unknown: the mark says so, and
    :func:`loop_guard.round_fix_resolutions` reads it as ``None``, never as
    an empty list. A FIX of the round recorded later replaces the mark. A
    malformed history is passed on unchanged for the validator to refuse.
    """
    if not isinstance(history, list):
        return history
    return [
        {**entry, "fix_resolutions_unknown": True}
        if isinstance(entry, dict) and entry.get("result") == RESULT_NEEDS_FIX
        else entry
        for entry in history
    ]


def _refuse_root_cause_fields(data: dict, protocol: str) -> None:
    """A file labelled before protocol 21 never wrote a finding's root-cause claims (#452).

    The label decides, not the value: an older file whose findings carry
    ``same_root_cause_as`` or ``criterion`` at all was not written by the
    controller its label names.
    """
    for finding in _persisted_findings(data):
        if isinstance(finding, dict) and any(key in finding for key in _ROOT_CAUSE_KEYS):
            raise StateError(
                f"state file is labelled protocol_version {protocol!r}, which never wrote a "
                "finding's 'same_root_cause_as' or 'criterion'; refusing to load a file that "
                "carries the protocol-21 root-cause claims -- it is a hand edit or a foreign "
                "file, not an older controller's state"
            )


def _refuse_delivered_reply(data: dict, protocol: str) -> None:
    """A file labelled before protocol 19 never wrote the delivered reply (#479).

    The label decides, not the value: an older file that carries the field at
    all, even ``{}``, was not written by the controller its label names.
    """
    if "delivered_reply" in data:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            "'delivered_reply'; refusing to load a file that carries the protocol-19 "
            "delivered reply -- it is a hand edit or a foreign file, not an older "
            "controller's state"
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


def _partial_fix_migration(data: dict) -> dict:
    """The fields of an older file as protocol 17 writes them (#433).

    ``partial_fix: {}``, and a FIX completion context gains ``unresolved: []``
    and ``message: ""``: an older controller planned a fix only when every
    finding was resolved. Malformed values are passed through for validation
    to refuse.
    """
    out: dict = {"partial_fix": {}}
    context = data.get("completion_context")
    if isinstance(context, dict) and context.get("phase") == Phase.FIX.value:
        out["completion_context"] = {**context, "unresolved": [], "message": ""}
    return out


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


def _refuse_pr_body_state(data: dict, protocol: str) -> None:
    """A file labelled before protocol 15 never wrote PR body state (#423)."""
    planted = _pr_body_state_in(data)
    if planted:
        raise StateError(
            f"state file is labelled protocol_version {protocol!r}, which never wrote "
            f"{', '.join(planted)}; refusing to load a file that carries protocol-15 PR body "
            "state -- it is a hand edit or a foreign file, not an older controller's state"
        )


def _pr_body_migration(data: dict) -> dict:
    """The fields of an older file as protocol 15 writes them (#423).

    A FIX context resolution gains ``pr_body_source: null`` and a
    ``last_fix_resolutions`` entry ``pr_body_update: null``: an older
    controller never updated a PR body. Malformed values are passed through
    for validation to refuse.
    """
    out: dict = {"pr_body_outcomes": []}
    last = data.get("last_fix_resolutions")
    if isinstance(last, list):
        out["last_fix_resolutions"] = [
            {**r, "pr_body_update": None} if isinstance(r, dict) else r for r in last
        ]
    context = data.get("completion_context")
    if isinstance(context, dict) and isinstance(context.get("resolutions"), list):
        out["completion_context"] = {
            **context,
            "resolutions": [
                {**r, "pr_body_source": None} if isinstance(r, dict) else r
                for r in context["resolutions"]
            ],
        }
    return out


def _operator_migration(data: dict) -> dict:
    """The fields of an older REMOTE file as protocol 11 writes them (#243).

    A FIX context resolution gains ``operator_sources: null`` and a
    ``last_fix_resolutions`` entry ``operator_evidence: []``: an older
    controller never recorded an operator action. Malformed values are
    passed through for validation to refuse.
    """
    out: dict = {"operator_comment_outcomes": []}
    last = data.get("last_fix_resolutions")
    if isinstance(last, list):
        out["last_fix_resolutions"] = [
            {**r, "operator_evidence": []} if isinstance(r, dict) else r for r in last
        ]
    context = data.get("completion_context")
    if isinstance(context, dict) and isinstance(context.get("resolutions"), list):
        out["completion_context"] = {
            **context,
            "resolutions": [
                {**r, "operator_sources": None} if isinstance(r, dict) else r
                for r in context["resolutions"]
            ],
        }
    return out


def _acceptance_migration(data: dict) -> dict:
    """The fields of an older REMOTE file as protocol 8 writes them (#211).

    A FIX context resolution gains ``acceptance_source: null`` and a
    ``last_fix_resolutions`` entry ``acceptance_comment_url: ""``: an older
    controller never published an acceptance comment. Malformed values are
    passed through for validation to refuse.
    """
    out: dict = {}
    last = data.get("last_fix_resolutions")
    if isinstance(last, list):
        out["last_fix_resolutions"] = [
            {**r, "acceptance_comment_url": ""} if isinstance(r, dict) else r for r in last
        ]
    context = data.get("completion_context")
    if isinstance(context, dict) and isinstance(context.get("resolutions"), list):
        out["completion_context"] = {
            **context,
            "resolutions": [
                {**r, "acceptance_source": None} if isinstance(r, dict) else r
                for r in context["resolutions"]
            ],
        }
    return out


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
        if entry["changed"] is not (entry["base_sha256"] != entry["body_sha256"]):
            raise StateError(f"{what}.changed must say whether the two digests differ")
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
        if receipt["changed"] is not (receipt["base_sha256"] != receipt["body_sha256"]):
            raise StateError(f"{what}.changed must say whether the two digests differ")
        if not isinstance(receipt["reviewed_head_sha"], str) or not re.fullmatch(
            r"[0-9a-f]{40}", receipt["reviewed_head_sha"]
        ):
            raise StateError(f"{what}.reviewed_head_sha must be a full commit SHA")
        if not isinstance(receipt["pr_url"], str) or not same_pr_url(
            receipt["pr_url"], state.current_pr_url
        ):
            raise StateError(f"{what}.pr_url must be the current PR")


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
        return AutoForgeState.from_dict(data)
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
