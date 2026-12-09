"""Deterministic REPLAN_REEXECUTE policy and compact history collection."""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass

from .config import ReplanConfig
from .github import CommentInfo, GitHubClient
from .loop_guard import RESULT_NEEDS_FIX, truncated_evidence_rounds
from .read_context import omission

# Any run of three or more tildes can close (or open) a tilde code fence, so
# the escape must break *runs*, not the literal fence string: replacing only
# "~~~~" is non-overlapping and left-to-right, which lets "~~~~~~~" re-form a
# closing fence out of the untouched tail.
_TILDE_RUN_RE = re.compile(r"~{3,}")

_OBSERVATION_SEPARATOR = "\n\n"


@dataclass(frozen=True)
class ReplanDecision:
    action: str  # continue_fix | replan | block_for_human
    reason: str = ""
    metadata: dict[str, object] | None = None


def evaluate_replan_policy(
    *,
    has_actionable_findings: bool,
    current_review_round: int,
    review_history: list[dict],
    escalation_count: int,
    config: ReplanConfig,
    workflow_stagnation_reason: str = "",
) -> ReplanDecision:
    """Choose the post-review route without inspecting agent prose.

    A clean review always wins. ``max_replans_per_issue`` counts completed
    fresh reimplementations, not the original implementation attempt.

    A replan is refused outright while any recorded round's findings are
    truncated (:func:`~autoforge.loop_guard.truncated_evidence_rounds`): that
    evidence is what the replacement must answer for, and the old PR is the
    only remaining copy of it.

    ``soft_threshold`` is the review round from which the controller may
    *replace* an implementation instead of continuing to patch it. Every
    stagnation trigger is gated behind it, including the ``workflow.stagnation_*``
    verdict passed in as ``workflow_stagnation_reason``: an early streak of
    identical resolutions is usually a single FIX round that missed a finding,
    and discarding the whole PR over that is far more destructive than the
    documented BLOCKED. Below the threshold this returns ``continue_fix`` and
    the caller's ordinary loop bounds (cap / stagnation -> BLOCKED) apply
    unchanged; at or above it, sustained non-convergence escalates to a replan.

    The window rule (``stagnation_window`` trailing rounds with findings, each
    holding at most ``max_findings_per_round`` of them) deliberately counts
    rounds of *entirely new* findings. Unlike ``workflow.stagnation_*`` it
    requires no recurring ``required_resolution``: recurrence is what those
    rules already detect, and their verdict arrives here as
    ``workflow_stagnation_reason``, so a recurrence requirement would leave
    this rule nothing of its own to catch. Its purpose is the long tail -- an
    implementation that, ``soft_threshold`` rounds in, still draws a small
    but never-ending trickle of fresh findings from every review. Below the
    threshold such rounds are progress bounded by the round cap only, exactly
    as the workflow rules treat them; the threshold, not a recurrence, is
    what protects a productive loop from being replaced.
    """
    if not has_actionable_findings or not config.enabled:
        return ReplanDecision("continue_fix")

    trigger = ""
    metadata: dict[str, object] = {
        "current_round": current_review_round,
        "soft_threshold": config.soft_threshold,
        "hard_threshold": config.hard_threshold,
    }
    if workflow_stagnation_reason and current_review_round >= config.soft_threshold:
        trigger = "workflow_stagnation"
        metadata["workflow_stagnation_reason"] = workflow_stagnation_reason
    elif current_review_round >= config.hard_threshold:
        trigger = "hard_review_round_threshold"
    elif current_review_round >= config.soft_threshold:
        window = config.stagnation_window
        tail = review_history[-window:]
        counts = [r.get("finding_count") for r in tail]
        metadata.update(
            {
                "stagnation_window": window,
                "max_findings_per_round": config.max_findings_per_round,
                "recent_finding_counts": counts,
            }
        )
        if (
            len(tail) == window
            and all(r.get("result") == RESULT_NEEDS_FIX for r in tail)
            and all(
                isinstance(count, int) and count <= config.max_findings_per_round
                for count in counts
            )
        ):
            trigger = "stagnation_after_soft_threshold"
    if not trigger:
        return ReplanDecision("continue_fix")
    metadata["trigger"] = trigger
    metadata["replan_count"] = escalation_count
    metadata["max_replans_per_issue"] = config.max_replans_per_issue
    truncated = truncated_evidence_rounds(review_history)
    if truncated:
        # Superseding the PR deletes the controller's record of its findings.
        # If that record is already incomplete, the replacement protocol cannot
        # require the agent to consider the missing findings, and closing the
        # PR would drop them for good. Keep the PR and the findings for a human.
        metadata["truncated_evidence_rounds"] = truncated
        return ReplanDecision("block_for_human", "replan_evidence_truncated", metadata)
    if escalation_count >= config.max_replans_per_issue:
        return ReplanDecision("block_for_human", "replan_limit_exceeded", metadata)
    return ReplanDecision("replan", trigger, metadata)


@dataclass(frozen=True)
class HistoricalReviewData:
    findings: list[dict]
    observations: list[str]
    verification_failures: list[str]
    # Number of findings actually rendered into the prompt, which the agent
    # must account for exactly. A replan only gets this far when no round was
    # truncated (``evaluate_replan_policy`` and ``_prepare_replan`` both refuse
    # otherwise), so this equals the reviews' own untruncated finding counts.
    recorded_finding_count: int = 0

    @staticmethod
    def _render_untrusted(text: str) -> str:
        """Prevent collected text from terminating the prompt's outer fence.

        Every run of 3+ tildes is broken apart, so no residual run of any
        length (indented or not) can act as a fence delimiter.
        """
        return _TILDE_RUN_RE.sub(lambda m: " ".join(m.group(0)), text)

    def render_findings(self) -> str:
        if not self.findings:
            return "(none)"
        return self._render_untrusted(
            "\n".join(
                "- {id} (round {round}, {classification}): {required_resolution}".format(
                    id=f.get("id", "(unknown)"),
                    round=f.get("round", "?"),
                    classification=f.get("classification", "unknown"),
                    required_resolution=f.get("required_resolution", ""),
                )
                for f in self.findings
            )
        )

    def render_observations(self) -> str:
        if not self.observations:
            return "(none)"
        return self._render_untrusted(_OBSERVATION_SEPARATOR.join(self.observations))

    def render_verification_failures(self) -> str:
        if not self.verification_failures:
            return "(none)"
        return self._render_untrusted("\n".join(self.verification_failures))


def _clip_notice(comment: CommentInfo, kept: int) -> str:
    """The line that ends a clipped body: how much was cut, where the whole text is."""
    return "\n" + omission(
        f"this clipped comment; full text: {comment.url}, also in pull-request.md "
        "of the read context",
        kept,
        len(comment.body),
        "characters",
    )


def _rendered_length(text: str) -> int:
    """What ``text`` takes of the prompt: the fence escaping lengthens every run of tildes."""
    return len(HistoricalReviewData._render_untrusted(text))


def _longest_start_within(text: str, limit: int) -> int:
    """How many characters of ``text`` render to at most ``limit``.

    Rendering never shortens a text and one more character never renders shorter, so
    the answer is searched for among the first ``limit`` characters. A share ending
    inside a run can fall short of it: the run's third tilde adds three characters.
    """
    starts = range(1, min(len(text), limit) + 1)
    return bisect_right(starts, limit, key=lambda n: _rendered_length(text[:n]))


def _fit_round_comments(rounds: list[tuple[object, CommentInfo]], budget: int) -> list[str]:
    """Each round's comment as one observation, oldest first, ``budget`` characters in all.

    The budget counts what the prompt will hold: headers, separators and clip
    notices included, and all of it after the fence escaping, which nearly doubles
    a body of tilde runs. The observations themselves stay unescaped, for
    ``render_observations`` to escape.

    A history that fits is rendered whole. Otherwise each round first pays for its
    header and a notice, so that a round left without a body still says where its
    comment is. The bodies then take an equal share of what is left, however small,
    so that every round shows some of its comment while there is a character for
    each, and what shorter bodies left over goes to the clipped ones, newest first.
    Only when the headers and notices alone do not fit do the oldest rounds drop out
    entirely.
    """
    entries = [
        (f"Review round {number} comment ({comment.url}, untrusted data):\n", comment)
        for number, comment in rounds
    ]
    whole = [header + comment.body for header, comment in entries]
    if _rendered_length(_OBSERVATION_SEPARATOR.join(whole)) <= budget:
        return whole

    remaining = budget
    fitting: list[tuple[str, CommentInfo]] = []
    for header, comment in reversed(entries):
        frame = _rendered_length(header + _clip_notice(comment, 0) + _OBSERVATION_SEPARATOR)
        if frame > remaining:
            break
        remaining -= frame
        fitting.append((header, comment))
    if not fitting:
        return []

    lengths = [_rendered_length(comment.body) for _, comment in fitting]
    allowed = [0] * len(fitting)
    for limit in (remaining // len(fitting), budget):
        for index, length in enumerate(lengths):
            grown = min(limit, length, allowed[index] + remaining)
            remaining -= grown - allowed[index]
            allowed[index] = grown

    observations = []
    for (header, comment), allowance in zip(fitting, allowed, strict=True):
        shown = _longest_start_within(comment.body, allowance)
        notice = "" if shown == len(comment.body) else _clip_notice(comment, shown)
        observations.append(header + comment.body[:shown] + notice)
    return observations[::-1]


class HistoricalReviewCollector:
    """Collect bounded, typed review evidence before an implementation is abandoned.

    State carries compact finding summaries and GitHub remains the source for
    review-comment bodies. Only comments referenced by the persisted review
    rounds are collected; arbitrary PR conversation is never injected.
    """

    def __init__(self, github: GitHubClient, max_comment_chars: int = 24000) -> None:
        self.github = github
        self.max_comment_chars = max_comment_chars

    def collect(
        self,
        previous_pr_url: str,
        review_history: list[dict],
        verification_failures: list[str],
    ) -> HistoricalReviewData:
        findings: list[dict] = []
        rounds: list[tuple[object, CommentInfo]] = []
        comments = {c.url: c for c in self.github.get_pr_comments(previous_pr_url)}
        for record in review_history:
            if record.get("result") != RESULT_NEEDS_FIX:
                continue
            round_number = record.get("round")
            for finding in record.get("findings", []):
                if isinstance(finding, dict):
                    findings.append({"round": round_number, **finding})
            comment_url = record.get("review_comment_url", "")
            comment = comments.get(comment_url)
            if comment is not None and comment.body:
                rounds.append((round_number, comment))
        return HistoricalReviewData(
            findings,
            _fit_round_comments(rounds, self.max_comment_chars),
            list(verification_failures),
            len(findings),
        )


def replan_refusal(decision: ReplanDecision) -> str:
    """Human-readable text for a ``block_for_human`` replan decision."""
    if decision.reason == "replan_evidence_truncated":
        listed = (decision.metadata or {}).get("truncated_evidence_rounds")
        rounds = ", ".join(str(r) for r in listed) if isinstance(listed, list) else ""
        return (
            "Automatic reimplementation is refused (replan_evidence_truncated): the "
            f"persisted findings of review round(s) {rounds or '(unknown)'} are an "
            "incomplete copy of the review, so a replacement could never be required "
            "to consider every actionable finding. The PR is kept so its findings are "
            "not lost"
        )
    return f"Automatic reimplementation limit reached ({decision.reason})"
