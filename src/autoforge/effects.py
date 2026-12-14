"""Controller-owned external effects: records, completion contexts, decisions.

ADR 0004 moves every externally visible write of a phase from the agent to
the controller. This module is the pure part of that layer (D12.1): the
persisted shapes, their validation on load, and the reconciliation
decisions as functions of (record, what was read back). It does no I/O,
knows no provider and speaks no ``gh``; the reads and writes live in
:mod:`autoforge.effect_ops`, :mod:`autoforge.github` and
:mod:`autoforge.git_transport`.

The vocabulary
--------------
An **effect** is one controller write to one exact remote object (D2.1). Its
**record** (:class:`EffectRecord`) holds the kind, a deterministic identity,
the exact target, the precondition, the payload (the exact bytes to send,
redaction-invariant), the completion criterion, the attempt count, the
stage, the observed result, the owner binding and the record's position in
the phase's ordered plan (D2.2). The stages are closed (D2.3)::

    intended  -> attempted -> observed
         \\            \\----> conflict
          \\-----------------> observed | conflict

Only ``observed`` lets the consuming phase advance. A record lives for one
phase entry: the save that commits the phase drops the records, the entry
observation and the completion context together (D2.4). The one exception is
K13, the audit comment of an automatic-recovery decision (#434): it belongs
to no phase plan, is never in ``effect_records`` (:func:`load_records`
refuses it there), and lives in the recovery journal
(:mod:`autoforge.auto_recovery`) until it is observed or in conflict.

The **entry observation** (:class:`EntryObservation`, D4.4) is what the
controller read before the phase's first launch, in a kind-neutral shape:
remote refs, the base revision, the marker-bearing objects of the
phase's identities, and the open PR headed at a ref, when the phase may
adopt one. It is the launch fence: a difference after the agent
returned is something published during the run (ADR 0004 §2.9).

The **completion context** (D4.6) is the validated result data the phase
consumes once its effects are observed, stored in the form its state field
takes. There is one closed schema per publishing phase; recovery completes
from it and never from a rendered payload or the run log.

Every value here is validated on load, and a value that fails is corruption
(:class:`~autoforge.errors.StateError`): never defaulted, clipped or
repaired from GitHub.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any, NoReturn

from .claims import (
    ACCEPTANCE,
    FOLLOW_UP,
    IMPLEMENTATION,
    MAX_RUN_ID_CHARS,
    OPERATOR_COMMENT,
    PROGRESS,
    RECOVERY_AUDIT,
    REVIEW,
    REVIEW_FINDING,
    REVIEW_INLINE,
    MarkerKind,
    render_acceptance_marker,
    render_follow_up_marker,
    render_implementation_marker,
    render_operator_comment_marker,
    render_progress_marker,
    render_review_marker,
    scan,
)
from .errors import ConfigurationError, ControlResultValidationError, StateError
from .inline_review import expected_comments
from .inline_review import review_body as inline_review_body
from .read_context import MAX_LISTED_ISSUES
from .redaction import MAX_GROWTH_FACTOR, redact
from .replan_txn import MARKER_RE as REPLAN_MARKER_RE
from .replan_txn import TRANSACTION_ID_RE, scan_replan_markers
from .result_parser import (
    AGENT_MARKER_OPEN_RE,
    CONTROLLER_SECTION_HEADING,
    FINDING_ID_RE,
    FIX_RESOLUTIONS,
    MAX_ACCEPTANCE_ACTIONS_PER_FIX,
    MAX_ANCHOR_PATH_CHARS,
    MAX_FINDING_CRITERION_CHARS,
    MAX_FINDING_ID_CHARS,
    MAX_FINDINGS_PER_REVIEW,
    MAX_FIX_RATIONALE_CHARS,
    MAX_OPERATOR_ACTIONS_PER_FIX,
    MAX_RESOLUTIONS_PER_FIX,
    MAX_ROADMAP_SECTION_CHARS,
    MAX_ROOT_CAUSE_LINKS,
    MAX_URL_CHARS,
    REVIEW_PROSE_SECTIONS,
    Finding,
    ReviewResult,
    check_published_finding,
    closes_other_issue,
    controller_section_problem,
    journaled_pr_body,
    journaled_pr_body_update,
    markdown_code_span,
    markdown_hides_what_follows,
    operator_markup_problem,
    published_markdown_problem,
    published_payload_problem,
    published_text_problem,
    validate_acceptance_body,
    validate_follow_up_body,
    validate_follow_up_title,
    validate_operator_comment_body,
    validate_pr_title,
    validate_pr_title_update,
    validate_progress_text,
    validate_review_section,
    validate_roadmap_section,
)
from .runlog import RUN_ID_RE
from .transitions import Phase
from .validation import (
    GitHubRef,
    parse_comment_url,
    parse_issue_url,
    parse_pr_url,
    parse_review_url,
)

# -- bounds ------------------------------------------------------------------------

# D4.3: at most two issues per effect, the ``MAX_CLOSE_ATTEMPTS`` precedent.
# A rebase (D5.5) consumes an attempt too.
MAX_EFFECT_ATTEMPTS = 2

# GitHub's limit for an issue, PR or comment body, and for a title, re-checked
# against the live API by #160 (D2.4). ``github.py`` refuses a write over
# either before sending it; the record refuses to hold one.
MAX_BODY_CHARS = 65536
MAX_TITLE_CHARS = 256

# D2.4: the largest plan is FIX: one push, one follow-up effect per deferred
# finding, and (#243) up to ``MAX_OPERATOR_ACTIONS_PER_FIX`` operator comments
# for one more finding, so 49 K5/K6, 4 K10 and one K1 (54). A K9 plan (one
# acceptance comment for one finding) is smaller. K12 (#423) consumes a finding
# of its own, so a plan holding it is within the same bound.
MAX_EFFECTS_PER_PLAN = (MAX_FINDINGS_PER_REVIEW - 1) + MAX_OPERATOR_ACTIONS_PER_FIX + 1
# The records a journal may hold: a REVIEW or FIX plan, and the operator's
# takeover (K11, #414) appended to it as its last record (PR #460 R1-F1),
# the one record that may sit past the plan's bound.
MAX_EFFECT_RECORDS = MAX_EFFECTS_PER_PLAN + 1

# D2.4's total bound, over every payload string of the plan and the
# completion context counted at its stored bound. ``json.dumps`` writes the
# state with ``ensure_ascii``, at most 12 bytes per character (a surrogate
# pair of ``\\uXXXX`` escapes), so the effect part of the state file stays
# under 12 MiB in the worst case, far below ``MAX_STATE_FILE_BYTES`` (64 MiB).
MAX_EFFECT_STATE_CHARS = 1 << 20

# The fixed separator of a body append (D5.5): base, separator, block.
APPEND_SEPARATOR = "\n\n"

# A conflict reason names objects and a rule; it is controller prose, redacted
# and clipped at the writer and bounded on load.
MAX_CONFLICT_REASON_CHARS = 4096

# What planning a round's inline review left out, and why (#651): one note per
# finding without an inline comment, or one for a diff that could not be read,
# and one for a thread listing that could not. Controller prose that may quote
# a path or a GitHub error; redacted and clipped at the writer, bounded on load.
MAX_INLINE_NOTES = MAX_FINDINGS_PER_REVIEW + 1
MAX_INLINE_NOTE_CHARS = 2048

# The entry observation: a phase reads at most a few refs, and one object per
# identity (an open finding's follow-up, an earlier round's deferral, a PR).
MAX_OBSERVED_REFS = 4
MAX_OBSERVED_OBJECTS = 4 * MAX_FINDINGS_PER_REVIEW
MAX_OBSERVED_KEY_CHARS = 2048

_SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}\Z")
_REPOSITORY_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_MAX_REPOSITORY_CHARS = 200
_MAX_REF_CHARS = 255
# What ``git check-ref-format`` refuses in a component, plus whitespace: the
# record holds a ref the controller derived, so anything outside this is
# corruption, not an exotic but valid branch name.
_REF_FORBIDDEN_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|/\.|\.lock(?:/|\Z)")
_TEXT_CONTROL_RE = re.compile(r"[\x00\x7f]")
_RATIONALE_CONTROL_RE = re.compile(r"(?![\n\t])[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def sha256_text(text: str) -> str:
    """The SHA-256 hex digest of ``text`` as UTF-8 (a body base, an outside-markers body)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compose_append(base: str, block: str) -> str:
    """The payload of a body append: the base, the fixed separator, the block (D5.5)."""
    return f"{base}{APPEND_SEPARATOR}{block}"


def progress_comment_body(progress: str, marker: str) -> str:
    """K8's payload: the validated progress text, a blank line, the marker (§2.5)."""
    return f"{progress}{APPEND_SEPARATOR}{marker}"


def recovery_audit_comment_body(text: str, marker: str) -> str:
    """K13's payload (#434): the controller's audit text, a blank line, the marker."""
    return f"{text}{APPEND_SEPARATOR}{marker}"


# The prose sections of a review comment, in rendered order, under their
# fixed headings (#162).
REVIEW_SECTION_HEADINGS: tuple[tuple[str, str], ...] = (
    ("spec", "Spec"),
    ("standards", "Standards"),
    ("assessment", "Assessment"),
    ("observations", "Observations"),
    ("verification", "Verification"),
    ("summary", "Summary"),
)


def _review_comment_parts(
    result: ReviewResult, head: str, base: str, merge_base: str
) -> tuple[str, str]:
    """The round's review comment up to its marker, and the marker (#162)."""
    lines = [
        f"# AI Code Review — Round {result.round}",
        "",
        f"Reviewed HEAD: {markdown_code_span(head)} against base {markdown_code_span(base)} "
        f"(merge base {markdown_code_span(merge_base)})",
        "",
        "## Findings",
    ]
    for finding in result.findings:
        heading = f"### {finding.id} [{finding.classification}]"
        if finding.location:
            heading += f" {markdown_code_span(finding.location)}"
        if finding.title:
            heading += f" — {finding.title}"
        # Every field is a block of its own, at column 0 between blank lines,
        # so GitHub reads it in the context it was judged in alone: a title's
        # unpaired backtick ends with its heading line, and a resolution's
        # fence opens where the resolution starts.
        lines.extend(["", heading])
        # #452: the reviewer's claims, shown when made and never otherwise,
        # so a finding without them renders as it did before they existed.
        if finding.criterion:
            lines.extend(["", f"Criterion: {finding.criterion}"])
        if finding.same_root_cause_as:
            lines.extend(["", "Same root cause as: " + ", ".join(finding.same_root_cause_as)])
        lines.extend(["", "Required resolution:", "", finding.required_resolution])
    if not result.findings:
        lines.extend(["", "None."])
    for key, heading in REVIEW_SECTION_HEADINGS:
        lines.extend(["", f"## {heading}", "", result.sections[key]])
    verdict = "YES" if result.needs_fix_round else "NO"
    lines.extend(["", f"Needs another fix round: {verdict}"])
    marker = render_review_marker(
        result.round,
        head,
        base,
        merge_base,
        result.needs_fix_round,
        [finding.id for finding in result.findings],
    )
    return "\n".join(lines), marker


def review_comment_body(result: ReviewResult, head: str, base: str, merge_base: str) -> str:
    """K4's payload (#162): the round's review comment, rendered from the validated result.

    The heading, the binding line (``head``, ``base`` and ``merge_base`` are
    the controller's binding of the round, never the reviewer's), the
    findings' layout, the needs-fix line and the marker are the controller's
    rendering; each finding's title, location and required resolution, and
    the reviewer's prose sections under their fixed headings, are blocks of
    their own. The marker's ``needs_fix_round`` and ``finding_ids`` and the
    needs-fix line come from the same result, so they cannot disagree with
    it or with each other.
    """
    text, marker = _review_comment_parts(result, head, base, merge_base)
    return f"{text}{APPEND_SEPARATOR}{marker}"


def review_comment_problem(
    result: ReviewResult, head: str, base: str, merge_base: str
) -> str | None:
    """Why the comment :func:`review_comment_body` renders may not be published, or ``None``.

    Each field passed the published-content policy alone
    (``check_published_finding``, ``validate_review_section``); the comment
    is judged as a whole too, because fields join (#162). The credential rule
    applies to the whole body (D8.3), and the mention rule to everything
    before the controller's marker (D8.2): one field's unclosed fence or raw
    HTML can make a later field's code text. Judged before the result is
    accepted and again when a saved plan is loaded, so recovery never posts
    a comment the result path would have refused.
    """
    text, marker = _review_comment_parts(result, head, base, merge_base)
    return published_payload_problem(
        "review comment", f"{text}{APPEND_SEPARATOR}{marker}"
    ) or published_markdown_problem("review comment", text)


def implementation_closing_block(issue_url: str, owner_run_id: str) -> str:
    """What K2's body ends with and K3 appends: ``Closes #n``, a blank line, the marker (#161).

    The marker names ``owner_run_id``, the run that publishes it (#414).
    """
    number = parse_issue_url(issue_url).number
    marker = render_implementation_marker(issue_url, owner_run_id)
    return f"Closes #{number}{APPEND_SEPARATOR}{marker}"


def take_over_body(body: str, issue_url: str, run_id: str) -> tuple[str, str | None] | None:
    """K11 (#414): ``body`` with the marker naming ``run_id``, and the owner it replaced.

    ``None`` unless ``body`` carries exactly one implementation marker, a
    readable one for ``issue_url``: a takeover replaces the owner of the
    issue's PR and nothing else, so a body with no marker, a malformed or a
    second one, or another issue's, is not taken over. The returned owner is
    the run the marker named before (``None``: none). Everything but the
    marker is kept byte for byte.
    """
    found = scan(IMPLEMENTATION, body)
    matches = list(IMPLEMENTATION.pattern.finditer(body))
    issue = parse_issue_url(issue_url)
    if found.defects or len(found.claims) != 1 or len(matches) != 1:
        return None
    if found.claims[0].key != issue.identity:
        return None
    match = matches[0]
    marker = render_implementation_marker(issue.canonical, run_id)
    return body[: match.start()] + marker + body[match.end() :], found.claims[0].owner_run_id


def replacement_pr_body(
    text: str, issue_url: str, transaction_marker: str, owner_run_id: str
) -> str:
    """K7's body: the agent's text, ``Closes #n`` and the marker, then the transaction marker.

    The controller renders everything after the agent's text (#164): the
    closing block of the issue (:func:`implementation_closing_block`), owned
    by ``owner_run_id`` (#414), and the transaction's marker with the
    validated counts.
    """
    return compose_append(
        compose_append(text, implementation_closing_block(issue_url, owner_run_id)),
        transaction_marker,
    )


def protected_pr_body_block(body: str, issue_url: str, run_id: str) -> tuple[str, str]:
    """K12 (#423): ``(block, "")``, what a replacement of ``body`` must keep, or ``("", why)``.

    The block is the controller's: ``Closes #n``, the implementation marker
    byte for byte, then every other controller marker the body holds, each
    byte for byte and in its order (a replacement PR's transaction marker).
    It is derived from the body the PR holds and from nothing an agent wrote,
    so an agent can neither remove, repeat nor alter it.

    ``why`` is set, and nothing may replace the body, unless the body carries
    exactly one readable implementation marker, for this issue and naming this
    run, and the ``Closes #n`` line of that issue. A closing reference to any
    other issue refuses too: the controller will not drop it unasked, and the
    agent's text may not restate it. So does a controller marker that never
    closes, which cannot be kept byte for byte.
    """
    issue = parse_issue_url(issue_url)
    found = scan(IMPLEMENTATION, body)
    matches = list(IMPLEMENTATION.pattern.finditer(body))
    if found.defects or len(found.claims) != 1 or len(matches) != 1:
        return "", "it does not carry exactly one readable implementation marker"
    claim = found.claims[0]
    if claim.key != issue.identity:
        return "", f"its implementation marker is for {claim.issue.canonical}, not this issue"
    if claim.owner_run_id != run_id:
        return "", "its implementation marker does not name this run"
    closing = f"Closes #{issue.number}"
    if not re.search(rf"(?m)^{re.escape(closing)}[ \t\r]*$", body):
        return "", f"it does not carry the line {closing!r}"
    if closes_other_issue(body, repository=issue.repository, issue_number=issue.number):
        return "", "it holds a closing reference to another issue, which no replacement may drop"
    marker = matches[0]
    kept: list[str] = []
    position = 0
    while (opening := AGENT_MARKER_OPEN_RE.search(body, position)) is not None:
        end = body.find("-->", opening.end())
        if end < 0:
            return "", "it holds a controller marker that never closes"
        position = end + len("-->")
        if opening.start() != marker.start():
            kept.append(body[opening.start() : position])
    return APPEND_SEPARATOR.join((closing, marker.group(0), *kept)), ""


def pr_body_update_body(text: str, block: str) -> str:
    """K12's body: the block :func:`protected_pr_body_block` derived, then the agent's text.

    The block comes first because Markdown is read forward (PR #467 R1-F3): an
    unclosed fence, HTML comment or ``<pre>`` runs on to whatever follows it, and
    an unclosed ``<details>`` folds it away, so a closing line and marker below
    the text would be at the mercy of the text. Above it, each is a block already
    closed when the text begins, and nothing the text holds can reach back. That
    takes no judgement of the agent's Markdown, and leaves it nothing to get past.
    """
    return f"{block}{APPEND_SEPARATOR}{text}"


# -- the controller's verification section in a PR description (#624) --------------
#
# The section is rendered from the controller's validation records
# (:mod:`autoforge.change_brief`); this is its envelope: where it sits in a
# body, how a record's body is split again on load, and when a body the
# controller appends to could hide it.

VERIFICATION_HEADING = f"## {CONTROLLER_SECTION_HEADING}"
# The section's last paragraph, fixed text: it says what the rest of the
# description is, and it is where a body is split from the text beside it.
VERIFICATION_END = (
    "Only this section is the controller's. The rest of this description is its author's "
    "text: a claim, which the controller did not verify. This section is not signed, and "
    "whoever can edit the description can change it; the controller's run log holds the "
    "records."
)
# Small enough that a section, an agent's text at the parser's bound, the
# closing block and a transaction marker fit GitHub's limit together.
MAX_VERIFICATION_CHARS = 3000


def verified_text(section: str, text: str) -> str:
    """The controller's section, a blank line, then the text it stands before.

    The section comes first for the reason :func:`pr_body_update_body` puts
    the controller's block first: Markdown is read forward, so nothing the
    text holds (an unclosed fence, raw HTML) can reach back and hide it.
    """
    return f"{section}{APPEND_SEPARATOR}{text}"


def split_verified_text(text: str) -> tuple[str, str] | None:
    """``(section, rest)`` of a text that may open with the controller's section.

    ``("", text)`` when it does not open with the section's heading. A text
    that opens with the heading and never reaches the section's fixed last
    paragraph, or whose section is over :data:`MAX_VERIFICATION_CHARS`, is
    ``None``. Used on what the controller composed and journaled, never on
    a description read from GitHub: nothing is attributed to the controller
    because of how it looks.
    """
    if not text.startswith(VERIFICATION_HEADING + "\n"):
        return "", text
    tail = f"\n{VERIFICATION_END}{APPEND_SEPARATOR}"
    end = text.find(tail)
    if end < 0 or end + len(tail) - len(APPEND_SEPARATOR) > MAX_VERIFICATION_CHARS:
        return None
    return text[: end + len(tail) - len(APPEND_SEPARATOR)], text[end + len(tail) :]


def implementation_pr_body(text: str, issue_url: str, owner_run_id: str) -> str:
    """K2's body: ``text``, then the controller's ``Closes #n`` and marker (#161).

    ``text`` is the agent's, behind the controller's verification section
    when the controller rendered one (:func:`verified_text`, #624).
    """
    return compose_append(text, implementation_closing_block(issue_url, owner_run_id))


def adoption_problem(base: str, block: str) -> str:
    """K3 (#624): why ``block`` may not be appended to the description ``base``, or "".

    Only a block that opens with the controller's verification section is
    judged. The base is a person's text the controller keeps byte for byte,
    so the section has to follow it, and two things would defeat it there:
    a base that already holds the section's heading, which a reader could
    take for the controller's, and Markdown that runs on into what follows
    it (:func:`~autoforge.result_parser.markdown_hides_what_follows`). The
    controller refuses rather than publish a section nobody is shown; the
    answer names a rule and a line, never the text.
    """
    if not block.startswith(VERIFICATION_HEADING + "\n"):
        return ""
    if controller_section_problem("description", base) is not None:
        return (
            f"its description already holds the heading {CONTROLLER_SECTION_HEADING!r}, which "
            "only the controller writes; remove that section from the description"
        )
    hidden = markdown_hides_what_follows(base)
    if hidden is not None:
        return (
            "the controller's verification section would be appended where GitHub may not "
            f"show it: {hidden}. Close or remove that construct in the description"
        )
    return ""


def follow_up_reference(pr_url: str, finding_id: str) -> str:
    """The controller's line in a follow-up issue it creates: the PR and finding (#163)."""
    return f"Deferred from finding `{finding_id}` of {parse_pr_url(pr_url).canonical}."


def follow_up_issue_body(text: str, pr_url: str, finding_id: str) -> str:
    """K5's body: the agent's text, the controller's reference, then the finding's marker (#163)."""
    return (
        f"{text}{APPEND_SEPARATOR}{follow_up_reference(pr_url, finding_id)}"
        f"{APPEND_SEPARATOR}{render_follow_up_marker(pr_url, finding_id)}"
    )


def acceptance_comment_header(issue_url: str, pr_url: str, round_: int, finding_id: str) -> str:
    """The controller's line that opens an acceptance comment (#211).

    It names the issue, the PR, the review round and the finding, and says
    whose the text below it is: the FIX agent's, published by the
    controller (or posted by the operator) as the evidence the finding asks
    for, never as the controller's own statement.
    """
    return (
        f"**AutoForge acceptance evidence** for finding `{finding_id}` of review round "
        f"{round_} of {parse_pr_url(pr_url).canonical}, on "
        f"{parse_issue_url(issue_url).canonical}. The text below is the FIX agent's."
    )


def acceptance_comment_body(
    text: str, issue_url: str, pr_url: str, round_: int, finding_id: str
) -> str:
    """K9's payload: the controller's header, the agent's text, then the finding's marker (#211)."""
    return (
        f"{acceptance_comment_header(issue_url, pr_url, round_, finding_id)}"
        f"{APPEND_SEPARATOR}{text}{APPEND_SEPARATOR}"
        f"{render_acceptance_marker(issue_url, pr_url, round_, finding_id)}"
    )


def acceptance_comment_problem(body: str, finding_id: str) -> str | None:
    """Why the rendered acceptance comment of ``finding_id`` may not be published, or ``None``.

    The parser judged the agent's text alone; this judges the comment the
    controller composes from it (ADR 0004 D8.2, D8.3, D8.6): the credential
    rule on the whole payload, the mention rule on everything before the
    marker, and GitHub's comment limit. Names the payload, never the text.
    """
    subject = f"acceptance comment of {finding_id}"
    if len(body) > MAX_BODY_CHARS:
        return (
            f"the rendered {subject!r} is {len(body)} characters, over GitHub's comment limit "
            f"of {MAX_BODY_CHARS}; shorten the acceptance_action body and re-emit the "
            "CONTROL_RESULT"
        )
    marker_at = body.rfind(APPEND_SEPARATOR)
    return published_payload_problem(subject, body) or published_markdown_problem(
        subject, body[:marker_at] if marker_at >= 0 else body
    )


def operator_comment_header(
    issue_url: str, pr_url: str, round_: int, finding_id: str, target_url: str
) -> str:
    """The controller's line that opens an operator comment (K10, #243).

    It names the run's issue, the PR, the review round, the finding and the
    issue the comment is for, and says whose the text below it is: the FIX
    agent's, prepared for the operator to post, and verified (never posted)
    by the controller.
    """
    return (
        f"**AutoForge operator action** for finding `{finding_id}` of review round {round_} "
        f"of {parse_pr_url(pr_url).canonical} ({parse_issue_url(issue_url).canonical}), on "
        f"{parse_issue_url(target_url).canonical}. The text below was prepared by the FIX "
        "agent for the operator to post; the controller only verifies it."
    )


def operator_comment_body(
    text: str, issue_url: str, pr_url: str, round_: int, finding_id: str, target_url: str
) -> str:
    """K10's payload: the controller's header, the agent's text, then the action's marker."""
    return (
        f"{operator_comment_header(issue_url, pr_url, round_, finding_id, target_url)}"
        f"{APPEND_SEPARATOR}{text}{APPEND_SEPARATOR}"
        f"{render_operator_comment_marker(issue_url, pr_url, round_, finding_id, target_url)}"
    )


def operator_comment_problem(body: str, finding_id: str, target_url: str) -> str | None:
    """Why the rendered operator comment may not be offered for posting, or ``None`` (#243).

    The comment as a whole (ADR 0004 D8.2, D8.3, D8.6): the credential rule
    on the whole payload, the mention, image and raw-HTML rules on
    everything before the marker, and GitHub's comment limit. Names the
    payload, never the text.
    """
    subject = f"operator comment of {finding_id} for {target_url}"
    if len(body) > MAX_BODY_CHARS:
        return (
            f"the rendered {subject!r} is {len(body)} characters, over GitHub's comment limit "
            f"of {MAX_BODY_CHARS}; shorten the operator_acceptance body and re-emit the "
            "CONTROL_RESULT"
        )
    marker_at = body.rfind(APPEND_SEPARATOR)
    markdown = body[:marker_at] if marker_at >= 0 else body
    return (
        published_payload_problem(subject, body)
        or published_markdown_problem(subject, markdown)
        or operator_markup_problem(f"rendered {subject}", markdown)
    )


def normalized_comment_text(text: str) -> str:
    """``text`` with CRLF/CR line endings as LF and trailing whitespace dropped per line.

    Never a comparison of record (K10 compares exact bytes): it only lets a
    conflict reason say that two bodies differ in nothing else (#243).
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.rstrip() for line in lines).rstrip()


# -- closed sets -------------------------------------------------------------------


class EffectKind(StrEnum):
    """The closed effect-kind set (D5.1). Adding one is a protocol bump."""

    PUSH = "push"  # K1
    IMPLEMENTATION_PR = "implementation_pr"  # K2
    ADOPT_PR = "adopt_pr"  # K3
    REVIEW_COMMENT = "review_comment"  # K4
    FOLLOW_UP_ISSUE = "follow_up_issue"  # K5
    FOLLOW_UP_APPEND = "follow_up_append"  # K6
    REPLACEMENT_PR = "replacement_pr"  # K7
    PROGRESS_COMMENT = "progress_comment"  # K8
    ACCEPTANCE_COMMENT = "acceptance_comment"  # K9 (#211)
    OPERATOR_COMMENT = "operator_comment"  # K10 (#243): operator-performed, never issued
    OWNER_TAKEOVER = "owner_takeover"  # K11 (#414): the operator's takeover of a PR
    PR_BODY_UPDATE = "pr_body_update"  # K12 (#423): FIX replaces its own PR's description
    # K13 (#434): the audit comment of one automatic-recovery decision, kept in
    # the recovery journal and never in a phase plan.
    RECOVERY_AUDIT_COMMENT = "recovery_audit_comment"
    # K14 (#651): a REVIEW round's inline comments, one PR review.
    REVIEW_INLINE = "review_inline"
    # K15 (#651): the resolution of one thread K14 started a round earlier.
    REVIEW_THREAD_RESOLVE = "review_thread_resolve"


class Stage(StrEnum):
    """D2.3: the closed stage set of a record."""

    INTENDED = "intended"  # validated, persisted, never issued
    ATTEMPTED = "attempted"  # the count is persisted before each issue
    OBSERVED = "observed"  # the read-back matched; terminal
    CONFLICT = "conflict"  # BLOCKED, naming the object


# The phases whose external writes are effects, and which kinds each may plan.
PUBLISHING_PHASES = frozenset(
    {
        Phase.ANALYZE_EXECUTE,
        Phase.REVIEW,
        Phase.FIX,
        Phase.REPLAN_REEXECUTE,
        Phase.UPDATE_EPIC,
    }
)
KIND_PHASES: Mapping[EffectKind, frozenset[Phase]] = {
    EffectKind.PUSH: frozenset({Phase.ANALYZE_EXECUTE, Phase.FIX, Phase.REPLAN_REEXECUTE}),
    EffectKind.IMPLEMENTATION_PR: frozenset({Phase.ANALYZE_EXECUTE}),
    EffectKind.ADOPT_PR: frozenset({Phase.ANALYZE_EXECUTE}),
    EffectKind.REVIEW_COMMENT: frozenset({Phase.REVIEW}),
    EffectKind.FOLLOW_UP_ISSUE: frozenset({Phase.FIX}),
    EffectKind.FOLLOW_UP_APPEND: frozenset({Phase.FIX}),
    EffectKind.REPLACEMENT_PR: frozenset({Phase.REPLAN_REEXECUTE}),
    EffectKind.PROGRESS_COMMENT: frozenset({Phase.UPDATE_EPIC}),
    EffectKind.ACCEPTANCE_COMMENT: frozenset({Phase.FIX}),
    EffectKind.OPERATOR_COMMENT: frozenset({Phase.FIX}),
    # ANALYZE_EXECUTE binds the PR it takes over; REVIEW and FIX take back the
    # PR they are bound to before their journaled plan completes (PR #460 R1-F1).
    EffectKind.OWNER_TAKEOVER: frozenset({Phase.ANALYZE_EXECUTE, Phase.REVIEW, Phase.FIX}),
    EffectKind.PR_BODY_UPDATE: frozenset({Phase.FIX}),
    # #434: a decision is taken about a failed step of any phase that launches
    # an agent, which is every publishing phase.
    EffectKind.RECOVERY_AUDIT_COMMENT: PUBLISHING_PHASES,
    EffectKind.REVIEW_INLINE: frozenset({Phase.REVIEW}),
    EffectKind.REVIEW_THREAD_RESOLVE: frozenset({Phase.REVIEW}),
}
# #651 (ADR 0004 amendment): the kinds whose object no decision reads. Their
# record still reaches a terminal stage before the phase completes, as every
# record does, but a conflict ends only that record: the phase completes,
# and the conflict is reported, never a reason to block. K4 stays the
# round's record; these are a view of it on the PR's diff.
ADVISORY_KINDS = frozenset({EffectKind.REVIEW_INLINE, EffectKind.REVIEW_THREAD_RESOLVE})
# The kinds a phase plan (``effect_records``) never holds: K13 lives in the
# recovery journal (:mod:`autoforge.auto_recovery`).
JOURNAL_ONLY_KINDS = frozenset({EffectKind.RECOVERY_AUDIT_COMMENT})

# The contract a launch ran under (D13.3), recorded in every pre-launch save
# of a publishing phase: the controller performs every write of every
# publishing phase itself. The label of the contract before it, under which
# an agent published, was only ever in a file of an older protocol (#637), so
# it is no label here and a state carrying it is refused on load.
LABEL_NONE = ""
LABEL_CONTROLLER_PUBLISHES = "controller_publishes"
LAUNCH_LABELS = frozenset({LABEL_NONE, LABEL_CONTROLLER_PUBLISHES})


def launch_label_for(phase: Phase) -> str:
    """The label the pre-launch save of ``phase`` records (D13.3)."""
    return LABEL_CONTROLLER_PUBLISHES if phase in PUBLISHING_PHASES else LABEL_NONE


# -- field checks ------------------------------------------------------------------

Checker = Callable[[object, str], None]


def _fail(what: str, message: str) -> NoReturn:
    raise StateError(f"{what} {message}")


def _exact(raw: object, keys: Sequence[str], what: str, optional: Sequence[str] = ()) -> dict:
    if not isinstance(raw, dict):
        _fail(what, f"must be an object, got {type(raw).__name__}")
    unknown = sorted(str(k) for k in raw if k not in keys and k not in optional)
    if unknown:
        _fail(what, f"has unknown key(s) {unknown}")
    missing = [k for k in keys if k not in raw]
    if missing:
        _fail(what, f"is missing key(s) {missing}")
    return raw


def _str(value: object, what: str, max_chars: int) -> str:
    if not isinstance(value, str):
        _fail(what, f"must be a string, got {type(value).__name__}")
    if len(value) > max_chars:
        _fail(what, f"is {len(value)} characters, over its bound of {max_chars}")
    return value


def _int(value: object, what: str, minimum: int = 0, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        _fail(what, f"must be an integer, got {type(value).__name__}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        _fail(what, f"must be {bound}, got {value}")
    return value


def _bool(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        _fail(what, f"must be a boolean, got {type(value).__name__}")
    return value


def _sha(value: object, what: str) -> None:
    if not isinstance(value, str) or not _SHA_RE.match(value):
        _fail(what, "must be a full 40-character lowercase commit SHA")


def _opt_sha(value: object, what: str) -> None:
    if value is not None:
        _sha(value, what)


def _digest(value: object, what: str) -> None:
    if not isinstance(value, str) or not _DIGEST_RE.match(value):
        _fail(what, "must be a 64-character lowercase SHA-256 hex digest")


def _opt_digest(value: object, what: str) -> None:
    if value is not None:
        _digest(value, what)


def _digest_or_empty(value: object, what: str) -> None:
    """A digest, or "" where the record has nothing to digest (K12's title, #643)."""
    if value != "":
        _digest(value, what)


def _repository(value: object, what: str) -> None:
    text = _str(value, what, _MAX_REPOSITORY_CHARS)
    if not _REPOSITORY_RE.match(text):
        _fail(what, "must be an <owner>/<repo> repository name")


def _branch(value: object, what: str) -> None:
    text = _str(value, what, _MAX_REF_CHARS)
    if (
        not text
        or text.startswith(("-", "/", "refs/"))
        or text.endswith(("/", "."))
        or _REF_FORBIDDEN_RE.search(text)
    ):
        _fail(what, "must be a plain branch name")


def _ref(value: object, what: str) -> None:
    text = _str(value, what, _MAX_REF_CHARS)
    if not text.startswith("refs/heads/"):
        _fail(what, "must be a full refs/heads/<branch> ref")
    _branch(text.removeprefix("refs/heads/"), what)


def _canonical(value: object, what: str, parse: Callable[[str], object]) -> str:
    text = _str(value, what, MAX_URL_CHARS)
    try:
        ref = parse(text)
    except ConfigurationError:
        _fail(what, "is not a GitHub URL of the expected kind")
    if getattr(ref, "canonical", None) != text:
        _fail(what, "must be stored in its canonical form")
    return text


def _issue_url(value: object, what: str) -> None:
    _canonical(value, what, parse_issue_url)


def _opt_issue_url(value: object, what: str) -> None:
    if value is not None:
        _issue_url(value, what)


def _pr_url(value: object, what: str) -> None:
    _canonical(value, what, parse_pr_url)


def _comment_url(value: object, what: str) -> None:
    _canonical(value, what, parse_comment_url)


def _review_url(value: object, what: str) -> None:
    _canonical(value, what, parse_review_url)


_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_=-]{1,200}$")


def _thread_id(value: object, what: str) -> None:
    text = _str(value, what, 200)
    if not _THREAD_ID_RE.match(text):
        _fail(what, "must be a GitHub review thread node id")


_INLINE_COMMENT_KEYS = ("finding_id", "path", "line", "side", "start_line", "body")


def _inline_comments(value: object, what: str) -> None:
    """K14's comments (#651): one per anchored finding, each in its stored form."""
    if not isinstance(value, list) or not value:
        _fail(what, "must be a non-empty list of inline comments")
    if len(value) > MAX_FINDINGS_PER_REVIEW:
        _fail(what, f"holds {len(value)} comments, over {MAX_FINDINGS_PER_REVIEW}")
    for i, item in enumerate(value):
        at = f"{what}[{i}]"
        data = _exact(item, _INLINE_COMMENT_KEYS, at)
        _str(data["finding_id"], f"{at}.finding_id", MAX_FINDING_ID_CHARS)
        if not isinstance(data["finding_id"], str) or not FINDING_ID_RE.match(data["finding_id"]):
            _fail(f"{at}.finding_id", "must be a finding id")
        _str(data["path"], f"{at}.path", MAX_ANCHOR_PATH_CHARS)
        line = _int(data["line"], f"{at}.line", minimum=1)
        start = _int(data["start_line"], f"{at}.start_line", minimum=0)
        if start and start >= line:
            _fail(f"{at}.start_line", "must be 0 or below its line")
        if data["side"] not in ("RIGHT", "LEFT"):
            _fail(f"{at}.side", "must be RIGHT or LEFT")
        _BODY(data["body"], f"{at}.body")


def _empty(value: object, what: str) -> None:
    _exact(value, (), what)


def _issue_or_pr_url(value: object, what: str) -> None:
    """An issue or a PR URL: the object a K13 audit comment is posted on."""
    text = _str(value, what, MAX_URL_CHARS)
    _canonical(text, what, _parse_issue_or_pr)


def _object_url(value: object, what: str) -> None:
    """An issue, PR or comment URL: what an observed marker-bearing object is."""
    text = _str(value, what, MAX_URL_CHARS)
    parse: Callable[[str], object] = parse_comment_url if "#" in text else _parse_issue_or_pr
    _canonical(text, what, parse)


def _parse_issue_or_pr(url: str) -> object:
    return _issue_or_pr_ref(url)


def _issue_or_pr_ref(url: str) -> GitHubRef:
    """``url`` parsed as an issue, else as a PR (ConfigurationError for neither)."""
    try:
        return parse_issue_url(url)
    except ConfigurationError:
        return parse_pr_url(url)


def _published_text(max_chars: int) -> Checker:
    """Persisted payload text: bounded and redaction-invariant (D2.4, D8.3)."""

    def check(value: object, what: str) -> None:
        text = _str(value, what, max_chars)
        if _TEXT_CONTROL_RE.search(text):
            _fail(what, "carries a NUL or DEL character")
        if redact(text) != text:
            # Never quoted: the text is what the check refused to keep.
            _fail(what, "is not redaction-invariant; a payload never holds a credential")

    return check


def _title(value: object, what: str) -> None:
    _published_text(MAX_TITLE_CHARS)(value, what)
    assert isinstance(value, str)
    if not value.strip() or "\n" in value or "\r" in value:
        _fail(what, "must be one non-empty line")


def _marker_of(kind: MarkerKind) -> Checker:
    def check(value: object, what: str) -> None:
        text = _str(value, what, MAX_OBSERVED_KEY_CHARS)
        found = scan(kind, text)
        if found.defects or len(found.claims) != 1 or not kind.pattern.fullmatch(text):
            _fail(what, f"must be exactly one well-formed {kind.name} marker")

    return check


def _replan_marker(value: object, what: str) -> None:
    text = _str(value, what, MAX_OBSERVED_KEY_CHARS)
    found = scan_replan_markers(text)
    if found.malformed or len(found.attestations) != 1 or not REPLAN_MARKER_RE.fullmatch(text):
        _fail(what, "must be exactly one well-formed replan transaction marker")


def _marker_list(value: object, what: str) -> None:
    if not isinstance(value, list) or not value:
        _fail(what, "must be a non-empty list of ai-follow-up markers")
    if len(value) > MAX_FINDINGS_PER_REVIEW:
        _fail(what, f"holds {len(value)} markers, over {MAX_FINDINGS_PER_REVIEW}")
    for i, item in enumerate(value):
        _marker_of(FOLLOW_UP)(item, f"{what}[{i}]")
    if len(set(value)) != len(value):
        _fail(what, "repeats a marker")


def _replaced_owner(value: object, what: str) -> None:
    """K11 (#414): the run a takeover replaces as the PR's owner, or ``""`` for none."""
    text = _str(value, what, MAX_RUN_ID_CHARS)
    if text and not RUN_ID_RE.fullmatch(text):
        _fail(what, "must be a run id or empty")


def _absent(value: object, what: str) -> None:
    if value is not True:
        _fail(what, "must be true: a create's precondition is that no object has the identity")


# K9's authorization (#211): who allowed the one write. ``operator`` is an
# ``unblock --approve-action`` of the record's action id (none yet while the
# id is ""); ``policy`` is ``safety.acceptance_actions: auto``, which
# records the id when the plan is saved. Persisted with the plan, so a
# later configuration change never widens it.
AUTHORIZATION_OPERATOR = "operator"
AUTHORIZATION_POLICY = "policy"
AUTHORIZATIONS = (AUTHORIZATION_OPERATOR, AUTHORIZATION_POLICY)
ACTION_ID_RE = re.compile(r"^A-[0-9a-f]{16}\Z")


def _authorization(value: object, what: str) -> None:
    if value not in AUTHORIZATIONS:
        _fail(what, f"must be one of {AUTHORIZATIONS}")


def _approved_action_id(value: object, what: str) -> None:
    text = _str(value, what, 32)
    if text and not ACTION_ID_RE.match(text):
        _fail(what, "must be empty or an action id of the form A-<16 hex>")


# K12 (#423): its own action id prefix and approval field, K9's authorization.
PR_BODY_ACTION_ID_RE = re.compile(r"^B-[0-9a-f]{16}\Z")


def _approved_pr_body_action_id(value: object, what: str) -> None:
    text = _str(value, what, 32)
    if text and not PR_BODY_ACTION_ID_RE.match(text):
        _fail(what, "must be empty or an action id of the form B-<16 hex>")


def _base_ref(value: object, what: str) -> None:
    if not _str(value, what, MAX_OBSERVED_KEY_CHARS):
        _fail(what, "must name the reviewed base branch")


# K10 (#243): the action id prefix, distinct from K9's, so no K10 id ever
# matches ``--approve-action``; why a target was allowed; and the evidence
# class an observation records.
OPERATOR_ACTION_ID_RE = re.compile(r"^X-[0-9a-f]{16}\Z")
ALLOWED_BY_ISSUE_BODY = "issue_body"
ALLOWED_BY_EPIC = "epic"
ALLOWED_BY = (ALLOWED_BY_ISSUE_BODY, ALLOWED_BY_EPIC)
EVIDENCE_EXACT = "exact"
EVIDENCE_BOUND = "bound"
EVIDENCE_CLASSES = (EVIDENCE_EXACT, EVIDENCE_BOUND)
_BINDING_KEYS = ("comment_url", "comment_id", "body_sha256")


def _allowed_by(value: object, what: str) -> None:
    if (
        not isinstance(value, list)
        or not value
        or any(v not in ALLOWED_BY for v in value)
        or value != sorted(set(value), key=ALLOWED_BY.index)
    ):
        _fail(what, f"must be a non-empty list of {ALLOWED_BY}, in that order, without repeats")


def _evidence(value: object, what: str) -> None:
    if value not in EVIDENCE_CLASSES:
        _fail(what, f"must be one of {EVIDENCE_CLASSES}")


def _binding(value: object, what: str) -> None:
    """K10's operator binding: ``null``, or the comment the operator bound (#243)."""
    if value is None:
        return
    data = _exact(value, _BINDING_KEYS, what)
    _comment_url(data["comment_url"], f"{what}.comment_url")
    _number(data["comment_id"], f"{what}.comment_id")
    _digest(data["body_sha256"], f"{what}.body_sha256")
    if parse_comment_url(data["comment_url"]).comment_id != data["comment_id"]:
        _fail(what, "names another comment id than its URL's")


def _watermark(value: object, what: str) -> None:
    _int(value, what)


def _opt_sha_value(value: object, what: str) -> None:
    _opt_sha(value, what)


def _number(value: object, what: str) -> None:
    _int(value, what, minimum=1)


# -- per-kind schemas ----------------------------------------------------------------


@dataclass(frozen=True)
class _KindSpec:
    identity: Mapping[str, Checker]
    target: Mapping[str, Checker]
    precondition: Mapping[str, Checker]
    payload: Mapping[str, Checker]
    observed: Mapping[str, Checker]
    completion: str
    # K10 (#243): the operator performs the write and the controller only
    # verifies it. Such a record is never attempted: ``attempting`` and
    # ``drive`` refuse it, and the load cross-check refuses one that claims
    # an attempt.
    operator_performed: bool = False
    # Payload keys a record may leave out (K12's body and title, #643); the
    # kind's cross-check says which combinations stand.
    optional_payload: Mapping[str, Checker] = field(default_factory=dict)


_BODY = _published_text(MAX_BODY_CHARS)

KIND_SPECS: Mapping[EffectKind, _KindSpec] = {
    EffectKind.PUSH: _KindSpec(
        identity={"repository": _repository, "ref": _ref, "candidate_sha": _sha},
        target={"repository": _repository, "ref": _ref},
        precondition={"expected_old": _opt_sha_value, "base_sha": _sha},
        payload={"sha": _sha},
        observed={"sha": _sha},
        completion="remote_ref_equals_candidate",
    ),
    EffectKind.IMPLEMENTATION_PR: _KindSpec(
        identity={
            "repository": _repository,
            "marker": _marker_of(IMPLEMENTATION),
            "head_branch": _branch,
        },
        target={"repository": _repository, "base": _branch, "head": _branch},
        precondition={"absent": _absent},
        payload={"title": _title, "body": _BODY},
        observed={"url": _pr_url, "number": _number},
        completion="one_pr_on_head_branch_matching_payload",
    ),
    EffectKind.ADOPT_PR: _KindSpec(
        identity={"pr_url": _pr_url, "marker": _marker_of(IMPLEMENTATION)},
        target={"pr_url": _pr_url},
        precondition={"base_sha256": _digest},
        payload={"body": _BODY, "block": _BODY},
        observed={"url": _pr_url},
        completion="body_equals_payload_marker_exactly_one",
    ),
    # K11 (#414, ADR 0004 D9.4a): the operator's takeover of the issue's
    # implementation PR. The payload is the PR's body as read, with only the
    # implementation marker's owner replaced by the taking run.
    EffectKind.OWNER_TAKEOVER: _KindSpec(
        identity={"pr_url": _pr_url, "marker": _marker_of(IMPLEMENTATION)},
        target={"pr_url": _pr_url},
        precondition={"base_sha256": _digest, "replaced_owner": _replaced_owner},
        payload={"body": _BODY},
        observed={"url": _pr_url},
        completion="body_equals_payload_marker_names_run",
    ),
    # K12 (#423): the description of the run's own PR, its title (#643), or
    # both, replaced at once. ``base_title_sha256`` and the observed
    # ``title_sha256`` are "" when the record leaves the title alone.
    EffectKind.PR_BODY_UPDATE: _KindSpec(
        identity={"pr_url": _pr_url, "marker": _marker_of(IMPLEMENTATION)},
        target={"pr_url": _pr_url},
        precondition={
            "base_sha256": _digest,
            "base_title_sha256": _digest_or_empty,
            "reviewed_head_sha": _sha,
            "reviewed_base_ref": _base_ref,
            "reviewed_merge_base_sha": _sha,
            "authorization": _authorization,
            "approved_action_id": _approved_pr_body_action_id,
        },
        payload={},
        observed={"url": _pr_url, "body_sha256": _digest, "title_sha256": _digest_or_empty},
        completion="body_equals_payload_at_reviewed_binding",
        optional_payload={"body": _BODY, "title": _title},
    ),
    EffectKind.REVIEW_COMMENT: _KindSpec(
        identity={"pr_url": _pr_url, "marker": _marker_of(REVIEW)},
        target={"pr_url": _pr_url},
        precondition={"absent": _absent},
        payload={"body": _BODY},
        observed={"url": _comment_url},
        completion="round_comment_exactly_one_body_equals_payload",
    ),
    # K14 (#651): one PR review, event COMMENT, pinned to the reviewed HEAD,
    # carrying the round's inline comments. Advisory (ADVISORY_KINDS).
    EffectKind.REVIEW_INLINE: _KindSpec(
        identity={"pr_url": _pr_url, "marker": _marker_of(REVIEW_INLINE)},
        target={"pr_url": _pr_url, "commit_id": _sha},
        precondition={"absent": _absent},
        payload={"body": _BODY, "comments": _inline_comments},
        observed={"url": _review_url, "review_id": _number},
        completion="inline_review_exactly_one_matching_payload",
    ),
    # K15 (#651): one thread of the previous round's K14 resolved. Advisory.
    EffectKind.REVIEW_THREAD_RESOLVE: _KindSpec(
        identity={
            "pr_url": _pr_url,
            "thread_id": _thread_id,
            "marker": _marker_of(REVIEW_FINDING),
        },
        target={"pr_url": _pr_url, "thread_id": _thread_id},
        precondition={"review_id": _number},
        payload={},
        observed={"thread_id": _thread_id},
        completion="thread_resolved",
    ),
    EffectKind.FOLLOW_UP_ISSUE: _KindSpec(
        identity={"repository": _repository, "marker": _marker_of(FOLLOW_UP)},
        target={"repository": _repository},
        precondition={"absent": _absent, "watermark": _watermark},
        payload={"title": _title, "body": _BODY},
        observed={"url": _issue_url, "number": _number},
        completion="one_issue_above_watermark_matching_payload",
    ),
    EffectKind.FOLLOW_UP_APPEND: _KindSpec(
        identity={"issue_url": _issue_url, "markers": _marker_list},
        target={"issue_url": _issue_url},
        precondition={"base_sha256": _digest},
        payload={"body": _BODY, "block": _BODY},
        observed={"url": _issue_url},
        completion="body_equals_payload_markers_exactly_one",
    ),
    EffectKind.REPLACEMENT_PR: _KindSpec(
        identity={
            "repository": _repository,
            "transaction_marker": _replan_marker,
            "head_branch": _branch,
        },
        target={"repository": _repository, "base": _branch, "head": _branch},
        precondition={"absent": _absent, "watermark": _watermark},
        payload={"title": _title, "body": _BODY},
        observed={"url": _pr_url, "number": _number},
        completion="replacement_bound_at_candidate_matching_payload",
    ),
    EffectKind.PROGRESS_COMMENT: _KindSpec(
        identity={"epic_url": _issue_url, "marker": _marker_of(PROGRESS)},
        target={"epic_url": _issue_url},
        precondition={"absent": _absent},
        payload={"body": _BODY},
        observed={"url": _comment_url},
        completion="progress_comment_exactly_one_body_equals_payload",
    ),
    # K13 (#434): the audit comment of one automatic-recovery decision, on the
    # run's PR, or on its issue while the run has no PR.
    EffectKind.RECOVERY_AUDIT_COMMENT: _KindSpec(
        identity={"target_url": _issue_or_pr_url, "marker": _marker_of(RECOVERY_AUDIT)},
        target={"target_url": _issue_or_pr_url},
        precondition={"absent": _absent},
        payload={"body": _BODY},
        observed={"url": _comment_url},
        completion="recovery_audit_comment_exactly_one_body_equals_payload",
    ),
    EffectKind.ACCEPTANCE_COMMENT: _KindSpec(
        identity={"issue_url": _issue_url, "marker": _marker_of(ACCEPTANCE)},
        target={"issue_url": _issue_url},
        precondition={
            "absent": _absent,
            "authorization": _authorization,
            "approved_action_id": _approved_action_id,
        },
        payload={"body": _BODY},
        observed={"url": _comment_url},
        completion="acceptance_comment_exactly_one_body_equals_payload",
    ),
    EffectKind.OPERATOR_COMMENT: _KindSpec(
        identity={"issue_url": _issue_url, "marker": _marker_of(OPERATOR_COMMENT)},
        target={"issue_url": _issue_url},
        precondition={
            "allowed_by": _allowed_by,
            "issue_body_sha256": _digest,
            "binding": _binding,
        },
        payload={"body": _BODY},
        observed={
            "url": _comment_url,
            "comment_id": _number,
            "evidence": _evidence,
            "body_sha256": _digest,
        },
        completion="operator_comment_exact_or_bound_in_complete_listing",
        operator_performed=True,
    ),
}


def _check_fields(
    raw: object, schema: Mapping[str, Checker], what: str, optional: Mapping[str, Checker] = {}
) -> dict:
    data = _exact(raw, tuple(schema), what, tuple(optional))
    for key, check in schema.items():
        check(data[key], f"{what}.{key}")
    for key, check in optional.items():
        if key in data:
            check(data[key], f"{what}.{key}")
    return dict(data)


# -- the owner binding ---------------------------------------------------------------


def _same_url(a: str, b: str, parse: Callable[[str], Any]) -> bool:
    if not a or not b:
        return a == b
    try:
        return bool(parse(a).identity == parse(b).identity)
    except ConfigurationError:
        return False


@dataclass(frozen=True)
class Binding:
    """What persisted effect state must agree with: the state it is loaded with.

    ``phase`` is the state's phase. A record, an observation or a context
    names a publishing phase; it must be the state's, unless the state is
    ``BLOCKED`` or ``FAILED`` (a conflict, or a rejection at the bound,
    stopped that phase), and then every piece names the same phase.
    """

    run_id: str
    phase: Phase
    issue_url: str
    pr_url: str
    review_round: int
    transaction_id: str
    open_finding_ids: tuple[str, ...] = ()

    def check_phase(self, phase: Phase, what: str) -> None:
        if phase not in PUBLISHING_PHASES:
            _fail(what, f"names {phase.value}, which publishes nothing")
        if self.phase in (Phase.BLOCKED, Phase.FAILED):
            return
        if phase != self.phase:
            _fail(what, f"is bound to {phase.value} but the state is in {self.phase.value}")

    def check_issue(self, issue_url: str, what: str) -> None:
        if not _same_url(issue_url, self.issue_url, parse_issue_url):
            _fail(what, "is bound to another issue than the state's current issue")

    def check_pr(self, pr_url: str, what: str) -> None:
        if not _same_url(pr_url, self.pr_url, parse_pr_url):
            _fail(what, "is bound to another PR than the state's current PR")


@dataclass(frozen=True)
class EffectOwner:
    """D2.2: the run, phase, issue, PR and (REPLAN_REEXECUTE) transaction of a record."""

    run_id: str
    phase: Phase
    issue_url: str
    pr_url: str
    transaction_id: str

    _KEYS = ("run_id", "phase", "issue_url", "pr_url", "transaction_id")

    @classmethod
    def from_dict(cls, raw: object, what: str) -> EffectOwner:
        data = _exact(raw, cls._KEYS, what)
        run_id = _str(data["run_id"], f"{what}.run_id", 128)
        phase_text = _str(data["phase"], f"{what}.phase", 64)
        try:
            phase = Phase(phase_text)
        except ValueError:
            _fail(f"{what}.phase", f"is not a phase: {phase_text!r}")
        _issue_url(data["issue_url"], f"{what}.issue_url")
        pr_url = _str(data["pr_url"], f"{what}.pr_url", MAX_URL_CHARS)
        if pr_url:
            _pr_url(pr_url, f"{what}.pr_url")
        txn = _str(data["transaction_id"], f"{what}.transaction_id", 32)
        if phase == Phase.REPLAN_REEXECUTE:
            if not TRANSACTION_ID_RE.match(txn):
                _fail(f"{what}.transaction_id", "must be the 32-hex replan transaction id")
        elif txn:
            _fail(f"{what}.transaction_id", f"must be empty outside {Phase.REPLAN_REEXECUTE.value}")
        return cls(run_id, phase, data["issue_url"], pr_url, txn)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "phase": self.phase.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "transaction_id": self.transaction_id,
        }

    def check(self, binding: Binding, what: str) -> None:
        if self.run_id != binding.run_id:
            _fail(what, "is bound to another run than the state's")
        binding.check_phase(self.phase, what)
        binding.check_issue(self.issue_url, what)
        binding.check_pr(self.pr_url, what)
        if self.transaction_id != binding.transaction_id and self.phase == Phase.REPLAN_REEXECUTE:
            _fail(what, "is bound to another replan transaction than the state's")


# -- the record ------------------------------------------------------------------------


@dataclass(frozen=True)
class EffectRecord:
    """One effect of one phase entry (D2.1, D2.2). Immutable: a stage change is a new record."""

    position: int
    kind: EffectKind
    owner: EffectOwner
    identity: dict
    target: dict
    precondition: dict
    payload: dict
    completion: str
    stage: Stage = Stage.INTENDED
    attempts: int = 0
    observed: dict | None = None
    reason: str = ""

    _KEYS = (
        "position",
        "kind",
        "owner",
        "identity",
        "target",
        "precondition",
        "payload",
        "completion",
        "stage",
        "attempts",
        "observed",
        "reason",
    )

    # -- construction -------------------------------------------------------------
    @classmethod
    def plan(
        cls,
        position: int,
        kind: EffectKind,
        owner: EffectOwner,
        *,
        identity: dict,
        target: dict,
        precondition: dict,
        payload: dict,
    ) -> EffectRecord:
        """A new ``intended`` record, validated exactly as it will be on load.

        A value that fails here is a controller bug or a payload the planner
        should have refused first (an oversized body, a credential); it is
        raised as :class:`StateError`, never persisted.
        """
        record = cls(
            position=position,
            kind=kind,
            owner=owner,
            identity=dict(identity),
            target=dict(target),
            precondition=dict(precondition),
            payload=dict(payload),
            completion=KIND_SPECS[kind].completion,
        )
        return cls.from_dict(record.to_dict())

    @classmethod
    def from_dict(cls, raw: object, what: str = "effect record") -> EffectRecord:
        data = _exact(raw, cls._KEYS, what)
        bound = MAX_EFFECT_RECORDS if _is_takeover(data) else MAX_EFFECTS_PER_PLAN
        position = _int(data["position"], f"{what}.position", 0, bound - 1)
        what = f"effect record {position}"
        kind_text = _str(data["kind"], f"{what}.kind", 64)
        try:
            kind = EffectKind(kind_text)
        except ValueError:
            _fail(f"{what}.kind", f"is not a Wave 1 effect kind: {kind_text!r}")
        spec = KIND_SPECS[kind]
        owner = EffectOwner.from_dict(data["owner"], f"{what}.owner")
        if owner.phase not in KIND_PHASES[kind]:
            _fail(what, f"is a {kind.value} effect, which {owner.phase.value} never plans")
        stage_text = _str(data["stage"], f"{what}.stage", 32)
        try:
            stage = Stage(stage_text)
        except ValueError:
            _fail(f"{what}.stage", f"is not a stage: {stage_text!r}")
        attempts = _int(data["attempts"], f"{what}.attempts", 0, MAX_EFFECT_ATTEMPTS)
        if stage == Stage.INTENDED and attempts != 0:
            _fail(what, "is intended but records an issued attempt")
        if stage == Stage.ATTEMPTED and attempts < 1:
            _fail(what, "is attempted but records no attempt")
        completion = data["completion"]
        if completion != spec.completion:
            _fail(f"{what}.completion", f"must be {spec.completion!r} for a {kind.value} effect")
        observed = data["observed"]
        if stage == Stage.OBSERVED:
            observed = _check_fields(observed, spec.observed, f"{what}.observed")
        elif observed is not None:
            _fail(f"{what}.observed", f"must be null while the record is {stage.value}")
        reason = _str(data["reason"], f"{what}.reason", MAX_CONFLICT_REASON_CHARS)
        # K10 (#243): an intended operator comment may keep the diagnostic of
        # its last failed verification (:meth:`diagnosed`); it stays pending.
        diagnosed = kind == EffectKind.OPERATOR_COMMENT and stage == Stage.INTENDED
        if (stage == Stage.CONFLICT and not reason) or (
            reason and stage != Stage.CONFLICT and not diagnosed
        ):
            _fail(
                f"{what}.reason",
                "is set exactly when the record is a conflict, or an intended operator comment "
                "whose last verification failed",
            )
        record = cls(
            position=position,
            kind=kind,
            owner=owner,
            identity=_check_fields(data["identity"], spec.identity, f"{what}.identity"),
            target=_check_fields(data["target"], spec.target, f"{what}.target"),
            precondition=_check_fields(
                data["precondition"], spec.precondition, f"{what}.precondition"
            ),
            payload=_check_fields(
                data["payload"], spec.payload, f"{what}.payload", spec.optional_payload
            ),
            completion=completion,
            stage=stage,
            attempts=attempts,
            observed=observed,
            reason=reason,
        )
        _CROSS_CHECKS[kind](record, what)
        return record

    def to_dict(self) -> dict:
        return {
            "position": self.position,
            "kind": self.kind.value,
            "owner": self.owner.to_dict(),
            "identity": dict(self.identity),
            "target": dict(self.target),
            "precondition": dict(self.precondition),
            "payload": dict(self.payload),
            "completion": self.completion,
            "stage": self.stage.value,
            "attempts": self.attempts,
            "observed": None if self.observed is None else dict(self.observed),
            "reason": self.reason,
        }

    # -- stage transitions (D2.3, D4.1, D5.5) ---------------------------------------
    @property
    def pending(self) -> bool:
        """Not yet terminal: reconciled before anything else (D4.2)."""
        return self.stage in (Stage.INTENDED, Stage.ATTEMPTED)

    @property
    def bound_left(self) -> bool:
        return self.attempts < MAX_EFFECT_ATTEMPTS

    def attempting(self) -> EffectRecord:
        """The record saved before an issue: ``attempted``, count incremented (D4.1)."""
        if not self.pending:
            raise StateError(f"effect record {self.position} is {self.stage.value}; not issued")
        if not self.bound_left:
            raise StateError(f"effect record {self.position} has used its {MAX_EFFECT_ATTEMPTS}")
        if self.operator_performed:
            # K10 (#243): the operator performs it; the controller never
            # issues it, under any policy or approval.
            raise StateError(
                f"effect record {self.position} ({self.kind.value} {self.action_id}) is "
                "operator-performed; the controller never issues it"
            )
        if (
            self.kind in (EffectKind.ACCEPTANCE_COMMENT, EffectKind.PR_BODY_UPDATE)
            and not self.authorized
        ):
            # The one write K9 or K12 makes needs its approval first (#211,
            # #423); the cross-check refuses the attempted record on load too.
            raise StateError(f"effect record {self.position} is not authorized; not issued")
        return replace(self, stage=Stage.ATTEMPTED, attempts=self.attempts + 1)

    def rebasing(self, body: str) -> EffectRecord:
        """D5.5: from ``intended`` only, the append over ``body``, saved before its issue."""
        if self.kind not in APPEND_KINDS or self.stage != Stage.INTENDED:
            raise StateError(f"effect record {self.position} cannot be rebased")
        payload = {**self.payload, "body": compose_append(body, self.payload["block"])}
        rebased = replace(
            self,
            payload=payload,
            precondition={**self.precondition, "base_sha256": sha256_text(body)},
        ).attempting()
        return EffectRecord.from_dict(rebased.to_dict())

    def observing(self, observed: dict) -> EffectRecord:
        if not self.pending:
            raise StateError(f"effect record {self.position} is {self.stage.value}; not observed")
        record = replace(self, stage=Stage.OBSERVED, observed=dict(observed), reason="")
        return EffectRecord.from_dict(record.to_dict())

    def conflicting(self, reason: str) -> EffectRecord:
        return replace(self, stage=Stage.CONFLICT, reason=bounded_reason(reason))

    def diagnosed(self, reason: str) -> EffectRecord:
        """K10 (#243): still ``intended``, with why its last verification failed, or "".

        A changed or deleted bound comment, or a target that no longer
        qualifies or cannot be read, is kept as the record's redacted,
        bounded ``reason`` until the next verification replaces it or finds
        nothing wrong ("" clears it), so an offline ``status`` reports
        ``verification_failed`` with the reason (PR #254 R3-F3).
        """
        if self.kind != EffectKind.OPERATOR_COMMENT or self.stage != Stage.INTENDED:
            raise StateError(f"effect record {self.position} cannot carry a verification failure")
        return replace(self, reason=bounded_reason(reason) if reason else "")

    def reopened(self) -> EffectRecord:
        """A ``conflict`` the operator resolved: reconciled again, as ``attempted``.

        ``unblock`` back into the phase keeps the records (D2.4: they belong
        to the phase entry). A conflict carries no promise that nothing was
        sent, so it is reconciled as a record whose issue may have landed,
        with its count kept: the bound of D4.3 still holds across an unblock.
        """
        if self.stage != Stage.CONFLICT:
            return self
        if self.attempts == 0:
            return replace(self, stage=Stage.INTENDED, reason="")
        return replace(self, stage=Stage.ATTEMPTED, reason="")

    # -- convenience ------------------------------------------------------------------
    @property
    def body(self) -> str:
        return str(self.payload.get("body", ""))

    @property
    def title(self) -> str:
        """K12's replacement title (#643), "" when the record leaves the title alone."""
        return str(self.payload.get("title", ""))

    @property
    def marker(self) -> str:
        return str(self.identity.get("marker", ""))

    @property
    def operator_performed(self) -> bool:
        """K10 (#243): the operator performs the write; the controller only verifies it."""
        return KIND_SPECS[self.kind].operator_performed

    @property
    def action_id(self) -> str:
        """K9's ``A-``, K10's ``X-`` or K12's ``B-`` action id, recomputed; "" for another kind."""
        if self.kind == EffectKind.ACCEPTANCE_COMMENT:
            return acceptance_action_id(self.owner, self.identity, self.target, self.payload)
        if self.kind == EffectKind.OPERATOR_COMMENT:
            return operator_action_id(self.owner, self.identity, self.target, self.payload)
        if self.kind == EffectKind.PR_BODY_UPDATE:
            return pr_body_action_id(self.owner, self.identity, self.target, self.payload)
        return ""

    @property
    def binding(self) -> dict | None:
        """K10: the comment the operator bound as evidence, or ``None`` (#243)."""
        value = self.precondition.get("binding")
        return dict(value) if isinstance(value, dict) else None

    def binding_to(self, comment_url: str, comment_id: int, body_sha256: str) -> EffectRecord:
        """K10 bound by the operator to one existing comment, digest-pinned (#243).

        The new binding supersedes the last verification's failure, which
        is cleared: the next verification is of this binding.
        """
        if self.kind != EffectKind.OPERATOR_COMMENT or self.stage != Stage.INTENDED:
            raise StateError(f"effect record {self.position} cannot be bound to evidence")
        binding = {"comment_url": comment_url, "comment_id": comment_id, "body_sha256": body_sha256}
        record = replace(self, precondition={**self.precondition, "binding": binding}, reason="")
        return EffectRecord.from_dict(record.to_dict())

    @property
    def authorized(self) -> bool:
        """K9, K12: an approval of exactly this record's action id is recorded (#211, #423)."""
        approved = self.precondition.get("approved_action_id", "")
        return bool(approved) and approved == self.action_id

    def approving(self) -> EffectRecord:
        """K9 or K12 approved by the operator: its recomputed action id recorded (#211, #423)."""
        if (
            self.kind not in (EffectKind.ACCEPTANCE_COMMENT, EffectKind.PR_BODY_UPDATE)
            or self.stage != Stage.INTENDED
        ):
            raise StateError(f"effect record {self.position} cannot be approved")
        record = replace(
            self, precondition={**self.precondition, "approved_action_id": self.action_id}
        )
        return EffectRecord.from_dict(record.to_dict())

    def describe(self) -> str:
        """``<kind> effect <position> on <target>``: names the object, never the payload."""
        target = (
            self.target.get("epic_url")
            or self.target.get("pr_url")
            or self.target.get("issue_url")
            or self.target.get("ref")
            or self.target.get("repository")
        )
        return f"{self.kind.value} effect {self.position} on {target}"


APPEND_KINDS = frozenset({EffectKind.ADOPT_PR, EffectKind.FOLLOW_UP_APPEND})


def unverified_before(records: Sequence[EffectRecord], record: EffectRecord) -> list[EffectRecord]:
    """What the plan ``records`` orders before ``record`` and has not observed."""
    return [r for r in records[: record.position] if r.stage is not Stage.OBSERVED]


def stored_inline_note(note: str) -> str:
    """A planning note of a round's inline review as it is persisted: redacted, then clipped.

    It is saved in the REVIEW completion context
    (:attr:`ReviewContext.inline_notes`) and can quote a GitHub error, so it
    crosses the same boundary as a conflict reason.
    """
    text = redact(note).strip() or "no reason was given"
    if len(text) > MAX_INLINE_NOTE_CHARS:
        text = text[: MAX_INLINE_NOTE_CHARS - 1] + "\u2026"
    return text


def bounded_reason(reason: str) -> str:
    """A conflict reason as it may be persisted: redacted, then clipped at the bound."""
    text = redact(reason or "conflict").strip() or "conflict"
    if len(text) > MAX_CONFLICT_REASON_CHARS:
        text = text[: MAX_CONFLICT_REASON_CHARS - 1] + "\u2026"
    return text


# -- per-kind cross-field checks --------------------------------------------------------


def _same(record: EffectRecord, what: str, *pairs: tuple[object, object, str]) -> None:
    for a, b, name in pairs:
        if a != b:
            _fail(what, f"has a {name} that differs between its identity and its target")


def _marker_claim(kind: MarkerKind, marker: str):  # noqa: ANN202 - the claim type varies
    return scan(kind, marker).claims[0]


def _check_owner_issue_marker(record: EffectRecord, kind: MarkerKind, what: str) -> None:
    claim = _marker_claim(kind, record.identity["marker"])
    issue = getattr(claim, "issue", None)
    if issue is not None and not _same_url(
        issue.canonical, record.owner.issue_url, parse_issue_url
    ):
        _fail(what, "carries a marker for another issue than its owner's")
    # #414: an implementation marker names the run that publishes it, which
    # is the record's own run. Every record of this protocol was planned
    # with its owner named (#637: a marker naming no run was only ever in a
    # record saved before #414, which no file this loader reads holds), so a
    # marker naming none is refused like one naming another run.
    if kind is IMPLEMENTATION and claim.owner_run_id != record.owner.run_id:
        _fail(what, "carries a marker that does not name its owner's run")
    pr = getattr(claim, "pr", None)
    if pr is not None and not _same_url(pr.canonical, record.owner.pr_url, parse_pr_url):
        _fail(what, "carries a marker for another PR than its owner's")


def _check_body_ends_with_marker(record: EffectRecord, marker: str, what: str) -> None:
    if not record.body.endswith(marker):
        _fail(what, "has a payload body that does not end with its identity's marker")


def _check_append(record: EffectRecord, markers: Sequence[str], what: str) -> None:
    block = record.payload["block"]
    tail = APPEND_SEPARATOR + block
    if not record.body.endswith(tail):
        _fail(what, "has a payload that is not its base, the separator and its block")
    base = record.body[: len(record.body) - len(tail)]
    if sha256_text(base) != record.precondition["base_sha256"]:
        _fail(what, "has a payload whose base does not match its recorded base digest")
    for marker in markers:
        if marker not in block:
            _fail(what, "has a block that does not carry its identity's marker")


def _journaled_agent_text(text: str, what: str, check: Callable[[str], str | None]) -> None:
    """Hold the agent's part of a journaled PR text to its rules, or fail (#624).

    ``text`` is what the controller composed: the agent's text, behind the
    controller's verification section when the plan rendered one.
    ``check`` names why a reading of the agent's text is refused, or
    ``None``. Two readings, tried in order, and the record loads when one
    passes:

    - the section and the text beside it (:func:`split_verified_text`), when
      ``text`` opens with a section that is well formed and publishable;
    - ``text`` whole, as the agent's, when it opens with the section's
      heading: a record of protocol 25 planned before #624 (PR #656 R1-F1),
      whose agent text could hold the heading, even at its start.

    The protocol did not change, so nothing in a record says which it is.
    Either way, every byte a resumed write publishes is held to the
    published-content policy: the section by itself, or as part of the text
    ``check`` judges whole. ``check`` applies the journal's rules
    (:func:`~autoforge.result_parser.journaled_pr_body`), which leave out the
    heading rule a result accepted now is held to.
    """
    readings: list[str] = []
    split = split_verified_text(text)
    if split is not None and (
        not split[0] or published_text_problem("verification section", split[0]) is None
    ):
        readings.append(split[1])
    if not readings or readings[0] != text:
        readings.append(text)
    problems = [check(reading) for reading in readings]
    if None not in problems:
        _fail(what, str(problems[0]))


def _pr_body_problem(phase: str) -> Callable[[str], str | None]:
    """K2's and K7's ``check`` for :func:`_journaled_agent_text`: the parser's stored form."""

    def problem(text: str) -> str | None:
        if text != text.strip():
            return "has a PR body that is not in the parser's stored form"
        try:
            journaled_pr_body(text, phase=phase)
        except ControlResultValidationError as exc:
            return f"has an invalid PR body: {exc}"
        return None

    return problem


def _pr_body_update_problem(text: str) -> str | None:
    """K12's ``check`` for :func:`_journaled_agent_text`: the parser's stored form."""
    try:
        if journaled_pr_body_update(text) != text:
            return "has a replacement text that is not in the parser's stored form"
    except ControlResultValidationError as exc:
        return f"has an invalid replacement text: {exc}"
    return None


def _beside_verification(text: str, what: str) -> str:
    """What follows the controller's verification section in K3's ``text`` (#624).

    K3's block is the controller's alone, so it has one reading: a record
    planned before the section existed opens with none and still loads, and
    a block that opens with the heading is a section that must be the
    controller's rendering. A section is held to the published-content
    policy again: a resumed write publishes it with no result between.
    """
    split = split_verified_text(text)
    if split is None:
        _fail(what, "opens with a verification section that is not the controller's rendering")
    section, rest = split
    if section and published_text_problem("verification section", section) is not None:
        _fail(what, "carries a verification section the published-content policy refuses")
    return rest


def _cross_push(record: EffectRecord, what: str) -> None:
    _same(
        record,
        what,
        (record.identity["repository"], record.target["repository"], "repository"),
        (record.identity["ref"], record.target["ref"], "ref"),
    )
    if record.identity["candidate_sha"] != record.payload["sha"]:
        _fail(what, "pushes another SHA than its identity's candidate")
    if record.payload["sha"] == record.precondition["base_sha"]:
        _fail(what, "pushes the base itself; a candidate differs from its base")
    if record.observed is not None and record.observed["sha"] != record.payload["sha"]:
        _fail(what, "is observed at another SHA than its candidate")


def _owner_closing_blocks(record: EffectRecord, repository: str, what: str) -> tuple[str, ...]:
    """The closing blocks of the owner's issue a record may carry, for a PR in ``repository``.

    ``Closes #n`` names issue ``n`` of the PR's own repository, so it is the
    owner's issue only when the PR is in that issue's repository. Its marker
    names the record's own run (#414). A record whose identity holds the
    implementation marker (K2, K3) may carry only the block of that marker,
    so the body and the identity agree on the owner; :func:`_check_owner_issue_marker`
    holds that marker to the record's run.
    """
    if not parse_issue_url(record.owner.issue_url).same_repository(repository):
        _fail(what, "is in another repository than its owner's issue, which 'Closes #n' names")
    if "marker" in record.identity:
        owner = _marker_claim(IMPLEMENTATION, record.identity["marker"]).owner_run_id
        if owner is None:
            _fail(what, "carries a marker that does not name its owner's run")
    else:
        owner = record.owner.run_id
    return (implementation_closing_block(record.owner.issue_url, owner),)


def _cross_implementation_pr(record: EffectRecord, what: str) -> None:
    _same(
        record,
        what,
        (record.identity["repository"], record.target["repository"], "repository"),
        (record.identity["head_branch"], record.target["head"], "head branch"),
    )
    _check_owner_issue_marker(record, IMPLEMENTATION, what)
    _check_body_ends_with_marker(record, record.identity["marker"], what)
    # The payload is the title and body the parser accepted, the body then
    # followed by a blank line and the controller's closing block; both texts
    # get the parser's rules again, the body the journal's
    # (:func:`_journaled_agent_text`), because a resumed create publishes
    # them with no agent result in between. The credential rule over the whole
    # body is the record's redaction invariance.
    tails = [
        APPEND_SEPARATOR + block
        for block in _owner_closing_blocks(record, record.target["repository"], what)
    ]
    tail = next((t for t in tails if record.body.endswith(t)), None)
    if tail is None:
        _fail(
            what,
            "has a payload body that is not its text, a blank line and the closing block "
            "of its owner's issue",
        )
    title = str(record.payload["title"])
    if title != title.strip():
        _fail(what, "has a PR title that is not in the parser's stored form")
    try:
        validate_pr_title(title)
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid PR title: {exc}")
    _journaled_agent_text(
        record.body[: len(record.body) - len(tail)],
        what,
        _pr_body_problem(Phase.ANALYZE_EXECUTE.value),
    )


def _cross_adopt_pr(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["pr_url"], record.target["pr_url"], "PR"))
    _check_owner_issue_marker(record, IMPLEMENTATION, what)
    _check_append(record, (record.identity["marker"],), what)
    # The base is the adopted PR's own body, a human's text the controller
    # keeps as it is; only the block is the controller's: its
    # verification section, when the plan has one (#624), then exactly the
    # closing block of the owner's issue.
    repository = parse_pr_url(record.target["pr_url"]).repository
    closing = _beside_verification(record.payload["block"], what)
    if closing not in _owner_closing_blocks(record, repository, what):
        _fail(what, "has a block that is not the closing block of its owner's issue")
    if record.observed is not None and record.observed["url"] != record.target["pr_url"]:
        _fail(what, "is observed on another PR than its target")


def _cross_owner_takeover(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["pr_url"], record.target["pr_url"], "PR"))
    claim = _marker_claim(IMPLEMENTATION, record.identity["marker"])
    if not _same_url(claim.issue.canonical, record.owner.issue_url, parse_issue_url):
        _fail(what, "carries a marker for another issue than its owner's")
    if claim.owner_run_id != record.owner.run_id:
        _fail(what, "carries a marker that does not name its owner's run")
    if record.owner.pr_url and not _same_url(
        record.target["pr_url"], record.owner.pr_url, parse_pr_url
    ):
        _fail(what, "takes over another PR than the one its owner is bound to")
    found = scan(IMPLEMENTATION, record.body)
    if found.defects or found.claims != (claim,) or record.identity["marker"] not in record.body:
        _fail(what, "has a payload that does not carry exactly its identity's marker")
    if record.precondition["replaced_owner"] == record.owner.run_id:
        _fail(what, "replaces its own run as the owner, which is no takeover")
    if not parse_issue_url(record.owner.issue_url).same_repository(
        parse_pr_url(record.target["pr_url"]).repository
    ):
        _fail(what, "takes over a PR in another repository than its owner's issue")
    if record.observed is not None and record.observed["url"] != record.target["pr_url"]:
        _fail(what, "is observed on another PR than its target")


def _cross_pr_body_update(record: EffectRecord, what: str) -> None:
    """K12 (#423): the run's own PR, exactly the controller's block, then the agent's text.

    The body is split again rather than trusted, because a resumed write
    publishes it with no agent result in between: it must open with the closing
    block of the identity's marker, further controller markers may follow, and
    the rest is the text, which gets the parser's rules again. The text holds no
    marker, so where the markers end is not in doubt.
    """
    _same(record, what, (record.identity["pr_url"], record.target["pr_url"], "PR"))
    if not _same_url(record.target["pr_url"], record.owner.pr_url, parse_pr_url):
        _fail(what, "targets another PR than its owner's; K12 targets the run's own PR")
    issue = parse_issue_url(record.owner.issue_url)
    if not issue.same_repository(parse_pr_url(record.target["pr_url"]).repository):
        _fail(what, "is in another repository than its owner's issue, which 'Closes #n' names")
    claim = _marker_claim(IMPLEMENTATION, record.identity["marker"])
    if claim.key != issue.identity:
        _fail(what, "carries a marker for another issue than its owner's")
    if claim.owner_run_id != record.owner.run_id:
        _fail(what, "carries a marker that does not name its owner's run")
    if "body" not in record.payload and "title" not in record.payload:
        _fail(f"{what}.payload", "replaces neither the body nor the title")
    _cross_pr_title_update(record, what)
    if "body" in record.payload:
        _cross_pr_body_text(record, claim, issue.number, what)
    authorization = record.precondition["authorization"]
    approved = record.precondition["approved_action_id"]
    if approved and approved != record.action_id:
        _fail(f"{what}.precondition.approved_action_id", "is not the record's action id")
    if authorization == AUTHORIZATION_POLICY and not approved:
        _fail(what, "is authorized by policy but records no approved action id")
    if record.attempts and not approved:
        _fail(what, "records an issued attempt without an approval of its action id")
    if record.observed is not None:
        if record.observed["url"] != record.target["pr_url"]:
            _fail(what, "is observed on another PR than its target")
        if record.observed["body_sha256"] != pr_update_body_sha256(record):
            _fail(
                what,
                "is observed with a body digest that is not its payload's, or its base's when "
                "it leaves the body alone",
            )
        if record.observed["title_sha256"] != (
            sha256_text(record.title) if "title" in record.payload else ""
        ):
            _fail(what, "is observed with a title digest that is not its payload's")


def _cross_pr_title_update(record: EffectRecord, what: str) -> None:
    """K12's title (#643): the parser's stored form, and a base digest exactly when replaced."""
    replaced = "title" in record.payload
    if replaced != bool(record.precondition["base_title_sha256"]):
        _fail(
            f"{what}.precondition.base_title_sha256",
            "is set exactly when the record replaces the title",
        )
    if not replaced:
        return
    try:
        if validate_pr_title_update(record.title) != record.title:
            _fail(what, "has a replacement title that is not in the parser's stored form")
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid replacement title: {exc}")


def _cross_pr_body_text(record: EffectRecord, claim: Any, number: int, what: str) -> None:
    """K12's body (#423): exactly the controller's block, then the agent's text."""
    closing = f"Closes #{number}{APPEND_SEPARATOR}{record.identity['marker']}"
    if not record.body.startswith(closing):
        _fail(what, "has a payload body that does not open with the controller's closing block")
    rest = record.body[len(closing) :]
    while rest.startswith(APPEND_SEPARATOR):
        opening = AGENT_MARKER_OPEN_RE.match(rest, len(APPEND_SEPARATOR))
        if opening is None:
            break
        end = rest.find("-->", opening.end())
        if end < 0:
            _fail(what, "has a controller marker that never closes before the replacement text")
        rest = rest[end + len("-->") :]
    if not rest.startswith(APPEND_SEPARATOR):
        _fail(what, "has a payload body with no replacement text after the controller's block")
    _journaled_agent_text(rest[len(APPEND_SEPARATOR) :], what, _pr_body_update_problem)
    found = scan(IMPLEMENTATION, record.body)
    if found.defects or found.claims != (claim,):
        _fail(what, "has a payload that does not carry exactly its identity's marker")


def _cross_review_comment(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["pr_url"], record.target["pr_url"], "PR"))
    if not _same_url(record.target["pr_url"], record.owner.pr_url, parse_pr_url):
        _fail(what, "targets another PR than its owner's")
    # The review marker names a revision, not a PR: the comment is bound to its
    # PR by where it is posted, which the two checks above pin to the owner's.
    claim = _marker_claim(REVIEW, record.identity["marker"])
    if claim.reviewed_base_ref is None or claim.reviewed_merge_base_sha is None:
        _fail(what, "carries a review marker without the base it reviewed, which no round binds")
    _check_body_ends_with_marker(record, record.identity["marker"], what)
    # The rest of the body is checked where its source is: the REVIEW
    # completion context saved with it must render exactly this body from
    # fields that pass the parser's rules (ReviewContext.from_dict).
    if record.observed is not None and not parse_comment_url(record.observed["url"]).on(
        parse_pr_url(record.target["pr_url"])
    ):
        _fail(what, "is observed on another PR than its target")


def _cross_review_inline(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["pr_url"], record.target["pr_url"], "PR"))
    if not _same_url(record.target["pr_url"], record.owner.pr_url, parse_pr_url):
        _fail(what, "targets another PR than its owner's")
    claim = _marker_claim(REVIEW_INLINE, record.identity["marker"])
    if record.target["commit_id"] != claim.reviewed_head_sha:
        _fail(what, "pins its comments to another commit than its marker's reviewed HEAD")
    _check_body_ends_with_marker(record, record.identity["marker"], what)
    ids = tuple(c["finding_id"] for c in record.payload["comments"])
    if ids != claim.finding_ids:
        _fail(what, "carries comments for other findings than its marker names")
    # The bodies are checked where their source is: the REVIEW context saved
    # with the record must render exactly these comments (ReviewContext).
    if record.observed is not None:
        review = parse_review_url(record.observed["url"])
        if not review.on(parse_pr_url(record.target["pr_url"])):
            _fail(what, "is observed on another PR than its target")
        if review.review_id != record.observed["review_id"]:
            _fail(what, "is observed with a review id its URL does not carry")


def _cross_review_thread_resolve(record: EffectRecord, what: str) -> None:
    _same(
        record,
        what,
        (record.identity["pr_url"], record.target["pr_url"], "PR"),
        (record.identity["thread_id"], record.target["thread_id"], "thread"),
    )
    if not _same_url(record.target["pr_url"], record.owner.pr_url, parse_pr_url):
        _fail(what, "targets another PR than its owner's")
    if record.observed is not None and record.observed["thread_id"] != record.target["thread_id"]:
        _fail(what, "is observed on another thread than its target")


def _cross_follow_up_issue(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["repository"], record.target["repository"], "repo"))
    _check_owner_issue_marker(record, FOLLOW_UP, what)
    _check_body_ends_with_marker(record, record.identity["marker"], what)
    if not parse_pr_url(record.owner.pr_url).same_repository(record.target["repository"]):
        _fail(what, "creates a follow-up issue in another repository than its owner's PR")
    # The payload is the title and body the parser accepted, the body then
    # followed by the controller's reference to the PR and finding and the
    # marker (#163); both texts get the parser's rules again, because a
    # resumed create publishes them with no agent result in between.
    claim = _marker_claim(FOLLOW_UP, record.identity["marker"])
    tail = (
        f"{APPEND_SEPARATOR}{follow_up_reference(record.owner.pr_url, claim.finding_id)}"
        f"{APPEND_SEPARATOR}{record.identity['marker']}"
    )
    if not record.body.endswith(tail):
        _fail(
            what,
            "has a payload body that is not its text, the controller's reference to its PR "
            "and finding, and its marker",
        )
    text = record.body[: len(record.body) - len(tail)]
    for key, value, validate in (
        ("title", str(record.payload["title"]), validate_follow_up_title),
        ("body", text, validate_follow_up_body),
    ):
        if value != value.strip():
            _fail(what, f"has a follow-up {key} that is not in the parser's stored form")
        try:
            validate(value)
        except ControlResultValidationError as exc:
            _fail(what, f"has an invalid follow-up {key}: {exc}")


def _cross_follow_up_append(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["issue_url"], record.target["issue_url"], "issue"))
    for marker in record.identity["markers"]:
        claim = _marker_claim(FOLLOW_UP, marker)
        if not _same_url(claim.pr.canonical, record.owner.pr_url, parse_pr_url):
            _fail(what, "carries a follow-up marker for another PR than its owner's")
    if record.payload["block"] != "\n".join(record.identity["markers"]):
        _fail(what, "has a block that is not its markers, one per line in plan order")
    _check_append(record, record.identity["markers"], what)
    if _same_url(record.target["issue_url"], record.owner.issue_url, parse_issue_url):
        _fail(what, "appends to the current issue, which is never a follow-up")
    if record.observed is not None and record.observed["url"] != record.target["issue_url"]:
        _fail(what, "is observed on another issue than its target")


def _cross_replacement_pr(record: EffectRecord, what: str) -> None:
    _same(
        record,
        what,
        (record.identity["repository"], record.target["repository"], "repository"),
        (record.identity["head_branch"], record.target["head"], "head branch"),
    )
    attestation = scan_replan_markers(record.identity["transaction_marker"]).attestations[0]
    if attestation.transaction_id != record.owner.transaction_id:
        _fail(what, "carries the marker of another replan transaction than its owner's")
    if not attestation.tests_passed:
        _fail(what, "carries a marker attesting failed tests, which is never published")
    _check_body_ends_with_marker(record, record.identity["transaction_marker"], what)
    # The payload is the title and body the parser accepted, the body then
    # followed by the controller's closing block and transaction marker
    # (#164); both texts get the parser's rules again, the body the
    # journal's (:func:`_journaled_agent_text`), because a resumed create
    # publishes them with no agent result in between.
    tails = [
        APPEND_SEPARATOR + block + APPEND_SEPARATOR + record.identity["transaction_marker"]
        for block in _owner_closing_blocks(record, record.target["repository"], what)
    ]
    tail = next((t for t in tails if record.body.endswith(t)), None)
    if tail is None:
        _fail(
            what,
            "has a payload body that is not its text, the closing block of its owner's issue "
            "and its transaction marker",
        )
    title = str(record.payload["title"])
    if title != title.strip():
        _fail(what, "has a PR title that is not in the parser's stored form")
    try:
        validate_pr_title(title, phase=Phase.REPLAN_REEXECUTE.value)
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid PR title: {exc}")
    _journaled_agent_text(
        record.body[: len(record.body) - len(tail)],
        what,
        _pr_body_problem(Phase.REPLAN_REEXECUTE.value),
    )
    if record.observed is not None and not parse_pr_url(record.observed["url"]).same_repository(
        record.target["repository"]
    ):
        _fail(what, "is observed in another repository than its target")


def _cross_progress_comment(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["epic_url"], record.target["epic_url"], "EPIC"))
    _check_owner_issue_marker(record, PROGRESS, what)
    _check_body_ends_with_marker(record, record.identity["marker"], what)
    # The payload is the progress text the parser accepted and the marker
    # (``progress_comment_body``); the text gets the parser's rules again,
    # because a resumed write publishes it with no agent result in between.
    tail = APPEND_SEPARATOR + record.identity["marker"]
    if not record.body.endswith(tail):
        _fail(what, "has a payload body that is not its progress text, a blank line and its marker")
    try:
        validate_progress_text(record.body[: len(record.body) - len(tail)])
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid progress text: {exc}")
    if record.observed is not None and not parse_comment_url(record.observed["url"]).on(
        parse_issue_url(record.target["epic_url"])
    ):
        _fail(what, "is observed on another issue than its EPIC")


def _cross_recovery_audit_comment(record: EffectRecord, what: str) -> None:
    """K13 (#434): on the owner's PR, or its issue without one; the owner's run and issue."""
    _same(record, what, (record.identity["target_url"], record.target["target_url"], "target"))
    target = record.target["target_url"]
    owner = record.owner
    expected = owner.pr_url or owner.issue_url
    if target != expected:
        _fail(
            what,
            "is posted on another object than its owner's PR (or, without one, its issue)",
        )
    _check_owner_issue_marker(record, RECOVERY_AUDIT, what)
    claim = _marker_claim(RECOVERY_AUDIT, record.identity["marker"])
    if claim.run_id != owner.run_id:
        _fail(what, "carries a marker of another run than its owner's")
    tail = APPEND_SEPARATOR + record.identity["marker"]
    if not record.body.endswith(tail) or not record.body[: len(record.body) - len(tail)].strip():
        _fail(what, "has a payload body that is not its audit text, a blank line and its marker")
    parent = _issue_or_pr_ref(target)
    if record.observed is not None and not parse_comment_url(record.observed["url"]).on(parent):
        _fail(what, "is observed on another object than its target")


def acceptance_action_id(owner: EffectOwner, identity: dict, target: dict, payload: dict) -> str:
    """The id of one acceptance action (#211): ``A-`` and 16 hex digits.

    The SHA-256 of a canonical encoding of the record's owner, identity,
    target and payload, so it names exactly one write of exactly these
    bytes to exactly this issue, for this run's FIX of this PR. It is
    recomputed whenever it is shown or used, never read as authority: an
    approval stores the id it approved, and a record whose stored approval
    is not its recomputed id fails to load.
    """
    return "A-" + _action_digest(owner, identity, target, payload)


def operator_action_id(owner: EffectOwner, identity: dict, target: dict, payload: dict) -> str:
    """The id of one operator action (K10, #243): ``X-`` and 16 hex digits.

    Computed as :func:`acceptance_action_id` is, over the same four parts
    (the binding is a precondition and never changes the id), and never
    stored as authority. Its prefix never matches ``--approve-action``.
    """
    return "X-" + _action_digest(owner, identity, target, payload)


def pr_body_action_id(owner: EffectOwner, identity: dict, target: dict, payload: dict) -> str:
    """The id of one PR body update (K12, #423): ``B-`` and 16 hex digits.

    Computed as :func:`acceptance_action_id` is, over the same four parts: it
    names exactly these bytes on exactly this PR, for this run's FIX of it,
    and is recomputed whenever it is shown or used, never read as authority.
    """
    return "B-" + _action_digest(owner, identity, target, payload)


def _action_digest(owner: EffectOwner, identity: dict, target: dict, payload: dict) -> str:
    canonical = json.dumps(
        {
            "owner": owner.to_dict(),
            "identity": identity,
            "target": target,
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:16]


def _cross_acceptance_comment(record: EffectRecord, what: str) -> None:
    _same(record, what, (record.identity["issue_url"], record.target["issue_url"], "issue"))
    if not _same_url(record.target["issue_url"], record.owner.issue_url, parse_issue_url):
        _fail(what, "comments on another issue than its owner's; K9 targets the run's issue")
    _check_owner_issue_marker(record, ACCEPTANCE, what)
    claim = _marker_claim(ACCEPTANCE, record.identity["marker"])
    # The payload is the controller's header, the text the parser accepted
    # and the marker (``acceptance_comment_body``); the text gets the
    # parser's rules again, because a resumed write publishes it with no
    # agent result in between.
    head = (
        acceptance_comment_header(
            record.owner.issue_url, record.owner.pr_url, claim.round, claim.finding_id
        )
        + APPEND_SEPARATOR
    )
    tail = APPEND_SEPARATOR + record.identity["marker"]
    body = record.body
    if not body.startswith(head) or not body.endswith(tail) or len(body) < len(head) + len(tail):
        _fail(
            what,
            "has a payload body that is not the controller's header, its text and its marker",
        )
    text = body[len(head) : len(body) - len(tail)]
    if text != text.strip():
        _fail(what, "has an acceptance text that is not in the parser's stored form")
    try:
        validate_acceptance_body(text)
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid acceptance text: {exc}")
    if body != acceptance_comment_body(
        text, record.owner.issue_url, record.owner.pr_url, claim.round, claim.finding_id
    ):
        _fail(what, "has a payload body that is not the controller's rendering of its text")
    authorization = record.precondition["authorization"]
    approved = record.precondition["approved_action_id"]
    if approved and approved != record.action_id:
        # An approval names the bytes and the target it approved: one that
        # is not this record's id approved something else.
        _fail(f"{what}.precondition.approved_action_id", "is not the record's action id")
    if authorization == AUTHORIZATION_POLICY and not approved:
        _fail(what, "is authorized by policy but records no approved action id")
    if record.attempts and not approved:
        _fail(what, "records an issued attempt without an approval of its action id")
    if record.observed is not None and not parse_comment_url(record.observed["url"]).on(
        parse_issue_url(record.target["issue_url"])
    ):
        _fail(what, "is observed on another issue than its target")


def _cross_operator_comment(record: EffectRecord, what: str) -> None:
    """K10 (#243): never attempted, a target of the owner's repository, the rendered payload."""
    if record.stage == Stage.ATTEMPTED or record.attempts != 0:
        _fail(
            what,
            "is an operator-performed operator_comment that records an attempt; the "
            "controller never issues it",
        )
    _same(record, what, (record.identity["issue_url"], record.target["issue_url"], "issue"))
    target_url = record.target["issue_url"]
    owner_issue = parse_issue_url(record.owner.issue_url)
    if _same_url(target_url, record.owner.issue_url, parse_issue_url):
        _fail(what, "targets its owner's own issue; an operator comment is for another issue")
    if not parse_issue_url(target_url).same_repository(owner_issue.repository):
        _fail(what, "targets an issue outside its owner's repository")
    if not record.owner.pr_url:
        _fail(what, "has an owner without a PR; an operator comment belongs to a PR's FIX")
    if parse_issue_url(target_url).number == parse_pr_url(record.owner.pr_url).number:
        # Issues and PRs share one number space in a repository.
        _fail(what, "targets its owner's PR; an operator comment is for another issue")
    _check_owner_issue_marker(record, OPERATOR_COMMENT, what)
    claim = _marker_claim(OPERATOR_COMMENT, record.identity["marker"])
    if claim.target.canonical != target_url:
        _fail(what, "carries a marker whose target is not its target")
    # The payload is the controller's header, the text the parser accepted
    # and the marker (``operator_comment_body``); the text gets the parser's
    # rules again, link rule included, because it is offered to the operator
    # with no agent result in between.
    head = (
        operator_comment_header(
            record.owner.issue_url, record.owner.pr_url, claim.round, claim.finding_id, target_url
        )
        + APPEND_SEPARATOR
    )
    tail = APPEND_SEPARATOR + record.identity["marker"]
    body = record.body
    if not body.startswith(head) or not body.endswith(tail) or len(body) < len(head) + len(tail):
        _fail(
            what,
            "has a payload body that is not the controller's header, its text and its marker",
        )
    text = body[len(head) : len(body) - len(tail)]
    if text != text.strip():
        _fail(what, "has an operator text that is not in the parser's stored form")
    try:
        validate_operator_comment_body(text, repository=owner_issue.repository)
    except ControlResultValidationError as exc:
        _fail(what, f"has an invalid operator text: {exc}")
    if body != operator_comment_body(
        text, record.owner.issue_url, record.owner.pr_url, claim.round, claim.finding_id, target_url
    ):
        _fail(what, "has a payload body that is not the controller's rendering of its text")
    target_ref = parse_issue_url(target_url)
    binding = record.binding
    if binding is not None and not parse_comment_url(binding["comment_url"]).on(target_ref):
        _fail(f"{what}.precondition.binding", "names a comment on another issue than its target")
    observed = record.observed
    if observed is not None:
        ref = parse_comment_url(observed["url"])
        if not ref.on(target_ref):
            _fail(what, "is observed on another issue than its target")
        if ref.comment_id != observed["comment_id"]:
            _fail(f"{what}.observed", "names another comment id than its URL's")
        if observed["evidence"] == EVIDENCE_EXACT:
            if observed["body_sha256"] != sha256_text(record.body):
                _fail(f"{what}.observed", "is exact evidence whose digest is not the payload's")
        elif binding is None or (
            binding["comment_id"] != observed["comment_id"]
            or binding["body_sha256"] != observed["body_sha256"]
        ):
            _fail(f"{what}.observed", "is bound evidence that is not the recorded binding")


_CROSS_CHECKS: Mapping[EffectKind, Callable[[EffectRecord, str], None]] = {
    EffectKind.PUSH: _cross_push,
    EffectKind.IMPLEMENTATION_PR: _cross_implementation_pr,
    EffectKind.ADOPT_PR: _cross_adopt_pr,
    EffectKind.OWNER_TAKEOVER: _cross_owner_takeover,
    EffectKind.REVIEW_COMMENT: _cross_review_comment,
    EffectKind.FOLLOW_UP_ISSUE: _cross_follow_up_issue,
    EffectKind.FOLLOW_UP_APPEND: _cross_follow_up_append,
    EffectKind.REPLACEMENT_PR: _cross_replacement_pr,
    EffectKind.PROGRESS_COMMENT: _cross_progress_comment,
    EffectKind.ACCEPTANCE_COMMENT: _cross_acceptance_comment,
    EffectKind.OPERATOR_COMMENT: _cross_operator_comment,
    EffectKind.PR_BODY_UPDATE: _cross_pr_body_update,
    EffectKind.RECOVERY_AUDIT_COMMENT: _cross_recovery_audit_comment,
    EffectKind.REVIEW_INLINE: _cross_review_inline,
    EffectKind.REVIEW_THREAD_RESOLVE: _cross_review_thread_resolve,
}


def payload_chars(records: Sequence[EffectRecord]) -> int:
    """The payload characters D2.4's total bound counts for ``records``."""
    return sum(len(v) for r in records for v in r.payload.values() if isinstance(v, str))


def _is_takeover(raw: object) -> bool:
    """Whether a raw record says it is K11, before it is parsed (PR #460 R1-F1)."""
    return isinstance(raw, dict) and raw.get("kind") == EffectKind.OWNER_TAKEOVER.value


def load_records(raw: object, binding: Binding) -> tuple[EffectRecord, ...]:
    """The persisted plan, validated: positions in order, one owner, D2.4's bounds."""
    if not isinstance(raw, list):
        _fail("effect_records", f"must be a list, got {type(raw).__name__}")
    bound = MAX_EFFECTS_PER_PLAN + (1 if raw and _is_takeover(raw[-1]) else 0)
    if len(raw) > bound:
        _fail("effect_records", f"holds {len(raw)} records, over {bound}")
    records = tuple(
        EffectRecord.from_dict(item, f"effect_records[{i}]") for i, item in enumerate(raw)
    )
    for i, record in enumerate(records):
        if record.kind in JOURNAL_ONLY_KINDS:
            # #434: an audit comment belongs to the recovery journal, never to
            # a phase's plan, whose completion it would hold up or join.
            _fail(f"effect_records[{i}]", f"is a {record.kind.value} effect, which no plan holds")
    takeovers = [r.position for r in records if r.kind == EffectKind.OWNER_TAKEOVER]
    if len(takeovers) > 1:
        _fail("effect_records", "plans more than one takeover")
    if takeovers and takeovers[0] != len(records) - 1:
        # K11 (#414): the takeover precedes nothing of a plan; one appended to
        # a REVIEW or FIX plan is completed before it (PR #460 R1-F1).
        _fail("effect_records", "plans a takeover before another effect")
    if len(records) - len(takeovers) > MAX_EFFECTS_PER_PLAN:
        _fail(
            "effect_records",
            f"plans {len(records) - len(takeovers)} effects, over {MAX_EFFECTS_PER_PLAN}",
        )
    for i, record in enumerate(records):
        if record.position != i:
            _fail(f"effect_records[{i}]", f"is at position {record.position}, not {i}")
        if record.owner != records[0].owner:
            _fail(f"effect_records[{i}]", "has another owner than the plan's first record")
        record.owner.check(binding, f"effect_records[{i}]")
    if sum(1 for r in records if r.kind == EffectKind.PUSH) > 1:
        _fail("effect_records", "plans more than one push")
    acceptance = [r.position for r in records if r.kind == EffectKind.ACCEPTANCE_COMMENT]
    if len(acceptance) > MAX_ACCEPTANCE_ACTIONS_PER_FIX:
        _fail("effect_records", "plans more than one acceptance comment")
    if acceptance and acceptance[0] != 0:
        # K9 first (#211): nothing else of the plan is sent before the one
        # write that may wait for an operator.
        _fail("effect_records", "plans an acceptance comment after another effect")
    operator = [r.position for r in records if r.kind == EffectKind.OPERATOR_COMMENT]
    if operator and acceptance:
        _fail("effect_records", "plans an acceptance comment and operator comments together")
    if len(operator) > MAX_OPERATOR_ACTIONS_PER_FIX:
        _fail(
            "effect_records",
            f"plans {len(operator)} operator comments, over {MAX_OPERATOR_ACTIONS_PER_FIX}",
        )
    if operator != list(range(len(operator))):
        # K10 is the plan's prefix (#243): nothing the controller sends
        # precedes an action the operator may still decline.
        _fail("effect_records", "plans an operator comment after another effect")
    updates = [r.position for r in records if r.kind == EffectKind.PR_BODY_UPDATE]
    if len(updates) > 1:
        _fail("effect_records", "plans more than one PR body update")
    if updates and updates[0] != len(acceptance) + len(operator):
        # K12 right after the K9 or K10 prefix (#423): the one write that may
        # still wait for an operator precedes every follow-up write and the
        # push, so nothing that cannot be withdrawn goes out before it.
        _fail("effect_records", "plans a PR body update after a follow-up write or the push")
    # By claim key, not marker text: GitHub names owners and repositories
    # case-insensitively, and the key folds that case.
    keys = [scan(OPERATOR_COMMENT, records[i].marker).claims[0].key for i in operator]
    if len(set(keys)) != len(keys):
        _fail("effect_records", "plans two operator comments with one identity")
    # One comment verifies one action (PR #254 R2-F1): verification never
    # observes a comment another record of the plan was observed on.
    consumed: dict[int, int] = {}
    for i in operator:
        if records[i].stage is not Stage.OBSERVED:
            continue
        cid = int((records[i].observed or {})["comment_id"])
        if cid in consumed:
            _fail(
                "effect_records",
                f"verifies the operator comments at positions {consumed[cid]} and {i} with one "
                "comment",
            )
        consumed[cid] = i
    return records


# -- the entry observation (D4.4) -----------------------------------------------------

# K10's allowed targets (#243): the issues the run's issue body references
# (at most ``MAX_LISTED_ISSUES``, as the EPIC reads them) and the run's EPIC.
MAX_OPERATOR_TARGETS = MAX_LISTED_ISSUES + 1
_OPERATOR_TARGET_KEYS = ("numbers", "allowed_by", "issue_body_sha256")


@dataclass(frozen=True)
class OperatorTargets:
    """The issues a FIX entry allows operator comments on, read once at entry (#243).

    ``numbers`` are issue numbers of the run's repository in order of first
    mention in the run's issue body, then the EPIC; ``allowed_by`` names why
    each is allowed (``issue_body`` and/or ``epic``); ``issue_body_sha256``
    is the digest of the body they were read from. The prompt's target list
    is rendered from this, and the result is validated against it, so an
    issue-body edit during the fixer run cannot make the two disagree.
    """

    numbers: tuple[int, ...]
    allowed_by: Mapping[int, tuple[str, ...]]
    issue_body_sha256: str

    @classmethod
    def from_dict(cls, raw: object, what: str) -> OperatorTargets:
        data = _exact(raw, _OPERATOR_TARGET_KEYS, what)
        numbers = data["numbers"]
        if not isinstance(numbers, list) or len(numbers) > MAX_OPERATOR_TARGETS:
            _fail(f"{what}.numbers", f"must be a list of at most {MAX_OPERATOR_TARGETS} numbers")
        for i, n in enumerate(numbers):
            _number(n, f"{what}.numbers[{i}]")
        if len(set(numbers)) != len(numbers):
            _fail(f"{what}.numbers", "repeats a number")
        allowed = data["allowed_by"]
        if not isinstance(allowed, dict) or sorted(allowed) != sorted(str(n) for n in numbers):
            _fail(f"{what}.allowed_by", "must name exactly the numbers, each by its decimal text")
        for key, value in allowed.items():
            _allowed_by(value, f"{what}.allowed_by[{key}]")
        if sum(1 for v in allowed.values() if ALLOWED_BY_EPIC in v) > 1:
            _fail(f"{what}.allowed_by", "names more than one EPIC")
        _digest(data["issue_body_sha256"], f"{what}.issue_body_sha256")
        return cls(
            tuple(numbers),
            {n: tuple(allowed[str(n)]) for n in numbers},
            data["issue_body_sha256"],
        )

    def to_dict(self) -> dict:
        return {
            "numbers": list(self.numbers),
            "allowed_by": {str(n): list(self.allowed_by[n]) for n in self.numbers},
            "issue_body_sha256": self.issue_body_sha256,
        }


@dataclass(frozen=True)
class EntryObservation:
    """What a publishing phase read before its first launch, kind-neutral (D4.4).

    ``refs`` maps a ``refs/heads/...`` ref to its head SHA, or ``None`` when
    the ref was absent. ``objects`` maps a marker (the identity text) to the
    one object that carried it, or ``None`` when none did. ``prs`` maps a
    ref of ``refs`` whose PRs were read to the one open PR of the repository
    headed at it, or ``None`` when there was none: the PR a phase may adopt
    carries no marker yet, so it is recorded by its branch (#161, ADR 0004
    K3). A ref missing from ``prs`` had its PRs not read, which is not "no
    PR": a phase that needs the answer fails where it uses it. ``prs`` is
    stored only when it is not empty, so an observation that read no PR
    (every phase but ``ANALYZE_EXECUTE``) is stored as before it existed.
    ``operator_targets`` (FIX only, #243) is the allowed set of K10 targets
    read at entry, or ``None`` when the run offers no operator action
    (``safety.acceptance_actions: off``, or an entry observed under protocol
    10); it is stored only when set. ``pr_body_sha256`` (FIX only, #423) is the
    digest of the PR body as GitHub held it before the launch, when this entry
    offers a K12 update of it, and "" when it does not; stored only when set.
    It is what a replacement written from that body is bound to, so an edit
    made while the fixer ran is never written over. ``pr_title_sha256`` (#643)
    is the digest of the PR's title read with that body, stored exactly when
    ``pr_body_sha256`` is: what a replacement title is bound to. It is ""
    when the entry could not read the title exactly (PR #653 R3-F1): the
    description is then offered without the title.
    """

    phase: Phase
    issue_url: str
    pr_url: str
    refs: Mapping[str, str | None]
    base_sha: str | None
    objects: Mapping[str, str | None]
    prs: Mapping[str, str | None] = field(default_factory=dict)
    operator_targets: OperatorTargets | None = None
    pr_body_sha256: str = ""
    pr_title_sha256: str = ""

    _KEYS = ("phase", "issue_url", "pr_url", "refs", "base_sha", "objects")
    _OPTIONAL_KEYS = ("prs", "operator_targets", "pr_body_sha256", "pr_title_sha256")

    @classmethod
    def from_dict(cls, raw: object, binding: Binding) -> EntryObservation:
        what = "entry_observation"
        data = _exact(raw, cls._KEYS, what, cls._OPTIONAL_KEYS)
        phase_text = _str(data["phase"], f"{what}.phase", 64)
        try:
            phase = Phase(phase_text)
        except ValueError:
            _fail(f"{what}.phase", f"is not a phase: {phase_text!r}")
        binding.check_phase(phase, what)
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        pr_url = _str(data["pr_url"], f"{what}.pr_url", MAX_URL_CHARS)
        if pr_url:
            _pr_url(pr_url, f"{what}.pr_url")
        binding.check_pr(pr_url, what)
        refs = data["refs"]
        if not isinstance(refs, dict) or len(refs) > MAX_OBSERVED_REFS:
            _fail(f"{what}.refs", f"must be an object of at most {MAX_OBSERVED_REFS} refs")
        for ref, sha in refs.items():
            _ref(ref, f"{what}.refs key")
            _opt_sha(sha, f"{what}.refs[{ref}]")
        _opt_sha(data["base_sha"], f"{what}.base_sha")
        objects = data["objects"]
        if not isinstance(objects, dict) or len(objects) > MAX_OBSERVED_OBJECTS:
            _fail(f"{what}.objects", f"must be an object of at most {MAX_OBSERVED_OBJECTS}")
        for key, url in objects.items():
            _observed_identity(key, f"{what}.objects key")
            if url is not None:
                _object_url(url, f"{what}.objects value")
                if phase == Phase.UPDATE_EPIC:
                    # #637: an UPDATE_EPIC entry reads whether a progress
                    # comment carries its marker and launches only when none
                    # does (D9.7). One recorded here was adopted from an
                    # agent of the contract before controller publication,
                    # which only a file of an older protocol could hold.
                    _fail(
                        f"{what}.objects",
                        "records a progress comment at an UPDATE_EPIC entry, which launches "
                        "only when none carries its marker",
                    )
        prs = data.get("prs", {})
        if not isinstance(prs, dict) or len(prs) > MAX_OBSERVED_REFS or ("prs" in data and not prs):
            _fail(
                f"{what}.prs",
                f"must be a non-empty object of at most {MAX_OBSERVED_REFS} refs when stored",
            )
        for ref, url in prs.items():
            _ref(ref, f"{what}.prs key")
            if ref not in refs:
                _fail(f"{what}.prs", f"records a PR on {ref}, a ref the observation did not read")
            if url is not None:
                _pr_url(url, f"{what}.prs[{ref}]")
        targets = None
        if "operator_targets" in data:
            if phase != Phase.FIX:
                _fail(f"{what}.operator_targets", "is recorded by a FIX entry only")
            targets = OperatorTargets.from_dict(
                data["operator_targets"], f"{what}.operator_targets"
            )
            issue = parse_issue_url(data["issue_url"])
            if issue.number in targets.numbers or (
                pr_url and parse_pr_url(pr_url).number in targets.numbers
            ):
                _fail(f"{what}.operator_targets", "allows the run's own issue or PR")
        body_digest = ""
        if "pr_body_sha256" in data:
            if phase != Phase.FIX or not pr_url:
                _fail(f"{what}.pr_body_sha256", "is recorded by a FIX entry of a PR only")
            _digest(data["pr_body_sha256"], f"{what}.pr_body_sha256")
            body_digest = data["pr_body_sha256"]
        if ("pr_title_sha256" in data) != bool(body_digest):
            _fail(f"{what}.pr_title_sha256", "is recorded exactly with pr_body_sha256")
        title_digest = ""
        if "pr_title_sha256" in data:
            # "" records a title the entry could not read exactly: not offered.
            _digest_or_empty(data["pr_title_sha256"], f"{what}.pr_title_sha256")
            title_digest = data["pr_title_sha256"]
        return cls(
            phase,
            data["issue_url"],
            pr_url,
            dict(refs),
            data["base_sha"],
            dict(objects),
            dict(prs),
            targets,
            body_digest,
            title_digest,
        )

    def to_dict(self) -> dict:
        data = {
            "phase": self.phase.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "refs": dict(self.refs),
            "base_sha": self.base_sha,
            "objects": dict(self.objects),
        }
        if self.prs:
            data["prs"] = dict(self.prs)
        if self.operator_targets is not None:
            data["operator_targets"] = self.operator_targets.to_dict()
        if self.pr_body_sha256:
            data["pr_body_sha256"] = self.pr_body_sha256
            data["pr_title_sha256"] = self.pr_title_sha256
        return data


def _observed_identity(value: object, what: str) -> None:
    text = _str(value, what, MAX_OBSERVED_KEY_CHARS)
    for kind in (IMPLEMENTATION, REVIEW, PROGRESS, FOLLOW_UP):
        if kind.pattern.fullmatch(text):
            _marker_of(kind)(text, what)
            return
    if REPLAN_MARKER_RE.fullmatch(text):
        _replan_marker(text, what)
        return
    _fail(what, "must be one controller marker (an identity)")


# -- completion contexts (D4.6) -------------------------------------------------------

# Per-key overhead counted for each stored value: the key, quotes and
# punctuation of its JSON form, generously.
_KEY_OVERHEAD = 64


def _context_header(raw: object, keys: Sequence[str], binding: Binding, phase: Phase) -> dict:
    what = f"{phase.value} completion context"
    data = _exact(raw, ("phase", *keys), what)
    if data["phase"] != phase.value:
        _fail(f"{what}.phase", f"must be {phase.value}")
    binding.check_phase(phase, what)
    return data


@dataclass(frozen=True)
class AnalyzeContext:
    """``ANALYZE_EXECUTE``: no result data; completion persists K1's and K2's/K3's results.

    The plan saved with it is the operator's takeover (K11) alone, or the
    push (K1) at position 0, then either the
    implementation PR (K2) on the pushed branch or the adoption (K3), and the
    push is the one the entry observation explains: its base is the
    observed default-branch head and its expected old value the observed
    head of its ref (#161). So is the PR: the observation read the PRs on
    the pushed ref, a create follows an observation of none there onto the
    default branch the observation read (its ref, at the base), and an
    adoption targets the very PR it recorded (ADR 0004 K2, K3), so a PR
    that appeared or changed after the entry is never adopted from a plan.
    """

    issue_url: str

    PHASE = Phase.ANALYZE_EXECUTE
    STORED_BOUND = MAX_URL_CHARS + 2 * _KEY_OVERHEAD

    @classmethod
    def from_dict(
        cls,
        raw: object,
        binding: Binding,
        *,
        records: Sequence[EffectRecord] = (),
        observation: EntryObservation | None = None,
        **_: object,
    ) -> AnalyzeContext:
        what = "ANALYZE_EXECUTE completion context"
        data = _context_header(raw, ("issue_url",), binding, cls.PHASE)
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        kinds = [r.kind for r in records]
        if kinds == [EffectKind.OWNER_TAKEOVER]:
            # K11 (#414): the operator's takeover is planned by 'unblock
            # --take-over' from its own read of the PR, not from an entry
            # observation; completing it binds the PR (ADR 0004 D9.4a).
            if observation is not None:
                _fail(what, "is a takeover saved with an entry observation")
            return cls(data["issue_url"])
        if kinds not in (
            [EffectKind.PUSH, EffectKind.IMPLEMENTATION_PR],
            [EffectKind.PUSH, EffectKind.ADOPT_PR],
        ):
            _fail(what, "must be saved with a push then a PR create or adoption")
        if observation is None:
            _fail(what, "must be saved with the entry observation it is checked against")
        push = records[0]
        ref = push.target["ref"]
        if ref not in observation.refs:
            _fail(what, "pushes a ref the entry observation did not read")
        if push.precondition["expected_old"] != observation.refs[ref]:
            _fail(what, "pushes over another head than the entry observed on its ref")
        if push.precondition["base_sha"] != observation.base_sha:
            _fail(what, "pushes a candidate checked against another base than the entry read")
        second = records[1]
        if second.kind is EffectKind.IMPLEMENTATION_PR and (
            "refs/heads/" + str(second.target["head"]) != ref
        ):
            _fail(what, "opens its PR from another branch than the one it pushes")
        if second.kind is EffectKind.IMPLEMENTATION_PR:
            base_ref = "refs/heads/" + str(second.target["base"])
            if (
                base_ref == ref
                or base_ref not in observation.refs
                or observation.refs[base_ref] != observation.base_sha
            ):
                _fail(
                    what, "opens its PR onto another branch than the default branch the entry read"
                )
        if ref not in observation.prs:
            _fail(what, "is saved with an entry observation that did not read the PRs on its ref")
        observed_pr = observation.prs[ref]
        if second.kind is EffectKind.IMPLEMENTATION_PR and observed_pr is not None:
            _fail(what, "opens a PR on a branch where the entry observed an open PR")
        if second.kind is EffectKind.ADOPT_PR and (
            observed_pr is None
            or not _same_url(str(second.target["pr_url"]), observed_pr, parse_pr_url)
        ):
            _fail(what, "adopts another PR than the one the entry observed on its branch")
        return cls(data["issue_url"])

    def to_dict(self) -> dict:
        return {"phase": self.PHASE.value, "issue_url": self.issue_url}


@dataclass(frozen=True)
class ReviewContext:
    """``REVIEW``: the round, ``needs_fix_round``, the findings and the prose sections.

    It is saved with the round's review comment (K4) first, then at most
    one inline review (K14) and the thread resolutions (K15) of the round
    (#651), and the comment's marker is the context's verdict: the same round, the same
    ``needs_fix_round`` and the findings' ids in the same order (#162).
    The comment's body is exactly what :func:`review_comment_body` renders
    from the context at the revision the marker binds, and passes
    :func:`review_comment_problem` as a whole, so every published field of a
    body that recovery posts, and their composition, was validated under the
    parser's rules when the state was loaded, not only when the result was
    accepted.

    ``inline_notes`` is what planning the inline review left out and why (a
    finding without an inline comment, a diff or a thread listing that could
    not be read), in the form :func:`stored_inline_note` gives it. The reads
    behind it are made once, before the plan is saved, and a malformed
    anchor's reason is no part of a stored finding, so an entry that
    completes the round from the saved plan could not work the notes out
    again: they are saved here and reported by whichever entry completes the
    round (PR #652 review). Nothing decides on them.
    """

    issue_url: str
    pr_url: str
    round: int
    needs_fix_round: bool
    findings: tuple[dict, ...]
    sections: dict[str, str]
    inline_notes: tuple[str, ...] = ()

    PHASE = Phase.REVIEW
    # A finding's stored form is bounded by its parser fields, the #452
    # root-cause links and criterion label included.
    _FINDING_BOUND = (
        2000
        + 200
        + 300
        + MAX_FINDING_ID_CHARS
        + 16
        + MAX_ROOT_CAUSE_LINKS * (MAX_FINDING_ID_CHARS + 4)
        + MAX_FINDING_CRITERION_CHARS
        + MAX_ANCHOR_PATH_CHARS
        + 12 * _KEY_OVERHEAD
    )
    _SECTIONS_BOUND = (
        sum(limit + _KEY_OVERHEAD for _, limit in REVIEW_PROSE_SECTIONS) + _KEY_OVERHEAD
    )
    STORED_BOUND = (
        2 * MAX_URL_CHARS
        + MAX_FINDINGS_PER_REVIEW * _FINDING_BOUND
        + _SECTIONS_BOUND
        + MAX_INLINE_NOTES * (MAX_INLINE_NOTE_CHARS + _KEY_OVERHEAD)
        + 8 * _KEY_OVERHEAD
    )

    @classmethod
    def from_dict(
        cls,
        raw: object,
        binding: Binding,
        *,
        records: Sequence[EffectRecord] = (),
        **_: object,
    ) -> ReviewContext:
        what = "REVIEW completion context"
        data = _context_header(
            raw,
            (
                "issue_url",
                "pr_url",
                "round",
                "needs_fix_round",
                "findings",
                "sections",
                "inline_notes",
            ),
            binding,
            cls.PHASE,
        )
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        _pr_url(data["pr_url"], f"{what}.pr_url")
        binding.check_pr(data["pr_url"], what)
        round_ = _int(data["round"], f"{what}.round", minimum=1)
        if round_ != binding.review_round + 1:
            _fail(
                f"{what}.round",
                f"is {round_} but the round under review is {binding.review_round + 1}",
            )
        needs_fix = _bool(data["needs_fix_round"], f"{what}.needs_fix_round")
        raw_findings = data["findings"]
        if not isinstance(raw_findings, list) or len(raw_findings) > MAX_FINDINGS_PER_REVIEW:
            _fail(f"{what}.findings", f"must be a list of at most {MAX_FINDINGS_PER_REVIEW}")
        parsed_findings: list[Finding] = []
        findings: list[dict] = []
        for i, item in enumerate(raw_findings):
            try:
                finding = Finding.from_payload(item, round_, i)
                # The findings were accepted as publishable in the round's comment.
                check_published_finding(finding)
            except ControlResultValidationError as exc:
                _fail(f"{what}.findings[{i}]", f"is invalid: {exc}")
            parsed = finding.to_dict()
            if parsed != item:
                _fail(f"{what}.findings[{i}]", "is not in the parser's stored form")
            parsed_findings.append(finding)
            findings.append(parsed)
        if len({f["id"] for f in findings}) != len(findings):
            _fail(f"{what}.findings", "repeats a finding id")
        if needs_fix != bool(findings):
            _fail(f"{what}.needs_fix_round", "must be true exactly when findings are present")
        sections = cls._sections(data["sections"], f"{what}.sections")
        notes = cls._inline_notes(data["inline_notes"], f"{what}.inline_notes")
        kinds = [r.kind for r in records]
        if not kinds or kinds[0] is not EffectKind.REVIEW_COMMENT:
            _fail(what, "must be saved with its review comment first")
        extras = kinds[1:]
        inline = extras[:1] == [EffectKind.REVIEW_INLINE]
        if any(k is not EffectKind.REVIEW_THREAD_RESOLVE for k in extras[1 if inline else 0 :]):
            _fail(
                what,
                "must be saved with its review comment, at most one inline review and "
                "thread resolutions, in that order",
            )
        record = records[0]
        claim = _marker_claim(REVIEW, record.identity["marker"])
        if (
            claim.round != round_
            or claim.needs_fix_round != needs_fix
            or claim.finding_ids != tuple(f["id"] for f in findings)
        ):
            _fail(what, "disagrees with its review comment's marker on the round's verdict")
        # A resumed create posts the body with no reviewer result in between
        # (D4.6), so the body must be the controller's rendering of what was
        # just validated, at the revision its marker binds: nothing else in it
        # is the reviewer's, and nothing in it escaped the parser's rules.
        # The record's own check has already refused a marker without a base.
        result = ReviewResult(
            round=round_,
            reviewed_head_sha=claim.reviewed_head_sha,
            needs_fix_round=needs_fix,
            findings=parsed_findings,
            sections=sections,
        )
        binding_args = (
            claim.reviewed_head_sha,
            claim.reviewed_base_ref or "",
            claim.reviewed_merge_base_sha or "",
        )
        if record.body != review_comment_body(result, *binding_args):
            _fail(
                what,
                "is saved with a review comment whose body is not the comment the controller "
                "renders from it",
            )
        # Fields valid one by one can still compose a comment the result path
        # refuses (an unclosed fence closed by a later field's); such a plan
        # was never accepted, so it is refused, never replayed.
        problem = review_comment_problem(result, *binding_args)
        if problem:
            _fail(what, f"is saved with a review comment the controller may not publish: {problem}")
        if inline:
            cls._check_inline(records[1], parsed_findings, round_, binding_args, what)
        for extra in records[2 if inline else 1 :]:
            if _marker_claim(REVIEW_FINDING, extra.identity["marker"]).round != round_ - 1:
                _fail(what, "is saved with a thread resolution of another round than the last")
        return cls(
            data["issue_url"], data["pr_url"], round_, needs_fix, tuple(findings), sections, notes
        )

    @staticmethod
    def _inline_notes(raw: object, what: str) -> tuple[str, ...]:
        """The planning notes: a bounded list of bounded, non-blank strings."""
        if not isinstance(raw, list) or len(raw) > MAX_INLINE_NOTES:
            _fail(what, f"must be a list of at most {MAX_INLINE_NOTES}")
        for i, note in enumerate(raw):
            if not _str(note, f"{what}[{i}]", MAX_INLINE_NOTE_CHARS).strip():
                _fail(f"{what}[{i}]", "is blank")
        return tuple(raw)

    @staticmethod
    def _check_inline(
        record: EffectRecord,
        findings: Sequence[Finding],
        round_: int,
        binding_args: tuple[str, str, str],
        what: str,
    ) -> None:
        """K14 (#651) is the controller's rendering of the round's anchored findings."""
        claim = _marker_claim(REVIEW_INLINE, record.identity["marker"])
        head, base, merge_base = binding_args
        if (
            claim.round != round_
            or claim.reviewed_head_sha != head
            or claim.reviewed_base_ref != base
            or claim.reviewed_merge_base_sha != merge_base
        ):
            _fail(what, "is saved with an inline review of another round or revision")
        try:
            comments = expected_comments(findings, round_, head, claim.finding_ids)
        except ValueError as exc:
            _fail(what, f"is saved with an inline review that is not its rendering: {exc}")
        if record.payload["comments"] != [c.to_dict() for c in comments]:
            _fail(what, "is saved with inline comments that are not its findings' rendering")
        if record.body != inline_review_body(round_, head, base, merge_base, claim.finding_ids):
            _fail(what, "is saved with an inline review body that is not the controller's")

    @staticmethod
    def _sections(raw: object, what: str) -> dict[str, str]:
        """The prose sections, each in the stored form the parser returns for it."""
        data = _exact(raw, tuple(key for key, _ in REVIEW_PROSE_SECTIONS), what)
        sections: dict[str, str] = {}
        for key, _ in REVIEW_PROSE_SECTIONS:
            try:
                parsed = validate_review_section(key, data[key])
            except ControlResultValidationError as exc:
                _fail(f"{what}.{key}", f"is invalid: {exc}")
            if parsed != data[key]:
                _fail(f"{what}.{key}", "is not in the parser's stored form")
            sections[key] = parsed
        return sections

    def to_dict(self) -> dict:
        return {
            "phase": self.PHASE.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "round": self.round,
            "needs_fix_round": self.needs_fix_round,
            "findings": [dict(f) for f in self.findings],
            "sections": dict(self.sections),
            "inline_notes": list(self.inline_notes),
        }


FOLLOW_UP_SOURCE_ENTRY = "entry"
# D4.6: the redacted form of a FIX rationale, at most this long.
MAX_STORED_RATIONALE_CHARS = MAX_FIX_RATIONALE_CHARS * MAX_GROWTH_FACTOR
# A partial fix's block message (#433), as the engine stores it: redacted, then
# bounded by ``state.MAX_BLOCK_REASON_CHARS`` (``state.bound_block_reason``),
# which this module cannot import; ``tests/test_partial_fix.py`` pins the two.
MAX_STORED_FIX_MESSAGE_CHARS = 8000


@dataclass(frozen=True)
class FixContext:
    """``FIX``: one resolution per open finding, rationales in their redacted form.

    ``follow_up_source`` names where a deferred finding's follow-up comes
    from (D4.6), ``acceptance_source`` the plan position of the K9 record
    that publishes an ``acceptance_action`` finding's comment (#211),
    ``operator_sources`` the plan positions of the K10 records of an
    ``operator_acceptance`` finding (#243), and ``pr_body_source`` the plan
    position of the K12 record of a ``pr_body_update`` finding (#423); each is
    set exactly on the resolutions of its kind.

    A partial fix (#433) is the plan of a FIX that reported ``blocked`` with
    what it resolved, its commits among it: ``unresolved`` names every other
    open finding with the fixer's (redacted) reason, and ``message`` is the
    fixer's (redacted, bounded) block message, which the stop that completes
    the plan quotes. Its resolutions are those of a successful FIX, at least
    one of them ``fixed``, and its plan is a successful FIX's plan for them,
    so it ends with the push (K1), which every write that waits for the
    operator (K9, K10, K12) precedes and holds (PR #475 R1-F2); completing it
    leaves the findings open and the run ``BLOCKED``. Both are empty for
    every other plan.
    """

    issue_url: str
    pr_url: str
    round: int
    resolutions: tuple[dict, ...]
    unresolved: tuple[dict, ...] = ()
    message: str = ""

    PHASE = Phase.FIX
    _RESOLUTION_KEYS = (
        "finding_id",
        "resolution",
        "rationale",
        "commit_sha",
        "follow_up_source",
        "acceptance_source",
        "operator_sources",
        "pr_body_source",
    )
    _RESOLUTION_BOUND = (
        MAX_STORED_RATIONALE_CHARS
        + MAX_FINDING_ID_CHARS
        + 40
        + 32
        + 16
        + 16
        + (MAX_OPERATOR_ACTIONS_PER_FIX * 16)
        + 16
        + (8 * _KEY_OVERHEAD)
    )
    # An unresolved entry (#433) holds less than a resolution's bound, and the
    # two lists together name each open finding once, so the resolution term
    # covers both; the fixer's message and two keys are added.
    STORED_BOUND = (
        2 * MAX_URL_CHARS
        + MAX_RESOLUTIONS_PER_FIX * _RESOLUTION_BOUND
        + MAX_STORED_FIX_MESSAGE_CHARS
        + (7 * _KEY_OVERHEAD)
    )

    @classmethod
    def from_dict(
        cls,
        raw: object,
        binding: Binding,
        *,
        records: Sequence[EffectRecord] = (),
        observation: EntryObservation | None = None,
        **_: object,
    ) -> FixContext:
        what = "FIX completion context"
        data = _context_header(
            raw,
            ("issue_url", "pr_url", "round", "resolutions", "unresolved", "message"),
            binding,
            cls.PHASE,
        )
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        _pr_url(data["pr_url"], f"{what}.pr_url")
        binding.check_pr(data["pr_url"], what)
        round_ = _int(data["round"], f"{what}.round", minimum=1)
        if round_ != binding.review_round:
            _fail(
                f"{what}.round", f"is {round_} but the round being fixed is {binding.review_round}"
            )
        raw_resolutions = data["resolutions"]
        if not isinstance(raw_resolutions, list) or len(raw_resolutions) > MAX_RESOLUTIONS_PER_FIX:
            _fail(f"{what}.resolutions", f"must be a list of at most {MAX_RESOLUTIONS_PER_FIX}")
        resolutions = [
            cls._resolution(item, f"{what}.resolutions[{i}]")
            for i, item in enumerate(raw_resolutions)
        ]
        unresolved = cls._unresolved(data["unresolved"], f"{what}.unresolved")
        message = _str(data["message"], f"{what}.message", MAX_STORED_FIX_MESSAGE_CHARS)
        ids = [r["finding_id"] for r in resolutions]
        if len(set(ids)) != len(ids):
            _fail(f"{what}.resolutions", "resolves a finding twice")
        left = [u["finding_id"] for u in unresolved]
        if set(ids) & set(left):
            _fail(f"{what}.unresolved", "names a finding the context resolves")
        if sorted(ids + left) != sorted(binding.open_finding_ids):
            _fail(f"{what}.resolutions", "must resolve exactly the open findings")
        if unresolved:
            cls._check_partial(resolutions, message, records, what)
        elif message:
            _fail(f"{what}.message", "is the message of a partial fix, and this plan is none")
        cls._check_sources(resolutions, data["pr_url"], records, observation, what)
        cls._check_acceptance(resolutions, data["issue_url"], data["pr_url"], round_, records, what)
        cls._check_operator(resolutions, round_, records, observation, what)
        cls._check_pr_body(resolutions, records, observation, what)
        return cls(
            data["issue_url"],
            data["pr_url"],
            round_,
            tuple(resolutions),
            tuple(unresolved),
            message,
        )

    @staticmethod
    def _unresolved(raw: object, what: str) -> list[dict]:
        """#433: the findings a partial fix leaves open, each with the fixer's reason."""
        if not isinstance(raw, list) or len(raw) > MAX_RESOLUTIONS_PER_FIX:
            _fail(what, f"must be a list of at most {MAX_RESOLUTIONS_PER_FIX}")
        out: list[dict] = []
        for i, item in enumerate(raw):
            data = _exact(item, ("finding_id", "reason"), f"{what}[{i}]")
            fid = _str(data["finding_id"], f"{what}[{i}].finding_id", MAX_FINDING_ID_CHARS)
            if not FINDING_ID_RE.match(fid):
                _fail(f"{what}[{i}].finding_id", "is not a finding id")
            reason = _str(data["reason"], f"{what}[{i}].reason", MAX_STORED_RATIONALE_CHARS)
            if not reason.strip():
                _fail(f"{what}[{i}].reason", "is blank")
            if _RATIONALE_CONTROL_RE.search(reason):
                _fail(
                    f"{what}[{i}].reason",
                    "carries a control character other than a newline or a tab",
                )
            out.append(dict(data))
        if len({u["finding_id"] for u in out}) != len(out):
            _fail(what, "names a finding twice")
        return out

    @staticmethod
    def _check_partial(
        resolutions: Sequence[dict],
        message: str,
        records: Sequence[EffectRecord],
        what: str,
    ) -> None:
        """#433: a partial fix publishes commits, so its plan ends with their push.

        Its other records are held to the rules of every FIX plan (the checks
        that follow this one), which order each write that waits for the
        operator before the push (PR #475 R1-F2).
        """
        if not message.strip():
            _fail(f"{what}.message", "is blank, and a partial fix keeps the fixer's message")
        if not any(r["resolution"] == "fixed" for r in resolutions):
            _fail(f"{what}.resolutions", "of a partial fix resolve no finding as 'fixed'")
        if not records or records[-1].kind != EffectKind.PUSH:
            _fail("effect_records", "of a partial fix must end with the push of its candidate")

    @classmethod
    def _resolution(cls, raw: object, what: str) -> dict:
        data = _exact(raw, cls._RESOLUTION_KEYS, what)
        fid = _str(data["finding_id"], f"{what}.finding_id", MAX_FINDING_ID_CHARS)
        if not FINDING_ID_RE.match(fid):
            _fail(f"{what}.finding_id", "is not a finding id")
        resolution = data["resolution"]
        if resolution not in FIX_RESOLUTIONS:
            _fail(f"{what}.resolution", f"must be one of {FIX_RESOLUTIONS}")
        rationale = _str(data["rationale"], f"{what}.rationale", MAX_STORED_RATIONALE_CHARS)
        if _RATIONALE_CONTROL_RE.search(rationale):
            _fail(f"{what}.rationale", "carries a control character other than a newline or a tab")
        commit = _str(data["commit_sha"], f"{what}.commit_sha", 40)
        if commit:
            _sha(commit, f"{what}.commit_sha")
        source = data["follow_up_source"]
        if source is not None and source != FOLLOW_UP_SOURCE_ENTRY:
            _int(source, f"{what}.follow_up_source", 0, MAX_EFFECTS_PER_PLAN - 1)
        if (resolution == "follow_up_created") != (source is not None):
            _fail(f"{what}.follow_up_source", "is set exactly when the finding is deferred")
        acceptance = data["acceptance_source"]
        if acceptance is not None:
            _int(acceptance, f"{what}.acceptance_source", 0, MAX_EFFECTS_PER_PLAN - 1)
        if (resolution == "acceptance_action") != (acceptance is not None):
            _fail(
                f"{what}.acceptance_source",
                "is set exactly when the finding is resolved by an acceptance action",
            )
        operator = data["operator_sources"]
        if operator is not None:
            if (
                not isinstance(operator, list)
                or not 1 <= len(operator) <= MAX_OPERATOR_ACTIONS_PER_FIX
            ):
                _fail(
                    f"{what}.operator_sources",
                    f"must be a list of 1 to {MAX_OPERATOR_ACTIONS_PER_FIX} plan positions",
                )
            for i, position in enumerate(operator):
                _int(position, f"{what}.operator_sources[{i}]", 0, MAX_EFFECTS_PER_PLAN - 1)
            if len(set(operator)) != len(operator):
                _fail(f"{what}.operator_sources", "repeats a plan position")
        if (resolution == "operator_acceptance") != (operator is not None):
            _fail(
                f"{what}.operator_sources",
                "is set exactly when the finding is resolved by operator actions",
            )
        body_source = data["pr_body_source"]
        if body_source is not None:
            _int(body_source, f"{what}.pr_body_source", 0, MAX_EFFECTS_PER_PLAN - 1)
        if (resolution == "pr_body_update") != (body_source is not None):
            _fail(
                f"{what}.pr_body_source",
                "is set exactly when the finding is resolved by a PR body update",
            )
        return dict(data)

    @staticmethod
    def _check_pr_body(
        resolutions: Sequence[dict],
        records: Sequence[EffectRecord],
        observation: EntryObservation | None,
        what: str,
    ) -> None:
        """#423: each ``pr_body_update`` names the K12 record, and K12 is bound to the entry.

        Several findings may share the one record; a record no finding names
        is refused, and so is one whose base is not the body the FIX entry read
        and offered to replace.
        """
        named: set[int] = set()
        for resolution in resolutions:
            source = resolution["pr_body_source"]
            if source is None:
                continue
            label = f"{what} resolution for {resolution['finding_id']}"
            if source >= len(records):
                _fail(label, f"names plan position {source}, which the plan does not hold")
            if records[source].kind != EffectKind.PR_BODY_UPDATE:
                _fail(label, f"names effect {source}, which is not a PR body update")
            named.add(source)
        offered = observation.pr_body_sha256 if observation is not None else ""
        for record in records:
            if record.kind != EffectKind.PR_BODY_UPDATE:
                continue
            where = f"effect_records[{record.position}]"
            if record.position not in named:
                _fail(where, "is a PR body update no resolution of the context names")
            if record.precondition["base_sha256"] != offered:
                _fail(where, "is bound to another PR body than the one the FIX entry read")

    @staticmethod
    def _check_operator(
        resolutions: Sequence[dict],
        round_: int,
        records: Sequence[EffectRecord],
        observation: EntryObservation | None,
        what: str,
    ) -> None:
        """#243: each ``operator_acceptance`` names its K10 records, each K10 one finding.

        Every K10 is of this round and an open finding, and its target is
        in the allowed set the FIX entry recorded, for the reasons and from
        the issue body digest recorded there.
        """
        named: set[int] = set()
        for resolution in resolutions:
            sources = resolution["operator_sources"]
            if sources is None:
                continue
            fid = resolution["finding_id"]
            label = f"{what} resolution for {fid}"
            for source in sources:
                if source >= len(records):
                    _fail(label, f"names plan position {source}, which the plan does not hold")
                record = records[source]
                if record.kind != EffectKind.OPERATOR_COMMENT:
                    _fail(label, f"names effect {source}, which is not an operator comment")
                claim = _marker_claim(OPERATOR_COMMENT, record.marker)
                if claim.finding_id != fid or claim.round != round_:
                    _fail(
                        label,
                        f"names operator effect {source}, which is another finding's or round's",
                    )
                named.add(source)
        targets = observation.operator_targets if observation is not None else None
        for record in records:
            if record.kind != EffectKind.OPERATOR_COMMENT:
                continue
            where = f"effect_records[{record.position}]"
            if record.position not in named:
                _fail(where, "is an operator comment no resolution of the context names")
            if targets is None:
                _fail(
                    where, "is an operator comment, but the FIX entry recorded no allowed targets"
                )
            number = parse_issue_url(record.target["issue_url"]).number
            if number not in targets.numbers:
                _fail(where, f"targets issue #{number}, which the FIX entry did not allow")
            if list(targets.allowed_by[number]) != record.precondition["allowed_by"] or (
                targets.issue_body_sha256 != record.precondition["issue_body_sha256"]
            ):
                _fail(where, "records another allowed set than the FIX entry's")

    @staticmethod
    def _check_acceptance(
        resolutions: Sequence[dict],
        issue_url: str,
        pr_url: str,
        round_: int,
        records: Sequence[EffectRecord],
        what: str,
    ) -> None:
        """#211: each ``acceptance_action`` names its K9 record, and each K9 one finding."""
        named: set[int] = set()
        for resolution in resolutions:
            source = resolution["acceptance_source"]
            if source is None:
                continue
            fid = resolution["finding_id"]
            label = f"{what} resolution for {fid}"
            if source >= len(records):
                _fail(label, f"names plan position {source}, which the plan does not hold")
            record = records[source]
            if record.kind != EffectKind.ACCEPTANCE_COMMENT:
                _fail(label, f"names effect {source}, which is not an acceptance comment")
            marker = render_acceptance_marker(issue_url, pr_url, round_, fid)
            if record.identity["marker"] != marker:
                _fail(
                    label,
                    f"names acceptance effect {source}, which is another finding's or round's",
                )
            named.add(source)
        for record in records:
            if record.kind == EffectKind.ACCEPTANCE_COMMENT and record.position not in named:
                _fail(
                    f"effect_records[{record.position}]",
                    "is an acceptance comment no resolution of the context names",
                )

    @staticmethod
    def _check_sources(
        resolutions: Sequence[dict],
        pr_url: str,
        records: Sequence[EffectRecord],
        observation: EntryObservation | None,
        what: str,
    ) -> None:
        """D4.6: each deferred finding has exactly one source, fixed at the plan."""
        observed = dict(observation.objects) if observation is not None else {}
        own: dict[str, bool] = {}
        for resolution in resolutions:
            marker = render_follow_up_marker(pr_url, resolution["finding_id"])
            own[marker] = observed.get(marker) is not None
        block_markers = {
            m
            for r in records
            if r.kind == EffectKind.FOLLOW_UP_APPEND
            for m in r.identity["markers"]
        }
        for resolution in resolutions:
            fid = resolution["finding_id"]
            marker = render_follow_up_marker(pr_url, fid)
            source = resolution["follow_up_source"]
            label = f"{what} resolution for {fid}"
            if own[marker]:
                if source != FOLLOW_UP_SOURCE_ENTRY:
                    _fail(label, "must reuse the finding's own follow-up through 'entry'")
                if marker in block_markers:
                    _fail(label, "is the marker of a reused follow-up, which no block carries")
                continue
            if source == FOLLOW_UP_SOURCE_ENTRY:
                _fail(label, "names 'entry' but the entry observation holds no follow-up for it")
            if source is None:
                continue
            assert isinstance(source, int)
            if source >= len(records):
                _fail(label, f"names plan position {source}, which the plan does not hold")
            record = records[source]
            if record.kind == EffectKind.FOLLOW_UP_ISSUE:
                if record.identity["marker"] != marker:
                    _fail(label, f"names follow-up effect {source}, which is another finding's")
            elif record.kind == EffectKind.FOLLOW_UP_APPEND:
                if marker not in record.identity["markers"]:
                    _fail(label, f"names append effect {source}, whose block lacks its marker")
            else:
                _fail(label, f"names effect {source}, which is not a follow-up effect")

    def to_dict(self) -> dict:
        return {
            "phase": self.PHASE.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "round": self.round,
            "resolutions": [dict(r) for r in self.resolutions],
            "unresolved": [dict(u) for u in self.unresolved],
            "message": self.message,
        }

    @property
    def partial(self) -> bool:
        """Whether this is the plan of a partial fix (#433)."""
        return bool(self.unresolved)


@dataclass(frozen=True)
class ReplanContext:
    """``REPLAN_REEXECUTE``: the counts the K7 marker renders (#164).

    The plan saved with it is the push (K1) of the candidate to the
    controller-derived replacement branch, compared against "absent", at
    position 0, then the replacement PR (K7) from that branch, and both are
    the ones the entry observation explains: the observation recorded the
    branch absent and the default branch at the base the candidate was
    checked against, and the PR is opened onto that default branch. The
    transaction marker the PR carries attests exactly these counts and
    passed tests, for the state's transaction and execution attempt.
    """

    issue_url: str
    pr_url: str
    transaction_id: str
    historical_findings_considered: int
    unique_failure_constraints: int

    PHASE = Phase.REPLAN_REEXECUTE
    STORED_BOUND = 2 * MAX_URL_CHARS + 32 + 2 * 20 + 6 * _KEY_OVERHEAD

    @classmethod
    def from_dict(
        cls,
        raw: object,
        binding: Binding,
        *,
        records: Sequence[EffectRecord] = (),
        observation: EntryObservation | None = None,
        **_: object,
    ) -> ReplanContext:
        what = "REPLAN_REEXECUTE completion context"
        data = _context_header(
            raw,
            (
                "issue_url",
                "pr_url",
                "transaction_id",
                "historical_findings_considered",
                "unique_failure_constraints",
            ),
            binding,
            cls.PHASE,
        )
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        _pr_url(data["pr_url"], f"{what}.pr_url")
        binding.check_pr(data["pr_url"], what)
        txn = _str(data["transaction_id"], f"{what}.transaction_id", 32)
        if not TRANSACTION_ID_RE.match(txn) or txn != binding.transaction_id:
            _fail(f"{what}.transaction_id", "is not the state's replan transaction id")
        context = cls(
            data["issue_url"],
            data["pr_url"],
            txn,
            _int(data["historical_findings_considered"], f"{what}.historical_findings_considered"),
            _int(data["unique_failure_constraints"], f"{what}.unique_failure_constraints"),
        )
        if context.unique_failure_constraints > context.historical_findings_considered:
            _fail(what, "counts more unique constraints than findings considered")
        if [r.kind for r in records] != [EffectKind.PUSH, EffectKind.REPLACEMENT_PR]:
            _fail(what, "must be saved with a push then the replacement PR")
        if observation is None:
            _fail(what, "must be saved with the entry observation it is checked against")
        push, create = records
        ref = push.target["ref"]
        if ref not in observation.refs or observation.refs[ref] is not None:
            _fail(what, "pushes a ref the entry observation did not read as absent")
        if push.precondition["expected_old"] is not None:
            _fail(what, "pushes over a head; the replacement branch is compared against absent")
        if push.precondition["base_sha"] != observation.base_sha:
            _fail(what, "pushes a candidate checked against another base than the entry read")
        if "refs/heads/" + str(create.target["head"]) != ref:
            _fail(what, "opens its PR from another branch than the one it pushes")
        base_ref = "refs/heads/" + str(create.target["base"])
        if (
            base_ref == ref
            or base_ref not in observation.refs
            or observation.refs[base_ref] != observation.base_sha
        ):
            _fail(what, "opens its PR onto another branch than the default branch the entry read")
        attestation = scan_replan_markers(create.identity["transaction_marker"]).attestations[0]
        if (
            attestation.findings_considered != context.historical_findings_considered
            or attestation.unique_constraints != context.unique_failure_constraints
        ):
            _fail(what, "is saved with a transaction marker that attests other counts")
        return context

    def to_dict(self) -> dict:
        return {
            "phase": self.PHASE.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "transaction_id": self.transaction_id,
            "historical_findings_considered": self.historical_findings_considered,
            "unique_failure_constraints": self.unique_failure_constraints,
        }


@dataclass(frozen=True)
class UpdateEpicContext:
    """``UPDATE_EPIC``: the roadmap section, the selection, and two digests (D4.6).

    ``roadmap_section`` is the section when one is required, else ``None``.
    ``next_issue_url`` is the validated selection, or ``None`` for "the EPIC
    is complete". The digests are SHA-256 of the EPIC body outside the
    roadmap markers: as the entry read before the result's launch saw it,
    and as the splice of this section into that body leaves it. They are
    present exactly when the section is.

    A re-request (D4.7) starts from a persisted rejection: ``selection_void``
    or ``section_void`` marks the input the rejection voided, and a void
    input is ``None``.
    """

    issue_url: str
    pr_url: str
    roadmap_section: str | None
    next_issue_url: str | None
    entry_outside_sha256: str | None
    spliced_outside_sha256: str | None
    selection_void: bool = False
    section_void: bool = False

    PHASE = Phase.UPDATE_EPIC
    _KEYS = (
        "issue_url",
        "pr_url",
        "roadmap_section",
        "next_issue_url",
        "entry_outside_sha256",
        "spliced_outside_sha256",
        "selection_void",
        "section_void",
    )
    STORED_BOUND = MAX_ROADMAP_SECTION_CHARS + 3 * MAX_URL_CHARS + 2 * 64 + 9 * _KEY_OVERHEAD

    @classmethod
    def from_dict(
        cls,
        raw: object,
        binding: Binding,
        *,
        records: Sequence[EffectRecord] = (),
        observation: EntryObservation | None = None,
        **_: object,
    ) -> UpdateEpicContext:
        what = "UPDATE_EPIC completion context"
        data = _context_header(raw, cls._KEYS, binding, cls.PHASE)
        _issue_url(data["issue_url"], f"{what}.issue_url")
        binding.check_issue(data["issue_url"], what)
        _pr_url(data["pr_url"], f"{what}.pr_url")
        binding.check_pr(data["pr_url"], what)
        section = data["roadmap_section"]
        if section is not None:
            _str(section, f"{what}.roadmap_section", MAX_ROADMAP_SECTION_CHARS)
            if not section.strip():
                _fail(f"{what}.roadmap_section", "must be non-empty when present")
            if redact(section) != section:
                _fail(f"{what}.roadmap_section", "is not redaction-invariant")
            # A parsed-form value gets its parser's rules again (D4.6): the
            # recovery that completes from this context writes the section
            # into the EPIC body with no agent result in between.
            try:
                validate_roadmap_section(section)
            except ControlResultValidationError as exc:
                _fail(f"{what}.roadmap_section", f"is invalid: {exc}")
        _opt_issue_url(data["next_issue_url"], f"{what}.next_issue_url")
        _opt_digest(data["entry_outside_sha256"], f"{what}.entry_outside_sha256")
        _opt_digest(data["spliced_outside_sha256"], f"{what}.spliced_outside_sha256")
        has_digests = data["entry_outside_sha256"] is not None
        if (data["spliced_outside_sha256"] is not None) != has_digests:
            _fail(what, "must hold both outside-markers digests or neither")
        if has_digests != (section is not None):
            _fail(what, "holds the outside-markers digests exactly when it holds a section")
        selection_void = _bool(data["selection_void"], f"{what}.selection_void")
        section_void = _bool(data["section_void"], f"{what}.section_void")
        if selection_void and data["next_issue_url"] is not None:
            _fail(what, "voids its selection but still holds one")
        if section_void and section is not None:
            _fail(what, "voids its roadmap section but still holds one")
        cls._check_publication(data["issue_url"], data["pr_url"], records, observation, what)
        return cls(
            data["issue_url"],
            data["pr_url"],
            section,
            data["next_issue_url"],
            data["entry_outside_sha256"],
            data["spliced_outside_sha256"],
            selection_void,
            section_void,
        )

    @staticmethod
    def _check_publication(
        issue_url: str,
        pr_url: str,
        records: Sequence[EffectRecord],
        observation: EntryObservation | None,
        what: str,
    ) -> None:
        """The progress comment is planned beside the context, always (D2.2, D4.6).

        Completion publishes only what the plan holds, so an empty plan beside
        this context would finish the phase with no progress comment. The
        entry observation records that no comment carried the marker of
        (issue, PR) at entry (:meth:`EntryObservation.from_dict` refuses one
        that records a comment: the controller never adopts one it did not
        post), and the plan is exactly that comment's K8 record.
        """
        if observation is None:
            _fail(what, "is persisted without the entry observation read before its launch")
        marker = render_progress_marker(issue_url, pr_url)
        if marker not in observation.objects:
            _fail(what, "has an entry observation that does not record its progress marker")
        if (
            len(records) != 1
            or records[0].kind != EffectKind.PROGRESS_COMMENT
            or records[0].identity["marker"] != marker
        ):
            _fail(what, "must be saved with the one progress-comment record of its marker")

    def to_dict(self) -> dict:
        return {
            "phase": self.PHASE.value,
            "issue_url": self.issue_url,
            "pr_url": self.pr_url,
            "roadmap_section": self.roadmap_section,
            "next_issue_url": self.next_issue_url,
            "entry_outside_sha256": self.entry_outside_sha256,
            "spliced_outside_sha256": self.spliced_outside_sha256,
            "selection_void": self.selection_void,
            "section_void": self.section_void,
        }

    @property
    def void(self) -> bool:
        return self.selection_void or self.section_void


CompletionContext = AnalyzeContext | ReviewContext | FixContext | ReplanContext | UpdateEpicContext

_CONTEXT_TYPES: Mapping[str, Any] = {
    Phase.ANALYZE_EXECUTE.value: AnalyzeContext,
    Phase.REVIEW.value: ReviewContext,
    Phase.FIX.value: FixContext,
    Phase.REPLAN_REEXECUTE.value: ReplanContext,
    Phase.UPDATE_EPIC.value: UpdateEpicContext,
}


def _context_type(raw: dict) -> Any:
    """The context class of the publishing phase ``raw`` names, or ``None``."""
    phase = raw.get("phase")
    return _CONTEXT_TYPES.get(phase) if isinstance(phase, str) else None


def load_context(
    raw: object,
    binding: Binding,
    *,
    records: Sequence[EffectRecord] = (),
    observation: EntryObservation | None = None,
) -> CompletionContext:
    """The persisted completion context of the phase it names, strictly validated."""
    if not isinstance(raw, dict):
        _fail("completion_context", f"must be an object, got {type(raw).__name__}")
    context_type = _context_type(raw)
    if context_type is None:
        _fail("completion_context.phase", "must name a publishing phase")
    context: CompletionContext = context_type.from_dict(
        raw, binding, records=records, observation=observation
    )
    return context


def plan_size_problem(records: Sequence[EffectRecord], context: CompletionContext | None) -> str:
    """D2.4's total bound, or "" when the plan fits: payloads plus the context's stored bound."""
    total = payload_chars(records) + (type(context).STORED_BOUND if context is not None else 0)
    if total > MAX_EFFECT_STATE_CHARS:
        return (
            f"the effect plan holds {total} characters with its completion context, over the "
            f"bound of {MAX_EFFECT_STATE_CHARS}"
        )
    return ""


@dataclass(frozen=True)
class PhaseEffects:
    """The effect state of one phase entry, as loaded: plan, observation, context."""

    records: tuple[EffectRecord, ...] = ()
    observation: EntryObservation | None = None
    context: CompletionContext | None = None

    @property
    def phase(self) -> Phase | None:
        for piece in (self.context, self.observation):
            if piece is not None:
                return piece.PHASE if hasattr(piece, "PHASE") else piece.phase  # type: ignore[union-attr]
        return self.records[0].owner.phase if self.records else None

    @property
    def empty(self) -> bool:
        return not self.records and self.observation is None and self.context is None

    @property
    def appended_takeover(self) -> EffectRecord | None:
        """The K11 record appended to this REVIEW or FIX plan, or ``None`` (PR #460 R1-F1).

        The operator's takeover of the PR a run is bound to, journaled while
        the run's plan for the phase was still incomplete: it is sent, read
        back and dropped before anything of the plan is, so the plan itself
        never holds it. A takeover journaled alone, in ANALYZE_EXECUTE, is
        no appended one.
        """
        if (
            len(self.records) > 1
            and self.records[-1].kind is EffectKind.OWNER_TAKEOVER
            and self.records[0].owner.phase in (Phase.REVIEW, Phase.FIX)
        ):
            return self.records[-1]
        return None

    @property
    def published(self) -> bool:
        """D4.7: every record of the plan is observed (an empty plan is published)."""
        return all(r.stage == Stage.OBSERVED for r in self.records)


def load_phase_effects(
    records_raw: object, observation_raw: object, context_raw: object, binding: Binding
) -> PhaseEffects:
    """Validate the three persisted pieces against the state and against each other."""
    records = load_records(records_raw, binding)
    # A takeover appended to a REVIEW or FIX plan (PR #460 R1-F1) is no part
    # of that plan: the context is checked against the plan alone, and the
    # plan's size bound counts the plan alone (K11's body is bounded as any
    # body is). Only those phases append one; ANALYZE_EXECUTE's is the plan.
    plan = records
    if records and records[-1].kind is EffectKind.OWNER_TAKEOVER and len(records) > 1:
        if records[0].owner.phase not in (Phase.REVIEW, Phase.FIX):
            _fail("effect_records", "append a takeover to a plan of a phase that takes none over")
        plan = records[:-1]
    observation = None
    if not isinstance(observation_raw, dict):
        _fail("entry_observation", f"must be an object, got {type(observation_raw).__name__}")
    if observation_raw:
        observation = EntryObservation.from_dict(observation_raw, binding)
    if not isinstance(context_raw, dict):
        _fail("completion_context", f"must be an object, got {type(context_raw).__name__}")
    # One phase first: a context is validated against the plan and the
    # observation of its own phase, never against another phase's.
    context_type = _context_type(context_raw)
    phases = {
        p
        for p in (
            context_type.PHASE if context_type is not None else None,
            observation.phase if observation is not None else None,
            records[0].owner.phase if records else None,
        )
        if p is not None
    }
    if len(phases) > 1:
        _fail("effect state", "names more than one phase across records, observation and context")
    context = None
    if context_raw:
        context = load_context(context_raw, binding, records=plan, observation=observation)
    effects = PhaseEffects(records, observation, context)
    if records and context is None:
        _fail("effect_records", "are persisted without the completion context saved with them")
    if (
        records
        and records[0].owner.phase in (Phase.REVIEW, Phase.FIX)
        and records[0].kind is EffectKind.OWNER_TAKEOVER
    ):
        _fail("effect_records", "hold a takeover with no plan of the phase to append it to")
    problem = plan_size_problem(plan, context)
    if problem:
        _fail("effect state", problem)
    return effects


# -- reconciliation decisions (D4.2, D5.5) -------------------------------------------


class Action(StrEnum):
    OBSERVE = "observe"  # the target is in the intended end state
    ISSUE = "issue"  # save attempted (count + 1), then issue the persisted payload once
    REBASE = "rebase"  # D5.5: save the rebased payload as attempted, then issue it
    CONFLICT = "conflict"  # BLOCKED, naming the object
    DONE = "done"  # already observed: terminal, nothing to do
    # K9 (#211): the write is due but may not be sent yet (no authorization,
    # or the run's issue no longer qualifies). Nothing is sent and the
    # record is unchanged; the phase blocks with the reason.
    HOLD = "hold"


@dataclass(frozen=True)
class Decision:
    action: Action
    # OBSERVE: the observed result; HOLD (K9): the exact comment found but not
    # adopted, because the run's issue no longer qualifies (PR #221 R1-F2).
    observed: dict | None = None
    reason: str = ""  # CONFLICT, HOLD: names the objects and the rule, never a payload
    rebase_body: str = ""  # REBASE: the body read now, the new base
    # CONFLICT only because the bound is spent and the write is still absent:
    # right after an issue that is "not visible yet", not yet a conflict.
    exhausted: bool = False
    # HOLD (K10, #243): the verification failed (the bound comment changed,
    # is gone or is another action's evidence; the target no longer
    # qualifies), not merely "awaiting the operator". The prefix pass keeps
    # the reason on the record, so an offline ``status`` reports it.
    failed: bool = False


@dataclass(frozen=True)
class Found:
    """One remote object that carries a create effect's identity, as read back.

    ``in_end_state`` is the kind's completion predicate, evaluated by the
    caller's read (open, at the candidate, title and body equal to the
    payload, ...). ``observed`` is what the record would hold.
    """

    url: str
    in_end_state: bool
    observed: Mapping[str, object]


def _exhausted(record: EffectRecord) -> Decision:
    return Decision(
        Action.CONFLICT,
        exhausted=True,
        reason=(
            f"{record.describe()} has used its {MAX_EFFECT_ATTEMPTS} attempts and its outcome "
            "is still not on GitHub; perform the write by hand or remove the conflicting "
            "object, then 'unblock'"
        ),
    )


def _terminal(record: EffectRecord) -> Decision | None:
    if record.stage == Stage.OBSERVED:
        return Decision(Action.DONE, observed=dict(record.observed or {}))
    if record.stage == Stage.CONFLICT:
        return Decision(Action.CONFLICT, reason=record.reason)
    return None


def decide_create(record: EffectRecord, found: Sequence[Found]) -> Decision:
    """D4.2 for a create (K2, K4, K5, K7, K8) over a *complete* identity read.

    ``found`` is every object that carries the identity, in every state the
    kind's read covers (D4.5). One in the intended end state is the write;
    none means the precondition still holds; anything else is a conflict
    naming every object found.
    """
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    if len(found) == 1 and found[0].in_end_state:
        return Decision(Action.OBSERVE, observed=dict(found[0].observed))
    if not found:
        if record.bound_left:
            return Decision(Action.ISSUE)
        return _exhausted(record)
    urls = ", ".join(f.url for f in found)
    if len(found) == 1:
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{record.describe()}: {urls} carries its identity but is not the object the "
                "controller intended (another body, title, head or state); it is never "
                "repaired in place or duplicated"
            ),
        )
    return Decision(
        Action.CONFLICT,
        reason=f"{record.describe()}: {len(found)} objects carry its identity ({urls})",
    )


def decide_acceptance(
    record: EffectRecord, found: Sequence[Found], *, issue_problem: str = ""
) -> Decision:
    """K9 (#211): :func:`decide_create`, except that a due write may be held.

    The exact payload already on the issue is adopted whoever posted it
    (an operator may post it instead of approving), and every conflict is
    decide_create's. ``issue_problem`` (the run's issue is closed, or not in
    the run's repository) holds an adoption as it holds a write (PR #221
    R1-F2): the exact payload on such an issue is not adopted, its URL is
    the hold's ``observed``, and the plan's later writes wait with it. A
    due write is also held while no approval of this record's action id is
    recorded. A hold sends nothing and changes nothing; for an ``attempted``
    record its reason says the earlier write was sent (PR #221 R2-F1).
    """
    decision = decide_create(record, found)
    if decision.action is Action.OBSERVE and issue_problem:
        url = (decision.observed or {}).get("url", "")
        return Decision(
            Action.HOLD,
            observed=decision.observed,
            reason=(
                f"{record.describe()}: its exact payload is on {url}, but {issue_problem}; it "
                "is not adopted while the issue does not qualify, and nothing more was sent"
            ),
        )
    if decision.action is not Action.ISSUE:
        return decision
    if not record.authorized:
        return Decision(
            Action.HOLD,
            reason=(
                f"{record.describe()}: action {record.action_id} awaits the operator's "
                "approval; nothing was sent"
            ),
        )
    if issue_problem:
        # An attempted record's write was sent (PR #221 R2-F1): its comment
        # is not on the issue, or not visible yet, and is not sent again.
        sent = (
            f"the comment of attempt {record.attempts} is not on the issue, and nothing more "
            "is sent while the issue does not qualify"
            if record.stage == Stage.ATTEMPTED
            else "nothing was sent"
        )
        return Decision(Action.HOLD, reason=f"{record.describe()}: {issue_problem}; {sent}")
    return decision


def pr_update_body_sha256(record: EffectRecord) -> str:
    """The digest K12 leaves the PR body at: its payload's, or its base's when it keeps it."""
    if "body" in record.payload:
        return sha256_text(record.body)
    return str(record.precondition["base_sha256"])


def pr_update_holds(record: EffectRecord, body: str, title: str) -> bool:
    """Whether a PR with this exact body and title holds K12's payload (#423, #643).

    The body equals the payload, or, for a record that leaves the body alone,
    is still its base, the body the fixer read; the title equals the payload's
    when the record replaces it, and is not looked at otherwise.
    """
    if "body" in record.payload:
        if body != record.body:
            return False
    elif sha256_text(body) != record.precondition["base_sha256"]:
        return False
    return "title" not in record.payload or title == record.title


def pr_update_observed(record: EffectRecord, body: str, title: str) -> dict:
    """The observation of a K12 record over a PR holding its payload (:func:`pr_update_holds`)."""
    return {
        "url": record.target["pr_url"],
        "body_sha256": sha256_text(body),
        "title_sha256": sha256_text(title) if "title" in record.payload else "",
    }


def decide_pr_body_update(
    record: EffectRecord, body_now: str, title_now: str = "", *, problem: str = ""
) -> Decision:
    """K12 (#423) over the PR's exact body and title, the last read before any write.

    Each part the record replaces is judged by itself: it holds the payload,
    is still its base, or changed outside the plan. A body the record leaves
    alone must still be its base, the body its title was written over; a title
    it leaves alone is not looked at (#643).

    ``problem`` says why the PR does not qualify now (closed, another target, a
    fork, another holder of the marker, or a HEAD, base or merge base off the
    reviewed binding); it is a conflict, written or not, and the engine routes
    a moved revision to REVIEW. Otherwise:

    - the body equals the payload: observed, whoever wrote it. The exact bytes
      of a persisted plan are the plan's, so a lost reply, or an operator who
      posted the payload instead of approving it, is settled by reading; a
      plan whose payload equals its base sends nothing at all (the idempotent
      case), which :attr:`EffectRecord.observed` alone cannot tell, so its
      evidence compares the base digest with the body's;
    - the body is still the base: the write is due, held until an approval of
      this record's action id is recorded, and issued within the attempt
      bound, so an issue that reached nothing is re-sent only over a body read
      to be untouched, never blindly;
    - anything else is a conflict naming the digests, never rebased or written
      over: GitHub offers no conditional update of a body, and a human edit
      outside the plan is not the controller's to adopt or discard.
    """
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    holds = pr_update_holds(record, body_now, title_now)
    if problem:
        part = "body" if "title" not in record.payload else "update"
        written = f"the {part} is written, but " if holds else ""
        return Decision(Action.CONFLICT, reason=f"{record.describe()}: {written}{problem}")
    if holds:
        return Decision(Action.OBSERVE, observed=pr_update_observed(record, body_now, title_now))
    digest = sha256_text(body_now)
    if digest != record.precondition["base_sha256"] and (
        "body" not in record.payload or body_now != record.body
    ):
        expects = (
            f"{record.precondition['base_sha256']} or its payload {sha256_text(record.body)}"
            if "body" in record.payload
            else f"{record.precondition['base_sha256']}, which it leaves as it is"
        )
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{record.describe()}: the PR body changed outside the plan: sha256 {digest}, "
                f"where the plan expects {expects}; it is never written over or adopted"
            ),
        )
    title_digest = sha256_text(title_now)
    if (
        "title" in record.payload
        and title_now != record.title
        and title_digest != record.precondition["base_title_sha256"]
    ):
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{record.describe()}: the PR title changed outside the plan: sha256 "
                f"{title_digest}, where the plan expects "
                f"{record.precondition['base_title_sha256']} or its payload "
                f"{sha256_text(record.title)}; it is never written over or adopted"
            ),
        )
    if not record.authorized:
        return Decision(
            Action.HOLD,
            reason=(
                f"{record.describe()}: action {record.action_id} awaits the operator's "
                "approval; nothing was sent"
            ),
        )
    return Decision(Action.ISSUE) if record.bound_left else _exhausted(record)


@dataclass(frozen=True)
class Listed:
    """One comment of a K10 target's complete listing, as the decision needs it (#243)."""

    url: str
    comment_id: int
    body: str


def decide_operator_comment(
    record: EffectRecord,
    *,
    own: Sequence[Listed],
    misplaced: Sequence[Listed],
    listing: Sequence[Listed],
    defects: Sequence[str] = (),
    target_problem: str = "",
    taken: Mapping[int, str] | None = None,
) -> Decision:
    """K10 (#243): verify an operator-performed comment; never ``ISSUE``.

    ``own`` are the target's comments carrying this record's marker key,
    ``misplaced`` those carrying the key of another record of this plan
    whose target is another issue, ``listing`` the target's complete
    listing (for a binding) and ``defects`` the unreadable
    ``ai-operator-comment`` markers in it. ``taken`` maps the id of each
    comment another action already consumes (observed for it, carrying its
    marker, or verified for it earlier in the round) to that action's id:
    one comment verifies one action (PR #254 R2-F1). Conflict rows are
    evaluated first, so an exact or bound match never hides a conflict: a
    misplaced payload, two comments with this key, one with other bytes, or
    the exact payload on a comment another action consumes. Then the exact
    payload (``exact``), then the bound comment with its digest unchanged
    (``bound``) unless another action consumes it. Everything else is a
    hold, which sends nothing: where :func:`decide_create` would issue, this
    waits for the operator. ``target_problem`` (transferred, deleted,
    unreadable) holds as well. A hold on a target problem or on bound
    evidence that does not verify is :attr:`Decision.failed`; only "nothing
    on the target carries it yet" is not.
    """
    taken = taken or {}
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    action = f"{record.describe()} ({record.action_id})"
    if target_problem:
        return Decision(
            Action.HOLD, reason=f"{action}: {target_problem}; nothing was verified", failed=True
        )
    if defects:
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{action}: the target's comments cannot be read unambiguously "
                f"({'; '.join(defects)}); edit or delete the named comment, then 'unblock'"
            ),
        )
    if misplaced:
        urls = ", ".join(c.url for c in misplaced)
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{action}: {urls} on this issue carries the marker of another operator action "
                "of this plan, which is meant for another issue (a misplaced payload); delete "
                "it here and post it on its own issue, then 'unblock'"
            ),
        )
    if len(own) > 1:
        urls = ", ".join(c.url for c in own)
        return Decision(
            Action.CONFLICT,
            reason=(
                f"{action}: {len(own)} comments carry its marker ({urls}); delete all but one, "
                "then 'unblock'"
            ),
        )
    if own:
        comment = own[0]
        if comment.body != record.body:
            cause = (
                "its bytes differ from the prepared payload only in line endings or trailing "
                "whitespace (an editor or the web UI changes them)"
                if normalized_comment_text(comment.body) == normalized_comment_text(record.body)
                else "its body is not the prepared payload"
            )
            return Decision(
                Action.CONFLICT,
                reason=(
                    f"{action}: {comment.url} carries its marker but {cause}; edit it to the "
                    "exact bytes, or delete it and post the payload through the pipe, then "
                    "'unblock'"
                ),
            )
        other = taken.get(comment.comment_id)
        if other:
            return Decision(
                Action.CONFLICT,
                reason=(
                    f"{action}: {comment.url} carries its exact payload but is already the "
                    f"evidence of {other}, and one comment verifies one action; post the "
                    "payload as a comment of its own and remove this action's marker from "
                    f"{comment.url}, then 'unblock'"
                ),
            )
        return Decision(
            Action.OBSERVE,
            observed={
                "url": comment.url,
                "comment_id": comment.comment_id,
                "evidence": EVIDENCE_EXACT,
                "body_sha256": sha256_text(comment.body),
            },
        )
    binding = record.binding
    if binding is not None:
        other = taken.get(binding["comment_id"])
        if other:
            return Decision(
                Action.HOLD,
                reason=(
                    f"{action}: the bound comment {binding['comment_url']} is the evidence of "
                    f"{other}, and one comment verifies one action; bind another comment or "
                    "post the payload"
                ),
                failed=True,
            )
        bound = [c for c in listing if c.comment_id == binding["comment_id"]]
        if bound and sha256_text(bound[0].body) == binding["body_sha256"]:
            return Decision(
                Action.OBSERVE,
                observed={
                    "url": bound[0].url,
                    "comment_id": bound[0].comment_id,
                    "evidence": EVIDENCE_BOUND,
                    "body_sha256": binding["body_sha256"],
                },
            )
        now = sha256_text(bound[0].body) if bound else "none: the comment is gone"
        return Decision(
            Action.HOLD,
            reason=(
                f"{action}: the bound comment {binding['comment_url']} changed since it was "
                f"bound (bound sha256 {binding['body_sha256']}, now {now}); bind it again or "
                "post the payload"
            ),
            failed=True,
        )
    return Decision(
        Action.HOLD,
        reason=f"{action}: awaiting the operator; no comment on the target carries it yet",
    )


def decide_append(
    record: EffectRecord,
    body_now: str,
    *,
    target_ok: bool,
    carries_block_marker: bool,
    rebase_problem: Callable[[str], str],
) -> Decision:
    """D5.5's table for a body append (K3, K6).

    ``target_ok`` is the kind's other conditions (open, in this repository,
    the K1 candidate as head, ...). ``carries_block_marker`` says whether
    ``body_now`` holds any marker of the block. ``rebase_problem`` judges a
    rebased payload (size and the credential check) and returns "" when it
    may be persisted; its reason names the pattern class only.
    """
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    if body_now == record.body:
        if target_ok:
            return Decision(Action.OBSERVE, observed={"url": _append_target(record)})
        return Decision(
            Action.CONFLICT,
            reason=f"{record.describe()}: the body is written but the target no longer qualifies",
        )
    if not target_ok:
        return Decision(
            Action.CONFLICT,
            reason=f"{record.describe()}: the target no longer meets the kind's conditions",
        )
    if sha256_text(body_now) == record.precondition["base_sha256"]:
        return Decision(Action.ISSUE) if record.bound_left else _exhausted(record)
    if record.stage == Stage.INTENDED and not carries_block_marker:
        problem = rebase_problem(compose_append(body_now, record.payload["block"]))
        if not problem:
            return Decision(Action.REBASE, rebase_body=body_now)
        return Decision(Action.CONFLICT, reason=f"{record.describe()}: no rebase: {problem}")
    if record.stage == Stage.INTENDED:
        why = "the body already carries a marker of the block but is not the payload"
    else:
        why = (
            "after an issue the body equals neither the payload nor its base; a write that "
            "landed and was edited cannot be told from one that never landed"
        )
    return Decision(Action.CONFLICT, reason=f"{record.describe()}: {why}")


def decide_replace(record: EffectRecord, body_now: str, *, target_ok: bool) -> Decision:
    """K11 (#414): a body replaced only over the exact body it was planned on.

    The body already equal to the payload is the write (whoever made it,
    D9.3), observed while the target qualifies. The body still equal to the
    one read when the takeover was planned is the precondition: the write is
    issued within the bound. Anything else is a conflict and nothing is
    sent: the body changed since it was read (a concurrent edit is never
    overwritten, and there is no rebase), or, after an issue, a write that
    landed and was edited cannot be told from one that never landed.
    """
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    if body_now == record.body:
        if target_ok:
            return Decision(Action.OBSERVE, observed={"url": record.target["pr_url"]})
        return Decision(
            Action.CONFLICT,
            reason=f"{record.describe()}: the body is written but the PR no longer qualifies",
        )
    if not target_ok:
        return Decision(
            Action.CONFLICT,
            reason=f"{record.describe()}: the PR no longer meets the takeover's conditions",
        )
    if sha256_text(body_now) == record.precondition["base_sha256"]:
        return Decision(Action.ISSUE) if record.bound_left else _exhausted(record)
    return Decision(
        Action.CONFLICT,
        reason=(
            f"{record.describe()}: the PR body changed since the takeover read it, so it is not "
            "written over; read the PR and run 'unblock --take-over' again"
        ),
    )


def _append_target(record: EffectRecord) -> str:
    return str(record.target.get("pr_url") or record.target.get("issue_url"))


def decide_push(record: EffectRecord, remote_head: str | None) -> Decision:
    """K1's windows: the ref at the candidate is observed, at the expected old value is
    pushed (within the bound), anywhere else is a conflict naming both SHAs."""
    terminal = _terminal(record)
    if terminal is not None:
        return terminal
    candidate = record.payload["sha"]
    expected = record.precondition["expected_old"]
    ref = record.target["ref"]
    if remote_head == candidate:
        return Decision(Action.OBSERVE, observed={"sha": candidate})
    if remote_head == expected:
        return Decision(Action.ISSUE) if record.bound_left else _exhausted(record)
    return Decision(
        Action.CONFLICT,
        reason=(
            f"{record.describe()}: {ref} is at {remote_head or 'nothing'}, neither the "
            f"expected {expected or 'absent ref'} nor the candidate {candidate}"
        ),
    )
