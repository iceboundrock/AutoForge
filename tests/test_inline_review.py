"""A REVIEW round's inline review (K14) and thread resolutions (K15), #651.

The round's comment (K4) stays the record. These tests hold what is added
around it: the reviewer's anchor is only a claim, checked against the diff
GitHub serves for the bound revision; the inline review is the controller's
rendering of the round, journaled and read back like every effect; a thread
is resolved only under the conjunction ``threads_to_resolve`` states; and
neither kind can stop a round.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from autoforge.claims import REVIEW_FINDING, render_review_finding_marker, scan
from autoforge.effects import (
    MAX_INLINE_NOTE_CHARS,
    MAX_INLINE_NOTES,
    ReviewContext,
)
from autoforge.errors import (
    ControlResultValidationError,
    GitHubError,
    GitHubUnavailableError,
    StateError,
)
from autoforge.github import DiffPatch
from autoforge.inline_publication import drive_advisory
from autoforge.inline_review import (
    ReviewDiff,
    ThreadInfo,
    anchor_problem,
    comment_body,
    parse_patch,
    plan_inline_comments,
    threads_to_resolve,
)
from autoforge.loop_guard import review_record, with_fix_resolutions
from autoforge.result_parser import MAX_FINDINGS_PER_REVIEW, Finding, FindingAnchor
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests.conftest import (
    MERGE_BASE,
    PR,
    SHA_A,
    SHA_B,
    FakeGitHub,
    block,
    controller_review_comment,
    make_engine,
    review_result,
)

PATCH = "\n".join(
    [
        "@@ -1,3 +1,4 @@",
        " a",
        "-b",
        "+B",
        "+C",
        " d",
        "@@ -10,2 +11,2 @@",
        " x",
        "-y",
        "+Y",
    ]
)


def _finding(n: int = 1, rnd: int = 1, anchor: dict | None = None, **extra) -> dict:
    raw = {
        "id": f"R{rnd}-F{n}",
        "classification": "nit",
        "title": "typo",
        "location": "src/x.py:2",
        "required_resolution": "fix the typo",
        **extra,
    }
    if anchor is not None:
        raw["anchor"] = anchor
    return raw


def _parsed(raw: dict, rnd: int = 1) -> Finding:
    return Finding.from_payload(raw, rnd, 0)


# -- the anchor is a bounded claim ----------------------------------------------------


def test_an_anchor_is_stored_only_when_given_and_round_trips():
    plain = _parsed(_finding())
    assert "anchor" not in plain.to_dict()
    anchored = _parsed(_finding(anchor={"path": "src/x.py", "line": 3, "start_line": 2}))
    stored = anchored.to_dict()
    assert stored["anchor"] == {"path": "src/x.py", "line": 3, "side": "RIGHT", "start_line": 2}
    assert _parsed(stored) == anchored


@pytest.mark.parametrize(
    "anchor",
    [
        "src/x.py:3",
        {"path": "/abs.py", "line": 1},
        {"path": "a/../b.py", "line": 1},
        {"path": "a//b.py", "line": 1},
        {"path": "a.py", "line": 0},
        {"path": "a.py", "line": True},
        {"path": "a.py", "line": 3, "start_line": 3},
        {"path": "a.py", "line": 3, "side": "BOTH"},
        {"path": "a.py", "line": 3, "column": 1},
        {"path": "a\nb.py", "line": 3},
    ],
)
def test_a_malformed_anchor_is_dropped_never_a_correction(anchor):
    """#651: the result is never rejected for an anchor (PR #652 review, R5). The
    finding is kept whole without it, and the reason is kept for the step's message."""
    finding = _parsed(_finding(anchor=anchor))
    assert finding == _parsed(_finding())
    assert finding.anchor is None and "anchor" in finding.anchor_refused
    assert "anchor" not in finding.to_dict()
    with pytest.raises(ControlResultValidationError, match="anchor"):
        FindingAnchor.from_payload(anchor, "R1-F1")


# -- the diff decides where a comment may sit -----------------------------------------


def test_the_patch_gives_each_side_its_lines_and_hunks():
    lines = parse_patch(PATCH)
    assert lines["RIGHT"] == {1: 0, 2: 0, 3: 0, 4: 0, 11: 1, 12: 1}
    assert lines["LEFT"] == {1: 0, 2: 0, 3: 0, 10: 1, 11: 1}


def test_an_anchor_outside_a_hunk_or_across_two_is_refused():
    diff = ReviewDiff.from_patches([("src/x.py", PATCH), ("big.bin", None)])
    assert anchor_problem(FindingAnchor("src/x.py", 3), diff) is None
    assert anchor_problem(FindingAnchor("src/x.py", 2, "LEFT"), diff) is None
    assert anchor_problem(FindingAnchor("src/x.py", 4, "RIGHT", 2), diff) is None
    assert "not in a hunk" in (anchor_problem(FindingAnchor("src/x.py", 7), diff) or "")
    assert "span two hunks" in (
        anchor_problem(FindingAnchor("src/x.py", 11, "RIGHT", 3), diff) or ""
    )
    assert "not a file" in (anchor_problem(FindingAnchor("other.py", 1), diff) or "")
    assert "not in a hunk" in (anchor_problem(FindingAnchor("big.bin", 1), diff) or "")


def test_only_findings_anchored_in_the_diff_get_a_comment_ending_with_their_marker():
    diff = ReviewDiff.from_patches([("src/x.py", PATCH)])
    findings = [
        _parsed(_finding(1, anchor={"path": "src/x.py", "line": 3})),
        _parsed(_finding(2)),
        _parsed(_finding(3, anchor={"path": "src/x.py", "line": 40})),
    ]
    plan = plan_inline_comments(findings, 1, SHA_A, diff)
    assert plan.finding_ids == ("R1-F1",)
    assert [fid for fid, _ in plan.skipped] == ["R1-F2", "R1-F3"]
    body = plan.comments[0].body
    assert body.endswith(render_review_finding_marker(1, "R1-F1", SHA_A))
    assert [c.finding_id for c in scan(REVIEW_FINDING, body).claims] == ["R1-F1"]


# -- which threads may be resolved ----------------------------------------------------


def _thread(fid: str, *, resolved=False, count=1, review=70, rnd=1, head=SHA_A, tid=None):
    return ThreadInfo(
        tid or f"T_{fid}",
        resolved,
        count,
        comment_body(_parsed(_finding(int(fid[-1]), rnd), rnd), rnd, head),
        review,
    )


FIXED = [
    {"finding_id": f"R1-F{n}", "resolution": "fixed", "commit_sha": SHA_B} for n in range(1, 8)
]


def test_a_thread_is_resolved_only_under_every_condition():
    threads = [
        _thread("R1-F1"),  # qualifies
        _thread("R1-F2", count=2),  # a reply waits on someone
        _thread("R1-F3", resolved=True),  # already resolved
        _thread("R1-F4", review=71),  # not in the observed review
        _thread("R1-F5", head=SHA_B),  # another HEAD's comment
        _thread("R1-F6"),  # linked by this round
        _thread("R1-F7"),  # two threads claim it
        _thread("R1-F7", tid="T_dup"),
    ]
    resolutions = [*FIXED[:6], dict(FIXED[6])]
    findings = [_parsed(_finding(1, 2, same_root_cause_as=["R1-F6"]), 2)]
    chosen = threads_to_resolve(
        previous_round=1,
        previous_head=SHA_A,
        inline_review_id=70,
        fix_resolutions=resolutions,
        findings=findings,
        threads=threads,
    )
    assert [t.finding_id for t in chosen] == ["R1-F1"]


def test_a_thread_whose_finding_was_not_claimed_fixed_stays_open():
    for resolution in (
        {"finding_id": "R1-F1", "resolution": "no_change_with_rationale"},
        {"finding_id": "R1-F1", "resolution": "follow_up_created"},
        {"finding_id": "R1-F1", "resolution": "fixed"},  # no commit
    ):
        assert not threads_to_resolve(
            previous_round=1,
            previous_head=SHA_A,
            inline_review_id=70,
            fix_resolutions=[resolution],
            findings=[],
            threads=[_thread("R1-F1")],
        )


# -- the engine: K14 after K4, advisory ----------------------------------------------


def _review_engine(tmp_state_dir, gh: FakeGitHub, findings: list[dict], round_done=0, during=None):
    def reviewer(req):
        result = block(review_result(round_done + 1, gh.prs[PR].head_sha, findings))
        if during is not None:
            during()
        return result

    eng = make_engine(tmp_state_dir, reviewer, github=gh)
    gh.add_pr(head_sha=SHA_A)
    eng.state.phase = Phase.REVIEW
    eng.state.current_pr_url = PR
    eng.state.current_branch = "autoforge/1-x"
    eng.state.current_head_sha = SHA_A
    eng.state.current_base_ref = "main"
    eng.state.current_merge_base_sha = MERGE_BASE
    eng.state.review_round = round_done
    gh.compare_patches[(MERGE_BASE, SHA_A)] = [DiffPatch("src/x.py", PATCH)]
    return eng


def test_an_anchored_finding_is_posted_inline_after_the_round_comment(tmp_state_dir):
    gh = FakeGitHub()
    findings = [_finding(1, anchor={"path": "src/x.py", "line": 3}), _finding(2)]
    eng = _review_engine(tmp_state_dir, gh, findings)
    out = eng.step()
    assert out.next_phase == "FIX"
    names = [c[0] for c in gh.calls if c[0] in ("create_pr_comment", "create_pr_review")]
    assert names == ["create_pr_comment", "create_pr_review"]
    (review,) = gh.pr_reviews[PR]
    assert review.commit_id == SHA_A and review.state == "COMMENTED"
    (comment,) = gh.pr_review_comments[PR]
    assert (comment.path, comment.side, comment.original_line) == ("src/x.py", "RIGHT", 3)
    assert "R1-F2 has no inline comment" in out.message
    s = load_state(eng.paths.state_file)
    assert s.review_history[-1]["inline_review_id"] == review.id
    assert s.effect_records == [] and controller_review_comment(eng, 1)


def test_no_anchor_in_the_diff_means_no_review_and_no_extra_read(tmp_state_dir):
    gh = FakeGitHub()
    eng = _review_engine(tmp_state_dir, gh, [_finding(1)])
    assert eng.step().next_phase == "FIX"
    assert not any(c[0] in ("get_compare_patches", "create_pr_review") for c in gh.calls)
    assert "inline_review_id" not in load_state(eng.paths.state_file).review_history[-1]


@pytest.mark.parametrize("failing", ["get_compare_patches", "create_pr_review"])
def test_a_refused_inline_review_never_stops_the_round(tmp_state_dir, failing):
    gh = FakeGitHub()
    gh.review_errors[failing] = GitHubError("HTTP 422: line must be part of the diff")
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    out = eng.step()
    assert out.next_phase == "FIX"
    assert "422" in out.message
    assert "inline_review_id" not in load_state(eng.paths.state_file).review_history[-1]
    assert not gh.pr_reviews.get(PR)


def test_an_unreadable_outcome_is_reconciled_and_never_sent_twice(tmp_state_dir):
    """The review landed but the reply was lost: the record stays attempted,
    the step stops for 'resume', and the next entry adopts the review it
    reads back instead of submitting a second one."""
    gh = FakeGitHub()
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    real = gh.create_pr_review

    def lost_reply(*args, **kwargs):
        real(*args, **kwargs)
        gh.review_errors["list_pr_reviews"] = GitHubUnavailableError("down")
        raise GitHubUnavailableError("timed out; the outcome is unknown")

    gh.create_pr_review = lost_reply  # type: ignore[method-assign]
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    saved = load_state(eng.paths.state_file)
    assert [(r["kind"], r["stage"]) for r in saved.effect_records] == [
        ("review_comment", "observed"),
        ("review_inline", "attempted"),
    ]
    gh.create_pr_review = real  # type: ignore[method-assign]
    del gh.review_errors["list_pr_reviews"]
    eng.close()
    eng2 = make_engine(tmp_state_dir, lambda req: pytest.fail("no relaunch"), github=gh)
    eng2.load()
    assert eng2.step().next_phase == "FIX"
    assert len(gh.pr_reviews[PR]) == 1
    assert sum(1 for c in gh.calls if c[0] == "create_pr_review") == 1


def test_a_saved_inline_review_that_is_not_the_controllers_rendering_is_corruption(
    tmp_state_dir,
):
    gh = FakeGitHub()
    gh.review_errors["create_pr_review"] = GitHubUnavailableError("down")
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    path = eng.paths.state_file
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["effect_records"][1]["payload"]["comments"][0]["line"] = 4
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(StateError, match="inline"):
        load_state(path).phase_effects()


def test_a_saved_finding_whose_anchor_does_not_parse_is_corruption(tmp_state_dir):
    """The parser drops a reviewer's malformed anchor; a saved plan holding one is
    not in the parser's stored form, and the load refuses it rather than drop it."""
    gh = FakeGitHub()
    gh.review_errors["create_pr_review"] = GitHubUnavailableError("down")
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    path = eng.paths.state_file
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["completion_context"]["findings"][0]["anchor"]["line"] = 0
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(StateError, match="stored form"):
        load_state(path).phase_effects()


def test_a_malformed_anchor_leaves_the_finding_in_the_round_comment_only(tmp_state_dir):
    """No correction launch, no rejected result: the round completes with both
    findings in K4, and the malformed anchor's reason is in the step's message."""
    gh = FakeGitHub()
    findings = [
        _finding(1, anchor={"path": "src/x.py", "line": 3}),
        _finding(2, anchor="src/x.py:3"),
    ]
    eng = _review_engine(tmp_state_dir, gh, findings)
    out = eng.step()
    assert out.next_phase == "FIX"
    assert len(eng.provider.calls) == 1
    assert "R1-F2 has no inline comment: its anchor was not used" in out.message
    body = controller_review_comment(eng, 1).body
    assert "R1-F1" in body and "R1-F2" in body
    (comment,) = gh.pr_review_comments[PR]
    assert comment.original_line == 3
    stored = load_state(eng.paths.state_file).open_findings
    assert [f["id"] for f in stored] == ["R1-F1", "R1-F2"] and "anchor" not in stored[1]


def test_a_malformed_anchor_alone_is_reported_without_reading_the_diff(tmp_state_dir):
    gh = FakeGitHub()
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "a.py", "line": 0})])
    out = eng.step()
    assert out.next_phase == "FIX"
    assert "R1-F1 has no inline comment: its anchor was not used" in out.message
    assert not any(c[0] in ("get_compare_patches", "create_pr_review") for c in gh.calls)


# -- the engine: K15 on the next round ------------------------------------------------


def test_the_next_round_resolves_only_the_threads_of_verified_fixes(tmp_state_dir):
    gh = FakeGitHub()
    eng = _review_engine(
        tmp_state_dir,
        gh,
        [_finding(1, 2, same_root_cause_as=["R1-F2"])],
        round_done=1,
    )
    old = [_parsed(_finding(n)) for n in (1, 2, 3)]
    history = [
        review_record(1, SHA_B, "needs_fix", [f.to_dict() for f in old], inline_review_id=70)
    ]
    eng.state.review_history = with_fix_resolutions(
        history,
        1,
        [
            {"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": SHA_A},
            {"finding_id": "R1-F2", "resolution": "fixed", "commit_sha": SHA_A},
            {"finding_id": "R1-F3", "resolution": "no_change_with_rationale"},
        ],
    )
    gh.review_threads[PR] = [
        {"id": f"T{f.id}", "resolved": False, "comments": [comment_body(f, 1, SHA_B)],
         "review_id": 70}
        for f in old
    ]  # fmt: skip
    assert eng.step().next_phase == "FIX"
    resolved = {t["id"] for t in gh.review_threads[PR] if t["resolved"]}
    assert resolved == {"TR1-F1"}


# -- PR #652's review: what an advisory record may and may not drop ---------------------


def _next_round(tmp_state_dir, gh: FakeGitHub, during=None, fixed=(1,), findings=None):
    """Round 2 of a run whose round 1 left threads for R1-F1 (fixed) and R1-F2."""
    eng = _review_engine(
        tmp_state_dir, gh, findings or [_finding(1, 2)], round_done=1, during=during
    )
    old = [_parsed(_finding(n)) for n in (1, 2)]
    eng.state.review_history = with_fix_resolutions(
        [review_record(1, SHA_B, "needs_fix", [f.to_dict() for f in old], inline_review_id=70)],
        1,
        [{"finding_id": f"R1-F{n}", "resolution": "fixed", "commit_sha": SHA_A} for n in fixed],
    )
    gh.review_threads[PR] = [
        {"id": f"T{f.id}", "resolved": False, "comments": [comment_body(f, 1, SHA_B)],
         "review_id": 70}
        for f in old
    ]  # fmt: skip
    return eng


def test_a_conclusive_read_failure_before_any_write_only_ends_the_record(tmp_state_dir):
    """Nothing was sent, so a refused read ends the record and the round goes on."""
    gh = FakeGitHub()
    gh.review_errors["list_pr_reviews"] = GitHubError("HTTP 403: Resource not accessible")
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    out = eng.step()
    assert out.next_phase == "FIX" and "403" in out.message
    assert not any(c[0] == "create_pr_review" for c in gh.calls)


def test_a_conclusive_read_failure_after_the_review_was_sent_keeps_it_attempted(tmp_state_dir):
    """The review landed and its read-back is refused: the outcome is unknown, so the
    round stops with the record attempted, and the next entry adopts the review
    instead of dropping it or submitting a second one (PR #652 review, R1)."""
    gh = FakeGitHub()
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    real = gh.create_pr_review

    def refused_read_back(*args, **kwargs):
        created = real(*args, **kwargs)
        gh.review_errors["list_pr_review_comments"] = GitHubError("HTTP 403: forbidden")
        return created

    gh.create_pr_review = refused_read_back  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "BLOCKED" and "could not be read back" in out.message
    saved = load_state(eng.paths.state_file)
    assert saved.stop_code == "github-read-failed"
    assert [(r["kind"], r["stage"]) for r in saved.effect_records] == [
        ("review_comment", "observed"),
        ("review_inline", "attempted"),
    ]
    assert saved.review_round == 0 and not saved.review_history
    gh.create_pr_review = real  # type: ignore[method-assign]
    del gh.review_errors["list_pr_review_comments"]
    eng.close()
    eng2 = make_engine(tmp_state_dir, lambda req: pytest.fail("no relaunch"), github=gh)
    eng2.load()
    eng2.unblock("the token can read review comments again")
    assert eng2.step().next_phase == "FIX"
    (review,) = gh.pr_reviews[PR]
    assert sum(1 for c in gh.calls if c[0] == "create_pr_review") == 1
    assert load_state(eng2.paths.state_file).review_history[-1]["inline_review_id"] == review.id


def test_a_conclusive_read_failure_after_a_resolution_was_sent_keeps_it_attempted(tmp_state_dir):
    gh = FakeGitHub()
    eng = _next_round(tmp_state_dir, gh)
    real = gh.resolve_review_thread

    def refused_read_back(thread_id):
        real(thread_id)
        gh.review_errors["get_review_thread"] = GitHubError("HTTP 403: forbidden")

    gh.resolve_review_thread = refused_read_back  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "BLOCKED"
    saved = load_state(eng.paths.state_file)
    assert [(r["kind"], r["stage"]) for r in saved.effect_records][1:] == [
        ("review_thread_resolve", "attempted")
    ]


def test_a_stale_round_resolves_no_thread(tmp_state_dir):
    """A push during the review may undo the fix the reviewer saw at the bound
    HEAD: the round is stale, and its threads are left open (PR #652 review, R2)."""
    gh = FakeGitHub()

    def push():
        gh.prs[PR] = replace(gh.prs[PR], head_sha=SHA_B)

    eng = _next_round(tmp_state_dir, gh, during=push)
    out = eng.step()
    assert out.next_phase == "REVIEW"
    assert "not sent, the round is stale" in out.message
    assert not any(c[0] == "resolve_review_thread" for c in gh.calls)
    assert not any(t["resolved"] for t in gh.review_threads[PR])


def test_a_push_during_the_inline_review_resolves_no_thread(tmp_state_dir):
    """The revision was the reviewed one after the reviewer returned, then moved
    while K14 was sent: each resolution reads it again first, so none is sent, and
    the round is judged stale on the read after them (PR #652 review)."""
    gh = FakeGitHub()
    anchored = [_finding(1, 2, anchor={"path": "src/x.py", "line": 3})]
    eng = _next_round(tmp_state_dir, gh, findings=anchored)
    real = gh.create_pr_review

    def then_pushed(*args, **kwargs):
        created = real(*args, **kwargs)
        gh.prs[PR] = replace(gh.prs[PR], head_sha=SHA_B)
        return created

    gh.create_pr_review = then_pushed  # type: ignore[method-assign]
    out = eng.step()
    assert gh.pr_reviews[PR]
    assert out.next_phase == "REVIEW"
    assert "not sent, the round is stale (PR HEAD moved to" in out.message
    assert not any(c[0] == "resolve_review_thread" for c in gh.calls)
    assert load_state(eng.paths.state_file).last_review_result == "stale"


def test_a_push_between_two_resolutions_stops_the_second(tmp_state_dir):
    gh = FakeGitHub()
    eng = _next_round(tmp_state_dir, gh, fixed=(1, 2))
    real = gh.resolve_review_thread

    def then_pushed(thread_id):
        real(thread_id)
        gh.prs[PR] = replace(gh.prs[PR], head_sha=SHA_B)

    gh.resolve_review_thread = then_pushed  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "REVIEW"
    assert sum(1 for c in gh.calls if c[0] == "resolve_review_thread") == 1
    assert {t["id"] for t in gh.review_threads[PR] if t["resolved"]} == {"TR1-F1"}
    assert "effect 2 on" in out.message and "not sent, the round is stale" in out.message


def test_a_revision_that_cannot_be_read_again_sends_no_resolution(tmp_state_dir):
    """The re-read before a resolution fails conclusively: nothing ties the thread to
    the reviewed revision any more, so it is not sent, and the round goes on."""
    gh = FakeGitHub()
    eng = _next_round(tmp_state_dir, gh)
    real_pr, real_base = gh.get_pr, gh.get_merge_base_sha
    armed = []

    def merge_base(*args):
        # The first merge-base read after the round's comment is the post-review
        # re-read; the PR read after it is the one before the resolution.
        if any(c[0] == "create_pr_comment" for c in gh.calls) and not armed:
            armed.append(True)
        return real_base(*args)

    def fails_once_armed(url):
        if armed == [True]:
            armed.append(False)
            raise GitHubError("HTTP 403: forbidden")
        return real_pr(url)

    gh.get_merge_base_sha = merge_base  # type: ignore[method-assign]
    gh.get_pr = fails_once_armed  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "FIX" and armed == [True, False]
    assert "could not be read again" in out.message
    assert not any(c[0] == "resolve_review_thread" for c in gh.calls)


def test_a_first_comment_edited_after_the_plan_is_not_resolved(tmp_state_dir):
    """The listing shows the comment as posted; by the send it was edited, perhaps
    into an objection: K15 conflicts and leaves it for a human (PR #652 review, R3)."""
    gh = FakeGitHub()
    eng = _next_round(tmp_state_dir, gh)
    real = gh.list_review_threads

    def then_edited(pr_url):
        rows = real(pr_url)
        for thread in gh.review_threads[PR]:
            thread["edited"] = True
        return rows

    gh.list_review_threads = then_edited  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "FIX"
    assert "as posted" in out.message
    assert not any(c[0] == "resolve_review_thread" for c in gh.calls)


def test_a_first_comment_edited_before_the_plan_is_never_chosen():
    edited = ThreadInfo("T_e", False, 1, _thread("R1-F1").first_body, 70, first_edited=True)
    assert not threads_to_resolve(
        previous_round=1,
        previous_head=SHA_A,
        inline_review_id=70,
        fix_resolutions=FIXED,
        findings=[],
        threads=[edited],
    )


def test_a_body_gh_prints_otherwise_is_judged_on_the_exact_read(tmp_state_dir):
    """A finding holding the text of a JSON escape prints differently through `gh`;
    the exact reads show the review landed as sent (PR #652 review, R4)."""
    gh = FakeGitHub()
    gh.gh_sanitizes = True
    eng = _review_engine(
        tmp_state_dir,
        gh,
        [_finding(1, anchor={"path": "src/x.py", "line": 3}, title="escape \\u001b text")],
    )
    out = eng.step()
    assert out.next_phase == "FIX" and "not completed" not in out.message
    (review,) = gh.pr_reviews[PR]
    assert load_state(eng.paths.state_file).review_history[-1]["inline_review_id"] == review.id
    assert any(c[0] == "get_review_comment_exact" for c in gh.calls)


def test_a_body_that_only_prints_like_the_payload_is_not_accepted(tmp_state_dir):
    """GitHub holds a control character where the payload has its caret notation:
    `gh` prints both alike, and only the exact read tells them apart."""
    gh = FakeGitHub()
    gh.gh_sanitizes = True
    eng = _review_engine(
        tmp_state_dir,
        gh,
        [_finding(1, anchor={"path": "src/x.py", "line": 3}, title="caret ^[ text")],
    )
    real = gh.create_pr_review

    def stored_otherwise(*args, **kwargs):
        created = real(*args, **kwargs)
        (comment,) = gh.pr_review_comments[PR]
        gh.pr_review_comments[PR] = [replace(comment, body=comment.body.replace("^[", "\x1b"))]
        return created

    gh.create_pr_review = stored_otherwise  # type: ignore[method-assign]
    out = eng.step()
    assert out.next_phase == "FIX" and "was not completed" in out.message
    assert "inline_review_id" not in load_state(eng.paths.state_file).review_history[-1]


def test_a_resolution_sent_before_the_round_went_stale_is_read_back_never_resent(tmp_state_dir):
    """The crash window: a resolution sent, its reply lost, then a push. The resumed
    round is stale, so nothing is sent; the earlier send is read back and observed."""
    gh = FakeGitHub()
    eng = _next_round(tmp_state_dir, gh)
    real = gh.resolve_review_thread

    def lost_reply(thread_id):
        real(thread_id)
        gh.review_errors["get_review_thread"] = GitHubUnavailableError("down")
        raise GitHubUnavailableError("timed out; the outcome is unknown")

    gh.resolve_review_thread = lost_reply  # type: ignore[method-assign]
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    gh.resolve_review_thread = real  # type: ignore[method-assign]
    del gh.review_errors["get_review_thread"]
    gh.prs[PR] = replace(gh.prs[PR], head_sha=SHA_B)
    eng.close()
    eng2 = make_engine(tmp_state_dir, lambda req: pytest.fail("no relaunch"), github=gh)
    eng2.load()
    out = eng2.step()
    assert out.next_phase == "REVIEW" and "was not completed" not in out.message
    assert sum(1 for c in gh.calls if c[0] == "resolve_review_thread") == 1
    assert {t["id"] for t in gh.review_threads[PR] if t["resolved"]} == {"TR1-F1"}


# -- PR #652's review: what planning left out is saved with the plan -------------------

# One finding placed inline, one anchored outside the diff, one with a malformed anchor.
_MIXED = [
    {"path": "src/x.py", "line": 3},
    {"path": "src/x.py", "line": 7},
    "src/x.py:3",
]
_OUTSIDE = "R1-F2 has no inline comment: line 7 of 'src/x.py' is not in a hunk on the RIGHT side"
_MALFORMED = "R1-F3 has no inline comment: its anchor was not used"


def _resumed(tmp_state_dir, gh: FakeGitHub):
    """A later entry of the saved round: a fresh engine whose reviewer must not run."""
    eng = make_engine(tmp_state_dir, lambda req: pytest.fail("no relaunch"), github=gh)
    eng.load()
    return eng


def _interrupt(gh: FakeGitHub, write: str) -> None:
    """Make the round's comment (K4) or its inline review (K14) fail once, unsent."""
    if write == "create_pr_comment":
        gh.write_failures.append((write, GitHubUnavailableError("down"), False))
    else:
        gh.review_errors[write] = GitHubUnavailableError("down")


@pytest.mark.parametrize("write", ["create_pr_comment", "create_pr_review"])
def test_the_reasons_a_finding_has_no_inline_comment_outlive_an_interrupted_round(
    tmp_state_dir, write
):
    """The plan is saved, then the round's comment or its inline review cannot be
    sent. The entry that completes the round launches nothing and reads no diff,
    and its message still says why two findings are in the round's comment only:
    an anchor outside the diff, and a malformed one no stored finding records."""
    gh = FakeGitHub()
    findings = [_finding(n, anchor=anchor) for n, anchor in enumerate(_MIXED, 1)]
    eng = _review_engine(tmp_state_dir, gh, findings)
    _interrupt(gh, write)
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    saved = load_state(eng.paths.state_file)
    notes = saved.completion_context["inline_notes"]
    assert len(notes) == 2 and notes[0] == _OUTSIDE and notes[1].startswith(_MALFORMED)
    gh.review_errors.clear()
    eng.close()
    out = _resumed(tmp_state_dir, gh).step()
    assert out.next_phase == "FIX" and "no reviewer launched" in out.message
    assert _OUTSIDE in out.message and _MALFORMED in out.message
    assert sum(1 for c in gh.calls if c[0] == "get_compare_patches") == 1
    (comment,) = gh.pr_review_comments[PR]
    assert comment.original_line == 3
    assert load_state(eng.paths.state_file).completion_context == {}


def test_the_step_that_planned_the_round_reports_what_a_resumed_one_would(tmp_state_dir):
    """One path for both entries: the uninterrupted step's notes are the saved ones."""
    gh = FakeGitHub()
    findings = [_finding(n, anchor=anchor) for n, anchor in enumerate(_MIXED, 1)]
    out = _review_engine(tmp_state_dir, gh, findings).step()
    assert out.next_phase == "FIX"
    assert _OUTSIDE in out.message and _MALFORMED in out.message


def test_a_diff_that_could_not_be_read_is_still_reported_after_an_interruption(tmp_state_dir):
    """No K14 was planned, so nothing in the saved records shows an inline review was
    meant: only the saved note tells the resumed round's operator why there is none.
    The diff is not read again, since the plan is not made again."""
    gh = FakeGitHub()
    gh.review_errors["get_compare_patches"] = GitHubError("HTTP 403: Resource not accessible")
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    _interrupt(gh, "create_pr_comment")
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    assert [r["kind"] for r in load_state(eng.paths.state_file).effect_records] == [
        "review_comment"
    ]
    gh.review_errors.clear()
    eng.close()
    out = _resumed(tmp_state_dir, gh).step()
    assert out.next_phase == "FIX"
    assert "no inline comments: the reviewed diff could not be read" in out.message
    assert "403" in out.message and not gh.pr_reviews.get(PR)
    assert sum(1 for c in gh.calls if c[0] == "get_compare_patches") == 1


def test_a_thread_listing_that_could_not_be_read_is_still_reported_after_an_interruption(
    tmp_state_dir,
):
    gh = FakeGitHub()
    gh.review_errors["list_review_threads"] = GitHubError("HTTP 403: Resource not accessible")
    eng = _next_round(tmp_state_dir, gh)
    _interrupt(gh, "create_pr_comment")
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    gh.review_errors.clear()
    eng.close()
    out = _resumed(tmp_state_dir, gh).step()
    assert out.next_phase == "FIX"
    assert "no thread of round 1 resolved: its threads could not be read" in out.message
    assert not any(c[0] == "resolve_review_thread" for c in gh.calls)


def test_a_saved_note_is_redacted_and_bounded(tmp_state_dir):
    """A note can quote a GitHub error, and it is written to state.json: it crosses
    the redaction boundary and is clipped before the plan is saved, and the message
    of the step that planned it is the saved text."""
    gh = FakeGitHub()
    token = "ghp_" + "A" * 36
    gh.review_errors["get_compare_patches"] = GitHubError(f"HTTP 403 for {token} " + "x" * 5000)
    eng = _review_engine(tmp_state_dir, gh, [_finding(1, anchor={"path": "src/x.py", "line": 3})])
    _interrupt(gh, "create_pr_comment")
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    assert token not in eng.paths.state_file.read_text(encoding="utf-8")
    (note,) = load_state(eng.paths.state_file).completion_context["inline_notes"]
    assert len(note) == MAX_INLINE_NOTE_CHARS and note.endswith("…")
    eng.close()
    out = _resumed(tmp_state_dir, gh).step()
    assert out.next_phase == "FIX" and note in out.message and token not in out.message


def test_a_round_that_ends_at_the_loop_cap_still_reports_its_notes(tmp_state_dir):
    """The round is consumed and its plan dropped by the step that blocks, so the
    block reason is the last place the notes can be shown."""
    gh = FakeGitHub()
    findings = [_finding(n, anchor=anchor) for n, anchor in enumerate(_MIXED, 1)]
    eng = _review_engine(tmp_state_dir, gh, findings)
    eng.config.workflow.max_review_rounds = 1
    _interrupt(gh, "create_pr_review")
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    gh.review_errors.clear()
    eng.close()
    eng2 = _resumed(tmp_state_dir, gh)
    eng2.config.workflow.max_review_rounds = 1
    assert eng2.step().next_phase == "BLOCKED"
    saved = load_state(eng.paths.state_file)
    assert saved.review_round == 1 and saved.completion_context == {}
    assert "workflow.max_review_rounds=1" in saved.block_reason
    assert _OUTSIDE in saved.block_reason and _MALFORMED in saved.block_reason


def test_a_plan_holds_at_most_one_note_per_finding_and_one_for_the_threads(tmp_state_dir):
    """The most notes a plan can hold load again: every finding of a full round
    left out, and the previous round's threads unreadable."""
    gh = FakeGitHub()
    gh.review_errors["list_review_threads"] = GitHubError("HTTP 403")
    findings = [
        _finding(n, 2, anchor={"path": "src/x.py", "line": 7})
        for n in range(1, MAX_FINDINGS_PER_REVIEW + 1)
    ]
    eng = _next_round(tmp_state_dir, gh, findings=findings)
    _interrupt(gh, "create_pr_comment")
    with pytest.raises(GitHubUnavailableError):
        eng.step()
    saved = load_state(eng.paths.state_file)
    assert len(saved.completion_context["inline_notes"]) == MAX_INLINE_NOTES
    assert isinstance(saved.phase_effects().context, ReviewContext)


def test_the_saved_notes_lead_what_driving_the_records_adds(tmp_state_dir):
    """One message for the round's inline publication: what the plan left out, then
    what became of the records it did plan."""
    gh = FakeGitHub()
    gh.review_errors["create_pr_review"] = GitHubError("HTTP 422: line must be part of the diff")
    findings = [_finding(n, anchor=anchor) for n, anchor in enumerate(_MIXED, 1)]
    out = _review_engine(tmp_state_dir, gh, findings).step()
    assert out.next_phase == "FIX"
    assert out.message.index(_OUTSIDE) < out.message.index(_MALFORMED)
    assert out.message.index(_MALFORMED) < out.message.index("was not completed")
    planned = (_OUTSIDE,)
    assert drive_advisory([], gh, lambda saved: None, planned=planned).notes == planned
