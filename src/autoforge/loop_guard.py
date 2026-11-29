"""Loop bounds for the REVIEW <-> FIX cycle (pure, easily tested logic).

The engine records one entry per *completed* review round of the current PR
in ``state.review_history`` (see :func:`review_record`) and asks these
functions whether the loop must stop:

- :func:`round_cap_reason` — the hard cap ``workflow.max_review_rounds``.
- :func:`stagnation_reason` — consecutive rounds with findings that show no
  progress: identical required resolutions (normalised text) for
  ``workflow.stagnation_identical_rounds`` rounds, or an unchanged finding
  count for ``workflow.stagnation_unchanged_count_rounds`` rounds *while at
  least one required resolution recurs inside that window* (the same demand
  keeps coming back, e.g. an A/B/A ping-pong). Rounds whose findings are all
  new are progress, not stagnation, however many of them there are: a picky
  reviewer that raises one fresh finding per round is bounded by the hard
  cap only. A clean or stale round breaks the streak. Both rules compare
  rounds *against each other*, so a window of 1 has no meaning and the
  configuration rejects it: the settings are 0 (disabled) or >= 2.
- :func:`class_recurrence_reason` — one failure class recurring under new
  wording (#454): a chain of blocking findings the reviewers linked
  (``same_root_cause_as``) with a member in each of the last
  ``workflow.stagnation_class_rounds`` consecutive needs_fix rounds, whose
  earlier members FIX resolved ``fixed`` and at least one of which was fixed
  in class mode. It narrows "all-new findings are progress": a finding the
  reviewer says has the root cause an instance fix already claimed to end is
  not new. Same 0 / >= 2 settings, same streak breaking; a history without
  links never fires it.
- :func:`step_budget_reason` — the cumulative ``workflow.max_total_steps``
  budget, measured on the persisted ``step_count`` so ``resume`` continues
  the same budget instead of starting a new one.

:func:`review_record` keeps that history bounded, so it also records when a
round's findings had to be dropped or clipped; :func:`truncated_evidence_rounds`
reports those rounds so the replan policy can refuse to discard a PR whose
findings the controller can no longer reproduce in full.

A ``needs_fix`` round's entry also keeps the resolutions its FIX reported
once that FIX is recorded (:func:`with_fix_resolutions`, #453), so state can
say which commit claimed to fix which finding of which round long after
``last_fix_resolutions`` moved on; :func:`round_fix_resolutions` reads them
and tells a round recorded before they were kept (unknown) from one whose
FIX was never recorded. A FIX of a round reviewed before ``review_history``
itself existed has no entry to be recorded in: the engine records that
round's entry from the review the state still holds
(:func:`pre_history_review_record`), and the rounds before it stay absent,
which :func:`fix_resolutions_of_round` reads as unknown.

:func:`recurring_chains` reads both together for the FIX prompt (#455): an
open finding the reviewer linked (``same_root_cause_as``, #452) to earlier
findings of the PR, at least one of which an earlier FIX resolved
``fixed``, is a problem an instance fix did not end. The links are the
reviewer's claims and the resolutions the fixer's, so what this returns
only shapes the prompt and asks a ``fixed`` resolution for a rationale; it
never advances state, resolves a finding or relaxes a gate.

Every function returns a human-readable reason (non-empty -> BLOCKED) or
``""``. Nothing here reads GitHub or invokes an agent.
"""

from __future__ import annotations

import hashlib
import re

from .errors import StateError
from .prompts import CONTROL_CHAR_RE
from .redaction import MAX_GROWTH_FACTOR
from .result_parser import (
    FINDING_ID_RE,
    FIX_RESOLUTIONS,
    MAX_FINDING_CRITERION_CHARS,
    MAX_FINDING_ID_CHARS,
    MAX_FINDING_RESOLUTION_CHARS,
    MAX_ROOT_CAUSE_LINKS,
    MAX_URL_CHARS,
)

_WS_RE = re.compile(r"\s+")
# Per-round bounds on the persisted findings. Both are at or above what the
# parser lets a REVIEW result carry (``result_parser.MAX_FINDINGS_PER_REVIEW``,
# ``MAX_FINDING_RESOLUTION_CHARS``), so a round the controller accepted is
# always retained complete and the clipping below only ever applies to state
# that did not come through the parser. The count bound is an independent
# number above the parser's; ``tests/test_result_parser.py`` pins that
# relation. The resolution bound is *computed* from the parser bound and
# ``redaction.MAX_GROWTH_FACTOR`` (2000 x 3 = 6000) rather than restated: the
# engine redacts a finding between the parser and this record, and redaction
# can lengthen a text (a one-character secret becomes a 14-character marker),
# so a bound equal to the parser's would clip an accepted resolution and mark
# the round truncated, which refuses every later replan of the PR (#33).
# Deriving it means neither input can drift away from it unnoticed.
MAX_PERSISTED_FINDINGS_PER_ROUND = 100
MAX_REQUIRED_RESOLUTION_CHARS = MAX_FINDING_RESOLUTION_CHARS * MAX_GROWTH_FACTOR
# A persisted finding's ``criterion`` (#452) went through the same redaction
# after the parser bounded it, so its bound is derived the same way.
MAX_PERSISTED_CRITERION_CHARS = MAX_FINDING_CRITERION_CHARS * MAX_GROWTH_FACTOR

# ``result`` values recorded per review round.
RESULT_NEEDS_FIX = "needs_fix"
RESULT_CLEAN = "clean"
RESULT_STALE = "stale"
RESULTS = (RESULT_NEEDS_FIX, RESULT_CLEAN, RESULT_STALE)

# Per-round bound on the persisted recurrence evidence. A review round may
# return arbitrarily many findings, and ``review_history`` keeps one entry per
# round for the whole PR, so an unbounded digest list would let a single
# verbose reviewer grow the state file without limit. A clipped round is
# marked ``resolutions_truncated`` and can then no longer prove the *absence*
# of a recurrence (see :func:`_recurring_resolutions`).
MAX_PERSISTED_RESOLUTION_DIGESTS = 50

# Per-round bound on the persisted FIX resolutions (#453), the same bound as
# the per-finding digests above and for the same reason: ``review_history``
# keeps every round of the PR. It is at or above what the parser lets a FIX
# result carry (``result_parser.MAX_RESOLUTIONS_PER_FIX``,
# ``tests/test_fix_history.py`` pins that relation), so an accepted FIX is
# always kept complete; a clipped round is marked
# ``fix_resolutions_truncated``. A record keeps the finding id, the
# resolution kind and, when present, the commit and the follow-up issue: the
# rationale is not persisted here, because it can be long and the run log
# and GitHub already hold it.
MAX_PERSISTED_FIX_RESOLUTIONS = MAX_PERSISTED_RESOLUTION_DIGESTS
_FIX_RECORD_KEYS = frozenset({"finding_id", "resolution", "commit_sha", "follow_up_issue_url"})
_FIX_FIELDS = ("fix_resolutions", "fix_resolutions_truncated", "fix_resolutions_unknown")
_COMMIT_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")


def normalize_resolution(text: object) -> str:
    """Whitespace-collapsed, lower-cased ``required_resolution`` text."""
    return _WS_RE.sub(" ", str(text or "")).strip().lower()


def findings_fingerprint(findings: list[dict]) -> str:
    """Order-independent digest of the findings' normalised required resolutions.

    Finding IDs (``R1-F1``, ``R2-F1``) change every round and are ignored;
    two rounds fingerprint the same when they request the same resolutions.
    """
    texts = sorted(normalize_resolution(f.get("required_resolution")) for f in findings)
    digest = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
    return digest[:16]


def resolution_digests(findings: list[dict]) -> list[str]:
    """Sorted per-finding digests of the normalised required resolutions.

    Unlike :func:`findings_fingerprint` (one digest per round) this keeps one
    digest per finding, so a later round can be checked for *recurring*
    demands without persisting the review text itself.

    A resolution that normalises to the empty string demands nothing, so it
    is not recurrence evidence and gets no digest: otherwise two rounds that
    each carry a blank ``required_resolution`` would look like the same
    demand coming back.
    """
    digests = {
        hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        for text in (normalize_resolution(f.get("required_resolution")) for f in findings)
        if text
    }
    return sorted(digests)


def _retained_finding(finding: dict) -> tuple[dict, bool]:
    """The persisted summary of ``finding`` plus whether its text was clipped.

    ``id``, ``classification`` and ``required_resolution`` are kept, and the
    reviewer's root-cause claims (``same_root_cause_as``, ``criterion``,
    #452) when the finding makes them: they are what lets a later loop rule
    tell the same problem reworded from a new one, and the parser bounded
    both. A finding's ``title``, ``location`` and any other field the
    reviewer supplied are dropped *by design* and that is not truncation: the
    persisted evidence exists so a replan can show the replacement agent
    every demand the reviews made, and the demand is the
    ``required_resolution`` text. So "complete" in
    :func:`round_evidence_is_complete` means *complete resolutions* -- every
    finding retained and none of their resolution texts clipped -- never a
    verbatim copy of the review comment, which stays on GitHub.
    """
    text = str(finding.get("required_resolution", ""))
    clipped = text[:MAX_REQUIRED_RESOLUTION_CHARS]
    retained: dict = {
        "id": str(finding.get("id", "")),
        "classification": str(finding.get("classification", "")),
        "required_resolution": clipped,
    }
    # Kept as given, never clipped: a value the parser did not accept fails
    # loudly on the next load (:func:`validate_review_history`).
    if finding.get("same_root_cause_as"):
        retained["same_root_cause_as"] = list(finding["same_root_cause_as"])
    if finding.get("criterion"):
        retained["criterion"] = finding["criterion"]
    return retained, len(clipped) != len(text)


def root_cause_fields_problem(finding: dict) -> str | None:
    """Why a persisted finding's #452 fields are malformed, or ``None``.

    A missing key is compatibility (a finding recorded before #452, or one
    that made no claim); a present one is held to the parser's rules: a list
    of at most ``MAX_ROOT_CAUSE_LINKS`` distinct finding ids, each of a
    round below the finding's own, and a non-blank one-line ``criterion``
    within ``MAX_PERSISTED_CRITERION_CHARS`` (the parser's bound after
    redaction). Shared by :func:`validate_review_history` and the state
    loader's check of ``open_findings`` and ``prior_findings``.
    """
    if "same_root_cause_as" in finding:
        links = finding["same_root_cause_as"]
        own = FINDING_ID_RE.match(str(finding.get("id", "")))
        if not isinstance(links, list) or not links or len(links) > MAX_ROOT_CAUSE_LINKS:
            return (
                "'same_root_cause_as' must be a non-empty list of at most "
                f"{MAX_ROOT_CAUSE_LINKS} finding ids"
            )
        for link in links:
            m = (
                FINDING_ID_RE.match(link)
                if isinstance(link, str) and len(link) <= MAX_FINDING_ID_CHARS
                else None
            )
            if m is None:
                return "'same_root_cause_as' holds an entry that is not a finding id"
            if own is None or int(m.group("round")) >= int(own.group("round")):
                return "'same_root_cause_as' names a finding that is not of an earlier round"
        if len(set(links)) != len(links):
            return "'same_root_cause_as' names a finding twice"
    if "criterion" in finding:
        criterion = finding["criterion"]
        if (
            not isinstance(criterion, str)
            or not criterion.strip()
            or len(criterion) > MAX_PERSISTED_CRITERION_CHARS
            or CONTROL_CHAR_RE.search(criterion) is not None
        ):
            return (
                "'criterion' must be one non-blank line of at most "
                f"{MAX_PERSISTED_CRITERION_CHARS} characters"
            )
    return None


def recorded_finding_ids(history: list[dict]) -> frozenset[str]:
    """Every finding id the PR's ``review_history`` records (#452).

    What a REVIEW result's ``same_root_cause_as`` may name: a finding an
    earlier round of this PR raised, whatever that round's result (a stale
    round's findings were carried, not resolved).
    """
    ids: set[str] = set()
    for record in history:
        for finding in record.get("findings") or []:
            if isinstance(finding, dict) and isinstance(finding.get("id"), str):
                ids.add(finding["id"])
    return frozenset(ids)


def round_evidence_is_complete(record: dict) -> bool:
    """True when ``record`` holds a complete copy of its round's findings.

    "Complete" means complete *resolutions*: every finding of the round is
    retained and no ``required_resolution`` text was clipped. The retained
    summary never carries a finding's ``title`` or ``location`` (see
    :func:`_retained_finding`), and their absence is not truncation.

    Only rounds that ended with findings carry evidence a replacement must
    consider; clean and stale rounds are trivially complete. The length
    comparison is a second, independent check on the ``evidence_truncated``
    marker (it also covers history written before that marker existed).
    """
    if record.get("result") != RESULT_NEEDS_FIX:
        return True
    if record.get("evidence_truncated"):
        return False
    try:
        expected = int(record.get("finding_count", 0) or 0)
    except (TypeError, ValueError):
        return False
    return len(record.get("findings") or []) == expected


def truncated_evidence_rounds(history: list[dict]) -> list[int]:
    """Rounds whose persisted findings are an incomplete copy of the review.

    Replacing a PR deletes the controller's only record of its findings, so a
    replan is refused while any of that record is missing: no acknowledgement
    the replacement agent can make covers a finding it was never shown.
    """
    return [
        int(record.get("round", 0) or 0)
        for record in history
        if not round_evidence_is_complete(record)
    ]


def review_record(
    round: int,
    reviewed_head_sha: str,
    result: str,
    findings: list[dict],
    review_comment_url: str = "",
    timestamp: str = "",
) -> dict:
    """One ``review_history`` entry (plain dict: it is persisted as JSON).

    The digest list is clipped to ``MAX_PERSISTED_RESOLUTION_DIGESTS``; a
    clipped entry carries ``resolutions_truncated: True`` so the stagnation
    rule knows its recurrence evidence is incomplete.
    """
    if result not in RESULTS:
        raise ValueError(f"unknown review result {result!r}")
    digests = resolution_digests(findings)
    record = {
        "round": int(round),
        "reviewed_head_sha": reviewed_head_sha,
        "result": result,
        "finding_count": len(findings),
        "fingerprint": findings_fingerprint(findings),
        "resolutions": digests[:MAX_PERSISTED_RESOLUTION_DIGESTS],
        "resolutions_truncated": len(digests) > MAX_PERSISTED_RESOLUTION_DIGESTS,
    }
    # Keep compact, bounded evidence. GitHub remains authoritative for comment
    # bodies and the full finding list if this history is truncated. Whenever
    # anything was dropped or clipped the round is marked explicitly, because a
    # replan discards the PR that carries the untruncated originals — see
    # :func:`truncated_evidence_rounds`.
    if findings:
        retained = [_retained_finding(f) for f in findings[:MAX_PERSISTED_FINDINGS_PER_ROUND]]
        record["findings"] = [item for item, _ in retained]
        if len(findings) > MAX_PERSISTED_FINDINGS_PER_ROUND or any(cut for _, cut in retained):
            record["evidence_truncated"] = True
    if review_comment_url:
        record["review_comment_url"] = review_comment_url
    if timestamp:
        record["timestamp"] = timestamp
    return record


def _retained_fix_resolution(resolution: dict) -> dict:
    """The persisted record of one FIX resolution (#453): no rationale."""
    kept: dict = {
        "finding_id": str(resolution.get("finding_id", "")),
        "resolution": str(resolution.get("resolution", "")),
    }
    if resolution.get("commit_sha"):
        kept["commit_sha"] = str(resolution["commit_sha"])
    if resolution.get("follow_up_issue_url"):
        kept["follow_up_issue_url"] = str(resolution["follow_up_issue_url"])
    return kept


def require_fix_round(history: list[dict], round: int) -> bool:
    """Whether ``history`` holds the entry a FIX of ``round`` is recorded in (#453).

    ``True`` when it holds ``round`` as one ``needs_fix`` round: only such a
    round starts a FIX, and the engine records the round before the FIX is
    entered. ``False`` when ``history`` is empty: the shape of a valid older
    file whose round was reviewed before ``review_history`` existed (#9
    added it under protocol 1, with no protocol bump, and a FIX that state
    entered had open findings and no entry; every earlier round of its PR
    predates the history too, so no entry of any round is held). Such a FIX
    goes on, and its completion records the round's entry from the review
    the state still holds (:func:`pre_history_review_record`), so its
    resolutions are kept like any other FIX's. Any other history, one that
    records later or earlier rounds but not this one or records it
    otherwise, is inconsistent state and raises :class:`StateError`, never
    recorded in an entry made up for it.
    """
    if not history:
        return False
    entries = [entry for entry in history if entry.get("round") == round]
    if not entries:
        raise StateError(
            f"review_history records no review round {round}, so no FIX of that round "
            "can be recorded"
        )
    if len(entries) > 1 or entries[0].get("result") != RESULT_NEEDS_FIX:
        results = ", ".join(repr(entry.get("result")) for entry in entries)
        raise StateError(
            f"review_history records review round {round} as {results}, not as one "
            f"{RESULT_NEEDS_FIX!r} round, so no FIX of it can be recorded"
        )
    return True


def pre_history_review_record(
    round: int, reviewed_head_sha: str, findings: list[dict], review_comment_url: str = ""
) -> dict:
    """The entry of a ``needs_fix`` round reviewed before ``review_history`` existed (#453).

    An older controller in FIX, or with a planned FIX, for such a round left
    an empty history, but the state it wrote still holds that round's review:
    the reviewed HEAD, the open findings (the review's own, set when it
    completed and resolved by this FIX) and the review comment. This is the
    entry the review would have recorded from them, but for its time, which
    is not known and is left out rather than replaced by the time of the
    FIX. :func:`with_fix_resolutions` records the FIX in it, so the FIX's
    claims outlive ``last_fix_resolutions`` like any other round's. The
    rounds before it predate the history and stay absent: nothing is known
    of them, and :func:`fix_resolutions_of_round` reads them as unknown,
    never as rounds whose FIX claimed nothing.
    """
    return review_record(round, reviewed_head_sha, RESULT_NEEDS_FIX, findings, review_comment_url)


def with_fix_resolutions(
    history: list[dict],
    round: int,
    resolutions: list[dict],
    *,
    pre_history_review: dict | None = None,
) -> list[dict]:
    """``history`` with the FIX of review round ``round`` recorded in its entry (#453).

    ``resolutions`` are the FIX's resolutions as ``last_fix_resolutions``
    holds them. The entry of ``round`` must be the one ``needs_fix`` entry
    of that round (:func:`require_fix_round`). An empty history, a round
    reviewed before ``review_history`` existed, takes
    ``pre_history_review`` (:func:`pre_history_review_record`, which must be
    that round's ``needs_fix`` entry) as its one entry and records the FIX
    in it; without one it raises :class:`StateError`, so a FIX is never
    dropped silently. A FIX recorded for the round again (never expected: a
    round has one FIX) replaces the earlier record, and a round marked
    unknown by the migration of an older file stops being unknown. At most
    ``MAX_PERSISTED_FIX_RESOLUTIONS`` records are kept;
    ``fix_resolutions_truncated`` says whether any was dropped. The input
    list is not modified.
    """
    if not require_fix_round(history, round):
        if pre_history_review is None:
            raise StateError(
                f"review_history is empty, so the FIX of review round {round} needs the "
                "round's entry recorded from the review the state holds"
            )
        history = [pre_history_review]
        require_fix_round(history, round)
    out: list[dict] = []
    for entry in history:
        if entry.get("round") != round:
            out.append(entry)
            continue
        updated = {k: v for k, v in entry.items() if k not in _FIX_FIELDS}
        updated["fix_resolutions"] = [
            _retained_fix_resolution(r) for r in resolutions[:MAX_PERSISTED_FIX_RESOLUTIONS]
        ]
        updated["fix_resolutions_truncated"] = len(resolutions) > MAX_PERSISTED_FIX_RESOLUTIONS
        out.append(updated)
    return out


def round_fix_resolutions(record: dict) -> list[dict] | None:
    """The FIX resolutions ``record``'s round recorded, or ``None`` when unknown (#453).

    ``None`` is a round written before the resolutions were kept (the
    migration marks it ``fix_resolutions_unknown``): its FIX may have
    claimed anything, so it is never read as having claimed nothing. A
    round without either key had no recorded FIX (a clean or stale round,
    or a ``needs_fix`` round whose FIX has not completed or was not
    recorded) and returns ``[]``. A round with ``fix_resolutions_truncated``
    returns the records kept; the caller asks the marker whether there were
    more.
    """
    if record.get("fix_resolutions_unknown"):
        return None
    return list(record.get("fix_resolutions") or [])


def fix_resolutions_of_round(history: list[dict], round: int) -> list[dict] | None:
    """What the FIX of review round ``round`` of the PR claimed, or ``None`` when unknown (#453).

    For a round the PR has reviewed (at most ``review_round``).
    ``review_history`` holds an entry for every such round from the
    PR's first review on, and is cleared with the round count when the PR
    is replaced, so a round it holds no entry of was reviewed before the
    history existed (the rounds before the one a pre-history FIX recorded,
    :func:`pre_history_review_record`): nothing is known of it, and it
    reads as ``None``, never as ``[]``. A round it holds is read by
    :func:`round_fix_resolutions`.
    """
    for record in history:
        if record.get("round") == round:
            return round_fix_resolutions(record)
    return None


# The resolution of an earlier finding of a chain whose round's FIX the state
# does not know (#455): a round recorded before the resolutions were kept, or
# one absent from the history. Never read as "not fixed".
CHAIN_RESOLUTION_UNKNOWN = "unknown"
# An earlier finding of a chain whose round has no recorded FIX (a stale
# round's findings were carried, not resolved).
CHAIN_RESOLUTION_NONE = "none recorded"


def _round_of(finding_id: str) -> int:
    m = FINDING_ID_RE.match(finding_id)
    return int(m.group("round")) if m is not None else 0


def _newest_first(member: dict) -> tuple[int, int, str]:
    m = FINDING_ID_RE.match(member["finding_id"])
    return (-member["round"], int(m.group("n")) if m is not None else 0, member["finding_id"])


def recurring_chains(history: list[dict], findings: list[dict]) -> dict[str, list[dict]]:
    """Each open finding linked to an earlier ``fixed`` finding, with its chain (#455).

    ``findings`` are the round's open findings, as ``open_findings`` holds
    them; ``history`` is the PR's ``review_history``. A finding's chain is
    every earlier finding its ``same_root_cause_as`` links reach, directly
    or through the links of the findings they name, as the history records
    them. Each member is ``{finding_id, round, resolution, commit_sha}``:
    the resolution kind the FIX of its round reported for it,
    :data:`CHAIN_RESOLUTION_UNKNOWN` when the state does not know what that
    FIX claimed (a round recorded before #453, one the history does not
    hold, a resolution list that was clipped without it), or
    :data:`CHAIN_RESOLUTION_NONE` when its round recorded no FIX. Members
    are newest round first, then by id.

    Only a finding whose chain holds at least one member resolved
    ``fixed`` is returned: an instance fix of the same root cause was tried
    and the reviewer says the problem came back. A finding without links,
    or whose chain holds no ``fixed`` member, is not. The mapping keeps the
    order of ``findings``. Pure: reads nothing but its arguments.
    """
    recorded: dict[str, tuple[int, dict]] = {}
    fixes: dict[str, dict] = {}
    unknown_rounds: set[int] = set()
    clipped_rounds: set[int] = set()
    for entry in history:
        rnd = int(entry.get("round", 0) or 0)
        for finding in entry.get("findings") or []:
            if isinstance(finding, dict) and isinstance(finding.get("id"), str):
                recorded[finding["id"]] = (rnd, finding)
        records = round_fix_resolutions(entry)
        if records is None:
            unknown_rounds.add(rnd)
            continue
        if entry.get("fix_resolutions_truncated"):
            clipped_rounds.add(rnd)
        for record in records:
            fixes[str(record.get("finding_id", ""))] = record
    held_rounds = {rnd for rnd, _ in recorded.values()}

    def member(fid: str) -> dict:
        rnd = recorded[fid][0] if fid in recorded else _round_of(fid)
        record = fixes.get(fid)
        if record is not None:
            resolution = str(record.get("resolution", ""))
        elif rnd in unknown_rounds or rnd in clipped_rounds or rnd not in held_rounds:
            resolution = CHAIN_RESOLUTION_UNKNOWN
        else:
            resolution = CHAIN_RESOLUTION_NONE
        return {
            "finding_id": fid,
            "round": rnd,
            "resolution": resolution,
            "commit_sha": str(record.get("commit_sha", "")) if record is not None else "",
        }

    chains: dict[str, list[dict]] = {}
    for finding in findings:
        own = str(finding.get("id", ""))
        pending = [str(link) for link in finding.get("same_root_cause_as") or []]
        seen: set[str] = {own}
        reached: list[str] = []
        while pending:
            fid = pending.pop(0)
            if fid in seen:
                continue
            seen.add(fid)
            reached.append(fid)
            if fid in recorded:
                pending += [str(link) for link in recorded[fid][1].get("same_root_cause_as") or []]
        members = sorted((member(fid) for fid in reached), key=_newest_first)
        if any(m["resolution"] == "fixed" for m in members):
            chains[own] = members
    return chains


def _fix_resolutions_problem(entry: dict) -> str | None:
    """Why ``entry``'s FIX fields (#453) are malformed, or ``None``.

    Absent keys are compatibility; present ones hold exactly what
    :func:`with_fix_resolutions` and the migration write.
    """
    has_records = "fix_resolutions" in entry
    has_marker = "fix_resolutions_truncated" in entry
    if "fix_resolutions_unknown" in entry:
        if entry["fix_resolutions_unknown"] is not True:
            return "'fix_resolutions_unknown' must be true when present"
        if has_records or has_marker:
            return "'fix_resolutions_unknown' cannot accompany recorded FIX resolutions"
        if entry.get("result") != RESULT_NEEDS_FIX:
            return f"'fix_resolutions_unknown' is only kept on a {RESULT_NEEDS_FIX!r} round"
    if has_records != has_marker:
        return "'fix_resolutions' and 'fix_resolutions_truncated' are kept together"
    if not has_records:
        return None
    if entry.get("result") != RESULT_NEEDS_FIX:
        return f"'fix_resolutions' is only kept on a {RESULT_NEEDS_FIX!r} round"
    if not isinstance(entry["fix_resolutions_truncated"], bool):
        return "'fix_resolutions_truncated' must be a boolean"
    records = entry["fix_resolutions"]
    if not isinstance(records, list) or len(records) > MAX_PERSISTED_FIX_RESOLUTIONS:
        return (
            f"'fix_resolutions' must be a list of at most {MAX_PERSISTED_FIX_RESOLUTIONS} objects"
        )
    seen: set[str] = set()
    for j, record in enumerate(records):
        where = f"'fix_resolutions[{j}]'"
        if not isinstance(record, dict):
            return f"{where} must be an object"
        unknown = sorted(set(record) - _FIX_RECORD_KEYS)
        if unknown:
            return f"{where} has unknown key(s) {', '.join(repr(k) for k in unknown)}"
        fid = record.get("finding_id")
        if (
            not isinstance(fid, str)
            or len(fid) > MAX_FINDING_ID_CHARS
            or FINDING_ID_RE.match(fid) is None
        ):
            return f"{where}.finding_id must be a finding id of the form R<round>-F<n>"
        match = FINDING_ID_RE.match(fid)
        if match is not None and int(match.group("round")) != entry.get("round"):
            # A FIX resolves the findings of the round it answers, and only
            # those (the parser holds a REVIEW's ids to its round, the FIX
            # entry the resolutions to the open findings): an id of another
            # round would attribute a resolution to a round it never had.
            return (
                f"{where}.finding_id {fid} does not belong to review round {entry.get('round')!r}"
            )
        if fid in seen:
            return f"{where}.finding_id {fid} is recorded twice"
        seen.add(fid)
        kind = record.get("resolution")
        if kind not in FIX_RESOLUTIONS:
            return f"{where}.resolution must be one of {FIX_RESOLUTIONS}"
        if "commit_sha" in record:
            sha = record["commit_sha"]
            if not isinstance(sha, str) or _COMMIT_SHA_RE.fullmatch(sha) is None:
                return f"{where}.commit_sha must be a 40-character hex commit id"
            if kind != "fixed":
                return f"{where}.commit_sha is only kept on a 'fixed' resolution"
        if "follow_up_issue_url" in record:
            url = record["follow_up_issue_url"]
            if (
                not isinstance(url, str)
                or not url.strip()
                or len(url) > MAX_URL_CHARS
                or CONTROL_CHAR_RE.search(url) is not None
            ):
                return (
                    f"{where}.follow_up_issue_url must be one non-blank line of at most "
                    f"{MAX_URL_CHARS} characters"
                )
            if kind != "follow_up_created":
                return (
                    f"{where}.follow_up_issue_url is only kept on a 'follow_up_created' resolution"
                )
    return None


def validate_review_history(history: object) -> None:
    """Raise :class:`StateError` unless ``history`` is a list of valid entries.

    Persisted ``review_history`` drives terminal decisions (BLOCKED) and, via
    :func:`round_evidence_is_complete`, the destructive close of a replan, so
    a malformed entry must fail loudly instead of being reinterpreted. Only a
    *missing* optional key (``resolutions`` on an entry written before
    per-finding digests existed, ``findings`` on a clean round, a finding's
    ``same_root_cause_as`` or ``criterion`` recorded before #452 or never
    claimed, the FIX fields of a round with no recorded FIX, #453) is
    compatibility; a present field is validated like any other.
    """
    if not isinstance(history, list):
        raise StateError("'review_history' must be a list")
    for i, entry in enumerate(history):
        where = f"'review_history[{i}]'"
        if not isinstance(entry, dict):
            raise StateError(f"{where} must be an object")
        for key, typ in (("round", int), ("finding_count", int)):
            value = entry.get(key)
            if not isinstance(value, typ) or isinstance(value, bool):
                raise StateError(f"{where}.{key} must be an integer, got {value!r}")
        for key in ("reviewed_head_sha", "fingerprint"):
            if not isinstance(entry.get(key), str):
                raise StateError(f"{where}.{key} must be a string, got {entry.get(key)!r}")
        if entry.get("result") not in RESULTS:
            raise StateError(
                f"{where}.result must be one of {RESULTS}, got {entry.get('result')!r}"
            )
        if "resolutions" in entry:
            digests = entry["resolutions"]
            if not isinstance(digests, list):
                raise StateError(
                    f"{where}.resolutions must be a list of digest strings, got {digests!r}"
                )
            for d in digests:
                if not isinstance(d, str) or not d.strip():
                    raise StateError(
                        f"{where}.resolutions must contain non-empty digest strings, got {d!r}"
                    )
        if "resolutions_truncated" in entry and not isinstance(
            entry["resolutions_truncated"], bool
        ):
            raise StateError(
                f"{where}.resolutions_truncated must be a boolean, "
                f"got {entry['resolutions_truncated']!r}"
            )
        if "findings" in entry:
            retained = entry["findings"]
            if not isinstance(retained, list) or not all(isinstance(f, dict) for f in retained):
                raise StateError(f"{where}.findings must be a list of objects, got {retained!r}")
            for j, finding in enumerate(retained):
                problem = root_cause_fields_problem(finding)
                if problem:
                    raise StateError(f"{where}.findings[{j}]: {problem}")
        if "evidence_truncated" in entry and not isinstance(entry["evidence_truncated"], bool):
            raise StateError(
                f"{where}.evidence_truncated must be a boolean, got {entry['evidence_truncated']!r}"
            )
        for key in ("review_comment_url", "timestamp"):
            if key in entry and not isinstance(entry[key], str):
                raise StateError(f"{where}.{key} must be a string, got {entry[key]!r}")
        problem = _fix_resolutions_problem(entry)
        if problem:
            raise StateError(f"{where}: {problem}")


def round_cap_reason(review_round: int, max_review_rounds: int, *, has_findings: bool) -> str:
    """Reason when review round ``review_round`` (just completed) hits the cap.

    A round *at* the cap that still has findings must not start another FIX
    (its result could never be reviewed); a round *past* the cap must never
    have run at all. A clean round at the cap is fine (``""``).
    """
    if review_round > max_review_rounds:
        return f"review round {review_round} exceeds workflow.max_review_rounds={max_review_rounds}"
    if has_findings and review_round >= max_review_rounds:
        return (
            f"review round {review_round} still has findings and workflow.max_review_rounds="
            f"{max_review_rounds} is reached; no further FIX round is started"
        )
    return ""


def next_round_cap_reason(completed_rounds: int, max_review_rounds: int) -> str:
    """Reason when review round ``completed_rounds + 1`` must not start."""
    if completed_rounds >= max_review_rounds:
        return (
            f"{completed_rounds} review round(s) completed for this PR and "
            f"workflow.max_review_rounds={max_review_rounds} is reached; review round "
            f"{completed_rounds + 1} is not started"
        )
    return ""


def _trailing_needs_fix(history: list[dict], window: int) -> list[dict]:
    """The last ``window`` entries when all of them are needs_fix rounds, else []."""
    if window < 1 or len(history) < window:
        return []
    tail = history[-window:]
    if any(r.get("result") != RESULT_NEEDS_FIX for r in tail):
        return []
    return tail


def _recurring_resolutions(tail: list[dict]) -> tuple[set[str], str]:
    """``(digests requested by more than one round, incomplete-evidence reason)``.

    The reason is ``""`` when every entry of the window carries its complete
    per-finding digests. It is non-empty when an entry predates the
    ``resolutions`` field (a run persisted by an older controller) or was
    clipped by :data:`MAX_PERSISTED_RESOLUTION_DIGESTS`: such a window can
    still *prove* a recurrence, but it can never prove there was none, so the
    count-only behaviour applies. Malformed entries raise (see
    :func:`validate_review_history`) rather than being read as either.
    """
    validate_review_history(tail)
    seen: set[str] = set()
    recurring: set[str] = set()
    incomplete = ""
    for r in tail:
        if "resolutions" not in r:
            incomplete = incomplete or (
                f"round {r.get('round')} was written by an older controller and has no "
                "per-finding resolution digests, so recurrence cannot be ruled out"
            )
            continue
        if r.get("resolutions_truncated"):
            incomplete = (
                f"round {r.get('round')} persisted only the first "
                f"{MAX_PERSISTED_RESOLUTION_DIGESTS} resolution digest(s) of "
                f"{r.get('finding_count')} finding(s), so recurrence cannot be ruled out"
            )
        digests = set(r["resolutions"])
        recurring |= seen & digests
        seen |= digests
    return recurring, incomplete


def stagnation_reason(
    history: list[dict], identical_rounds: int, unchanged_count_rounds: int
) -> str:
    """Reason when the trailing review rounds show no progress; ``""`` otherwise.

    ``identical_rounds`` / ``unchanged_count_rounds`` of 0 disable the
    respective rule. Only *consecutive* rounds that ended with findings are
    considered: a clean or stale round in between resets both rules.

    The unchanged-count rule needs, on top of the constant count, at least
    one required resolution that was requested by two different rounds of
    the window: the count alone cannot tell an A/B/A ping-pong from a
    reviewer that raises one genuinely new finding per round (every earlier
    finding was resolved), and the latter is progress bounded by
    ``workflow.max_review_rounds``. A window whose recurrence evidence is
    incomplete — an entry written before the per-finding digests existed, or
    one clipped by :data:`MAX_PERSISTED_RESOLUTION_DIGESTS` — cannot rule a
    recurrence out and keeps the count-only behaviour; the reason says which.

    Both windows are 0 (disabled) or >= 2: a window of 1 compares a round
    with nothing and is rejected by the configuration loader.

    Raises :class:`StateError` when ``history`` holds a malformed entry.
    """
    validate_review_history(history)
    tail = _trailing_needs_fix(history, identical_rounds)
    if tail and len({r.get("fingerprint") for r in tail}) == 1:
        rounds = ", ".join(str(r.get("round")) for r in tail)
        return (
            f"review rounds {rounds} requested identical resolutions "
            f"({tail[-1].get('finding_count')} finding(s) each); the FIX rounds between them "
            f"changed nothing the reviewer accepts (workflow.stagnation_identical_rounds="
            f"{identical_rounds})"
        )
    tail = _trailing_needs_fix(history, unchanged_count_rounds)
    if tail and len({r.get("finding_count") for r in tail}) == 1:
        recurring, incomplete = _recurring_resolutions(tail)
        detail = (
            f"{len(recurring)} required resolution(s) recur across them"
            if recurring
            else incomplete
        )
        if detail:
            rounds = ", ".join(str(r.get("round")) for r in tail)
            return (
                f"review rounds {rounds} each ended with {tail[-1].get('finding_count')} "
                f"finding(s); the finding count has not changed and {detail} "
                f"(workflow.stagnation_unchanged_count_rounds={unchanged_count_rounds})"
            )
    return ""


def _chain_of(head: dict, recorded: dict[str, tuple[int, dict]]) -> list[tuple[int, dict]]:
    """``head`` and the blocking findings its ``same_root_cause_as`` links reach (#454).

    Links are followed directly and through the links of the findings they
    name, as the history records them, but only through findings classified
    ``blocked``: a ``non-blocked`` finding or a ``nit`` is not a member of
    the failure class and carries no link of the chain onwards. Returned
    oldest round first, ``head`` last.
    """
    chain: list[tuple[int, dict]] = []
    pending = [str(link) for link in head.get("same_root_cause_as") or []]
    seen: set[str] = {str(head.get("id", ""))}
    while pending:
        fid = pending.pop(0)
        if fid in seen:
            continue
        seen.add(fid)
        if fid not in recorded:
            continue
        rnd, finding = recorded[fid]
        if finding.get("classification") != "blocked":
            continue
        chain.append((rnd, finding))
        pending += [str(link) for link in finding.get("same_root_cause_as") or []]
    chain.sort(key=lambda item: (item[0], str(item[1].get("id", ""))))
    return chain


def class_recurrence_reason(history: list[dict], class_rounds: int) -> str:
    """Reason when one failure class kept recurring under new wording (#454); ``""`` otherwise.

    ``class_rounds`` is ``workflow.stagnation_class_rounds`` (0 disables the
    rule, 1 is rejected by the configuration). A chain is a blocking finding
    of the latest round together with the blocking findings its
    ``same_root_cause_as`` links (#452) reach (:func:`_chain_of`). The rule
    fires when one chain satisfies all three of:

    1. the last ``class_rounds`` entries of ``history`` are consecutive
       ``needs_fix`` rounds (a clean or stale round breaks the streak), and
       the chain holds a blocking finding of each of them;
    2. in every one of those rounds but the latest, each of the chain's
       findings was resolved ``fixed`` by that round's FIX (#453): a finding
       deferred to a follow-up issue, declined, or whose resolution the
       state does not know, means the instance fix was not what failed;
    3. at least one of those ``fixed`` findings was in class mode when its
       FIX ran (#455; :func:`recurring_chains` of that finding is
       non-empty), so a fixer was asked to change the mechanism before the
       loop stops.

    Rounds whose findings are all new and unlinked are still progress: a
    history without links can never fire this rule. The links are the
    reviewer's claims and the resolutions the fixer's, so the verdict only
    ever stops the loop (or, from ``review.replan.soft_threshold``, is a
    replan trigger); it never resolves a finding or advances state.

    Raises :class:`StateError` when ``history`` holds a malformed entry.
    """
    validate_review_history(history)
    if class_rounds < 2:
        return ""
    tail = _trailing_needs_fix(history, class_rounds)
    if not tail:
        return ""
    recorded: dict[str, tuple[int, dict]] = {}
    fixes: dict[str, dict] = {}
    for entry in history:
        rnd = int(entry.get("round", 0) or 0)
        for finding in entry.get("findings") or []:
            if isinstance(finding, dict) and isinstance(finding.get("id"), str):
                recorded[finding["id"]] = (rnd, finding)
        for record in round_fix_resolutions(entry) or []:
            fixes[str(record.get("finding_id", ""))] = record
    window = [int(entry.get("round", 0) or 0) for entry in tail]
    latest = window[-1]
    for head in tail[-1].get("findings") or []:
        if head.get("classification") != "blocked" or not head.get("same_root_cause_as"):
            continue
        members = [(rnd, f) for rnd, f in _chain_of(head, recorded) if rnd in window]
        earlier = [(rnd, f) for rnd, f in members if rnd != latest]
        if {rnd for rnd, _ in earlier} != set(window[:-1]):
            continue
        if any(
            str(fixes.get(str(f.get("id")), {}).get("resolution", "")) != "fixed"
            for _, f in earlier
        ):
            continue
        class_mode = [
            f"round {rnd} ({f.get('id')})" for rnd, f in earlier if recurring_chains(history, [f])
        ]
        if not class_mode:
            continue
        ids = ", ".join(str(f.get("id")) for _, f in earlier)
        commits = []
        for _, f in earlier:
            sha = str(fixes[str(f.get("id"))].get("commit_sha", ""))
            commits.append(f"{f.get('id')} in {sha[:12]}" if sha else f"{f.get('id')} (no commit)")
        rounds = ", ".join(str(r) for r in window)
        return (
            f"review rounds {rounds} each raised a blocking finding of one failure class: "
            f"{head.get('id')} is linked (same_root_cause_as) to {ids}, which FIX resolved as "
            f"fixed ({'; '.join(commits)}); the FIX of {', '.join(class_mode)} was asked to "
            "change the mechanism (class mode) and the class came back. Deciding whether to "
            "change the design or restate the acceptance criterion is a human's "
            f"(workflow.stagnation_class_rounds={class_rounds})"
        )
    return ""


def step_budget_reason(step_count: int, max_total_steps: int) -> str:
    """Reason when the run's cumulative step budget is exhausted."""
    if step_count >= max_total_steps:
        return (
            f"{step_count} step(s) executed in this run and workflow.max_total_steps="
            f"{max_total_steps} is reached; no further step is executed"
        )
    return ""
