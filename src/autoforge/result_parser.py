"""CONTROL_RESULT protocol: extraction + strict per-phase validation.

Agent stdout may contain arbitrary logs, but must end with exactly one
machine-readable block::

    <<<CONTROL_RESULT>>>
    { ... JSON object ... }
    <<<END_CONTROL_RESULT>>>

Rules: find ALL complete blocks, use only the LAST one; JSON must be valid;
payload must be an object containing at least ``phase`` and ``status``; the
payload phase must equal the controller's current phase; per-phase required
fields are enforced with typed dataclass models.

The controller never "guesses what the agent meant": a REVIEW result whose
``needs_fix_round`` disagrees with its ``findings`` list, or a FIX
resolution without the evidence its kind requires, is rejected outright. So
is a REVIEW result larger than the controller is willing to persist and
render (``MAX_FINDINGS_PER_REVIEW`` and the per-field character bounds,
finding ids included): it is refused whole, never clipped, so the reviewer
can re-emit it. The FIX payload is bounded the same way
(``MAX_RESOLUTIONS_PER_FIX``, ``MAX_FIX_RATIONALE_CHARS``, the shape of
``commit_sha`` and the length of any URL): every resolution is persisted
whole. A finding's one-line fields (``title``, ``location``) may carry no
control character at all, and its ``required_resolution`` and a FIX
``rationale`` only a newline or a tab (#78): the prompt renderer would
escape or indent anything else, and a value the controller would have to
rewrite before it can show it is refused, not repaired. The same holds for
the block as a whole
(``MAX_CONTROL_RESULT_CHARS``): the accepted payload is persisted whole and
is what the next phase acts on, so its size is checked before it is decoded.

Agent text the controller publishes is held to one content policy (ADR 0004
D8.2, D8.3, D8.5): no controller marker opener of either prefix, no
credential-shaped string (refused by the redactor's pattern class, never
redacted), no closing keyword followed by an issue reference, and no
``@``-mention outside code. :func:`published_text_problem` judges one field,
:func:`published_payload_problem` a whole rendered payload,
:func:`published_markdown_problem` the Markdown several fields compose and
:func:`commit_message_problem` a commit message; each names the subject and
the rule, never the text. An ANALYZE_EXECUTE result carries the PR title
and body the controller publishes (``pr_title``, ``pr_body``), under that
policy and bounded (``MAX_PR_TITLE_CHARS``, ``MAX_PR_BODY_CHARS``), plus
the issue URL and the candidate SHA as cross-checks; it names no PR, branch
or push target (#161). A REPLAN_REEXECUTE result carries the replacement
PR's title and body under the same policy and bounds, the candidate SHA and
the transaction checkpoint's cross-checks, and names no replacement PR,
branch or push target either (#164). A REMOTE REVIEW result carries the prose sections of
the review comment the controller renders and posts (``spec``,
``standards``, ``assessment``, ``observations``, ``verification``,
``summary``), each under that policy and bounded
(``MAX_REVIEW_SECTION_CHARS``, ``MAX_REVIEW_SUMMARY_CHARS``), and so is
every finding field the comment shows; ``round`` and ``reviewed_head_sha``
are cross-checks, and it names no comment (#162). A REMOTE FIX result
carries one resolution per open finding; a deferral either names an issue
the controller handed over or carries the title and body of a new follow-up
issue the controller creates, under that policy and bounded
(``MAX_FOLLOW_UP_TITLE_CHARS``, ``MAX_FOLLOW_UP_BODY_CHARS``), and
``previous_head_sha`` and ``head_sha`` are cross-checks; it names no push
target and creates nothing (#163). One of its resolutions may instead ask
the controller to publish an acceptance comment on the run's own issue: a
closed ``kind`` and a bounded body under the same policy
(``MAX_ACCEPTANCE_BODY_CHARS``, ``MAX_ACCEPTANCE_ACTIONS_PER_FIX``), never
a target, URL, method, path or command (#211). A FIX result whose status is
``blocked`` and which carries ``unresolved`` is a partial fix (#433,
:class:`PartialFixResult`): the schema of a successful one for the findings it
resolves, at least one of them ``fixed``, and every other open finding listed
with the fixer's reason and a required boolean ``blocks_publication`` (PR #475
R2-F2); any other blocked result is read for its ``message`` alone. An
UPDATE_EPIC result is validated against the schema of the request that
launched the agent
(:class:`UpdateEpicRequest`, D4.7): a re-request after publication carries
only what it asks for.
"""

from __future__ import annotations

import html
import json
import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import unquote

from .errors import ConfigurationError, ControlResultError, ControlResultValidationError
from .prompts import CONTROL_CHAR_RE, CONTROL_CHARS
from .redaction import credential_classes
from .roadmap import ROADMAP_END_MARKER, ROADMAP_START_MARKER
from .transitions import Phase
from .validation import parse_comment_url, parse_issue_url, parse_pr_url

BEGIN = "<<<CONTROL_RESULT>>>"
END = "<<<END_CONTROL_RESULT>>>"

_BLOCK_RE = re.compile(r"<<<CONTROL_RESULT>>>(.*?)<<<END_CONTROL_RESULT>>>", re.DOTALL)
# A SHA field is the full 40-character object id, as the prompts require and
# as GitHub reports it: every SHA the controller accepts is compared by
# equality with one read from GitHub, so an abbreviated SHA could only pass
# the schema and then fail that comparison with a misleading "mismatch"
# instead of the schema error it is (#19). The same shape ``autoforge.claims``
# reads back from a marker.
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# The one finding-id rule: the parser applies it to CONTROL_RESULT ids and
# ``autoforge.claims`` to the ids read back from follow-up markers, so a
# marker can never carry an id the parser would have refused. ``\Z``, not
# ``$``: ``$`` also matches before a trailing newline, and ``"R1-F1\n"`` is
# not a finding id (it would look like one and compare unequal to it).
FINDING_ID_RE = re.compile(r"^R(?P<round>[1-9][0-9]*)-F(?P<n>[1-9][0-9]*)\Z")
_FINDING_ID_RE = FINDING_ID_RE

ALLOWED_STATUSES = ("success", "failure", "blocked")
FINDING_CLASSIFICATIONS = ("blocked", "non-blocked", "nit")
FIX_RESOLUTIONS = (
    "fixed",
    "follow_up_created",
    "no_change_with_rationale",
    "acceptance_action",
    "operator_acceptance",
    "pr_body_update",
)
MIN_RATIONALE_CHARS = 40

# Bounds on the REVIEW payload the controller accepts. Review output is
# untrusted project data, and every accepted finding is persisted in full in
# ``state.open_findings`` (a full atomic rewrite of ``state.json``) and
# rendered verbatim into the next FIX prompt. Without a controller-owned
# limit a single pathological round decides the size of both. An oversized
# result is *rejected*, never clipped: the findings are the work the FIX
# round has to act on, so clipping them would silently drop work, whereas a
# rejection is correctable (the reviewer re-emits a bounded result through the
# ordinary correction retry). Each bound is at or below the corresponding
# persisted-evidence bound in ``loop_guard`` so an accepted round is always
# retained complete (``tests/test_result_parser.py`` pins that relation).
MAX_FINDINGS_PER_REVIEW = 50
MAX_FINDING_RESOLUTION_CHARS = 2000
MAX_FINDING_TITLE_CHARS = 200
MAX_FINDING_LOCATION_CHARS = 300
# A finding id is ``R<round>-F<n>``; its shape does not bound its length (the
# digit runs are open-ended), and the id is persisted and rendered like every
# other finding field, so it is bounded explicitly. The bound is checked
# before the shape, so an oversized id is never echoed into a message. A FIX
# ``finding_id`` must equal an accepted finding's id, so the same bound
# applies to it at parse time rather than after the coverage check.
MAX_FINDING_ID_CHARS = 32
# A finding's optional root-cause links and criterion label (#452). Both are
# the reviewer's claims, untrusted like the rest of the finding: the loop
# guard may read them only to stop or slow the REVIEW/FIX loop, never to
# advance it, resolve a finding or relax a gate. ``same_root_cause_as``
# names at most ``MAX_ROOT_CAUSE_LINKS`` earlier findings of this PR (the
# count is checked before any element is parsed, each id is bounded like
# ``id`` before its shape is checked); ``criterion`` is one line of at most
# ``MAX_FINDING_CRITERION_CHARS`` printable characters. Rejected, never
# clipped or dropped, like every other finding field.
MAX_ROOT_CAUSE_LINKS = 8
MAX_FINDING_CRITERION_CHARS = 64
# #651: a finding's optional diff anchor. The path is a repository path as
# GitHub's diff names it; the bound keeps an oversized value out of a
# rejection, and a line beyond the bound is no line of a reviewable file.
MAX_ANCHOR_PATH_CHARS = 1024
MAX_ANCHOR_LINE = 10_000_000
ANCHOR_SIDES = ("RIGHT", "LEFT")
# Bounds on the FIX payload (#77). Every accepted resolution is persisted
# whole in ``state.last_fix_resolutions`` (after redaction, which can lengthen
# it). A FIX can never
# legitimately report more resolutions than the controller accepted findings,
# so the count bound *is* the REVIEW's, derived rather than restated, and it
# is checked before any element is parsed. The rationale bound times
# ``redaction.MAX_GROWTH_FACTOR`` is at or below
# ``loop_guard.MAX_REQUIRED_RESOLUTION_CHARS`` (``tests/test_result_parser.py``
# pins that relation), so a persisted rationale is never larger than a
# persisted resolution. Rejected, never clipped, like a REVIEW field.
MAX_RESOLUTIONS_PER_FIX = MAX_FINDINGS_PER_REVIEW
MAX_FIX_RATIONALE_CHARS = 2000
# Bound on any URL field before the ``validation`` parser sees it: that
# parser quotes the value in its error, and the error is echoed into the
# correction prompt and the run log. A real GitHub issue, PR or comment URL
# is far shorter.
MAX_URL_CHARS = 512
# Bound on the whole CONTROL_RESULT block (the raw JSON text between the
# markers, in characters). The accepted payload is written whole to
# ``control-result.json`` and as one ``events.jsonl`` line, and its fields
# drive the next phase, so it is bounded where it is accepted: checked by
# size alone before ``json.loads``, rejected rather than clipped. The bound
# sits above the largest REVIEW the field bounds admit even in the worst
# JSON encoding (every character escaped as ``\uXXXX``, six per character:
# ``tests/test_result_parser.py`` pins that relation), so the field bounds,
# not this one, are what a reviewer is held to. Any stdout the parser sees is
# itself bounded by the executor's capture bound.
MAX_CONTROL_RESULT_CHARS = 1024 * 1024
# Bound on the EPIC's managed roadmap section an UPDATE_EPIC result may
# carry. The controller writes it into the EPIC body itself (between the
# roadmap markers, nothing else), so the section is the one piece of agent
# text that reaches a GitHub issue body verbatim; it is bounded where it is
# accepted and rejected, never clipped, so a truncated roadmap is never
# published. GitHub bounds an issue body at 65536 characters; the section
# leaves the operator's own text room.
MAX_ROADMAP_SECTION_CHARS = 32768
# Bound on an UPDATE_EPIC result's ``progress`` text. The controller posts it
# as the EPIC progress comment and appends its own marker, and the whole
# comment must stay far under GitHub's 65,536-character comment limit.
# Rejected, never clipped, like every other published field.
MAX_PROGRESS_CHARS = 16384
# Bounds on the PR text an ANALYZE_EXECUTE result carries (#161). The
# controller creates the PR with this title and with the body followed by
# its own ``Closes #n`` and implementation marker, so the body leaves room
# for those under GitHub's 65,536-character body limit and the effect
# payload's bound; the title is the effect's one-line title bound. Rejected,
# never clipped, like every other published field.
MAX_PR_TITLE_CHARS = 256
MAX_PR_BODY_CHARS = 60000
# Bounds on the prose sections of a REVIEW result (#162). The controller
# renders the round's review comment from the result: its heading, binding
# line, findings, needs-fix line and marker are its own, and each prose
# section is the reviewer's text under its fixed heading. Rejected, never
# clipped, like every other published field; the rendered comment as a
# whole is checked against GitHub's comment limit too (ADR 0004 D8.6),
# because the findings alone may already exceed it.
MAX_REVIEW_SECTION_CHARS = 6000
MAX_REVIEW_SUMMARY_CHARS = 2000
# The prose sections, in the order the comment renders them, each mapped to
# its bound.
REVIEW_PROSE_SECTIONS: tuple[tuple[str, int], ...] = (
    ("spec", MAX_REVIEW_SECTION_CHARS),
    ("standards", MAX_REVIEW_SECTION_CHARS),
    ("assessment", MAX_REVIEW_SECTION_CHARS),
    ("observations", MAX_REVIEW_SECTION_CHARS),
    ("verification", MAX_REVIEW_SECTION_CHARS),
    ("summary", MAX_REVIEW_SUMMARY_CHARS),
)
# Bounds on a new follow-up issue a FIX result asks for (#163). The
# controller creates the issue with this title and with the body followed by
# its own reference to the PR and finding and the finding's follow-up marker,
# so the body leaves room for those under GitHub's 65,536-character body
# limit and the effect payload's bound; the title is the effect's one-line
# title bound. Rejected, never clipped, like every other published field.
MAX_FOLLOW_UP_TITLE_CHARS = 256
MAX_FOLLOW_UP_BODY_CHARS = 60000
# An ``acceptance_action`` resolution (#211): the one kind of external action
# a fixer may request, a comment on the run's own issue whose text is the
# evidence a finding asks for. The kind is a closed set and the request
# names no target: the controller derives the issue from its state (ADR 0004
# D8.1), so any key that looks like one is refused rather than ignored. The
# body is the agent's part of the comment the controller renders (its
# header, the body, its marker), bounded like a follow-up issue body.
# Rejected, never clipped, like every other published field.
ACCEPTANCE_ACTION_KINDS = ("issue_comment",)
ACCEPTANCE_ACTION_KEYS = ("kind", "body")
ACCEPTANCE_TARGET_KEYS = ("url", "issue", "repository", "target", "method", "path", "command")
MAX_ACCEPTANCE_BODY_CHARS = 60000
MAX_ACCEPTANCE_ACTIONS_PER_FIX = 1
# A ``pr_body_update`` resolution (K12, #423): the full replacement text of the
# description of the run's own PR, its new title, or both (#643). A closed
# schema of two optional keys, at least one present: ``body`` under the rules of
# a ``pr_body``, ``title`` under those of a ``pr_title``. It names no PR, URL or
# method, and the body carries neither the controller's ``Closes #n`` nor any
# marker, which the controller keeps. The controller holds no convention for a
# title, so a replacement title is published as it is.
PR_BODY_UPDATE_KEYS = ("body", "title")
# An ``operator_acceptance`` resolution (#243): 1 to
# ``MAX_OPERATOR_ACTIONS_PER_FIX`` comments on *other* issues of the run's
# repository that the operator posts and the controller only verifies (K10).
# Each action is a closed schema: a kind, a target issue *number* the
# controller checks against the allowed set it read at FIX entry, and the
# text. Nothing names a URL, repository or command: those keys are refused
# by name. The operator often pipes the text unedited under their own
# identity, so beyond the published-text rules it carries no image, no raw
# HTML and no link other than one into the run's repository
# (:func:`operator_comment_link_problem`). Rejected, never clipped.
OPERATOR_ACTION_KINDS = ("related_issue_comment",)
OPERATOR_ACTION_KEYS = ("kind", "issue", "body")
OPERATOR_ACCEPTANCE_KEYS = ("actions",)
OPERATOR_TARGET_KEYS = (
    "url",
    "repository",
    "owner",
    "repo",
    "target",
    "method",
    "path",
    "command",
)
MAX_OPERATOR_COMMENT_CHARS = 16000
MAX_OPERATOR_ACTIONS_PER_FIX = 4
# The largest issue number ``engine._ISSUE_REFERENCE_RE`` reads (nine digits).
MAX_OPERATOR_ISSUE_NUMBER = 999_999_999
# Bounds on the ``tests`` list: names of what the agent ran, recorded with
# the result and never published.
MAX_TESTS_REPORTED = 50
MAX_TEST_CHARS = 500


class UpdateEpicRequest(StrEnum):
    """Which UPDATE_EPIC result the controller asked for (ADR 0004 D4.7).

    ``FULL`` is the phase's launch: ``progress`` (required),
    ``roadmap_section`` (optional) and ``next_issue_url`` (a required key,
    ``null`` when the EPIC is complete). The others are re-requests after the
    phase's publication is complete: each asks only for the input a later
    controller step rejected, and a field outside its schema is refused.

    - ``SELECTION``: ``next_issue_url`` only.
    - ``SELECTION_WITH_ROADMAP``: ``next_issue_url`` and an optional
      ``roadmap_section``.
    - ``ROADMAP``: ``roadmap_section`` only, required and non-blank.
    """

    FULL = "full"
    SELECTION = "selection"
    SELECTION_WITH_ROADMAP = "selection_with_roadmap"
    ROADMAP = "roadmap"


# The opening every controller marker shares: ``<!--``, any whitespace (none
# included), ``ai-``. ``autoforge.claims`` builds each marker kind's scanner
# pattern on this expression, and the roadmap-section refusal below matches
# it, so what the section may not carry is exactly what the scanner would
# later read. The whitespace run is possessive as in the scanner (the
# expression runs over agent-supplied text; see ``MarkerKind.pattern``).
CONTROLLER_MARKER_OPEN_RE = re.compile(r"<!--\s*+ai-")
# A roadmap section may not carry a controller marker: the roadmap markers
# would split the body into more than one managed section, and any other
# ``<!-- ai-`` marker would plant a durable claim in an open issue that the
# controller later scans and trusts (``autoforge.claims``). The refusal uses
# the scanner's own opening, so ``<!--ai-`` and ``<!--\nai-`` are refused too.
_CONTROLLER_MARKER_PREFIX = "<!-- ai-"
# The opening of every marker the controller writes or later trusts: its own
# ``<!-- ai-`` claims (:data:`CONTROLLER_MARKER_OPEN_RE`) and the replan
# transaction's ``<!-- autoforge-`` markers (``autoforge.replan_txn``).
# Agent text may carry neither (ADR 0004 D8.2). Case-insensitive, unlike the
# scanner's own opening: a refusal wider than the scanner fails closed.
# Possessive like it, for the same reason.
AGENT_MARKER_OPEN_RE = re.compile(r"<!--\s*+(?:ai|autoforge)-", re.IGNORECASE)

# The heading of the verification section the controller renders into a PR
# description from its own validation records (#624, ADR 0016 D6). Like a
# marker, it is the controller's: text an agent writes for a PR description
# may not carry it (:func:`controller_section_problem`).
CONTROLLER_SECTION_HEADING = "Verification by the AutoForge controller"


def extract_last_block(stdout: str) -> str:
    """Return the raw JSON text of the last complete CONTROL_RESULT block."""
    matches = _BLOCK_RE.findall(stdout or "")
    if not matches:
        if BEGIN in (stdout or ""):
            raise ControlResultError(
                "found '<<<CONTROL_RESULT>>>' but no closing "
                "'<<<END_CONTROL_RESULT>>>' — incomplete block"
            )
        raise ControlResultError(
            "no CONTROL_RESULT block found in agent stdout "
            "(expected '<<<CONTROL_RESULT>>>{...}<<<END_CONTROL_RESULT>>>')"
        )
    return matches[-1].strip()


def _block_object(stdout: str) -> dict:
    """The JSON object of the last complete block, within the whole-block bound."""
    raw = extract_last_block(stdout)
    if len(raw) > MAX_CONTROL_RESULT_CHARS:
        raise ControlResultValidationError(
            f"CONTROL_RESULT block is {len(raw)} characters and the controller accepts at "
            f"most {MAX_CONTROL_RESULT_CHARS}. Keep the block to the fields the phase "
            "requires and re-emit it."
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ControlResultError(f"CONTROL_RESULT block is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ControlResultValidationError(
            f"CONTROL_RESULT must be a JSON object, got {type(payload).__name__}"
        )
    return payload


def holds_control_result(text: str) -> bool:
    """Whether ``text`` is a reply the agent meant as its last (#439).

    True when its last complete block is within the bound and a JSON object:
    the part of :func:`parse_control_result` that says the agent wrote a
    result, not whether that result is right. A wrong phase or a missing
    field is for the engine to refuse and correct, and only a CLI that has
    ended is corrected, so such a reply counts here.
    """
    try:
        _block_object(text)
    except (ControlResultError, ValueError, RecursionError):
        # ValueError and RecursionError: the decoder's own integer and nesting
        # limits, which are not JSONDecodeError.
        return False
    return True


class BlockShape(StrEnum):
    """What the ``CONTROL_RESULT`` blocks of a final reply say as a whole (#479)."""

    #: Its last complete block is a JSON object within the bound
    #: (:func:`holds_control_result`), every other complete block decodes to
    #: the same value, and no block begins after the last one.
    ONE = "one"
    #: No complete block, or a last one that is not a JSON object within the bound.
    NONE = "none"
    #: A block begins after the last complete one and never ends.
    INCOMPLETE = "incomplete"
    #: Two complete blocks that do not decode to the same value.
    CONFLICTING = "conflicting"


def reply_block_shape(text: str) -> BlockShape:
    """The shape of ``text``'s blocks, for a reply delivered before its launch failed (#479).

    Stricter than :func:`parse_control_result`, which reads the last complete
    block whatever comes before or after it. A reply whose launch then timed
    out or exited badly is taken to the controller's checks only when it says
    one thing: a second complete block that decodes to anything else (an
    earlier draft, a quoted schema, a block that is not JSON) makes it
    ``CONFLICTING``, and a block begun after the last complete one, which the
    agent never closed, ``INCOMPLETE``. A reply that repeats the same block is
    ``ONE``. Nothing here reads a phase, a status or a field: the checks the
    engine runs on any reply come after it.
    """
    if not holds_control_result(text):
        return BlockShape.NONE
    found = list(_BLOCK_RE.finditer(text))
    if BEGIN in text[found[-1].end() :]:
        return BlockShape.INCOMPLETE
    values: list[str] = []
    for match in found:
        try:
            # Compared in one canonical text, so that ``1``, ``1.0`` and
            # ``true`` (equal as Python values) still differ.
            values.append(json.dumps(json.loads(match.group(1).strip()), sort_keys=True))
        except (ValueError, RecursionError):
            # JSONDecodeError is a ValueError, as is the decoder's own integer
            # limit; RecursionError is its nesting limit. A block that does
            # not decode says something other than the last one, which
            # holds_control_result decoded.
            return BlockShape.CONFLICTING
    if any(value != values[-1] for value in values):
        return BlockShape.CONFLICTING
    return BlockShape.ONE


def parse_control_result(
    stdout: str,
    expected_phase: Phase,
    *,
    update_epic_request: UpdateEpicRequest = UpdateEpicRequest.FULL,
) -> dict:
    """Extract + JSON-parse + validate the CONTROL_RESULT payload.

    Returns the payload dict. Raises ControlResultError on extraction/JSON
    problems and ControlResultValidationError on schema/phase problems.
    ``update_epic_request`` selects the UPDATE_EPIC schema
    (:class:`UpdateEpicRequest`).
    """
    payload = _block_object(stdout)
    for key in ("phase", "status"):
        if key not in payload:
            raise ControlResultValidationError(f"CONTROL_RESULT missing required field {key!r}")
    if payload["phase"] != expected_phase.value:
        raise ControlResultValidationError(
            f"phase mismatch: controller is in {expected_phase.value}, "
            f"but CONTROL_RESULT says {payload['phase']!r}"
        )
    if payload["status"] not in ALLOWED_STATUSES:
        raise ControlResultValidationError(
            f"unknown status {payload['status']!r} (expected one of {ALLOWED_STATUSES})"
        )
    if payload["status"] == "success":
        validate_for_phase(expected_phase, payload, update_epic_request=update_epic_request)
    else:
        msg = payload.get("message")
        if not isinstance(msg, str) or not msg.strip():
            raise ControlResultValidationError(
                f"status {payload['status']!r} requires a non-empty 'message' explaining why"
            )
        if is_partial_fix(expected_phase, payload):
            # #433: a blocked FIX that offers the commits it made is held to
            # the same schema as a successful one, so a malformed offer is
            # corrected rather than read as a plain block.
            PartialFixResult.from_payload(payload)
    return payload


# -- helpers --------------------------------------------------------------
def _req(payload: dict, key: str, phase: str):
    if key not in payload or payload[key] in (None, ""):
        raise ControlResultValidationError(
            f"CONTROL_RESULT for {phase} missing required field {key!r}"
        )
    return payload[key]


def _req_str(payload: dict, key: str, phase: str) -> str:
    v = _req(payload, key, phase)
    if not isinstance(v, str):
        raise ControlResultValidationError(f"{phase}: field {key!r} must be a string")
    # ``_req`` rejects "" before stripping; a whitespace-only value is just as
    # absent (a blank required_resolution demands nothing) and is rejected
    # with the same message rather than becoming an empty required field.
    stripped = v.strip()
    if not stripped:
        raise ControlResultValidationError(
            f"CONTROL_RESULT for {phase} missing required field {key!r}"
        )
    return stripped


def _opt_str(payload: dict, key: str, phase: str) -> str:
    """An optional free-text field: absent, JSON ``null``, or a string.

    Never ``str(...)``. Coercion made a number, a list or an object into a
    *successful* result whose text the controller then persisted and rendered
    back into a prompt, so a schema violation arrived as content instead of as
    a rejection. ``null`` is JSON's other spelling of "absent" and is treated
    as such (the same rule :func:`_opt_str_list` already applies); anything
    else is the protocol violation it looks like.
    """
    raw = payload.get(key)
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ControlResultValidationError(
            f"{phase}: optional field {key!r} must be a string when present, got "
            f"{type(raw).__name__}"
        )
    return raw.strip()


def _checked_sha(v: str, key: str, phase: str) -> str:
    """``v`` as a lower-cased full git SHA, or a rejection that quotes it
    only when it is no longer than a SHA: an oversized value is reported by
    its length, never echoed into the correction prompt or the run log."""
    if not _SHA_RE.match(v):
        shown = repr(v) if len(v) <= 40 else f"{len(v)} characters"
        raise ControlResultValidationError(
            f"{phase}: field {key!r} must be a full git SHA (exactly 40 hex chars, as "
            f"`git rev-parse HEAD` and `gh pr view --json headRefOid` report it), got {shown}"
        )
    return v.lower()


def _req_sha(payload: dict, key: str, phase: str) -> str:
    return _checked_sha(_req_str(payload, key, phase), key, phase)


def _opt_sha(payload: dict, key: str, phase: str) -> str:
    """An optional SHA: absent or ``null`` is ``""``; a present value must be a SHA."""
    v = _opt_str(payload, key, phase)
    return _checked_sha(v, key, phase) if v else ""


def _checked_url(v: str, key: str, phase: str, kind: str) -> str:
    """``v`` validated as a GitHub ``kind`` URL, bounded first.

    The ``validation`` parser quotes the value in its error, and that error
    reaches the correction prompt and the run log, so the length is checked
    before the parser sees the text.
    """
    if len(v) > MAX_URL_CHARS:
        raise ControlResultValidationError(
            f"{phase}: field {key!r} is {len(v)} characters; a GitHub {kind} URL is at most "
            f"{MAX_URL_CHARS}. Re-emit the CONTROL_RESULT with the real URL."
        )
    parser = {"issue": parse_issue_url, "pr": parse_pr_url, "comment": parse_comment_url}[kind]
    try:
        parser(v)
    except ConfigurationError as exc:
        raise ControlResultValidationError(
            f"{phase}: field {key!r} must be a GitHub {kind} URL: {exc}"
        ) from exc
    return v


def _req_url(payload: dict, key: str, phase: str, kind: str) -> str:
    return _checked_url(_req_str(payload, key, phase), key, phase, kind)


def _opt_url(payload: dict, key: str, phase: str, kind: str) -> str:
    """An optional URL: absent or ``null`` is ``""``; a present value must parse."""
    v = _opt_str(payload, key, phase)
    return _checked_url(v, key, phase, kind) if v else ""


def _req_bool(payload: dict, key: str, phase: str) -> bool:
    if key not in payload:
        raise ControlResultValidationError(
            f"CONTROL_RESULT for {phase} missing required field {key!r}"
        )
    v = payload[key]
    if not isinstance(v, bool):
        raise ControlResultValidationError(f"{phase}: field {key!r} must be a boolean")
    return v


# -- published-content policy (ADR 0004 D8.2, D8.3, D8.5) ------------------
# Every rule refuses; none rewrites. Where a rule approximates how GitHub
# reads Markdown, the approximation errs toward refusing: a refusal costs a
# correction, a miss publishes. A message names the subject and the rule,
# and at most an index, never the text.

# A closing keyword followed by an issue reference: ``#n``, ``owner/repo#n``,
# an issue or pull URL, or ``GH-n``. Any case, an optional ``:`` after the
# keyword. Matched anywhere, code spans included: GitHub's own reading of a
# commit message has no code spans, and a wider refusal fails closed. Every
# quantifier is possessive and each candidate starts at a keyword, so a
# candidate scans only the run that follows its own keyword.
_REF_NAME = r"[A-Za-z0-9_.-]++"
_CLOSING_REFERENCE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)(?::\s*+|\s++)(?:"
    rf"https?://(?:www\.)?github\.com/(?P<url_repo>{_REF_NAME}/{_REF_NAME})"
    r"/(?P<url_kind>issues|pull)/(?P<url_number>[0-9]++)"
    rf"|(?P<repo>{_REF_NAME}/{_REF_NAME})#(?P<repo_number>[0-9]++)"
    r"|#(?P<number>[0-9]++)"
    r"|gh-(?P<gh_number>[0-9]++))",
    re.IGNORECASE,
)
# An ``@`` that starts a GitHub mention: not after an ASCII word character
# (so ``a@b.com`` is an address, not a mention; a non-ASCII letter before
# the ``@`` counts as punctuation, which fails closed), followed by a name
# character. ``@org/team`` starts the same way.
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9]")
# A URL in UPDATE_EPIC ``progress`` (#160: the agent's progress text carries
# no URL; the controller's marker names the issue and the PR). A scheme
# separator ``://``, or a ``www.`` host not inside a word: the two forms
# GitHub autolinks, the first widened to any scheme so the rule errs toward
# refusing. Matched anywhere, code included, and in ``progress`` only:
# ``roadmap_section`` may link the EPIC's PRs.
_PROGRESS_URL_RE = re.compile(r"://|(?<![A-Za-z0-9])www\.", re.IGNORECASE)
# Raw HTML (a tag, a comment, an autolink): GitHub reads backticks and fences
# inside an HTML block or tag as text, so wherever raw HTML sits outside code
# the code exemption for mentions is not trusted at all.
_RAW_HTML_RE = re.compile(r"<[A-Za-z/!?]")
# CommonMark's line endings, and nothing else: ``str.splitlines`` would also
# break at characters GitHub reads as text, and so find fences GitHub does
# not.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")
# A fence opens at column 0 only. CommonMark allows three spaces of indent,
# but an indented ``` may sit inside a list item or block quote, where it is
# not the top-level fence it looks like; at column 0 it is one (or it is in
# an HTML block, which the raw-HTML rule covers). A backtick fence's info
# string has no backtick.
_FENCE_OPEN_RE = re.compile(r"(`{3,}+|~{3,}+)(.*)")
_FENCE_CLOSE_RE = re.compile(r" {0,3}(`{3,}+|~{3,}+)[ \t]*+\Z")
_BACKTICK_RUN_RE = re.compile(r"`++")


def _lines(text: str) -> Iterator[tuple[int, str]]:
    """``(offset, line)`` for each line of ``text``, without its line ending."""
    start = 0
    for m in _LINE_BREAK_RE.finditer(text):
        yield start, text[start : m.start()]
        start = m.end()
    yield start, text[start:]


def _line_code_spans(line: str) -> tuple[list[tuple[int, int]], bool, bool]:
    """The inline code spans of one line, by CommonMark's backtick matching.

    A run of ``n`` backticks opens a span closed by the next run of exactly
    ``n``; a run with no such closer is literal. Returns the spans' content
    ranges, whether every run was paired (``balanced``: nothing can carry
    into the next line) and whether the spans are ``trusted``. They are not
    when an opener is escaped (``\\```), which CommonMark reads differently,
    or a span holds a ``|``, which splits a GFM table cell before code spans
    are parsed. Linear: the next run of each length is found through a
    queue per length, each index dequeued once.
    """
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN_RE.finditer(line)]
    by_length: dict[int, deque[int]] = {}
    for index, (start, end) in enumerate(runs):
        by_length.setdefault(end - start, deque()).append(index)
    spans: list[tuple[int, int]] = []
    balanced = trusted = True
    k = 0
    while k < len(runs):
        start, end = runs[k]
        if start and line[start - 1] == "\\":
            balanced = trusted = False
        later = by_length[end - start]
        while later and later[0] <= k:
            later.popleft()
        if not later:
            balanced = False
            k += 1
            continue
        closer = later.popleft()
        content_end = runs[closer][0]
        if line.find("|", end, content_end) != -1:
            trusted = False
        spans.append((end, content_end))
        k = closer + 1
    return spans, balanced, trusted


def _code_ranges(text: str) -> list[tuple[int, int]]:
    """Ascending, disjoint ranges of ``text`` that are certainly code.

    Fenced blocks (``` or ~~~, at least three, closed by the same character
    at least as long; an unclosed fence runs to the end) and inline code
    spans. Spans are paired per line, and a line's spans count only when
    they are trusted and no earlier line of the same paragraph run (lines
    since the last blank line or fence) left a backtick unpaired: such a
    backtick may pair across the line break and shift every span after it.
    A multi-line span is therefore never exempt; it fails closed.
    """
    ranges: list[tuple[int, int]] = []
    fence: tuple[str, int] | None = None
    carried = False
    for start, line in _lines(text):
        if fence is not None:
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
            elif line:
                ranges.append((start, start + len(line)))
            continue
        m = _FENCE_OPEN_RE.match(line)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)))
            carried = False
            continue
        if not line.strip(" \t"):
            carried = False
            continue
        spans, balanced, trusted = _line_code_spans(line)
        if trusted and not carried:
            ranges.extend((start + s, start + e) for s, e in spans)
        carried = carried or not balanced
    return ranges


def _outside(ranges: list[tuple[int, int]], positions: Iterable[int]) -> Iterator[int]:
    """The ascending ``positions`` that no range of ascending, disjoint ``ranges`` holds."""
    i = 0
    for position in positions:
        while i < len(ranges) and ranges[i][1] <= position:
            i += 1
        if i < len(ranges) and ranges[i][0] <= position:
            continue
        yield position


def _exposed_mention(text: str) -> tuple[int, int | None] | None:
    """The first ``@``-mention of ``text`` GitHub may read as one, if any.

    ``(index, None)`` for a mention outside every code range; ``(index,
    html)`` for the first mention, even one in code, when raw HTML stands
    outside code at ``html``, where the code exemption is not trusted.
    """
    mentions = [m.start() for m in _MENTION_RE.finditer(text)]
    if not mentions:
        return None
    ranges = _code_ranges(text)
    outside = next(_outside(ranges, mentions), None)
    raw_html = next(_outside(ranges, (m.start() for m in _RAW_HTML_RE.finditer(text))), None)
    if raw_html is not None and outside != mentions[0]:
        return mentions[0], raw_html
    if outside is None:
        return None
    return outside, None


def _mention_problem(subject: str, text: str) -> str | None:
    """The refusal of the first ``@``-mention outside code in ``text``, if any."""
    exposed = _exposed_mention(text)
    if exposed is None:
        return None
    index, raw_html = exposed
    if raw_html is not None:
        return (
            f"{subject!r} contains an @-mention at index {index} and raw HTML (a tag, "
            f"comment or autolink) outside code at index {raw_html}; GitHub may read code "
            "near raw HTML as text, so the code exemption does not apply. Remove the HTML or "
            "the mention and re-emit the CONTROL_RESULT."
        )
    return (
        f"{subject!r} contains an @-mention at index {index} outside a code span or fenced "
        "block; GitHub would notify that user or team. Put such tokens in code spans "
        "(`@name`) and re-emit the CONTROL_RESULT."
    )


def published_text_problem(subject: str, text: str) -> str | None:
    """Why agent text ``subject`` may not be published as is, or ``None``.

    The rules, in order (ADR 0004 D8.2, D8.3): a controller marker opener of
    either prefix (:data:`AGENT_MARKER_OPEN_RE`); a credential-shaped string,
    named by its redaction pattern class (refused, never redacted); a closing
    keyword followed by an issue reference, anywhere; an ``@``-mention
    outside a code span or fenced block. The answer is one line naming
    ``subject`` and the rule, never quoting ``text``. Roughly linear in the
    length of ``text``.
    """
    m = AGENT_MARKER_OPEN_RE.search(text)
    if m is not None:
        return (
            f"{subject!r} contains a controller marker opener at index {m.start()} ('<!--' "
            "then 'ai-' or 'autoforge-', in any case or spacing); only the controller writes "
            "markers. Remove it and re-emit the CONTROL_RESULT."
        )
    classes = credential_classes(text)
    if classes:
        return (
            f"{subject!r} contains a credential-shaped string (pattern class: "
            f"{', '.join(classes)}); published text is refused, never redacted. Remove it "
            "and re-emit the CONTROL_RESULT."
        )
    m = _CLOSING_REFERENCE_RE.search(text)
    if m is not None:
        return (
            f"{subject!r} contains a closing keyword followed by an issue reference at index "
            f"{m.start()} ('close', 'fix' or 'resolve' in any form, then '#n', 'owner/repo#n' "
            "or an issue URL), even inside code; GitHub closes issues named that way, and the "
            "controller links the run's own issue itself. Reword it and re-emit the "
            "CONTROL_RESULT."
        )
    return _mention_problem(subject, text)


def published_payload_problem(subject: str, payload: str) -> str | None:
    """Why the rendered ``payload`` ``subject`` may not be published, or ``None``.

    Judges the credential rule alone, on the whole payload (ADR 0004 D8.3):
    fields that pass one by one do not make a payload that passes, because a
    pattern can span a field's end and the text rendered after it (a field
    ending in ``GITHUB_TOKEN=`` takes the next rendered word as its value).
    Names the payload and the pattern classes, never the text.
    """
    classes = credential_classes(payload)
    if not classes:
        return None
    return (
        f"the rendered {subject!r} contains a credential-shaped string (pattern class: "
        f"{', '.join(classes)}), although each field may pass alone: a field's end can join "
        "the text rendered after it. Published text is refused, never redacted; change the "
        "fields so that no credential shape remains and re-emit the CONTROL_RESULT."
    )


def published_markdown_problem(subject: str, markdown: str) -> str | None:
    """Why the Markdown ``subject`` composed of several fields may not be published, or ``None``.

    Judges the mention rule on the composition (ADR 0004 D8.2): fields that
    pass one by one do not make Markdown that passes, because a field's
    unclosed fence, unpaired backtick or raw HTML can change how GitHub
    reads the text rendered after it (a fence one field leaves open is
    closed by another's, and the mention that followed that fence is no
    longer code). ``markdown`` is everything the controller renders before
    its own marker, the one raw HTML it writes. Names the payload and an
    index, never the text.
    """
    exposed = _exposed_mention(markdown)
    if exposed is None:
        return None
    index, raw_html = exposed
    where = (
        f"and raw HTML (a tag, comment or autolink) outside code at index {raw_html}, near "
        "which GitHub may read code as text"
        if raw_html is not None
        else "outside a code span or fenced block"
    )
    return (
        f"the rendered {subject!r} contains an @-mention at index {index} {where}, although "
        "each field may pass alone: an unclosed fence, an unpaired backtick or raw HTML in one "
        "field changes how GitHub reads the fields rendered after it. Close every code span and "
        "fenced block in the field that opens it, drop the raw HTML or the mention, and "
        "re-emit the CONTROL_RESULT."
    )


def controller_section_problem(subject: str, text: str) -> str | None:
    """Why ``text`` may not be published as part of a PR description, or ``None`` (#624).

    It names the heading of the controller's verification section
    (:data:`CONTROLLER_SECTION_HEADING`), compared without regard to case or
    to how its words are spaced. The rule keeps a plain imitation out of
    text the controller publishes beside its own section. It is no proof of
    authorship: the same words in other characters pass, and anyone who can
    edit a description on GitHub can write them there.
    """
    if " ".join(CONTROLLER_SECTION_HEADING.casefold().split()) not in " ".join(
        text.casefold().split()
    ):
        return None
    return (
        f"{subject!r} contains the heading of the controller's verification section "
        f"({CONTROLLER_SECTION_HEADING!r}); only the controller writes that section, from "
        "its own validation records. Describe your testing in other words and re-emit the "
        "CONTROL_RESULT."
    )


# A fence run that is not at column 0: inside a list item or block quote, or
# indented. Whether such a fence is open at the end depends on its container.
_NESTED_FENCE_RE = re.compile(r"[ \t>*+\-0-9.)]+(?:`{3,}|~{3,})")
# A URI autolink. Its scheme is followed by ``:``, which no HTML tag name
# holds, so CommonMark never reads it as a tag or as the start of an HTML block.
_URI_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*>")
_COMMENT_OPEN = "<!--"
_COMMENT_CLOSE = "-->"


def markdown_hides_what_follows(markdown: str) -> str | None:
    """Why a block appended to ``markdown`` after a blank line may not be shown, or ``None``.

    For text the controller keeps byte for byte and appends to (an adopted
    PR's description, #624): GitHub reads Markdown forward, so a construct
    the text leaves open runs on into whatever follows it. ``None`` means
    that a block starting at column 0 after a blank line is certainly read
    as a block of its own. The judgement fails closed; it names a line and
    a construct, never the text. Refused:

    - a fenced code block opened at column 0 and never closed;
    - a fence that is not at column 0 (in a list item or block quote, or
      indented), because whether it is still open at the end depends on its
      container, which is not parsed here;
    - raw HTML outside a code span (``<`` before a letter, ``/``, ``!`` or
      ``?``): an unclosed ``<details>``, ``<pre>`` or comment hides or
      rewrites what follows. Two forms are known to be closed and pass: a
      URI autolink, and an HTML comment that starts at column 0, holds no
      ``<`` or ``>``, and is followed by nothing on the line that closes it;
    - ``$$`` outside a code span, which opens a math block.

    A paragraph, list, block quote, table or indented code block ends at a
    blank line followed by a line at column 0, and an inline construct ends
    with its paragraph, so none of those can hold the appended block.
    """
    fence: tuple[str, int, int] | None = None
    comment = 0
    carried = False
    for number, (_, line) in enumerate(_lines(markdown), 1):
        if fence is not None:
            m = _FENCE_CLOSE_RE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= fence[1]:
                fence = None
            continue
        if comment or line.startswith(_COMMENT_OPEN):
            inner, closed, rest = (line if comment else line[len(_COMMENT_OPEN) :]).partition(
                _COMMENT_CLOSE
            )
            if "<" in inner or ">" in inner or rest.strip(" \t"):
                return (
                    f"line {number} is in an HTML comment that holds '<' or '>', or that text "
                    "follows on its closing line"
                )
            comment = 0 if closed else comment or number
            carried = False
            continue
        m = _FENCE_OPEN_RE.match(line)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            fence = (m.group(1)[0], len(m.group(1)), number)
            carried = False
            continue
        if not line.strip(" \t"):
            carried = False
            continue
        if _NESTED_FENCE_RE.match(line):
            return (
                f"line {number} holds a code fence that is not at column 0 (in a list item "
                "or block quote, or indented)"
            )
        spans, balanced, trusted = _line_code_spans(line)
        code = spans if trusted and not carried else []
        carried = carried or not balanced
        autolinks = [(m.start(), m.end()) for m in _URI_AUTOLINK_RE.finditer(line)]
        html = [m.start() for m in _RAW_HTML_RE.finditer(line)]
        if next(_outside(sorted(code + autolinks), html), None) is not None:
            return f"line {number} holds raw HTML outside a code span"
        math = [m.start() for m in re.finditer(r"\$\$", line)]
        if next(_outside(code, math), None) is not None:
            return f"line {number} holds '$$' outside a code span, which opens a math block"
    if fence is not None:
        return f"the fenced code block opened at line {fence[2]} is never closed"
    if comment:
        return f"the HTML comment opened at line {comment} is never closed"
    return None


def markdown_code_span(text: str) -> str:
    """``text`` as one Markdown code span, whatever backticks it holds.

    The delimiter is one backtick longer than the longest run inside, and a
    space pads a value that starts or ends with a backtick, or that starts
    and ends with a space (CommonMark strips one such pair), so the span
    shows ``text`` exactly. One-line text only; an empty value is ``""``.
    """
    if not text:
        return ""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if text[0] == "`" or text[-1] == "`" or (text[0] == " " and text[-1] == " ") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _names_issue(m: re.Match[str], repository: str, issue_number: int) -> bool:
    """Whether closing reference ``m`` names issue ``issue_number`` of ``repository``.

    Repository names compare case-insensitively, as GitHub treats them; the
    number compares as digits, so a padded ``#07`` is another reference and
    fails closed.
    """
    number = str(issue_number)
    repo = repository.strip().lower()
    if m.group("url_number") is not None:
        return (
            m.group("url_kind").lower() == "issues"
            and m.group("url_repo").lower() == repo
            and m.group("url_number") == number
        )
    if m.group("repo_number") is not None:
        return m.group("repo").lower() == repo and m.group("repo_number") == number
    return (m.group("number") or m.group("gh_number")) == number


def closes_other_issue(text: str, *, repository: str, issue_number: int) -> bool:
    """Whether ``text`` holds a closing reference to anything but that issue (#423).

    GitHub reads the reference where it stands, so :data:`_CLOSING_REFERENCE_RE`
    applies as it does to a commit message: code spans included, which fails
    closed.
    """
    return any(
        not _names_issue(m, repository, issue_number) for m in _CLOSING_REFERENCE_RE.finditer(text)
    )


def commit_message_problem(message: str, *, repository: str, issue_number: int) -> str | None:
    """Why commit ``message`` may not be published, or ``None`` (ADR 0004 D8.5).

    Refuses a credential-shaped string, and a closing keyword that names any
    issue other than the run's own: ``#<issue_number>``,
    ``<repository>#<issue_number>`` (``owner/repo``, any case) or that
    issue's URL. GitHub closes every issue named that way once the commit
    reaches the default branch. Never quotes the message.
    """
    classes = credential_classes(message)
    if classes:
        return (
            f"commit message contains a credential-shaped string (pattern class: "
            f"{', '.join(classes)}); published text is refused, never redacted. Rewrite the "
            "commit without it."
        )
    for m in _CLOSING_REFERENCE_RE.finditer(message):
        if not _names_issue(m, repository, issue_number):
            return (
                "commit message names an issue other than this run's own "
                f"#{issue_number} with a closing keyword at index {m.start()}; GitHub would "
                "close that issue when the commit reaches the default branch. Reword the "
                f"commit message so that a closing keyword names #{issue_number} only."
            )
    return None


# -- typed per-phase models -----------------------------------------------
@dataclass
class AnalyzeExecuteResult:
    """What an implementation agent reports; the controller publishes it (#161).

    ``issue_url`` and ``head_sha`` are cross-checks against the run's issue
    and the worktree's ``HEAD``, which the controller reads itself; neither
    is a target. ``pr_title`` and ``pr_body`` are the agent's text for the PR
    the controller creates: bounded, held to the published-content policy,
    and never carrying a marker (the controller appends ``Closes #n`` and
    the marker itself). ``tests`` names what the agent ran.
    """

    issue_url: str
    head_sha: str
    pr_title: str
    pr_body: str
    tests: list[str] = field(default_factory=list)

    @classmethod
    def from_payload(cls, p: dict) -> AnalyzeExecuteResult:
        ph = "ANALYZE_EXECUTE"
        issue_url = _req_url(p, "issue_url", ph, "issue")
        head_sha = _req_sha(p, "head_sha", ph)
        title = validate_pr_title(_req_str(p, "pr_title", ph))
        body = validate_pr_body(_req_str(p, "pr_body", ph))
        tests = _opt_str_list(p, "tests", ph)
        if len(tests) > MAX_TESTS_REPORTED:
            raise ControlResultValidationError(
                f"{ph}: field 'tests' lists {len(tests)} entries; the controller accepts at "
                f"most {MAX_TESTS_REPORTED}. Summarise them and re-emit the CONTROL_RESULT."
            )
        for test in tests:
            _one_line(_bounded(test, ph, "result", "tests", MAX_TEST_CHARS), ph, "result", "tests")
        return cls(
            issue_url=issue_url,
            head_sha=head_sha,
            pr_title=title,
            pr_body=body,
            tests=tests,
        )


def _published_field(text: str, key: str, phase: str) -> str:
    """Refuse ``phase``'s field ``key`` under the published-content policy."""
    problem = published_text_problem(key, text)
    if problem is not None:
        raise ControlResultValidationError(f"{phase}: field {problem}")
    return text


def _pr_text(
    text: str, key: str, limit: int, lines: Callable[[str, str, str, str], str], ph: str
) -> str:
    if not isinstance(text, str):
        raise ControlResultValidationError(f"{ph}: field {key!r} must be a string")
    if not text.strip():
        raise ControlResultValidationError(
            f"CONTROL_RESULT for {ph} missing required field {key!r}"
        )
    text = _bounded(text, ph, "result", key, limit)
    return _published_field(lines(text, ph, "result", key), key, ph)


def _not_controller_section(text: str, key: str, ph: str) -> str:
    """Refuse a PR description text that names the controller's section heading (#624)."""
    problem = controller_section_problem(key, text)
    if problem is not None:
        raise ControlResultValidationError(f"{ph}: field {problem}")
    return text


def validate_pr_title(text: str, *, phase: str = "ANALYZE_EXECUTE") -> str:
    """``text`` as a ``pr_title`` of ``phase``, or a rejection.

    Non-blank, at most :data:`MAX_PR_TITLE_CHARS`, one line of printable
    text, and publishable (:func:`published_text_problem`): the controller
    creates the PR with it, the implementation PR of ANALYZE_EXECUTE (#161)
    or the replacement PR of REPLAN_REEXECUTE (#164). The checks
    :meth:`AnalyzeExecuteResult.from_payload` and
    :meth:`ReplanReexecuteResult.from_payload` apply, with the same messages,
    so a persisted K2 or K7 title can be re-validated under the parser's
    rules.
    """
    return _pr_text(text, "pr_title", MAX_PR_TITLE_CHARS, _one_line, phase)


def validate_pr_body(text: str, *, phase: str = "ANALYZE_EXECUTE") -> str:
    """``text`` as a ``pr_body`` of ``phase``, or a rejection.

    Non-blank, at most :data:`MAX_PR_BODY_CHARS`, multi-line text with no
    other control character, and publishable (:func:`published_text_problem`):
    the agent's part of the PR body, before the controller's ``Closes #n``
    and markers, which may not name the heading of the controller's section.
    The checks :meth:`AnalyzeExecuteResult.from_payload` and
    :meth:`ReplanReexecuteResult.from_payload` apply, with the same messages.
    The agent's part of a persisted K2 or K7 body is re-validated by
    :func:`journaled_pr_body`, which leaves the heading rule out.
    """
    return _not_controller_section(journaled_pr_body(text, phase=phase), "pr_body", phase)


def journaled_pr_body(text: str, *, phase: str = "ANALYZE_EXECUTE") -> str:
    """``text`` as the agent's part of a journaled K2 or K7 body, or a rejection.

    :func:`validate_pr_body` without the rule on the controller's section
    heading (#624, PR #656 R1-F1). That rule is the parser's, for a result it
    accepts now; a record already in a journal was planned under the rules of
    its protocol, and protocol 25 planned agent text that held the heading
    before the rule existed. Re-validating a journaled record under the
    stricter rule would leave a pending write that loads nowhere, so the
    loader holds it to these rules: the bounds and the published-content
    policy, which still apply to everything a resumed write publishes.
    """
    return _pr_text(text, "pr_body", MAX_PR_BODY_CHARS, _multi_line, phase)


def validate_pr_body_update(text: object, subject: str = "pr_body_update") -> str:
    """``text`` as the agent's part of a K12 PR body (#423), or a rejection.

    A ``pr_body``'s rules with the subject in the message: the text the
    controller puts before ``Closes #n`` and the markers it keeps. The checks
    :meth:`FindingResolution.from_payload` applies; the agent's part of a
    persisted K12 body is re-validated by :func:`journaled_pr_body_update`,
    which leaves the heading rule out. Surrounding whitespace is not part of
    the stored form: it would make equal descriptions differ by bytes.
    """
    key = f"body of {subject}"
    return _not_controller_section(journaled_pr_body_update(text, subject), key, "FIX")


def journaled_pr_body_update(text: object, subject: str = "pr_body_update") -> str:
    """``text`` as the agent's part of a journaled K12 body, or a rejection.

    :func:`validate_pr_body_update` without the rule on the controller's
    section heading, for the reason :func:`journaled_pr_body` gives: a K12
    record planned before #624 may hold the heading and still loads.
    """
    if not isinstance(text, str):
        raise ControlResultValidationError(f"FIX: {subject} field 'body' must be a string")
    key = f"body of {subject}"
    return _pr_text(text.strip(), key, MAX_PR_BODY_CHARS, _multi_line, "FIX")


def validate_pr_title_update(text: object, subject: str = "pr_body_update") -> str:
    """``text`` as the replacement title of a K12 update (#643), or a rejection.

    A ``pr_title``'s rules with the subject in the message: one non-blank line
    of at most :data:`MAX_PR_TITLE_CHARS`, publishable. The checks
    :meth:`FindingResolution.from_payload` applies, so a persisted K12 title
    can be re-validated. Surrounding whitespace is not part of the stored form,
    as for the body.
    """
    if not isinstance(text, str):
        raise ControlResultValidationError(f"FIX: {subject} field 'title' must be a string")
    return _pr_text(text.strip(), f"title of {subject}", MAX_PR_TITLE_CHARS, _one_line, "FIX")


def _pr_body_update_text(raw: object, fid: str) -> tuple[str, str]:
    """The body and title of ``fid``'s ``pr_body_update`` object, or a rejection.

    Either is "" when the object does not carry it, and at least one is
    carried (#643). The object is a closed schema of those two keys. A key that
    would name a target is refused by name, any other unknown key as unknown:
    nothing is ignored, because an ignored ``url`` would read as a target the
    controller honoured.
    """
    if not isinstance(raw, dict):
        raise ControlResultValidationError(
            f"FIX: {fid} field 'pr_body_update' must be an object with body, title or both"
        )
    targets = sorted(k for k in raw if k in ACCEPTANCE_TARGET_KEYS)
    if targets:
        raise ControlResultValidationError(
            f"FIX: {fid} pr_body_update carries {', '.join(repr(k) for k in targets)}; it names "
            "no target, URL, method, path or command: the controller replaces the description "
            "of the run's own PR. Remove the field and re-emit the CONTROL_RESULT."
        )
    unknown = sorted(str(k) for k in raw if k not in PR_BODY_UPDATE_KEYS)
    if unknown:
        raise ControlResultValidationError(
            f"FIX: {fid} pr_body_update has unknown field(s) "
            f"{', '.join(repr(k[:MAX_FINDING_ID_CHARS]) for k in unknown)}; it carries "
            "'body', 'title' or both"
        )
    if not any(k in raw for k in PR_BODY_UPDATE_KEYS):
        raise ControlResultValidationError(
            f"FIX: {fid} pr_body_update carries neither 'body' nor 'title'; it replaces the "
            "description, the title or both, so it carries at least one of them"
        )
    subject = f"pr_body_update of {fid}"
    body = validate_pr_body_update(raw["body"], subject) if "body" in raw else ""
    title = validate_pr_title_update(raw["title"], subject) if "title" in raw else ""
    return body, title


# Control characters a *multi-line* text field may still carry: a newline
# structures a resolution and a tab is ordinary indentation; every other
# member of the class the prompt renderer escapes is refused (#78).
_MULTI_LINE_CONTROL_RE = re.compile(rf"(?![\n\t])[{CONTROL_CHARS}]")


def _one_line(text: str, phase: str, subject: str, key: str) -> str:
    """Reject a one-line text field of ``subject`` carrying a control character.

    The class is ``prompts.CONTROL_CHAR_RE``, the one ``escape_inline`` would
    otherwise escape when the field is rendered on one line of a prompt: a
    value the controller would have to rewrite before it can show it is not
    accepted. The message names the code point and its index, never the
    text. Length is checked first (``_bounded``), so the index is into a
    value of accepted size.
    """
    m = CONTROL_CHAR_RE.search(text)
    if m is not None:
        raise ControlResultValidationError(
            f"{phase}: {subject} field {key!r} contains a control character "
            f"(U+{ord(m.group(0)):04X} at index {m.start()}); keep it to one line of "
            "printable text and re-emit the CONTROL_RESULT."
        )
    return text


def _multi_line(text: str, phase: str, subject: str, key: str) -> str:
    """Reject a multi-line text field of ``subject`` carrying a control
    character other than a newline or a tab. Same message discipline as
    :func:`_one_line`."""
    m = _MULTI_LINE_CONTROL_RE.search(text)
    if m is not None:
        raise ControlResultValidationError(
            f"{phase}: {subject} field {key!r} contains a control character "
            f"(U+{ord(m.group(0)):04X} at index {m.start()}); only newlines and tabs are "
            f"accepted inside {key!r}. Remove it and re-emit the CONTROL_RESULT."
        )
    return text


def _bounded(text: str, phase: str, subject: str, key: str, limit: int) -> str:
    """Reject a text field of ``subject`` longer than ``limit`` characters.

    The message reports the size, never the text: the oversized value is the
    thing being refused, and the error is echoed into the correction prompt
    and the run log.
    """
    if len(text) > limit:
        raise ControlResultValidationError(
            f"{phase}: {subject} field {key!r} is {len(text)} characters; the controller "
            f"accepts at most {limit}. Shorten it and re-emit the CONTROL_RESULT."
        )
    return text


def _raw_resolutions(p: dict) -> list:
    """The ``resolutions`` list of a FIX result, count-checked before any
    element is parsed (both modes)."""
    raw = p.get("resolutions")
    if not isinstance(raw, list):
        raise ControlResultValidationError("'resolutions' must be a list (one per finding)")
    if len(raw) > MAX_RESOLUTIONS_PER_FIX:
        raise ControlResultValidationError(
            f"FIX: {len(raw)} resolutions reported; the controller accepts at most "
            f"{MAX_RESOLUTIONS_PER_FIX}, one per open finding. Report exactly one resolution "
            "per finding id listed in the prompt and re-emit the CONTROL_RESULT."
        )
    return raw


def _finding_id(payload: dict, key: str, phase: str, round: int | None = None) -> str:
    """The bounded, well-formed finding id at ``payload[key]``.

    Length is checked first: the shape and round checks quote the id in their
    messages, and those messages reach the correction prompt and the run log.
    With ``round`` given (REVIEW), the id must belong to that round.
    """
    fid = _req_str(payload, key, phase)
    if len(fid) > MAX_FINDING_ID_CHARS:
        raise ControlResultValidationError(
            f"{phase}: field {key!r} is {len(fid)} characters; a finding id is R<round>-F<n> "
            f"and the controller accepts at most {MAX_FINDING_ID_CHARS}. Re-emit the "
            "CONTROL_RESULT with well-formed ids."
        )
    m = _FINDING_ID_RE.match(fid)
    if not m:
        if round is None:
            raise ControlResultValidationError(f"{phase}: invalid {key} {fid!r}")
        raise ControlResultValidationError(
            f"{phase}: finding id {fid!r} must look like R<round>-F<n> (e.g. R{round}-F1)"
        )
    if round is not None and int(m.group("round")) != round:
        raise ControlResultValidationError(
            f"{phase}: finding id {fid!r} does not belong to review round {round}"
        )
    return fid


def _parse_findings(payload: dict, round: int, needs_fix: bool) -> list[Finding]:
    """The bounded, validated findings list of a REVIEW result.

    The count is checked before any element is parsed, so an oversized list is
    refused without the controller doing per-element work on it, and the
    review invariant (``needs_fix_round == (findings > 0)``) is enforced here.
    """
    raw_findings = payload.get("findings")
    if not isinstance(raw_findings, list):
        raise ControlResultValidationError("'findings' must be a list (empty when clean)")
    if len(raw_findings) > MAX_FINDINGS_PER_REVIEW:
        raise ControlResultValidationError(
            f"REVIEW: {len(raw_findings)} findings reported; the controller accepts at most "
            f"{MAX_FINDINGS_PER_REVIEW} per review round. Keep the actionable findings, move "
            "non-actionable remarks to observations, and re-emit the CONTROL_RESULT."
        )
    findings = [Finding.from_payload(f, round, i) for i, f in enumerate(raw_findings)]
    ids = [f.id for f in findings]
    if len(set(ids)) != len(ids):
        raise ControlResultValidationError(f"duplicate finding ids: {ids}")
    # Controller invariant (§14): the boolean must agree with the list.
    if needs_fix != (len(findings) > 0):
        raise ControlResultValidationError(
            f"invalid REVIEW result: needs_fix_round={needs_fix} but "
            f"{len(findings)} finding(s) reported — the two must agree "
            "(any finding, even a nit, requires a fix round; observations are not findings)"
        )
    return findings


def _root_cause_links(raw: dict, fid: str, round: int) -> tuple[str, ...]:
    """The finding's ``same_root_cause_as`` ids, shape-checked (#452).

    Absent or ``null`` is no link. Each id is an earlier round's
    (``R<k>-F<n>`` with ``k`` below ``round``): a self-link, a link inside
    this round and a link to a later round are refused. Whether the id was
    ever a finding of this PR is the engine's check against its
    ``review_history`` (:meth:`ReviewResult.root_cause_link_problem`), which
    the parser cannot see. The count is checked before any element, and each
    element's length before its shape, so an oversized value is never
    quoted.
    """
    ph = "REVIEW"
    key = "same_root_cause_as"
    links = raw.get(key)
    if links is None:
        return ()
    if not isinstance(links, list):
        raise ControlResultValidationError(
            f"{ph}: finding {fid} field {key!r} must be a list of earlier finding ids "
            "(R<k>-F<n> with k below this round), or omitted"
        )
    if len(links) > MAX_ROOT_CAUSE_LINKS:
        raise ControlResultValidationError(
            f"{ph}: finding {fid} field {key!r} names {len(links)} findings; the controller "
            f"accepts at most {MAX_ROOT_CAUSE_LINKS}. Keep the earlier findings this one "
            "shares a root cause with and re-emit the CONTROL_RESULT."
        )
    seen: list[str] = []
    for i, link in enumerate(links):
        if not isinstance(link, str):
            raise ControlResultValidationError(
                f"{ph}: finding {fid} field {key!r}[{i}] must be a finding id string"
            )
        if len(link) > MAX_FINDING_ID_CHARS:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} field {key!r}[{i}] is {len(link)} characters; a finding "
                f"id is R<round>-F<n> and the controller accepts at most {MAX_FINDING_ID_CHARS}. "
                "Re-emit the CONTROL_RESULT with well-formed ids."
            )
        m = _FINDING_ID_RE.match(link)
        if m is None:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} field {key!r}[{i}] is {link!r}, which is not a finding "
                "id of the form R<round>-F<n>"
            )
        if link == fid:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} links {key!r} to itself; link only earlier rounds' "
                "findings that share its root cause, or omit the field"
            )
        if int(m.group("round")) >= round:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} links {key!r} to {link}, which is not a finding of an "
                f"earlier round; this is review round {round}, so a link names R<k>-F<n> with "
                f"k below {round}"
            )
        if link in seen:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} field {key!r} names {link} twice"
            )
        seen.append(link)
    return tuple(seen)


def _criterion(raw: dict, fid: str) -> str:
    """The finding's optional ``criterion`` label: one line, bounded (#452)."""
    ph = "REVIEW"
    subject = f"finding {fid}"
    return _one_line(
        _bounded(
            _opt_str(raw, "criterion", ph), ph, subject, "criterion", MAX_FINDING_CRITERION_CHARS
        ),
        ph,
        subject,
        "criterion",
    )


@dataclass(frozen=True)
class FindingAnchor:
    """Where a finding sits in the reviewed diff (#651): the reviewer's claim.

    ``path`` is the file as the diff names it, ``line`` the last line of the
    range on ``side`` (``RIGHT``: the reviewed HEAD's file; ``LEFT``: the
    merge base's), and ``start_line`` its first line, ``0`` for a one-line
    anchor. The parser checks only the shape; whether the lines are in the
    diff is the controller's to read (:mod:`autoforge.inline_review`), and
    an anchor outside it only leaves the finding without an inline comment.
    :meth:`from_payload` raises for a malformed one; :class:`Finding` then
    keeps the finding without it, since an anchor never rejects a result.
    """

    path: str
    line: int
    side: str = "RIGHT"
    start_line: int = 0

    @classmethod
    def from_payload(cls, raw: object, fid: str) -> FindingAnchor | None:
        ph = "REVIEW"
        subject = f"finding {fid}"
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor' must be an object with path, line and side, "
                "or be omitted"
            )
        unknown = sorted(set(raw) - {"path", "line", "side", "start_line"})
        if unknown:
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor' has {len(unknown)} unknown key(s); it holds "
                "path, line, side and optionally start_line"
            )
        path = raw.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor.path' must be a non-empty string"
            )
        path = _one_line(
            _bounded(path, ph, subject, "anchor.path", MAX_ANCHOR_PATH_CHARS),
            ph,
            subject,
            "anchor.path",
        )
        parts = path.split("/")
        if path != path.strip() or path.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor.path' must be a repository-relative path as the "
                "diff names it (no leading '/', no empty, '.' or '..' component)"
            )
        line = cls._line(raw.get("line"), subject, "anchor.line")
        start = raw.get("start_line")
        start_line = 0 if start is None else cls._line(start, subject, "anchor.start_line")
        if start_line and start_line >= line:
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor.start_line' must be below 'anchor.line'; omit "
                "it for a one-line anchor"
            )
        side = raw.get("side", "RIGHT")
        if side not in ANCHOR_SIDES:
            raise ControlResultValidationError(
                f"{ph}: {subject} field 'anchor.side' must be one of {ANCHOR_SIDES}"
            )
        return cls(path=path, line=line, side=str(side), start_line=start_line)

    @staticmethod
    def _line(value: object, subject: str, key: str) -> int:
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or not 1 <= value <= MAX_ANCHOR_LINE
        ):
            raise ControlResultValidationError(
                f"REVIEW: {subject} field {key!r} must be an integer from 1 to {MAX_ANCHOR_LINE}"
            )
        return value

    def to_dict(self) -> dict:
        stored: dict = {"path": self.path, "line": self.line, "side": self.side}
        if self.start_line:
            stored["start_line"] = self.start_line
        return stored


@dataclass
class Finding:
    id: str
    classification: str
    required_resolution: str
    title: str = ""
    location: str = ""
    # #452: the reviewer's claim that this finding shares a root cause with
    # these earlier findings of the PR, and the acceptance criterion or
    # standard it is about. Untrusted; stored only when present.
    same_root_cause_as: tuple[str, ...] = ()
    criterion: str = ""
    # #651: the reviewer's claim of where the finding sits in the diff.
    # Untrusted; it decides only whether the finding also gets an inline
    # comment, never the verdict. Stored only when present.
    anchor: FindingAnchor | None = None
    # Why the anchor the reviewer gave was not kept, "" when none was
    # refused. A malformed anchor never rejects the result (#651): the
    # finding keeps no anchor, and this reason reaches the step's message.
    # Never stored with the finding (the REVIEW plan's context keeps the note
    # made from it), and no part of a finding's identity.
    anchor_refused: str = field(default="", compare=False)

    @classmethod
    def from_payload(cls, raw: object, round: int, index: int) -> Finding:
        ph = "REVIEW"
        if not isinstance(raw, dict):
            raise ControlResultValidationError(
                f"{ph}: findings[{index}] must be an object with id/classification/"
                "required_resolution"
            )
        fid = _finding_id(raw, "id", ph, round)
        subject = f"finding {fid}"
        cls_ = _req_str(raw, "classification", ph)
        if cls_ not in FINDING_CLASSIFICATIONS:
            raise ControlResultValidationError(
                f"{ph}: finding {fid} classification must be one of "
                f"{FINDING_CLASSIFICATIONS}, got {cls_!r}"
            )
        try:
            anchor = FindingAnchor.from_payload(raw.get("anchor"), fid)
            refused = ""
        except ControlResultValidationError as exc:
            anchor, refused = None, str(exc)
        return cls(
            id=fid,
            classification=cls_,
            required_resolution=_multi_line(
                _bounded(
                    _req_str(raw, "required_resolution", ph),
                    ph,
                    subject,
                    "required_resolution",
                    MAX_FINDING_RESOLUTION_CHARS,
                ),
                ph,
                subject,
                "required_resolution",
            ),
            title=_one_line(
                _bounded(_opt_str(raw, "title", ph), ph, subject, "title", MAX_FINDING_TITLE_CHARS),
                ph,
                subject,
                "title",
            ),
            location=_one_line(
                _bounded(
                    _opt_str(raw, "location", ph),
                    ph,
                    subject,
                    "location",
                    MAX_FINDING_LOCATION_CHARS,
                ),
                ph,
                subject,
                "location",
            ),
            same_root_cause_as=_root_cause_links(raw, fid, round),
            criterion=_criterion(raw, fid),
            anchor=anchor,
            anchor_refused=refused,
        )

    def to_dict(self) -> dict:
        """The stored form. The two #452 fields and the #651 anchor appear only
        when present, so a finding without them is stored exactly as before
        they existed."""
        stored: dict = {
            "id": self.id,
            "classification": self.classification,
            "required_resolution": self.required_resolution,
            "title": self.title,
            "location": self.location,
        }
        if self.same_root_cause_as:
            stored["same_root_cause_as"] = list(self.same_root_cause_as)
        if self.criterion:
            stored["criterion"] = self.criterion
        if self.anchor is not None:
            stored["anchor"] = self.anchor.to_dict()
        return stored


@dataclass
class ReviewResult:
    """What a REMOTE reviewer reports; the controller publishes it (#162).

    ``round`` and ``reviewed_head_sha`` are cross-checks against the round
    and the HEAD the controller bound; neither is a target, and the result
    names no comment. ``needs_fix_round`` and ``findings`` are the verdict.
    ``sections`` holds the prose of :data:`REVIEW_PROSE_SECTIONS`, in that
    order. Every field the controller renders into the review comment (the
    prose, and each finding's ``title``, ``location`` and
    ``required_resolution``) is held to the published-content policy.
    """

    round: int
    reviewed_head_sha: str
    needs_fix_round: bool
    findings: list[Finding] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, p: dict) -> ReviewResult:
        ph = "REVIEW"
        rnd = _req(p, "round", ph)
        if not isinstance(rnd, int) or isinstance(rnd, bool) or rnd < 1:
            raise ControlResultValidationError("'round' must be an int >= 1")
        needs_fix = _req_bool(p, "needs_fix_round", ph)
        findings = _parse_findings(p, rnd, needs_fix)
        for finding in findings:
            check_published_finding(finding)
        sections = {
            key: validate_review_section(key, p.get(key)) for key, _ in REVIEW_PROSE_SECTIONS
        }
        return cls(
            round=rnd,
            reviewed_head_sha=_req_sha(p, "reviewed_head_sha", ph),
            needs_fix_round=needs_fix,
            findings=findings,
            sections=sections,
        )

    def root_cause_link_problem(self, known_ids: Iterable[str]) -> str | None:
        """Why a ``same_root_cause_as`` link names no finding of this PR, or ``None`` (#452).

        ``known_ids`` are the finding ids the PR's ``review_history`` holds
        (``loop_guard.recorded_finding_ids``). The parser has already refused
        a self-link and a link to this round or a later one; what is left is
        an id of an earlier round that no recorded round raised. The text is
        a correction: the link is refused, never dropped.
        """
        known = frozenset(known_ids)
        for finding in self.findings:
            for link in finding.same_root_cause_as:
                if link not in known:
                    return (
                        f"REVIEW: finding {finding.id} links 'same_root_cause_as' to {link}, "
                        "which no earlier review round of this PR raised; link only ids that "
                        "appear as findings of an earlier round's review comment, or omit the "
                        "link, and re-emit the CONTROL_RESULT"
                    )
        return None


def check_published_finding(finding: Finding) -> None:
    """Refuse ``finding`` unless the round's review comment may show it (#162).

    Each field is judged as the comment renders it: the location inside a
    code span, the others as Markdown text. A persisted REVIEW plan's
    findings are held to the same rule when they are loaded (ADR 0004 D4.6).
    """
    _review_published(finding.title, f"{finding.id}.title")
    _review_published(markdown_code_span(finding.location), f"{finding.id}.location")
    if credential_classes(finding.location):
        # The span's backticks must not hide a shape the bare value has: the
        # findings are persisted as reported, in plain state.
        _review_published(finding.location, f"{finding.id}.location")
    _review_published(finding.required_resolution, f"{finding.id}.required_resolution")
    if finding.criterion:
        _review_published(finding.criterion, f"{finding.id}.criterion")


def validate_review_section(key: str, text: object) -> str:
    """``text`` as REVIEW prose section ``key``, or a rejection (#162).

    Non-blank, within the section's bound (:data:`REVIEW_PROSE_SECTIONS`),
    multi-line text with no other control character, and publishable
    (:func:`published_text_problem`): the controller renders it into the
    round's review comment under its fixed heading. The checks
    :meth:`ReviewResult.from_payload` applies, with the same messages, so a
    persisted section can be re-validated under the parser's rules.
    """
    ph = "REVIEW"
    limit = dict(REVIEW_PROSE_SECTIONS)[key]
    stripped = _req_str({key: text}, key, ph)
    stripped = _multi_line(_bounded(stripped, ph, "result", key, limit), ph, "result", key)
    return _review_published(stripped, key)


def _review_published(text: str, subject: str) -> str:
    """Refuse REVIEW text ``subject`` under the published-content policy."""
    problem = published_text_problem(subject, text)
    if problem is not None:
        raise ControlResultValidationError(f"REVIEW: field {problem}")
    return text


def _fix_text(text: object, subject: str, key: str, limit: int, one_line: bool) -> str:
    """A FIX follow-up text the controller publishes: non-blank, bounded, publishable."""
    ph = "FIX"
    if not isinstance(text, str):
        raise ControlResultValidationError(f"{ph}: {subject} field {key!r} must be a string")
    stripped = text.strip()
    if not stripped:
        raise ControlResultValidationError(f"{ph}: {subject} is missing required field {key!r}")
    stripped = _bounded(stripped, ph, subject, key, limit)
    stripped = (_one_line if one_line else _multi_line)(stripped, ph, subject, key)
    problem = published_text_problem(f"{subject} {key}", stripped)
    if problem is not None:
        raise ControlResultValidationError(f"{ph}: field {problem}")
    return stripped


def validate_follow_up_title(text: object, subject: str = "follow_up_issue") -> str:
    """``text`` as the title of a new follow-up issue (#163), or a rejection.

    Non-blank, at most :data:`MAX_FOLLOW_UP_TITLE_CHARS`, one line of
    printable text, and publishable (:func:`published_text_problem`): the
    controller creates the issue with it. The checks
    :meth:`FindingResolution.from_payload` applies, so a persisted K5 title
    can be re-validated under the parser's rules.
    """
    return _fix_text(text, subject, "title", MAX_FOLLOW_UP_TITLE_CHARS, one_line=True)


def validate_follow_up_body(text: object, subject: str = "follow_up_issue") -> str:
    """``text`` as the agent's part of a new follow-up issue's body (#163), or a rejection.

    Non-blank, at most :data:`MAX_FOLLOW_UP_BODY_CHARS`, multi-line text
    with no other control character, and publishable: the controller
    follows it with its own reference to the PR and finding and the
    finding's marker. The checks :meth:`FindingResolution.from_payload`
    applies, so the agent's part of a persisted K5 body can be re-validated.
    """
    return _fix_text(text, subject, "body", MAX_FOLLOW_UP_BODY_CHARS, one_line=False)


def validate_acceptance_body(text: object, subject: str = "acceptance_action") -> str:
    """``text`` as the agent's part of an acceptance comment (#211), or a rejection.

    Non-blank, at most :data:`MAX_ACCEPTANCE_BODY_CHARS`, multi-line text
    with no other control character, and publishable: the controller puts
    its own header before it and the finding's ``ai-acceptance`` marker
    after it. The checks :meth:`FindingResolution.from_payload` applies, so
    the agent's part of a persisted K9 body can be re-validated.
    """
    return _fix_text(text, subject, "body", MAX_ACCEPTANCE_BODY_CHARS, one_line=False)


def _acceptance_body(raw: object, fid: str) -> str:
    """The body of ``fid``'s ``acceptance_action`` object, or a rejection.

    The object is a closed schema: ``kind`` (one of
    :data:`ACCEPTANCE_ACTION_KINDS`) and ``body``. A key that would name a
    target is refused by name, any other unknown key as unknown; nothing is
    ignored, because an ignored ``url`` would read as a target the
    controller honoured.
    """
    ph = "FIX"
    if not isinstance(raw, dict):
        raise ControlResultValidationError(
            f"{ph}: {fid} field 'acceptance_action' must be an object with kind and body"
        )
    targets = sorted(k for k in raw if k in ACCEPTANCE_TARGET_KEYS)
    if targets:
        raise ControlResultValidationError(
            f"{ph}: {fid} acceptance_action carries {', '.join(repr(k) for k in targets)}; an "
            "acceptance action names no target, URL, method, path or command: the controller "
            "comments on the run's own issue. Remove the field and re-emit the CONTROL_RESULT."
        )
    unknown = sorted(str(k) for k in raw if k not in ACCEPTANCE_ACTION_KEYS)
    if unknown:
        raise ControlResultValidationError(
            f"{ph}: {fid} acceptance_action has unknown field(s) "
            f"{', '.join(repr(k[:MAX_FINDING_ID_CHARS]) for k in unknown)}; it carries "
            "exactly 'kind' and 'body'"
        )
    kind = raw.get("kind")
    if kind not in ACCEPTANCE_ACTION_KINDS:
        shown = repr(kind[:MAX_FINDING_ID_CHARS]) if isinstance(kind, str) else type(kind).__name__
        raise ControlResultValidationError(
            f"{ph}: {fid} acceptance_action kind {shown} is not supported; the one supported "
            f"kind is {ACCEPTANCE_ACTION_KINDS[0]!r} (a comment on the run's own issue)"
        )
    return validate_acceptance_body(raw.get("body"), f"acceptance_action of {fid}")


# A link or bare URL in operator text (#243): a scheme separator, an
# extended ``www.`` autolink, a Markdown inline link destination or a link
# reference definition. Matched anywhere, code included, like
# :data:`_PROGRESS_URL_RE`: the operator copies the text whole. A
# definition is read wherever ``]:`` occurs, not only at a line start:
# CommonMark honours one inside a block quote or list item, with an escaped
# bracket or a line break in its label, and with its destination on the next
# line. A ``]:`` that starts no definition is refused too unless what follows
# links into the repository; rephrasing it costs the fixer one correction.
_OPERATOR_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*+://[^\s<>\"'`)\]]*+")
_OPERATOR_WWW_RE = re.compile(r"(?<![A-Za-z0-9.])www\.", re.IGNORECASE)
_OPERATOR_LINK_DEST_RE = re.compile(r"\]\(\s*+<?([^\s)>]*+)")
_OPERATOR_LINK_DEF_RE = re.compile(r"\]:[ \t]*+(?:\r?\n[ \t]*+)?(<?)([^\s>]*+)")
_OPERATOR_IMAGE_RE = re.compile(r"!\[")
# An e-mail address GitHub autolinks as a ``mailto:`` link.
_OPERATOR_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]@[A-Za-z0-9-]++\.[A-Za-z]")


def _repository_url_prefix(repository: str) -> re.Pattern[str]:
    """The one link form operator text may carry: ``https://github.com/<owner>/<repo>``.

    Owner and repository compare case-insensitively, as GitHub does; the
    prefix must end the URL or be followed by ``/``, ``?`` or ``#``, so a
    longer name (``repo-evil``) or another host never matches.
    """
    return re.compile(rf"https://github\.com/{re.escape(repository)}(?:[/?#]|\Z)", re.IGNORECASE)


def operator_comment_link_problem(subject: str, text: str, repository: str) -> str | None:
    """Why operator text ``subject`` links outside ``repository``, or ``None`` (#243).

    Every link or bare URL must be ``https://github.com/<repository>/...``;
    a relative link, another scheme, another host or repository, a ``www.``
    or e-mail autolink and a path that climbs out with ``..`` or a backslash
    are refused, as written and once entity and percent escapes are decoded
    (CommonMark decodes an entity in a destination, and a browser resolves
    ``%2e%2e`` as ``..``). Names the subject, the index and the rule, never
    the text.
    """
    allowed = _repository_url_prefix(repository)

    def bad(url: str) -> bool:
        return any(
            allowed.match(form) is None
            or "\\" in form
            or re.search(r"/\.{1,2}(?:[/?#]|\Z)", form) is not None
            for form in (url, unquote(html.unescape(url)))
        )

    found: list[int] = []
    for m in _OPERATOR_URL_RE.finditer(text):
        if bad(m.group(0)):
            found.append(m.start())
    found.extend(m.start() for m in _OPERATOR_WWW_RE.finditer(text))
    found.extend(m.start() for m in _OPERATOR_EMAIL_RE.finditer(text))
    for m in _OPERATOR_LINK_DEST_RE.finditer(text):
        if bad(m.group(1)):
            found.append(m.start(1))
    for m in _OPERATOR_LINK_DEF_RE.finditer(text):
        if (m.group(1) or m.group(2)) and bad(m.group(2)):
            found.append(m.start(2))
    if not found:
        return None
    return (
        f"{subject!r} contains a link or URL at index {min(found)} that is not "
        f"'https://github.com/{repository}/...'; the operator posts this text under their own "
        "identity, so it links only into the run's repository (no relative link, other host, "
        "other repository, 'www.' form or e-mail address). Remove it and re-emit the "
        "CONTROL_RESULT."
    )


def operator_markup_problem(subject: str, text: str) -> str | None:
    """Why operator text ``subject`` carries an image or raw HTML, or ``None`` (#243).

    Both are judged outside code spans and fenced blocks, where GitHub
    renders them. Names the subject and an index, never the text.
    """
    ranges = _code_ranges(text)
    image = next(_outside(ranges, (m.start() for m in _OPERATOR_IMAGE_RE.finditer(text))), None)
    if image is not None:
        return (
            f"{subject!r} contains a Markdown image at index {image} outside code; the operator "
            "posts this text under their own identity, so it embeds no image. Remove it and "
            "re-emit the CONTROL_RESULT."
        )
    html = next(_outside(ranges, (m.start() for m in _RAW_HTML_RE.finditer(text))), None)
    if html is not None:
        return (
            f"{subject!r} contains raw HTML (a tag, comment or autolink) at index {html} outside "
            "code; the operator posts this text under their own identity, so it carries no raw "
            "HTML. Remove it (or put it in a code span) and re-emit the CONTROL_RESULT."
        )
    return None


def validate_operator_comment_body(
    text: object, subject: str = "operator_acceptance", repository: str = ""
) -> str:
    """``text`` as the agent's part of an operator comment (K10, #243), or a rejection.

    Non-blank, at most :data:`MAX_OPERATOR_COMMENT_CHARS`, multi-line text
    with no other control character, publishable
    (:func:`published_text_problem`), and with no image or raw HTML
    (:func:`operator_markup_problem`). With ``repository``
    (``owner/name``) the link rule applies too
    (:func:`operator_comment_link_problem`): the parser does not know the
    run's repository, so the controller applies it when it checks the
    result and when it reloads a persisted record.
    """
    body = _fix_text(text, subject, "body", MAX_OPERATOR_COMMENT_CHARS, one_line=False)
    problem = operator_markup_problem(f"{subject} body", body)
    if problem is None and repository:
        problem = operator_comment_link_problem(f"{subject} body", body, repository)
    if problem is not None:
        raise ControlResultValidationError(f"FIX: field {problem}")
    return body


@dataclass(frozen=True)
class OperatorAction:
    """One ``related_issue_comment`` an ``operator_acceptance`` resolution requests (#243).

    ``issue`` is a number of the run's repository the controller checks
    against the allowed set it read at FIX entry; ``body`` is the agent's
    text the controller renders between its header and marker.
    """

    issue: int
    body: str


def _operator_issue_number(value: object, fid: str, index: int) -> int:
    """The target issue number of ``fid``'s action ``index``, or a rejection."""
    if isinstance(value, bool) or not isinstance(value, int):
        shown = "a string" if isinstance(value, str) else type(value).__name__
        raise ControlResultValidationError(
            f"FIX: {fid} operator_acceptance actions[{index}] field 'issue' is {shown}; it is "
            "a JSON integer, the issue number alone (never a URL, '#n' or 'owner/repo#n'). Fix "
            "it and re-emit the CONTROL_RESULT."
        )
    if not 1 <= value <= MAX_OPERATOR_ISSUE_NUMBER:
        raise ControlResultValidationError(
            f"FIX: {fid} operator_acceptance actions[{index}] field 'issue' must be between 1 "
            f"and {MAX_OPERATOR_ISSUE_NUMBER}"
        )
    return value


def _operator_actions(raw: object, fid: str) -> tuple[OperatorAction, ...]:
    """The actions of ``fid``'s ``operator_acceptance`` object, or a rejection.

    A closed schema at both levels: the object carries ``actions`` only, and
    each action exactly ``kind``, ``issue`` and ``body``. A key that would
    name a target is refused by name, any other unknown key as unknown;
    nothing is ignored, because an ignored ``url`` would read as a target
    the controller honoured.
    """
    ph = "FIX"
    if not isinstance(raw, dict):
        raise ControlResultValidationError(
            f"{ph}: {fid} field 'operator_acceptance' must be an object with 'actions'"
        )

    def refuse_keys(obj: dict, allowed: tuple[str, ...], what: str) -> None:
        targets = sorted(str(k) for k in obj if k in OPERATOR_TARGET_KEYS)
        if targets:
            raise ControlResultValidationError(
                f"{ph}: {fid} {what} carries {', '.join(repr(k) for k in targets)}; an operator "
                "action names no URL, repository, owner, target, method, path or command: it "
                "names an issue number of the run's repository. Remove the field and re-emit "
                "the CONTROL_RESULT."
            )
        unknown = sorted(str(k) for k in obj if k not in allowed)
        if unknown:
            raise ControlResultValidationError(
                f"{ph}: {fid} {what} has unknown field(s) "
                f"{', '.join(repr(k[:MAX_FINDING_ID_CHARS]) for k in unknown)}; it carries "
                f"exactly {', '.join(repr(k) for k in allowed)}"
            )

    refuse_keys(raw, OPERATOR_ACCEPTANCE_KEYS, "operator_acceptance")
    actions = raw.get("actions")
    if not isinstance(actions, list) or not actions:
        raise ControlResultValidationError(
            f"{ph}: {fid} operator_acceptance must carry a non-empty 'actions' array"
        )
    if len(actions) > MAX_OPERATOR_ACTIONS_PER_FIX:
        raise ControlResultValidationError(
            f"{ph}: {fid} operator_acceptance carries {len(actions)} actions; the controller "
            f"accepts at most {MAX_OPERATOR_ACTIONS_PER_FIX} per FIX result. Re-emit the "
            "CONTROL_RESULT with fewer."
        )
    out: list[OperatorAction] = []
    for index, action in enumerate(actions):
        what = f"operator_acceptance actions[{index}]"
        if not isinstance(action, dict):
            raise ControlResultValidationError(
                f"{ph}: {fid} {what} must be an object with kind, issue and body"
            )
        refuse_keys(action, OPERATOR_ACTION_KEYS, what)
        kind = action.get("kind")
        if kind not in OPERATOR_ACTION_KINDS:
            shown = (
                repr(kind[:MAX_FINDING_ID_CHARS]) if isinstance(kind, str) else type(kind).__name__
            )
            raise ControlResultValidationError(
                f"{ph}: {fid} {what} kind {shown} is not supported; the one supported kind is "
                f"{OPERATOR_ACTION_KINDS[0]!r} (a comment the operator posts on another issue "
                "of the run's repository)"
            )
        issue = _operator_issue_number(action.get("issue"), fid, index)
        if any(a.issue == issue for a in out):
            raise ControlResultValidationError(
                f"{ph}: {fid} operator_acceptance names issue #{issue} twice; one finding "
                "requests at most one comment per issue"
            )
        body = validate_operator_comment_body(
            action.get("body"), f"operator_acceptance of {fid} for #{issue}"
        )
        out.append(OperatorAction(issue=issue, body=body))
    return tuple(out)


@dataclass
class FindingResolution:
    """One open finding's resolution, as a REMOTE fixer reports it (#163).

    A ``follow_up_created`` resolution either names an issue the controller
    handed over (``follow_up_issue_url``) or carries the title and body of a
    new follow-up issue the controller creates (``follow_up_title``,
    ``follow_up_body``; the payload's ``follow_up_issue`` object), never
    both. An ``acceptance_action`` resolution carries the body of the
    comment the controller publishes on the run's issue
    (``acceptance_body``; the payload's ``acceptance_action`` object, #211)
    and the rationale a ``no_change_with_rationale`` needs. An
    ``operator_acceptance`` resolution carries the comments the operator
    posts on other issues (``operator_actions``; the payload's
    ``operator_acceptance`` object, #243) and a rationale too. A
    ``pr_body_update`` resolution carries the full replacement text of the
    description of the run's own PR (``pr_body_text``; the payload's
    ``pr_body_update`` object, #423), its replacement title
    (``pr_title_text``, #643), or both, and a rationale. ``commit_sha``
    is allowed on ``fixed`` only. ``to_dict`` keeps the persisted shape of
    ``state.last_fix_resolutions``.
    """

    finding_id: str
    resolution: str
    rationale: str = ""
    follow_up_issue_url: str = ""
    commit_sha: str = ""
    follow_up_title: str = ""
    follow_up_body: str = ""
    acceptance_body: str = ""
    operator_actions: tuple[OperatorAction, ...] = ()
    pr_body_text: str = ""
    pr_title_text: str = ""

    @property
    def new_follow_up(self) -> bool:
        """A follow-up issue the controller creates for this finding."""
        return bool(self.follow_up_title)

    @property
    def acceptance_action(self) -> bool:
        """An acceptance comment the controller publishes for this finding (#211)."""
        return self.resolution == "acceptance_action"

    @property
    def operator_acceptance(self) -> bool:
        """Comments the operator posts on other issues for this finding (#243)."""
        return self.resolution == "operator_acceptance"

    @property
    def pr_body_update(self) -> bool:
        """A replacement of the run's own PR's description or title for this finding (K12)."""
        return self.resolution == "pr_body_update"

    @classmethod
    def from_payload(cls, raw: object, index: int) -> FindingResolution:
        ph = "FIX"
        if not isinstance(raw, dict):
            raise ControlResultValidationError(
                f"{ph}: resolutions[{index}] must be an object with finding_id/resolution"
            )
        fid = _finding_id(raw, "finding_id", ph)
        res = _req_str(raw, "resolution", ph)
        if res not in FIX_RESOLUTIONS:
            raise ControlResultValidationError(
                f"{ph}: resolution for {fid} must be one of {FIX_RESOLUTIONS}, got {res!r}"
            )
        subject = f"resolution for {fid}"
        rationale = _multi_line(
            _bounded(
                _opt_str(raw, "rationale", ph), ph, subject, "rationale", MAX_FIX_RATIONALE_CHARS
            ),
            ph,
            subject,
            "rationale",
        )
        follow_up = _opt_url(raw, "follow_up_issue_url", ph, "issue")
        new_issue = raw.get("follow_up_issue")
        commit_sha = _opt_sha(raw, "commit_sha", ph)
        action = raw.get("acceptance_action")
        operator = raw.get("operator_acceptance")
        body_update = raw.get("pr_body_update")
        if res in (
            "no_change_with_rationale",
            "acceptance_action",
            "operator_acceptance",
            "pr_body_update",
        ):
            if len(rationale) < MIN_RATIONALE_CHARS:
                raise ControlResultValidationError(
                    f"{ph}: {fid} uses {res} but the rationale is missing "
                    f"or too short (>= {MIN_RATIONALE_CHARS} chars of actual reasoning required)"
                )
        if res != "acceptance_action" and action is not None:
            raise ControlResultValidationError(
                f"{ph}: {fid} carries an acceptance_action but resolution is {res!r}"
            )
        if res != "operator_acceptance" and operator is not None:
            raise ControlResultValidationError(
                f"{ph}: {fid} carries an operator_acceptance but resolution is {res!r}"
            )
        if res != "pr_body_update" and body_update is not None:
            raise ControlResultValidationError(
                f"{ph}: {fid} carries a pr_body_update but resolution is {res!r}"
            )
        if res != "follow_up_created":
            if follow_up or new_issue is not None:
                raise ControlResultValidationError(
                    f"{ph}: {fid} carries a follow-up issue but resolution is {res!r}"
                )
        elif bool(follow_up) == (new_issue is not None):
            raise ControlResultValidationError(
                f"{ph}: {fid} uses follow_up_created and must carry exactly one of "
                "'follow_up_issue_url' (an issue the prompt lists) and 'follow_up_issue' "
                "(the title and body of a new issue the controller creates)"
            )
        if commit_sha and res != "fixed":
            raise ControlResultValidationError(
                f"{ph}: {fid} carries commit_sha but resolution is {res!r}; only a fixed "
                "finding names the commit that fixed it"
            )
        title = body = ""
        if new_issue is not None:
            if not isinstance(new_issue, dict):
                raise ControlResultValidationError(
                    f"{ph}: {fid} field 'follow_up_issue' must be an object with title and body"
                )
            what = f"follow_up_issue of {fid}"
            title = validate_follow_up_title(new_issue.get("title"), what)
            body = validate_follow_up_body(new_issue.get("body"), what)
        acceptance = ""
        if res == "acceptance_action":
            if action is None:
                raise ControlResultValidationError(
                    f"{ph}: {fid} uses acceptance_action and must carry an 'acceptance_action' "
                    "object with kind and body"
                )
            acceptance = _acceptance_body(action, fid)
        operator_actions: tuple[OperatorAction, ...] = ()
        if res == "operator_acceptance":
            if operator is None:
                raise ControlResultValidationError(
                    f"{ph}: {fid} uses operator_acceptance and must carry an "
                    "'operator_acceptance' object with 'actions'"
                )
            operator_actions = _operator_actions(operator, fid)
        pr_body_text = pr_title_text = ""
        if res == "pr_body_update":
            if body_update is None:
                raise ControlResultValidationError(
                    f"{ph}: {fid} uses pr_body_update and must carry a 'pr_body_update' object "
                    "with body, title or both"
                )
            pr_body_text, pr_title_text = _pr_body_update_text(body_update, fid)
        return cls(
            finding_id=fid,
            resolution=res,
            rationale=rationale,
            follow_up_issue_url=follow_up,
            commit_sha=commit_sha,
            follow_up_title=title,
            follow_up_body=body,
            acceptance_body=acceptance,
            operator_actions=operator_actions,
            pr_body_text=pr_body_text,
            pr_title_text=pr_title_text,
        )

    def to_dict(self) -> dict:
        return {
            "finding_id": self.finding_id,
            "resolution": self.resolution,
            "rationale": self.rationale,
            "follow_up_issue_url": self.follow_up_issue_url,
            "commit_sha": self.commit_sha,
        }


@dataclass
class FixResult:
    """What a REMOTE fixer reports; the controller publishes it (#163).

    ``previous_head_sha`` and ``head_sha`` are cross-checks against the
    reviewed HEAD and the worktree's ``HEAD``, which the controller reads
    itself; neither is a target. ``resolutions`` holds one resolution per
    open finding, ``tests`` names what the agent ran.
    """

    previous_head_sha: str
    head_sha: str
    resolutions: list[FindingResolution] = field(default_factory=list)
    tests: list[str] = field(default_factory=list)

    @property
    def pr_body_update(self) -> bool:
        """Whether this result asks for a K12 update of the PR's description or title."""
        return any(r.pr_body_update for r in self.resolutions)

    @property
    def pr_body_text(self) -> str:
        """The one replacement description of this result, "" when it asks for none (#423)."""
        return next((r.pr_body_text for r in self.resolutions if r.pr_body_update), "")

    @property
    def pr_title_text(self) -> str:
        """The one replacement title of this result, "" when it asks for none (#643)."""
        return next((r.pr_title_text for r in self.resolutions if r.pr_body_update), "")

    @classmethod
    def from_payload(cls, p: dict) -> FixResult:
        ph = "FIX"
        previous = _req_sha(p, "previous_head_sha", ph)
        head = _req_sha(p, "head_sha", ph)
        resolutions = [
            FindingResolution.from_payload(r, i) for i, r in enumerate(_raw_resolutions(p))
        ]
        ids = [r.finding_id for r in resolutions]
        if len(set(ids)) != len(ids):
            raise ControlResultValidationError(f"duplicate resolution finding_ids: {ids}")
        actions = [r.finding_id for r in resolutions if r.acceptance_action]
        if len(actions) > MAX_ACCEPTANCE_ACTIONS_PER_FIX:
            raise ControlResultValidationError(
                f"{ph}: {len(actions)} resolutions use acceptance_action "
                f"({', '.join(actions)}); the controller accepts at most "
                f"{MAX_ACCEPTANCE_ACTIONS_PER_FIX} per FIX result. Resolve the others another "
                "way and re-emit the CONTROL_RESULT."
            )
        operators = [r for r in resolutions if r.operator_acceptance]
        if actions and operators:
            raise ControlResultValidationError(
                f"{ph}: the result mixes acceptance_action ({', '.join(actions)}) and "
                f"operator_acceptance ({', '.join(r.finding_id for r in operators)}); one FIX "
                "result carries one or the other, never both. Resolve one of them another way "
                "and re-emit the CONTROL_RESULT."
            )
        requested = sum(len(r.operator_actions) for r in operators)
        if requested > MAX_OPERATOR_ACTIONS_PER_FIX:
            raise ControlResultValidationError(
                f"{ph}: the operator_acceptance resolutions request {requested} actions; the "
                f"controller accepts at most {MAX_OPERATOR_ACTIONS_PER_FIX} per FIX result. "
                "Re-emit the CONTROL_RESULT with fewer."
            )
        # One replacement per result (#423): a description is one whole text,
        # so two findings asking for it must ask for the same bytes, and so
        # for the title (#643): each carries the same body and the same title,
        # or leaves the same one out. The controller never chooses between
        # them or composes one from several.
        updates = {(r.pr_body_text, r.pr_title_text) for r in resolutions if r.pr_body_update}
        if len(updates) > 1:
            named = ", ".join(r.finding_id for r in resolutions if r.pr_body_update)
            raise ControlResultValidationError(
                f"{ph}: the pr_body_update resolutions of {named} carry different text; a FIX "
                "result replaces the PR description and title once, so each must carry the "
                "same complete body and the same title, or leave the same one out. Write one "
                "update that resolves them all and re-emit the CONTROL_RESULT."
            )
        tests = _reported_tests(p, ph)
        return cls(previous_head_sha=previous, head_sha=head, resolutions=resolutions, tests=tests)


def _reported_tests(p: dict, ph: str) -> list[str]:
    """A FIX result's optional ``tests``: one-line strings, bounded, never published."""
    tests = _opt_str_list(p, "tests", ph)
    if len(tests) > MAX_TESTS_REPORTED:
        raise ControlResultValidationError(
            f"{ph}: field 'tests' lists {len(tests)} entries; the controller accepts at "
            f"most {MAX_TESTS_REPORTED}. Summarise them and re-emit the CONTROL_RESULT."
        )
    for test in tests:
        _one_line(_bounded(test, ph, "result", "tests", MAX_TEST_CHARS), ph, "result", "tests")
    return tests


# The key that makes a blocked FIX result a partial one (#433). A blocked
# result without it is a plain block: the controller reads nothing else of
# it and pushes nothing, as before.
PARTIAL_FIX_KEY = "unresolved"


def is_partial_fix(phase: Phase, payload: dict) -> bool:
    """Whether ``payload`` is a blocked FIX result that offers a partial fix (#433).

    The agent opts in with :data:`PARTIAL_FIX_KEY`; nothing else of a blocked
    result is read for it, so a result that names no unresolved finding is
    never taken for one.
    """
    return phase == Phase.FIX and payload.get("status") == "blocked" and PARTIAL_FIX_KEY in payload


# The key of an ``unresolved`` entry that says whether what the finding needs
# must be on GitHub before the fixer's commits are (PR #475 R2-F2). Required,
# a JSON boolean: the controller decides publication from it alone, never
# from the entry's reason text, and an entry that leaves it out is corrected.
BLOCKS_PUBLICATION_KEY = "blocks_publication"


@dataclass(frozen=True)
class UnresolvedFinding:
    """An open finding a blocked FIX left unresolved, and the fixer's reason (#433).

    ``blocks_publication`` is the fixer's typed answer to whether the commits
    may be published while this finding stays open (PR #475 R2-F2): ``True``
    when what it needs must reach GitHub first, typically a PR description,
    an acceptance comment or operator comments that this run does not offer
    (disabled, unoffered or declined), so that no resolution can represent it
    and order it before the push. One such entry makes the whole result a
    partial fix the controller does not publish.
    """

    finding_id: str
    reason: str
    blocks_publication: bool

    def to_dict(self) -> dict:
        return {
            "finding_id": self.finding_id,
            "reason": self.reason,
            BLOCKS_PUBLICATION_KEY: self.blocks_publication,
        }


@dataclass
class PartialFixResult(FixResult):
    """A blocked FIX result that carries what it resolved, its commits among it (#433).

    The fixer could resolve some open findings and not the others: a human
    must act on those in a way no resolution kind expresses (a secret, a
    setting, a decision). It reports what it resolved exactly as a successful
    FIX does, every resolution kind included, with the same cross-checks
    (``previous_head_sha``, ``head_sha``) and the same rules for each kind,
    and lists every other open finding in ``unresolved`` with its reason. At
    least one resolution is ``fixed``: a partial fix exists to publish the
    commits it made, so its plan always ends with their push. The controller
    plans every resolution as it plans a successful FIX's, so a write that
    waits for the operator (an acceptance action, operator actions, a PR
    description update) is ordered before the push and holds it (PR #475
    R1-F2). Each claim is the agent's; the controller verifies the candidate
    and the commits before it plans their push, and records no finding as
    resolved.

    A finding whose need is a publication prerequisite no resolution can
    represent (a PR description update this run does not offer, say) is an
    ``unresolved`` entry with ``blocks_publication`` true (PR #475 R2-F2):
    then the result is :attr:`held`, and the controller publishes nothing of
    it, checks none of its claims and leaves the commits in the worktree.
    """

    unresolved: list[UnresolvedFinding] = field(default_factory=list)

    @property
    def held(self) -> tuple[str, ...]:
        """The unresolved findings that must be met before any publication (PR #475 R2-F2)."""
        return tuple(u.finding_id for u in self.unresolved if u.blocks_publication)

    @classmethod
    def from_payload(cls, p: dict) -> PartialFixResult:
        ph = "FIX"
        what = "a blocked FIX result with 'unresolved' (a partial fix)"
        if isinstance(p.get("resolutions"), list) and not p["resolutions"]:
            raise ControlResultValidationError(
                f"{ph}: {what} resolves no finding; list at least one 'fixed' resolution, "
                "or drop 'unresolved' (and the other result fields) for a plain block"
            )
        base = FixResult.from_payload(p)
        if not any(r.resolution == "fixed" for r in base.resolutions):
            raise ControlResultValidationError(
                f"{ph}: {what} publishes the commits you made, and none of its resolutions is "
                "'fixed'; list the findings your commits fix as 'fixed', or drop "
                "'unresolved' (and the other result fields) for a plain block"
            )
        unresolved_raw = p.get(PARTIAL_FIX_KEY)
        if not isinstance(unresolved_raw, list) or not unresolved_raw:
            raise ControlResultValidationError(
                f"{ph}: field {PARTIAL_FIX_KEY!r} must be a non-empty list of "
                f"{{finding_id, reason, {BLOCKS_PUBLICATION_KEY}}} objects; report status "
                "'success' when no finding is left"
            )
        raw = base.resolutions
        if len(raw) + len(unresolved_raw) > MAX_RESOLUTIONS_PER_FIX:
            raise ControlResultValidationError(
                f"{ph}: {len(raw)} resolutions and {len(unresolved_raw)} unresolved findings "
                f"reported; the controller accepts at most {MAX_RESOLUTIONS_PER_FIX} together, "
                "one per open finding. Re-emit the CONTROL_RESULT."
            )
        unresolved = [_unresolved(item, i) for i, item in enumerate(unresolved_raw)]
        ids = [r.finding_id for r in raw] + [u.finding_id for u in unresolved]
        if len(set(ids)) != len(ids):
            raise ControlResultValidationError(
                f"{ph}: {what} names a finding twice across 'resolutions' and "
                f"{PARTIAL_FIX_KEY!r}: {ids}; each open finding is resolved or unresolved, once"
            )
        return cls(
            previous_head_sha=base.previous_head_sha,
            head_sha=base.head_sha,
            resolutions=base.resolutions,
            tests=base.tests,
            unresolved=unresolved,
        )


_UNRESOLVED_KEYS = ("finding_id", "reason", BLOCKS_PUBLICATION_KEY)


def _unresolved(raw: object, index: int) -> UnresolvedFinding:
    """One ``unresolved`` entry of a partial FIX result: a finding id, a reason, and
    whether it blocks publication (PR #475 R2-F2), exactly."""
    ph = "FIX"
    where = f"{PARTIAL_FIX_KEY}[{index}]"
    if not isinstance(raw, dict):
        raise ControlResultValidationError(
            f"{ph}: {where} must be an object with finding_id, reason and {BLOCKS_PUBLICATION_KEY}"
        )
    extra = sorted(str(k)[:MAX_FINDING_ID_CHARS] for k in raw if k not in _UNRESOLVED_KEYS)
    if extra:
        raise ControlResultValidationError(
            f"{ph}: {where} carries {', '.join(repr(k) for k in extra)}; an unresolved "
            f"finding is exactly {{finding_id, reason, {BLOCKS_PUBLICATION_KEY}}}"
        )
    fid = _finding_id(raw, "finding_id", ph)
    subject = f"unresolved finding {fid}"
    reason = _multi_line(
        _bounded(_req_str(raw, "reason", ph), ph, subject, "reason", MAX_FIX_RATIONALE_CHARS),
        ph,
        subject,
        "reason",
    )
    blocks = raw.get(BLOCKS_PUBLICATION_KEY)
    if not isinstance(blocks, bool):
        # A JSON boolean, never inferred: an absent, null or string value is
        # not an answer, and the reason text is never read for one.
        raise ControlResultValidationError(
            f"{ph}: {where} ({fid}) field {BLOCKS_PUBLICATION_KEY!r} must be true or false: "
            "true when something this finding needs must be on GitHub before your commits "
            "are (the controller then publishes nothing of this result), false when your "
            "commits can be pushed and reviewed while it stays open. Re-emit the CONTROL_RESULT."
        )
    return UnresolvedFinding(finding_id=fid, reason=reason, blocks_publication=blocks)


@dataclass
class ReplanReexecuteResult:
    """What a replan agent reports; the controller publishes it (#164).

    ``issue_url``, ``previous_pr_url``, ``previous_branch``,
    ``previous_head_sha`` and ``execution_attempt`` are cross-checks against
    the transaction's checkpoint, and ``head_sha`` against the worktree's
    ``HEAD``, which the controller reads itself; none of them is a target.
    The counts and ``verification.tests_passed`` become the transaction
    marker the controller renders. ``pr_title`` and ``pr_body`` are the
    agent's text for the replacement PR the controller creates, under the
    same bounds and content policy as ANALYZE_EXECUTE's: the controller
    appends ``Closes #n``, the implementation marker and the transaction
    marker itself. The result names no replacement PR, branch or push target.
    """

    issue_url: str
    previous_pr_url: str
    previous_branch: str
    previous_head_sha: str
    head_sha: str
    execution_attempt: int
    historical_findings_considered: int
    unique_failure_constraints: int
    fresh_review_round: int
    tests_run: list[str]
    tests_passed: bool
    pr_title: str
    pr_body: str

    @classmethod
    def from_payload(cls, p: dict) -> ReplanReexecuteResult:
        ph = "REPLAN_REEXECUTE"
        previous_pr = _req_url(p, "previous_pr_url", ph, "pr")
        previous_branch = _req_str(p, "previous_branch", ph)
        ints: dict[str, int] = {}
        for key in (
            "execution_attempt",
            "historical_findings_considered",
            "unique_failure_constraints",
            "fresh_review_round",
        ):
            value = _req(p, key, ph)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ControlResultValidationError(f"{ph}: field {key!r} must be an integer >= 0")
            ints[key] = value
        if ints["execution_attempt"] < 1:
            raise ControlResultValidationError("REPLAN_REEXECUTE: execution_attempt must be >= 1")
        if ints["fresh_review_round"] != 1:
            raise ControlResultValidationError("REPLAN_REEXECUTE: fresh_review_round must equal 1")
        if ints["unique_failure_constraints"] > ints["historical_findings_considered"]:
            raise ControlResultValidationError(
                "REPLAN_REEXECUTE: unique_failure_constraints cannot exceed "
                "historical_findings_considered"
            )
        if _req_str(p, "previous_pr_disposition", ph) != "superseded":
            raise ControlResultValidationError(
                "REPLAN_REEXECUTE: previous_pr_disposition must be 'superseded'"
            )
        verification = _req(p, "verification", ph)
        if not isinstance(verification, dict):
            raise ControlResultValidationError("REPLAN_REEXECUTE: verification must be an object")
        tests_run = verification.get("tests_run")
        tests_passed = verification.get("tests_passed")
        if not isinstance(tests_run, list) or not all(isinstance(test, str) for test in tests_run):
            raise ControlResultValidationError(
                "REPLAN_REEXECUTE: verification.tests_run must be a list"
            )
        if not isinstance(tests_passed, bool):
            raise ControlResultValidationError(
                "REPLAN_REEXECUTE: verification.tests_passed must be a boolean"
            )
        return cls(
            issue_url=_req_url(p, "issue_url", ph, "issue"),
            previous_pr_url=previous_pr,
            previous_branch=previous_branch,
            previous_head_sha=_req_sha(p, "previous_head_sha", ph),
            head_sha=_req_sha(p, "head_sha", ph),
            execution_attempt=ints["execution_attempt"],
            historical_findings_considered=ints["historical_findings_considered"],
            unique_failure_constraints=ints["unique_failure_constraints"],
            fresh_review_round=1,
            tests_run=tests_run,
            tests_passed=tests_passed,
            pr_title=validate_pr_title(_req_str(p, "pr_title", ph), phase=ph),
            pr_body=validate_pr_body(_req_str(p, "pr_body", ph), phase=ph),
        )


# Phases that never produce a CONTROL_RESULT: INITIALIZING and
# READY_FOR_MERGE are deterministic, and MERGE is executed by the controller
# itself (gh pr merge), never by an agent.
NON_AGENT_PHASES = frozenset(
    {
        Phase.INITIALIZING,
        Phase.READY_FOR_MERGE,
        Phase.MERGE,
        Phase.DONE,
        Phase.BLOCKED,
        Phase.FAILED,
    }
)


# The keys every re-request accepts besides the fields it asks for (D4.7).
_RE_REQUEST_ENVELOPE = ("phase", "status", "message")
_RE_REQUEST_FIELDS: dict[UpdateEpicRequest, tuple[str, ...]] = {
    UpdateEpicRequest.SELECTION: ("next_issue_url",),
    UpdateEpicRequest.SELECTION_WITH_ROADMAP: ("next_issue_url", "roadmap_section"),
    UpdateEpicRequest.ROADMAP: ("roadmap_section",),
}
# The UPDATE_EPIC field names a refusal may quote: they are the controller's
# own. Any other key is agent text and is only counted.
_UPDATE_EPIC_FIELDS = ("progress", "roadmap_section", "next_issue_url")


def validate_progress_text(text: str) -> str:
    """``text`` as an UPDATE_EPIC ``progress`` field, or a rejection.

    Non-blank, at most :data:`MAX_PROGRESS_CHARS`, multi-line text with no
    other control character, publishable (:func:`published_text_problem`),
    and with no URL (:data:`_PROGRESS_URL_RE`): the controller posts it as
    the EPIC progress comment. The checks
    :meth:`UpdateEpicResult.from_payload` applies, with the same messages,
    so a persisted value can be re-validated under the parser's rules.
    """
    if not isinstance(text, str):
        raise ControlResultValidationError("UPDATE_EPIC: field 'progress' must be a string")
    if not text.strip():
        raise ControlResultValidationError(
            "CONTROL_RESULT for UPDATE_EPIC missing required field 'progress'"
        )
    text = _bounded(text, "UPDATE_EPIC", "result", "progress", MAX_PROGRESS_CHARS)
    text = _multi_line(text, "UPDATE_EPIC", "result", "progress")
    text = _published_field(text, "progress", "UPDATE_EPIC")
    m = _PROGRESS_URL_RE.search(text)
    if m is not None:
        raise ControlResultValidationError(
            f"UPDATE_EPIC: field 'progress' contains a URL at index {m.start()} ('://' or "
            "'www.'), even inside code; the progress comment carries no URL, and the "
            "controller's marker names the issue and PR. Refer to them as '#n' instead, and "
            "re-emit the CONTROL_RESULT."
        )
    return text


def validate_roadmap_section(text: str) -> str:
    """``text`` as a present UPDATE_EPIC ``roadmap_section``, or a rejection.

    Non-blank, at most :data:`MAX_ROADMAP_SECTION_CHARS`, multi-line text,
    no ``<!-- ai-`` marker (the controller writes the roadmap markers around
    the section itself), and publishable (:func:`published_text_problem`).
    The checks :meth:`UpdateEpicResult.from_payload` applies, with the same
    messages.
    """
    if not isinstance(text, str):
        raise ControlResultValidationError(
            "UPDATE_EPIC: optional field 'roadmap_section' must be a string when present, "
            f"got {type(text).__name__}"
        )
    if not text.strip():
        raise ControlResultValidationError(
            "CONTROL_RESULT for UPDATE_EPIC missing required field 'roadmap_section'"
        )
    text = _bounded(text, "UPDATE_EPIC", "result", "roadmap_section", MAX_ROADMAP_SECTION_CHARS)
    text = _multi_line(text, "UPDATE_EPIC", "result", "roadmap_section")
    if CONTROLLER_MARKER_OPEN_RE.search(text):
        raise ControlResultValidationError(
            "UPDATE_EPIC: field 'roadmap_section' must not contain a controller "
            f"marker ({_CONTROLLER_MARKER_PREFIX}...): the controller writes "
            f"{ROADMAP_START_MARKER!r} and {ROADMAP_END_MARKER!r} around the section "
            "itself. Return only the section's content and re-emit the CONTROL_RESULT."
        )
    return _published_field(text, "roadmap_section", "UPDATE_EPIC")


def validate_next_issue_url(url: str) -> str:
    """``url`` as a present UPDATE_EPIC ``next_issue_url``, or a rejection.

    Shape and length at parse time (the ``next_issue_url`` half of #15).
    Which issue the URL names is the engine's to verify (repository, EPIC,
    finished issue, exists, OPEN); whether the string is an issue URL at all
    is a malformed result, corrected like any other rather than spent as a
    selection, and an oversized value is never quoted into
    ``next_issue_rejections``, the re-selection prompt or the run log.
    """
    if not isinstance(url, str):
        raise ControlResultValidationError("'next_issue_url' must be a string or null")
    return _checked_url(url, "next_issue_url", "UPDATE_EPIC", "issue")


def _refuse_outside_re_request(p: dict, request: UpdateEpicRequest) -> None:
    """Refuse a re-request result carrying a key outside its schema (D4.7)."""
    asked = _RE_REQUEST_FIELDS[request]
    allowed = (*_RE_REQUEST_ENVELOPE, *asked)
    extra = [key for key in p if key not in allowed]
    if not extra:
        return
    named = [key for key in _UPDATE_EPIC_FIELDS if key in extra]
    others = len(extra) - len(named)
    carried = [repr(key) for key in named]
    if others:
        carried.append(f"{others} other key{'s' if others > 1 else ''}")
    accepted = ", ".join(repr(key) for key in allowed)
    asked_for = " and ".join(repr(key) for key in asked)
    raise ControlResultValidationError(
        f"UPDATE_EPIC: this re-request accepts only {accepted}, and the result also "
        f"carries {', '.join(carried)}. The published progress comment is already done and "
        f"this re-request asks only for {asked_for}. Remove the other keys and re-emit the "
        "CONTROL_RESULT."
    )


def _next_issue_url(p: dict) -> str | None:
    """The ``next_issue_url`` key, required; ``null`` or ``""`` is ``None``."""
    if "next_issue_url" not in p:
        raise ControlResultValidationError(
            "CONTROL_RESULT for UPDATE_EPIC missing required field "
            "'next_issue_url' (use null when the epic is complete)"
        )
    nxt = p["next_issue_url"]
    if nxt is None or nxt == "":
        return None
    return validate_next_issue_url(nxt)


@dataclass
class UpdateEpicResult:
    next_issue_url: str | None
    # The new content of the EPIC's managed roadmap section, or ``None`` when
    # the agent returned none (absent, ``null`` or blank). Whether one is
    # required is the engine's decision (``workflow.epic_update_every``);
    # the parser only bounds and shapes it. It is the *content between* the
    # markers: the markers themselves are written by the controller.
    roadmap_section: str | None = None
    # The EPIC progress comment's text: required in a ``FULL`` result,
    # ``None`` in a re-request, which never carries progress (D4.7).
    progress: str | None = None

    @classmethod
    def from_payload(
        cls, p: dict, request: UpdateEpicRequest = UpdateEpicRequest.FULL
    ) -> UpdateEpicResult:
        """Validate ``p`` against the schema of ``request``.

        ``FULL`` ignores unknown keys, as every phase schema does; a
        re-request refuses any key outside its own schema, a ``null`` one
        included.
        """
        request = UpdateEpicRequest(request)
        if request != UpdateEpicRequest.FULL:
            _refuse_outside_re_request(p, request)
        section: str | None = _opt_str(p, "roadmap_section", "UPDATE_EPIC") or None
        if section is not None:
            section = validate_roadmap_section(section)
        elif request == UpdateEpicRequest.ROADMAP:
            raise ControlResultValidationError(
                "CONTROL_RESULT for UPDATE_EPIC missing required field 'roadmap_section' "
                "(this re-request asks only for the roadmap section)"
            )
        nxt = None if request == UpdateEpicRequest.ROADMAP else _next_issue_url(p)
        progress = None
        if request == UpdateEpicRequest.FULL:
            progress = validate_progress_text(_req_str(p, "progress", "UPDATE_EPIC"))
        return cls(next_issue_url=nxt, roadmap_section=section, progress=progress)


def _opt_str_list(payload: dict, key: str, phase: str) -> list[str]:
    raw = payload.get(key, [])
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise ControlResultValidationError(f"{phase}: field {key!r} must be a list of strings")
    return [x.strip() for x in raw if x.strip()]


def validate_for_phase(
    phase: Phase,
    payload: dict,
    *,
    update_epic_request: UpdateEpicRequest = UpdateEpicRequest.FULL,
) -> None:
    """Enforce the per-phase required-fields schema (raises on violation).

    ``update_epic_request`` selects the UPDATE_EPIC schema; other phases
    ignore it.
    """
    if phase == Phase.ANALYZE_EXECUTE:
        AnalyzeExecuteResult.from_payload(payload)
    elif phase == Phase.REVIEW:
        ReviewResult.from_payload(payload)
    elif phase == Phase.FIX:
        FixResult.from_payload(payload)
    elif phase == Phase.REPLAN_REEXECUTE:
        ReplanReexecuteResult.from_payload(payload)
    elif phase == Phase.UPDATE_EPIC:
        UpdateEpicResult.from_payload(payload, update_epic_request)
    elif phase in NON_AGENT_PHASES:
        raise ControlResultValidationError(
            f"phase {phase.value} is executed by the controller and never accepts an "
            "agent CONTROL_RESULT"
        )
