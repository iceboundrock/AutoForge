"""A review round's inline comments and the threads they start (#651): pure logic.

The round's review comment (K4) is the record of a REVIEW round: the merge
gate, FIX and recovery read it and ``review_history``, never anything here.
This module decides what the controller *also* shows on the PR's diff:

- **Where a finding may sit.** A finding's ``anchor`` is the reviewer's
  claim. :class:`ReviewDiff` is the reviewed diff as GitHub computes it for
  the bound revision (the compare of the merge base and the reviewed HEAD),
  and an anchor is used only when every line it names is a line of one hunk
  of that diff on the side it names. Any other finding stays in the round's
  comment only; an anchor never makes a result invalid.
- **What K14 posts.** One pull-request review per round, its body a short
  pointer ending with the ``ai-review-inline`` marker, and one comment per
  anchored finding, each ending with its ``ai-review-finding`` marker.
  Every body is rendered here from the validated finding, so a saved plan
  can be checked against its context on load exactly as K4's body is.
- **Which threads K15 resolves.** Only a thread the controller started for
  a finding of the previous round, in the review that round's K14
  observed, still unresolved and with no reply, whose finding the last FIX
  claimed ``fixed`` with a commit the controller verified, and which no
  finding of this round links through ``same_root_cause_as``. Anything
  else, a reply in the thread included, is left for a human.

Nothing here reads GitHub, persists, or decides a phase.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .claims import (
    REVIEW_FINDING,
    render_review_finding_marker,
    render_review_inline_marker,
    scan,
)
from .result_parser import (
    Finding,
    FindingAnchor,
    published_markdown_problem,
    published_payload_problem,
)

# The ``@@ -a[,b] +c[,d] @@`` line that opens a hunk of a unified diff patch.
_HUNK_RE = re.compile(
    r"^@@ -(?P<old>\d+)(?:,(?P<old_n>\d+))? \+(?P<new>\d+)(?:,(?P<new_n>\d+))? @@"
)
# GitHub's own limit for one comment body; a comment never comes near it,
# because a finding's fields are bounded far below it.
MAX_INLINE_COMMENT_CHARS = 65536

RIGHT = "RIGHT"
LEFT = "LEFT"


# -- the reviewed diff ---------------------------------------------------------------


@dataclass(frozen=True)
class DiffFile:
    """One file of the reviewed diff: the lines a comment may name, by side.

    ``lines[side]`` maps each line number that appears in a hunk on that
    side to the hunk's index in the file, so a range can be held to one
    hunk. A file GitHub sent without a patch (binary, or too large to show)
    has no lines, and no anchor in it is used.
    """

    path: str
    lines: Mapping[str, Mapping[int, int]]


@dataclass(frozen=True)
class ReviewDiff:
    """The reviewed diff as GitHub computes it, by the path a comment names."""

    files: Mapping[str, DiffFile]

    @classmethod
    def from_patches(cls, patches: Iterable[tuple[str, str | None]]) -> ReviewDiff:
        """``patches`` are (path, unified patch or ``None``) as GitHub's compare lists them."""
        files: dict[str, DiffFile] = {}
        for path, patch in patches:
            files[path] = DiffFile(path, parse_patch(patch) if patch else {RIGHT: {}, LEFT: {}})
        return cls(files)


def parse_patch(patch: str) -> dict[str, dict[int, int]]:
    """The commentable lines of one file's unified ``patch``, by side, with their hunk.

    A context line is on both sides (its new number on ``RIGHT``, its old on
    ``LEFT``), an added line on ``RIGHT``, a removed line on ``LEFT``. A
    line the patch cannot be read past (text before the first hunk header,
    a hunk longer than its header says) ends the parse: what was read is
    kept, and nothing is guessed.
    """
    right: dict[int, int] = {}
    left: dict[int, int] = {}
    hunk = -1
    old = new = 0
    old_left = new_left = 0
    for raw in patch.split("\n"):
        header = _HUNK_RE.match(raw)
        if header is not None:
            hunk += 1
            old = int(header.group("old"))
            new = int(header.group("new"))
            old_left = int(header.group("old_n") or "1")
            new_left = int(header.group("new_n") or "1")
            continue
        if hunk < 0 or raw.startswith("\\"):
            continue
        if raw.startswith("+"):
            if new_left <= 0:
                break
            right[new] = hunk
            new += 1
            new_left -= 1
        elif raw.startswith("-"):
            if old_left <= 0:
                break
            left[old] = hunk
            old += 1
            old_left -= 1
        elif raw.startswith(" ") or raw == "":
            if old_left <= 0 or new_left <= 0:
                continue
            right[new] = hunk
            left[old] = hunk
            new += 1
            old += 1
            new_left -= 1
            old_left -= 1
        else:
            break
    return {RIGHT: right, LEFT: left}


def anchor_problem(anchor: FindingAnchor, diff: ReviewDiff) -> str | None:
    """Why ``anchor`` cannot carry an inline comment on ``diff``, or ``None``."""
    file = diff.files.get(anchor.path)
    if file is None:
        return f"{anchor.path!r} is not a file of the reviewed diff"
    lines = file.lines.get(anchor.side, {})
    if anchor.line not in lines:
        return f"line {anchor.line} of {anchor.path!r} is not in a hunk on the {anchor.side} side"
    if anchor.start_line:
        if anchor.start_line not in lines:
            return (
                f"line {anchor.start_line} of {anchor.path!r} is not in a hunk on the "
                f"{anchor.side} side"
            )
        if lines[anchor.start_line] != lines[anchor.line]:
            return f"lines {anchor.start_line} to {anchor.line} of {anchor.path!r} span two hunks"
    return None


# -- what K14 posts ------------------------------------------------------------------


@dataclass(frozen=True)
class InlineComment:
    """One inline comment of a round's K14 review, as it is sent and read back."""

    finding_id: str
    path: str
    line: int
    side: str
    start_line: int
    body: str

    def to_dict(self) -> dict:
        return {
            "finding_id": self.finding_id,
            "path": self.path,
            "line": self.line,
            "side": self.side,
            "start_line": self.start_line,
            "body": self.body,
        }

    def api_payload(self) -> dict:
        """The comment as the create-review endpoint takes it."""
        sent: dict = {"path": self.path, "line": self.line, "side": self.side, "body": self.body}
        if self.start_line:
            sent["start_line"] = self.start_line
            sent["start_side"] = self.side
        return sent


def comment_text(finding: Finding) -> str:
    """The comment of ``finding`` up to its marker: every block from the validated finding."""
    heading = f"**{finding.id} [{finding.classification}]**"
    lines = [heading]
    if finding.title:
        # A block of its own, like every reviewer field in the K4 comment, so
        # an unpaired backtick ends with its own line.
        lines.extend(["", finding.title])
    lines.extend(["", "Required resolution:", "", finding.required_resolution])
    lines.extend(
        [
            "",
            "The round's review comment holds every finding and the verdict; this thread is "
            "a view of it.",
        ]
    )
    return "\n".join(lines)


def comment_body(finding: Finding, round_: int, head: str) -> str:
    """The inline comment of ``finding``: its text, then its ``ai-review-finding`` marker."""
    return f"{comment_text(finding)}\n\n{render_review_finding_marker(round_, finding.id, head)}"


def comment_problem(finding: Finding, round_: int, head: str) -> str | None:
    """Why ``finding``'s inline comment may not be published as rendered, or ``None``.

    Each field passed the published-content policy in the K4 comment; here
    it is composed again, so the composition is judged again: the mention
    rule before the marker, the credential rule on the whole body.
    """
    subject = f"the inline comment of {finding.id}"
    body = comment_body(finding, round_, head)
    if len(body) > MAX_INLINE_COMMENT_CHARS:
        return f"{subject} is longer than GitHub's comment limit"
    return published_markdown_problem(subject, comment_text(finding)) or (
        published_payload_problem(subject, body)
    )


def review_body(
    round_: int, head: str, base: str, merge_base: str, finding_ids: Sequence[str]
) -> str:
    """K14's review body: a pointer to the round's comment, then its marker."""
    text = (
        f"AI code review, round {round_}: inline comments on {len(finding_ids)} of the round's "
        "findings. The round's review comment is the record; a thread here is a view of one "
        "finding, and resolving or replying to it changes nothing the controller decides."
    )
    marker = render_review_inline_marker(round_, head, base, merge_base, finding_ids)
    return f"{text}\n\n{marker}"


@dataclass(frozen=True)
class InlinePlan:
    """What K14 sends for a round, and why each other finding has no inline comment."""

    comments: tuple[InlineComment, ...]
    skipped: tuple[tuple[str, str], ...]  # (finding id, reason)

    @property
    def finding_ids(self) -> tuple[str, ...]:
        return tuple(c.finding_id for c in self.comments)


def plan_inline_comments(
    findings: Sequence[Finding], round_: int, head: str, diff: ReviewDiff
) -> InlinePlan:
    """One comment per finding whose anchor is in ``diff`` and whose comment is publishable.

    A finding without an anchor (the parser drops a malformed one), with one
    outside the diff, or whose composed comment the published-content policy
    refuses, is skipped with its reason: it stays in the round's comment,
    and nothing is rejected.
    """
    comments: list[InlineComment] = []
    skipped: list[tuple[str, str]] = []
    for finding in findings:
        anchor = finding.anchor
        if anchor is None:
            why = finding.anchor_refused
            skipped.append(
                (finding.id, f"its anchor was not used: {why}" if why else "it has no anchor")
            )
            continue
        problem = anchor_problem(anchor, diff) or comment_problem(finding, round_, head)
        if problem:
            skipped.append((finding.id, problem))
            continue
        comments.append(
            InlineComment(
                finding_id=finding.id,
                path=anchor.path,
                line=anchor.line,
                side=anchor.side,
                start_line=anchor.start_line,
                body=comment_body(finding, round_, head),
            )
        )
    return InlinePlan(tuple(comments), tuple(skipped))


def expected_comments(
    findings: Sequence[Finding], round_: int, head: str, finding_ids: Sequence[str]
) -> tuple[InlineComment, ...]:
    """The comments a K14 naming ``finding_ids`` must carry, rendered from ``findings``.

    Used on load: a saved K14 plan is the controller's rendering of the
    context's findings, the ones its marker names, in that order, each at
    its anchor. Raises :class:`ValueError` naming what disagrees.
    """
    by_id = {f.id: f for f in findings}
    out: list[InlineComment] = []
    for fid in finding_ids:
        finding = by_id.get(fid)
        if finding is None or finding.anchor is None:
            raise ValueError(f"names {fid}, which is no anchored finding of the round")
        problem = comment_problem(finding, round_, head)
        if problem:
            raise ValueError(problem)
        anchor = finding.anchor
        out.append(
            InlineComment(
                fid,
                anchor.path,
                anchor.line,
                anchor.side,
                anchor.start_line,
                comment_body(finding, round_, head),
            )
        )
    return tuple(out)


# -- which threads K15 resolves ------------------------------------------------------


@dataclass(frozen=True)
class ThreadInfo:
    """A review thread as the controller reads it: what K15 decides on."""

    thread_id: str
    is_resolved: bool
    comment_count: int
    first_body: str
    first_review_id: int | None
    first_edited: bool = False


@dataclass(frozen=True)
class ThreadToResolve:
    """One thread K15 resolves: the controller's thread of one earlier finding."""

    thread_id: str
    finding_id: str
    marker: str


def finding_of_thread(thread: ThreadInfo) -> tuple[int, str, str] | None:
    """(round, finding id, head) of the one ``ai-review-finding`` marker opening ``thread``."""
    found = scan(REVIEW_FINDING, thread.first_body)
    if found.defects or len(found.claims) != 1:
        return None
    claim = found.claims[0]
    return claim.round, claim.finding_id, claim.reviewed_head_sha


def threads_to_resolve(
    *,
    previous_round: int,
    previous_head: str,
    inline_review_id: int,
    fix_resolutions: Sequence[Mapping[str, object]],
    findings: Sequence[Finding],
    threads: Sequence[ThreadInfo],
) -> list[ThreadToResolve]:
    """The previous round's threads this round may resolve, in thread order.

    A thread qualifies only when all of these hold: its first comment is in
    the review ``inline_review_id`` (the K14 the previous round observed)
    and carries exactly one ``ai-review-finding`` marker of the previous
    round at ``previous_head`` and was never edited (an edit may be a
    human's objection written into it); it is unresolved and has no reply; its
    finding's FIX resolution is ``fixed`` with a commit; no finding of this
    round names it in ``same_root_cause_as``; and no other thread claims
    the same finding. Everything else stays open for a human.
    """
    fixed = {
        str(r.get("finding_id")): str(r.get("commit_sha") or "")
        for r in fix_resolutions
        if r.get("resolution") == "fixed"
    }
    linked = {link for f in findings for link in f.same_root_cause_as}
    claimed: dict[str, list[ThreadInfo]] = {}
    for thread in threads:
        if thread.first_review_id != inline_review_id:
            continue
        found = finding_of_thread(thread)
        if found is None:
            continue
        round_, fid, head = found
        if round_ != previous_round or head != previous_head.lower():
            continue
        claimed.setdefault(fid, []).append(thread)
    out: list[ThreadToResolve] = []
    for fid, holders in claimed.items():
        if len(holders) != 1 or not fixed.get(fid) or fid in linked:
            continue
        thread = holders[0]
        if thread.is_resolved or thread.comment_count != 1 or thread.first_edited:
            continue
        out.append(
            ThreadToResolve(
                thread.thread_id,
                fid,
                render_review_finding_marker(previous_round, fid, previous_head),
            )
        )
    return out
