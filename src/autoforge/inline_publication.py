"""A REVIEW round's inline review (K14) and thread resolutions (K15): plan and drive (#651).

The engine plans a round's review comment (K4) and hands this module the
rest of the round's publication:

- :func:`plan_inline_records` reads what the plan needs from GitHub (the
  reviewed diff as GitHub computes it for the bound revision, and the PR's
  review threads when the previous round left any the controller may
  resolve) and returns the records to save after K4, in plan order. A read
  that fails is never a reason to stop: the round's comment is the record,
  so the round then has no inline comments, or resolves no thread, and the
  reason is returned as a note.
- :func:`drive_advisory` reconciles and issues those records once K4 is
  observed. Every record still reaches a terminal stage before the phase
  completes, and a write whose outcome is not readable yet propagates for
  'resume', as for every effect (ADR 0004 D4.3). A conflict, or a GitHub
  refusal the read-back confirms, ends that record only: these kinds are
  advisory (``effects.ADVISORY_KINDS``), and the outcome is reported, never
  a block.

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
    EffectKind,
    EffectOwner,
    EffectRecord,
    Stage,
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
    """What the round's advisory records came to: the K14 review id, and notes."""

    review_id: int = 0
    notes: tuple[str, ...] = ()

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
) -> tuple[list[EffectRecord], list[str]]:
    """The round's K14 (when a finding is anchored in the diff) and K15 records, and notes."""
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
    previous = next((e for e in history if e.get("round") == round_ - 1), None)
    review_id = int(previous.get("inline_review_id") or 0) if previous else 0
    resolutions = round_fix_resolutions(previous) if previous else []
    if previous is None or not review_id or not resolutions:
        return records, notes
    try:
        rows = github.list_review_threads(pr_url)
    except GitHubError as exc:
        notes.append(
            f"no thread of round {round_ - 1} resolved: its threads could not be read ({exc})"
        )
        return records, notes
    threads = [
        ThreadInfo(r.thread_id, r.is_resolved, r.comment_count, r.first_body, r.first_review_id)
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
    return records, notes


def drive_advisory(
    records: Sequence[EffectRecord],
    github: GitHubClient,
    persist: Persist,
    before_send: Callable[[], None],
) -> AdvisoryOutcome:
    """Reconcile and issue each advisory record once; a failure ends that record only.

    ``before_send`` runs once, before the first record that is still
    pending: the engine's check that the PR is still the run's own. It may
    raise to stop the phase (a takeover is never an advisory matter); a
    GitHub refusal it meets is the records' failure, not the round's.
    """
    notes: list[str] = []
    review_id = 0
    checked = False
    for record in records:
        if record.kind not in ADVISORY_KINDS:
            raise StateError(f"{record.describe()} is no advisory record of a REVIEW plan")
        if record.pending:
            op = (
                ReviewInlineOp(github)
                if record.kind is EffectKind.REVIEW_INLINE
                else ReviewThreadResolveOp(github)
            )
            try:
                if not checked:
                    before_send()
                    checked = True
                record = drive(record, op, persist).record
            except GitHubUnavailableError:
                raise
            except GitHubError as exc:
                record = record.conflicting(f"{record.describe()}: GitHub refused it ({exc})")
                persist(record)
        if record.stage is Stage.CONFLICT:
            notes.append(f"{record.describe()} was not completed: {record.reason}")
        elif record.kind is EffectKind.REVIEW_INLINE and record.observed is not None:
            review_id = int(str(record.observed["review_id"]))
    return AdvisoryOutcome(review_id, tuple(notes))
