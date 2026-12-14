"""K12, the replacement of the run's own PR's description and title (#423, #643).

What the engine asks of a K12 record besides driving it: the record planned
from a fixer's text and the PR's exact read, the receipt the next reviewer is
handed, the outcome kept for ``status``, and the words an operator reads for
it. Each is a pure function of its arguments; nothing here reads GitHub or
the state. The decision over the PR as read is :func:`effects.decide_pr_body_update`.

A record replaces the body, the title or both (ADR 0004 K12, amended by
#643). A part it leaves out is not written. A body it leaves alone must still
be its base, the description the title was written over; a title it leaves
alone is not looked at.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .claims import IMPLEMENTATION
from .effects import (
    APPEND_SEPARATOR,
    AUTHORIZATION_OPERATOR,
    AUTHORIZATION_POLICY,
    MAX_BODY_CHARS,
    EffectKind,
    EffectOwner,
    EffectRecord,
    Stage,
    pr_body_action_id,
    pr_body_update_body,
    pr_update_body_sha256,
    protected_pr_body_block,
    sha256_text,
    verification_title_problem,
)
from .result_parser import published_payload_problem
from .validation import parse_issue_url, parse_pr_url


def plan_pr_description_update(
    position: int,
    owner: EffectOwner,
    *,
    text: str,
    title: str,
    body: str,
    current_title: str,
    issue_url: str,
    run_id: str,
    reviewed: tuple[str, str, str],
    by_policy: bool,
    verification: Callable[[int], str],
) -> EffectRecord | str:
    """The K12 record replacing ``body`` by ``text`` and the title by ``title``, or why not.

    Either of ``text`` and ``title`` may be "", which leaves that part as it
    is, never both. ``body`` and ``current_title`` are the PR's exact bytes,
    the bases the record is bound to; ``reviewed`` is the reviewed HEAD, base
    ref and merge base the findings were raised on.

    The target is the run's bound PR, derived from ``owner`` and never from
    the result; what precedes the text is derived from ``body``. The
    authorization is the policy at plan time, recorded with the record so a
    later configuration change never widens it: ``by_policy`` (``auto``)
    approves the record's own action id; anything else waits for the
    operator's approval of that id. A body or title the controller would
    refuse to publish is refused here, before the record is validated. The
    body must qualify even when only the title is replaced: its marker is the
    record's identity, and it is the description the title was written over.

    A replaced body carries the controller's verification block between the
    protected block and the text (#624): ``verification`` renders it from
    the controller's records, given the characters GitHub's limit leaves it,
    and returns "" when even its smallest form does not fit, which refuses
    the text as too long. Nothing of the block ``body`` may hold is kept:
    anyone who can edit the description could have written those bytes (PR
    #655 R2-F1). A text with a line that reads as the block's heading is
    refused (:func:`~autoforge.effects.verification_title_problem`).
    """
    issue = parse_issue_url(issue_url).canonical
    pr_url = parse_pr_url(owner.pr_url).canonical
    block, problem = protected_pr_body_block(body, issue, run_id)
    if problem:
        return f"the body of PR {pr_url} may not be replaced: {problem}"
    marker = IMPLEMENTATION.pattern.search(body)
    assert marker is not None  # protected_pr_body_block found exactly one
    payload: dict[str, str] = {}
    if text:
        problem = verification_title_problem("replacement PR description", text)
        if problem:
            return problem
        room = MAX_BODY_CHARS - len(block) - 2 * len(APPEND_SEPARATOR) - len(text)
        section = verification(room)
        if not section:
            return (
                f"the replacement PR description holds {len(text)} characters, which with "
                "the controller's markers and its verification section is over GitHub's "
                f"limit of {MAX_BODY_CHARS}; shorten it and re-emit the CONTROL_RESULT"
            )
        composed = pr_body_update_body(text, block, section)
        problem = published_payload_problem("replacement PR description", composed) or ""
        if problem:
            return problem
        if len(composed) > MAX_BODY_CHARS:
            return (
                f"the replacement PR description with the controller's markers holds "
                f"{len(composed)} characters, over GitHub's limit of {MAX_BODY_CHARS}; "
                "shorten it and re-emit the CONTROL_RESULT"
            )
        payload["body"] = composed
    if title:
        problem = published_payload_problem("replacement PR title", title) or ""
        if problem:
            return problem
        payload["title"] = title
    identity = {"pr_url": pr_url, "marker": marker.group(0)}
    target = {"pr_url": pr_url}
    head, base_ref, merge_base = reviewed
    return EffectRecord.plan(
        position,
        EffectKind.PR_BODY_UPDATE,
        owner,
        identity=identity,
        target=target,
        precondition={
            "base_sha256": sha256_text(body),
            "base_title_sha256": sha256_text(current_title) if title else "",
            "reviewed_head_sha": head,
            "reviewed_base_ref": base_ref,
            "reviewed_merge_base_sha": merge_base,
            "authorization": AUTHORIZATION_POLICY if by_policy else AUTHORIZATION_OPERATOR,
            "approved_action_id": (
                pr_body_action_id(owner, identity, target, payload) if by_policy else ""
            ),
        },
        payload=payload,
    )


def pr_update_receipt(record: EffectRecord) -> dict:
    """What the next reviewer is handed for an observed K12: facts, no judgement.

    The title's digests are "" when the update left the title alone (#643).
    """
    body = str((record.observed or {})["body_sha256"])
    base = str(record.precondition["base_sha256"])
    title = str((record.observed or {})["title_sha256"])
    base_title = str(record.precondition["base_title_sha256"])
    return {
        "action_id": record.action_id,
        "pr_url": record.target["pr_url"],
        "base_sha256": base,
        "body_sha256": body,
        "base_title_sha256": base_title,
        "title_sha256": title,
        "reviewed_head_sha": record.precondition["reviewed_head_sha"],
        "changed": base != body or base_title != title,
    }


def pr_update_outcome(
    record: EffectRecord,
    *,
    round_: int,
    finding_ids: list[str],
    outcome: str,
    at: str,
    reason: str,
) -> dict:
    """One ``pr_body_outcomes`` entry for ``record``: its digests, and what became of it."""
    body = pr_update_body_sha256(record)
    base = str(record.precondition["base_sha256"])
    title = sha256_text(record.title) if "title" in record.payload else ""
    base_title = str(record.precondition["base_title_sha256"])
    return {
        "action_id": record.action_id,
        "round": round_,
        "finding_ids": finding_ids,
        "outcome": outcome,
        "at": at,
        "base_sha256": base,
        "body_sha256": body,
        "base_title_sha256": base_title,
        "title_sha256": title,
        "changed": base != body or base_title != title,
        "reason": reason,
    }


@dataclass(frozen=True)
class PrUpdateWords:
    """How operator text names the parts of the PR one K12 payload shape replaces.

    Every K12 hold, conflict, refusal and recovery step takes its words about
    the PR from here, never from a literal, so no message can direct an edit
    of a part the record does not replace (PR #653 R1-F2, R2-F1). The payload
    of a title-only record, as ``status --action`` prints it, is its title,
    and its description must stay at its base.
    """

    #: What the record replaces: "description", "title" or both.
    parts: str
    #: The subject of "... holds the payload", agreeing with its verb.
    holds: str
    #: What follows the payload when the PR holds it: the part it leaves alone.
    held_rest: str
    #: How to move the PR off the payload, touching only the parts it replaces.
    unset: str
    #: The PR as a decline keeps it and the fixer then reads it.
    as_is: str
    #: The parts whose edit after verification takes the PR off the payload.
    changed: str


#: Keyed by :func:`pr_update_shape`; a test drives every K12 unblock and
#: recovery text through each shape.
PR_UPDATE_WORDS: dict[str, PrUpdateWords] = {
    "body": PrUpdateWords(
        parts="description",
        holds="the PR description holds",
        held_rest="",
        unset="change the PR description",
        as_is="the PR description as it is",
        changed="the PR description",
    ),
    "title": PrUpdateWords(
        parts="title",
        holds="the PR title holds",
        held_rest=", with the description at its base",
        unset=(
            "change the PR title and leave the description at its base: only the title is "
            "the payload, so never edit the description to reject it"
        ),
        as_is="the PR title and description as they are",
        changed="the PR title or description",
    ),
    "both": PrUpdateWords(
        parts="description and title",
        holds="the PR description and title hold",
        held_rest="",
        unset="change the PR title or the description",
        as_is="the PR description and title as they are",
        changed="the PR description or title",
    ),
}


def pr_update_shape(record: EffectRecord) -> str:
    """Which parts a K12 record replaces: ``body``, ``title`` or ``both``."""
    if "title" not in record.payload:
        return "body"
    return "both" if "body" in record.payload else "title"


def pr_update_words(record: EffectRecord) -> PrUpdateWords:
    """The operator's words for the parts ``record`` replaces (:class:`PrUpdateWords`)."""
    return PR_UPDATE_WORDS[pr_update_shape(record)]


def pr_update_parts(record: EffectRecord) -> str:
    """What a K12 record replaces, in an operator's words."""
    return pr_update_words(record).parts


def pr_update_held_text(record: EffectRecord, payload: str) -> str:
    """That the PR holds ``payload`` (the words naming it), part by part (PR #653 R2-F1)."""
    words = pr_update_words(record)
    return f"{words.holds} {payload}{words.held_rest}"


def pr_update_decline_held_text(record: EffectRecord) -> str:
    """Why a decline of ``record`` is refused over a PR holding its payload, and the way on.

    The way on changes only the parts the record replaces: a title-only
    payload is rejected by changing the title, never the description
    (PR #653 R2-F1).
    """
    held = pr_update_held_text(record, "its exact payload")
    return f"{held}. To decline it, {pr_update_words(record).unset} first"


def pr_update_found_text(record: EffectRecord, body: str, title: str) -> str:
    """The digests of the parts of a PR read off ``record``'s payload, for its conflict."""
    if "title" not in record.payload:
        return f"sha256 {sha256_text(body)}"
    return f"body sha256 {sha256_text(body)}, title sha256 {sha256_text(title)}"


def pr_update_payload_text(record: EffectRecord, status_command: str) -> str:
    """A K12 payload as an operator's text names it: its digests and how to print it.

    A replacement title is named by its text too: it is one line, and
    ``status`` shows it the same way. ``status_command`` prints the body, or
    the title of a record that leaves the body alone.
    """
    parts = []
    if "body" in record.payload:
        parts.append(f"body sha256 {sha256_text(record.body)}")
    else:
        parts.append(f"the body left at sha256 {record.precondition['base_sha256']}")
    if "title" in record.payload:
        parts.append(f"title {record.title!r} (sha256 {sha256_text(record.title)})")
    return f"{' and '.join(parts)} ({status_command})"


def pr_update_set_text(
    record: EffectRecord, payload: str = "that payload", *, back: bool = False
) -> str:
    """How an operator makes the PR hold ``record``'s payload, part by part (PR #653 R1-F2).

    The instruction names each part the record replaces and nothing else:
    the description set to ``payload`` (the words naming the payload body),
    the title set to the payload title, or both. A record that leaves the
    body alone never directs the description to its payload, which
    ``status --action`` prints as the title then: the description stays at,
    or goes back to, its base, the body the title was written over. ``back``
    words it as a restoration.
    """
    again = " back" if back else ""
    title = f"the PR title{again} to exactly {record.title!r}"
    if "body" not in record.payload:
        return (
            f"set {title}, with the PR description at its base, sha256 "
            f"{record.precondition['base_sha256']}: only the title is replaced, so never paste "
            "it into the description"
        )
    text = f"set the PR description{again} to exactly {payload}"
    if "title" in record.payload:
        text += f", and {title}"
    return text


def pr_update_base_text(record: EffectRecord) -> str:
    """What a K12 record expects the PR to hold before its write: its bases, by digest."""
    text = f"the body back to exactly sha256 {record.precondition['base_sha256']}"
    if "title" in record.payload:
        text += f" and the title to sha256 {record.precondition['base_title_sha256']}"
    return text


def later_writes_out(records: Sequence[EffectRecord], record: EffectRecord) -> bool:
    """Whether a write the plan orders after ``record`` may be out (PR #467 R1-F1)."""
    return any(r.attempts or r.stage is not Stage.INTENDED for r in records[record.position + 1 :])
