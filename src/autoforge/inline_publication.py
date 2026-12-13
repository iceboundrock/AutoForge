"""A REVIEW round's inline review (K14) and thread resolutions (K15): plan and drive (#651).

The engine plans a round's review comment (K4) and hands this module the
rest of the round's publication:

- :func:`plan_inline_records` reads what the plan needs from GitHub (the
  reviewed diff as GitHub computes it for the bound revision, and the PR's
  review threads when the previous round left any the controller may
  resolve) and returns the records to save after K4, in plan order. A read
  that fails is never a reason to stop: the round's comment is the record,
  so the round then has no inline comments, or resolves no thread, and the
  reason is returned as a note. The notes come back in their stored form,
  for the engine to save with the plan: the reads are not made again, so an
  entry that completes the round from the saved plan reports them from
  there (PR #652 review).
- :func:`drive_advisory` reconciles and issues those records once K4 is
  observed. Every record still reaches a terminal stage before the phase
  completes, and a write whose outcome is not readable yet propagates for
  'resume', as for every effect (ADR 0004 D4.3). A conflict, or a GitHub
  refusal the read-back confirms, ends that record only: these kinds are
  advisory (``effects.ADVISORY_KINDS``), and the outcome is reported, never
  a block. The plan's saved notes are reported with it.

Nothing here decides a phase, and the engine reads only the observed review
id back, which it records in the round's ``review_history`` entry for the
next round's thread resolutions.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .claims import render_review_inline_marker
from .effect_ops import ReviewInlineOp, ReviewThreadResolveOp, drive
from .effects import (
    ADVISORY_KINDS,
    Action,
    EffectKind,
    EffectOwner,
    EffectRecord,
    Stage,
    stored_inline_note,
)
from .errors import GitHubError, GitHubUnavailableError, StateError
from .github import GitHubClient
from .inline_review import (
    ReviewDiff,
    ThreadInfo,
    plan_inline_comments,
    review_body,
    threads_to_resolve,
)
from .loop_guard import round_fix_resolutions
from .result_parser import Finding
from .validation import parse_pr_url

Persist = Callable[[EffectRecord], None]


@dataclass(frozen=True)
class AdvisoryOutcome:
    """What the round's inline publication came to: the K14 review id, notes, and a stop.

    ``notes`` holds the plan's saved notes first (what planning left out),
    then what driving the records added (a record that was not completed).

    ``unreadable`` is set, and the records after the one it names are left
    as they were, when a record whose write may have left the process
    (``attempted``) could not be read back conclusively: whether it landed
    is unknown, so it is neither settled nor sent again, and the round
    stops for the operator with the record kept for the next entry.
    """

    review_id: int = 0
    notes: tuple[str, ...] = ()
    unreadable: str = ""

    @property
    def suffix(self) -> str:
        """The notes as a clause to append to the step's message, "" when none."""
        return "".join(f"; {note}" for note in self.notes)


def plan_inline_records(
    github: GitHubClient,
    owner: EffectOwner,
    findings: Sequence[Finding],
    *,
    round_: int,
    head: str,
    base: str,
    merge_base: str,
    repository: str,
    history: Sequence[dict],
    first_position: int,
) -> tuple[list[EffectRecord], tuple[str, ...]]:
    """The round's K14 (when a finding is anchored in the diff) and K15 records, and notes.

    The notes say what was left out and why, each as it is persisted
    (:func:`~autoforge.effects.stored_inline_note`): the engine saves them
    in the plan's context, so the step that saved the plan and a later entry
    that completes it report the same text.
    """
    pr_url = parse_pr_url(owner.pr_url).canonical
    records: list[EffectRecord] = []
    notes: list[str] = []
    if any(f.anchor is not None for f in findings):
        try:
            patches = github.get_compare_patches(repository, merge_base, head)
        except GitHubError as exc:
            notes.append(f"no inline comments: the reviewed diff could not be read ({exc})")
            patches = None
        if patches is not None:
            diff = ReviewDiff.from_patches((p.path, p.patch) for p in patches)
            plan = plan_inline_comments(findings, round_, head, diff)
            notes.extend(f"{fid} has no inline comment: {why}" for fid, why in plan.skipped)
            if plan.comments:
                marker = render_review_inline_marker(
                    round_, head, base, merge_base, plan.finding_ids
                )
                records.append(
                    EffectRecord.plan(
                        first_position,
                        EffectKind.REVIEW_INLINE,
                        owner,
                        identity={"pr_url": pr_url, "marker": marker},
                        target={"pr_url": pr_url, "commit_id": head.lower()},
                        precondition={"absent": True},
                        payload={
                            "body": review_body(round_, head, base, merge_base, plan.finding_ids),
                            "comments": [c.to_dict() for c in plan.comments],
                        },
                    )
                )
    else:
        # No anchor to place, so no diff is read; a malformed one is still reported.
        notes.extend(
            f"{f.id} has no inline comment: its anchor was not used: {f.anchor_refused}"
            for f in findings
            if f.anchor_refused
        )
    previous = next((e for e in history if e.get("round") == round_ - 1), None)
    review_id = int(previous.get("inline_review_id") or 0) if previous else 0
    resolutions = round_fix_resolutions(previous) if previous else []
    if previous is None or not review_id or not resolutions:
        return records, _stored(notes)
    try:
        rows = github.list_review_threads(pr_url)
    except GitHubError as exc:
        notes.append(
            f"no thread of round {round_ - 1} resolved: its threads could not be read ({exc})"
        )
        return records, _stored(notes)
    threads = [
        ThreadInfo(
            r.thread_id,
            r.is_resolved,
            r.comment_count,
            r.first_body,
            r.first_review_id,
            r.first_edited,
        )
        for r in rows
    ]
    for thread in threads_to_resolve(
        previous_round=round_ - 1,
        previous_head=str(previous.get("reviewed_head_sha", "")),
        inline_review_id=review_id,
        fix_resolutions=resolutions,
        findings=findings,
        threads=threads,
    ):
        records.append(
            EffectRecord.plan(
                first_position + len(records),
                EffectKind.REVIEW_THREAD_RESOLVE,
                owner,
                identity={"pr_url": pr_url, "thread_id": thread.thread_id, "marker": thread.marker},
                target={"pr_url": pr_url, "thread_id": thread.thread_id},
                precondition={"review_id": review_id},
                payload={},
            )
        )
    return records, _stored(notes)


def _stored(notes: Sequence[str]) -> tuple[str, ...]:
    return tuple(stored_inline_note(note) for note in notes)


def drive_advisory(
    records: Sequence[EffectRecord],
    github: GitHubClient,
    persist: Persist,
    *,
    stale: str = "",
    recheck: Callable[[], str] | None = None,
    planned: Sequence[str] = (),
) -> AdvisoryOutcome:
    """Reconcile and issue each advisory record once; a failure ends that record only.

    The engine calls it after its post-review re-read of the PR, whose
    check that the PR is still the run's own (#414) is the one before any
    of these records is sent: a takeover raises there and is never an
    advisory matter.

    ``stale`` is why the round no longer describes the PR's revision (its
    HEAD, base or merge base moved during the review), "" when it still
    does. A stale round sends no thread resolution: the threads it would
    resolve were judged on a revision the PR no longer has, and a later
    push may have undone the fix. Its K15 records are read, never sent
    (:func:`_settle_unsent`); its K14 is driven as usual, since it is
    pinned to the HEAD the round reviewed.

    ``recheck`` reads the PR again and says why the round no longer
    describes it, "" when it still does. It is called right before each
    K15 record is driven, so a push during K14 or between two resolutions
    stops every resolution after it (PR #652 review): from the first
    answer that is not "", the rest of the round's K15 records are settled
    as a stale round's. What remains is the window between the last
    recheck and GitHub applying the mutation, which no read can close; the
    engine's final re-read before it consumes the round decides whether
    the round itself is stale.

    A conclusive read failure (:class:`GitHubError`) ends a record that
    was never sent with a conflict. Once its write may have left the
    process (the record is ``attempted``, in this entry or an earlier one),
    the same failure means its outcome is unknown: the record is left as
    persisted and :attr:`AdvisoryOutcome.unreadable` says why, so the round
    stops rather than settle or resend it.

    ``planned`` is the plan's saved notes (``ReviewContext.inline_notes``).
    They lead the outcome's notes on every entry, so the step that
    completes the round reports them whether or not it is the one that
    planned it.
    """
    notes: list[str] = list(planned)
    review_id = 0
    for record in records:
        if record.kind not in ADVISORY_KINDS:
            raise StateError(f"{record.describe()} is no advisory record of a REVIEW plan")
        if record.pending:
            latest = [record]

            def keep(saved: EffectRecord, latest: list[EffectRecord] = latest) -> None:
                persist(saved)
                latest[0] = saved

            try:
                if record.kind is EffectKind.REVIEW_THREAD_RESOLVE and not stale and recheck:
                    stale = recheck()
                if stale and record.kind is EffectKind.REVIEW_THREAD_RESOLVE:
                    record = _settle_unsent(record, ReviewThreadResolveOp(github), keep, stale)
                else:
                    record = drive(record, _op(record, github), keep).record
            except GitHubUnavailableError:
                raise
            except GitHubError as exc:
                if latest[0].stage is Stage.ATTEMPTED:
                    return AdvisoryOutcome(
                        review_id,
                        tuple(notes),
                        unreadable=(
                            f"{record.describe()} was sent but could not be read back: {exc}. "
                            "This is not a transient failure (authentication, permissions, or "
                            "malformed data); whether it landed is unknown, so it is kept and "
                            "nothing is sent again. Fix the cause, then 'unblock'"
                        ),
                    )
                record = latest[0].conflicting(f"{record.describe()}: GitHub refused it ({exc})")
                persist(record)
        if record.stage is Stage.CONFLICT:
            notes.append(f"{record.describe()} was not completed: {record.reason}")
        elif record.kind is EffectKind.REVIEW_INLINE and record.observed is not None:
            review_id = int(str(record.observed["review_id"]))
    return AdvisoryOutcome(review_id, tuple(notes))


def _op(record: EffectRecord, github: GitHubClient) -> ReviewInlineOp | ReviewThreadResolveOp:
    if record.kind is EffectKind.REVIEW_INLINE:
        return ReviewInlineOp(github)
    return ReviewThreadResolveOp(github)


def _settle_unsent(
    record: EffectRecord, op: ReviewThreadResolveOp, persist: Persist, why: str
) -> EffectRecord:
    """End a K15 record of a stale round without sending it (PR #652 review).

    One never sent ends with a conflict that says why, with no read. One
    already ``attempted`` (an earlier entry sent it, then stopped) is read
    back first: a thread GitHub shows resolved is observed, as its own
    read-back would have; any other answer ends it with the same conflict,
    and nothing is sent again.
    """
    reason = f"{record.describe()}: not sent, the round is stale ({why})"
    if record.stage is Stage.ATTEMPTED:
        reason = (
            f"{record.describe()}: the round is stale ({why}); the thread an earlier entry "
            "sent its resolution for does not show as resolved, and it is not sent again"
        )
        decision = op.reconcile(record)
        if decision.action is Action.OBSERVE:
            observed = record.observing(decision.observed or {})
            persist(observed)
            return observed
        if decision.action is Action.CONFLICT:
            reason = decision.reason
    ended = record.conflicting(reason)
    persist(ended)
    return ended
