"""Each round's FIX resolutions are kept in review history (#453).

``last_fix_resolutions`` holds only the latest FIX. The entry of the round a
FIX answered keeps that FIX's resolutions as compact records (finding id,
resolution kind, the commit and the follow-up issue when set, never the
rationale), bounded like the per-finding digests and marked when clipped.
A file written before protocol 22 loads with its ``needs_fix`` rounds
marked unknown, never read as a FIX that claimed nothing; an older label
carrying the new keys and a present malformed value are refused. A FIX of a
round reviewed before ``review_history`` existed records its round's entry
from the review the state holds, and the rounds before it read as unknown.
"""

from __future__ import annotations

import json

import pytest

from autoforge import __protocol_version__
from autoforge.errors import StateError
from autoforge.loop_guard import (
    MAX_PERSISTED_FIX_RESOLUTIONS,
    MAX_PERSISTED_RESOLUTION_DIGESTS,
    RESULT_CLEAN,
    RESULT_NEEDS_FIX,
    RESULT_STALE,
    fix_resolutions_of_round,
    pre_history_review_record,
    require_fix_round,
    review_record,
    round_fix_resolutions,
    validate_review_history,
    with_fix_resolutions,
)
from autoforge.result_parser import MAX_RESOLUTIONS_PER_FIX
from autoforge.state import AutoForgeState, load_state, save_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    PR,
    SHA_A,
    FakeGitHub,
    block,
    fix_commit,
    fix_payload,
    fixed,
    fixer,
    make_engine,
    no_change,
    publish_pr_head,
    review_result,
    reviewed_head_in,
)
from tests.test_engine import _as_protocol_5, _crash, _in_fix, _resumed

SHA_FIX = "c" * 40
FOLLOW_UP = "https://github.com/owner/repo/issues/77"


def finding(fid: str, text: str = "fix the typo") -> dict:
    return {
        "id": fid,
        "classification": "non-blocked",
        "title": "typo",
        "location": "src/x.py:1",
        "required_resolution": text,
    }


def resolution(fid: str, kind: str = "fixed", **extra) -> dict:
    """A resolution as ``last_fix_resolutions`` holds it."""
    return {
        "finding_id": fid,
        "resolution": kind,
        "rationale": "a long rationale the history does not keep",
        "follow_up_issue_url": "",
        "commit_sha": "",
        "acceptance_comment_url": "",
        "operator_evidence": [],
        "pr_body_update": None,
        **extra,
    }


def _history() -> list[dict]:
    return [
        review_record(1, SHA_A, RESULT_NEEDS_FIX, [finding("R1-F1"), finding("R1-F2", "other")]),
        review_record(2, SHA_A, RESULT_STALE, [finding("R2-F1", "second")]),
        review_record(3, SHA_A, RESULT_NEEDS_FIX, [finding("R3-F1", "third")]),
    ]


# -- recording --------------------------------------------------------------------


def test_the_round_s_entry_keeps_compact_records_and_no_rationale():
    history = _history()
    before = json.loads(json.dumps(history))
    out = with_fix_resolutions(
        history,
        1,
        [
            resolution("R1-F1", commit_sha=SHA_FIX),
            resolution("R1-F2", "follow_up_created", follow_up_issue_url=FOLLOW_UP),
        ],
    )
    assert history == before  # the input is not modified
    assert out[0]["fix_resolutions"] == [
        {"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": SHA_FIX},
        {
            "finding_id": "R1-F2",
            "resolution": "follow_up_created",
            "follow_up_issue_url": FOLLOW_UP,
        },
    ]
    assert out[0]["fix_resolutions_truncated"] is False
    assert {k: v for k, v in out[0].items() if not k.startswith("fix_")} == before[0]
    assert out[1:] == before[1:]
    validate_review_history(out)
    assert round_fix_resolutions(out[0]) == out[0]["fix_resolutions"]


def test_a_round_with_no_recorded_fix_reads_as_none_claimed_not_unknown():
    history = _history()
    assert round_fix_resolutions(history[0]) == []
    assert round_fix_resolutions(history[1]) == []


def test_a_fix_recorded_again_replaces_the_earlier_record_and_the_unknown_mark():
    history = _history()
    history[0]["fix_resolutions_unknown"] = True
    assert round_fix_resolutions(history[0]) is None
    once = with_fix_resolutions(history, 1, [resolution("R1-F1")])
    assert "fix_resolutions_unknown" not in once[0]
    twice = with_fix_resolutions(once, 1, [resolution("R1-F2", "no_change_with_rationale")])
    assert twice[0]["fix_resolutions"] == [
        {"finding_id": "R1-F2", "resolution": "no_change_with_rationale"}
    ]


@pytest.mark.parametrize(
    ("round_", "needle"), [(2, "as 'stale', not as one"), (9, "no review round 9")]
)
def test_a_fix_of_a_round_that_is_not_needs_fix_is_refused(round_, needle):
    with pytest.raises(StateError, match=needle):
        with_fix_resolutions(_history(), round_, [resolution("R2-F1")])


def test_a_fix_of_a_round_reviewed_before_review_history_existed_records_its_round():
    """R1-F1, R2-F1: #9 added ``review_history`` under protocol 1, with no
    bump, so a valid older FIX state can hold open findings and no entry of
    any round. Its FIX goes on and records the round's entry from the review
    the state holds, its resolutions in it; the earlier rounds stay absent
    and read as unknown, never as a FIX that claimed nothing."""
    assert require_fix_round([], 3) is False
    assert require_fix_round(_history(), 1) is True
    review = pre_history_review_record(3, SHA_A, [finding("R3-F1")], "https://x/c/1")
    assert review == review_record(3, SHA_A, RESULT_NEEDS_FIX, [finding("R3-F1")], "https://x/c/1")
    assert "timestamp" not in review
    history: list[dict] = []
    out = with_fix_resolutions(
        history, 3, [resolution("R3-F1", commit_sha=SHA_FIX)], pre_history_review=review
    )
    assert history == [] and "fix_resolutions" not in review
    assert [r["round"] for r in out] == [3]
    validate_review_history(out)
    assert fix_resolutions_of_round(out, 3) == [
        {"finding_id": "R3-F1", "resolution": "fixed", "commit_sha": SHA_FIX}
    ]
    assert fix_resolutions_of_round(out, 1) is None
    assert fix_resolutions_of_round(out, 2) is None


def test_a_fix_of_an_empty_history_without_its_round_s_review_is_refused_not_dropped():
    with pytest.raises(StateError, match="review_history is empty"):
        with_fix_resolutions([], 1, [resolution("R1-F1")])
    stale = review_record(1, SHA_A, RESULT_STALE, [finding("R1-F1")])
    with pytest.raises(StateError, match="not as one 'needs_fix' round"):
        with_fix_resolutions([], 1, [resolution("R1-F1")], pre_history_review=stale)


def test_a_round_read_from_the_history_is_unknown_only_when_marked_or_absent():
    history = with_fix_resolutions(_history(), 1, [resolution("R1-F1"), resolution("R1-F2")])
    history[2] = {**history[2], "fix_resolutions_unknown": True}
    assert [r["finding_id"] for r in fix_resolutions_of_round(history, 1) or []] == [
        "R1-F1",
        "R1-F2",
    ]
    assert fix_resolutions_of_round(history, 2) == []
    assert fix_resolutions_of_round(history, 3) is None


def test_a_history_holding_other_rounds_but_not_the_fix_s_is_still_refused():
    """Only the empty history is the older shape: one that records rounds,
    but not the FIX's, was written after the history existed."""
    with pytest.raises(StateError, match="no review round 4"):
        require_fix_round(_history(), 4)
    with pytest.raises(StateError, match="no review round 1"):
        require_fix_round(_history()[2:], 1)


def test_the_bound_is_the_digest_bound_and_covers_every_accepted_fix():
    assert MAX_PERSISTED_FIX_RESOLUTIONS == MAX_PERSISTED_RESOLUTION_DIGESTS
    assert MAX_PERSISTED_FIX_RESOLUTIONS >= MAX_RESOLUTIONS_PER_FIX


def test_more_resolutions_than_the_bound_are_clipped_and_marked():
    many = [resolution(f"R1-F{n}") for n in range(1, MAX_PERSISTED_FIX_RESOLUTIONS + 2)]
    (entry, *_) = with_fix_resolutions(_history(), 1, many)
    assert len(entry["fix_resolutions"]) == MAX_PERSISTED_FIX_RESOLUTIONS
    assert entry["fix_resolutions"][-1]["finding_id"] == f"R1-F{MAX_PERSISTED_FIX_RESOLUTIONS}"
    assert entry["fix_resolutions_truncated"] is True
    validate_review_history([entry])
    (entry, *_) = with_fix_resolutions(_history(), 1, many[:-1])
    assert entry["fix_resolutions_truncated"] is False


# -- validation -------------------------------------------------------------------


def _recorded() -> dict:
    return with_fix_resolutions(_history(), 1, [resolution("R1-F1", commit_sha=SHA_FIX)])[0]


@pytest.mark.parametrize(
    ("edit", "needle"),
    [
        (lambda e: e.update(fix_resolutions={}), "must be a list of at most"),
        (
            lambda e: e.update(fix_resolutions=[{"finding_id": "R1-F1"}] * 51),
            "must be a list of at most",
        ),
        (lambda e: e.update(fix_resolutions=["R1-F1"]), r"\[0\]' must be an object"),
        (lambda e: e["fix_resolutions"][0].update(rationale="x"), "unknown key"),
        (lambda e: e["fix_resolutions"][0].update(finding_id="F1"), "finding id of the form"),
        (lambda e: e["fix_resolutions"][0].update(finding_id=7), "finding id of the form"),
        (
            lambda e: e["fix_resolutions"][0].update(finding_id="R2-F1"),
            "R2-F1 does not belong to review round 1",
        ),
        (
            lambda e: e["fix_resolutions"].append(dict(e["fix_resolutions"][0])),
            "recorded twice",
        ),
        (lambda e: e["fix_resolutions"][0].update(resolution="done"), "must be one of"),
        (lambda e: e["fix_resolutions"][0].update(commit_sha="abc"), "40-character hex"),
        (lambda e: e["fix_resolutions"][0].update(commit_sha=None), "40-character hex"),
        (
            lambda e: e["fix_resolutions"][0].update(resolution="no_change_with_rationale"),
            "only kept on a 'fixed'",
        ),
        (
            lambda e: e["fix_resolutions"][0].update(follow_up_issue_url=FOLLOW_UP),
            "only kept on a 'follow_up_created'",
        ),
        (
            lambda e: e.update(
                fix_resolutions=[
                    {
                        "finding_id": "R1-F1",
                        "resolution": "follow_up_created",
                        "follow_up_issue_url": " ",
                    }
                ]
            ),
            "one non-blank line",
        ),
        (lambda e: e.update(fix_resolutions_truncated="no"), "must be a boolean"),
        (lambda e: e.pop("fix_resolutions_truncated"), "are kept together"),
        (lambda e: e.pop("fix_resolutions"), "are kept together"),
        (lambda e: e.update(fix_resolutions_unknown=True), "cannot accompany"),
        (lambda e: e.update(result=RESULT_CLEAN), "only kept on a 'needs_fix' round"),
    ],
)
def test_a_present_malformed_value_fails_loudly(edit, needle):
    entry = _recorded()
    edit(entry)
    with pytest.raises(StateError, match=needle):
        validate_review_history([entry])


@pytest.mark.parametrize(
    ("entry", "needle"),
    [
        ({**_history()[0], "fix_resolutions_unknown": False}, "must be true"),
        ({**_history()[0], "fix_resolutions_unknown": "yes"}, "must be true"),
        ({**_history()[1], "fix_resolutions_unknown": True}, "only kept on a 'needs_fix'"),
    ],
)
def test_a_malformed_unknown_mark_fails_loudly(entry, needle):
    with pytest.raises(StateError, match=needle):
        validate_review_history([entry])


# -- the state file ---------------------------------------------------------------


def _state(**kw) -> AutoForgeState:
    base = dict(
        run_id="af-test-1",
        repository="owner/repo",
        epic_url="https://github.com/owner/repo/issues/1",
        current_issue_url="https://github.com/owner/repo/issues/2",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        phase=Phase.FIX,
        review_round=3,
        open_findings=[finding("R3-F1", "third")],
    )
    base.update(kw)
    return AutoForgeState(**base)


def _saved(tmp_path, state: AutoForgeState, label: str | None = None):
    path = tmp_path / "state.json"
    save_state(state, path)
    if label is not None:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["protocol_version"] = label
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_records_round_trip_through_the_state_file(tmp_path):
    history = with_fix_resolutions(
        _history(),
        1,
        [
            resolution("R1-F1", commit_sha=SHA_FIX),
            resolution("R1-F2", "follow_up_created", follow_up_issue_url=FOLLOW_UP),
        ],
    )
    path = _saved(tmp_path, _state(review_history=history))
    loaded = load_state(path)
    assert loaded.protocol_version == __protocol_version__ == "22"
    assert loaded.review_history == history
    save_state(loaded, path)
    assert load_state(path).review_history == history


@pytest.mark.parametrize("label", ["21", "20"])
def test_an_older_file_loads_with_its_fix_rounds_unknown_and_is_relabelled(tmp_path, label):
    path = _saved(tmp_path, _state(review_history=_history()), label)
    before = path.read_bytes()
    loaded = load_state(path)
    assert path.read_bytes() == before  # loading writes nothing
    assert loaded.protocol_version == "22"
    first, stale, third = loaded.review_history
    assert first["fix_resolutions_unknown"] is True
    assert third["fix_resolutions_unknown"] is True
    assert "fix_resolutions_unknown" not in stale
    assert round_fix_resolutions(first) is None  # unknown, never empty
    assert round_fix_resolutions(stale) == []
    expected = _history()
    assert [
        {k: v for k, v in e.items() if k != "fix_resolutions_unknown"}
        for e in loaded.review_history
    ] == expected
    save_state(loaded, path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["protocol_version"] == "22"
    again = load_state(path)
    assert again.review_history == loaded.review_history  # the mark survives a save
    # The FIX of the open round, recorded after the upgrade, replaces the mark.
    again.review_history = with_fix_resolutions(
        again.review_history, 3, [resolution("R3-F1", commit_sha=SHA_FIX)]
    )
    save_state(again, path)
    third = load_state(path).review_history[2]
    assert "fix_resolutions_unknown" not in third
    assert round_fix_resolutions(third) == [
        {"finding_id": "R3-F1", "resolution": "fixed", "commit_sha": SHA_FIX}
    ]
    assert round_fix_resolutions(load_state(path).review_history[0]) is None


@pytest.mark.parametrize(
    "key", ["fix_resolutions", "fix_resolutions_truncated", "fix_resolutions_unknown"]
)
@pytest.mark.parametrize("label", ["21", "20"])
def test_an_older_label_carrying_the_new_keys_is_refused_unchanged(tmp_path, key, label):
    path = _saved(tmp_path, _state(review_history=_history()), label)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["review_history"][0][key] = [] if key == "fix_resolutions" else True
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    beside = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(StateError) as exc:
        load_state(path)
    assert f"labelled protocol_version {label!r}" in str(exc.value)
    assert "FIX resolutions" in str(exc.value)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == beside


def test_a_corrupt_record_in_the_current_protocol_fails_on_load(tmp_path):
    history = with_fix_resolutions(_history(), 1, [resolution("R1-F1", commit_sha=SHA_FIX)])
    path = _saved(tmp_path, _state(review_history=history))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["review_history"][0]["fix_resolutions"][0]["commit_sha"] = "not-a-sha"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StateError, match=r"review_history\[0\]'.*40-character hex"):
        load_state(path)


def test_a_resolution_of_another_round_fails_on_load(tmp_path):
    """R1-F2: a round's FIX resolves only that round's findings, so a round-1
    entry recording R2-F1 is corrupt, refused on load and left unchanged."""
    history = with_fix_resolutions(_history(), 1, [resolution("R1-F1", commit_sha=SHA_FIX)])
    path = _saved(tmp_path, _state(review_history=history))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["review_history"][0]["fix_resolutions"][0]["finding_id"] = "R3-F1"
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(
        StateError, match=r"review_history\[0\]'.*R3-F1 does not belong to review round 1"
    ):
        load_state(path)
    assert path.read_bytes() == before


# -- the engine -------------------------------------------------------------------


def _pre_history(eng, label: str) -> None:
    """Rewrite the state file as an older controller left a FIX it entered
    before ``review_history`` existed: open findings and no history at all."""
    if label == "5":
        _as_protocol_5(eng, attempt=0)
    data = json.loads(eng.paths.state_file.read_text(encoding="utf-8"))
    data["protocol_version"] = label
    del data["review_history"]
    eng.paths.state_file.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("label", ["5", "21"])
def test_an_older_fix_state_with_no_history_resumes_and_records_its_round(tmp_state_dir, label):
    """R1-F1, R2-F1: the FIX of a round reviewed before ``review_history``
    existed is entered and completed after the upgrade, not refused, and its
    round's entry is recorded from the review the state holds, with the
    FIX's resolutions in it."""
    gh = FakeGitHub()
    eng = _in_fix(tmp_state_dir, gh, fixer(fixed("R1-F1")), origin=True)
    eng.state.review_history = []
    eng._save()
    _pre_history(eng, label)
    eng2 = _resumed(eng, tmp_state_dir, gh, fixer(fixed("R1-F1")))
    assert eng2.state.phase == Phase.FIX and eng2.state.review_history == []
    reviewed = eng2.state.reviewed_head_sha
    comment = eng2.state.last_review_comment_url
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert len(eng2.provider.calls) == 1
    s = load_state(eng2.paths.state_file)
    assert s.protocol_version == __protocol_version__
    (entry,) = s.review_history
    assert {k: entry[k] for k in ("round", "reviewed_head_sha", "result", "finding_count")} == {
        "round": 1,
        "reviewed_head_sha": reviewed,
        "result": RESULT_NEEDS_FIX,
        "finding_count": 1,
    }
    assert entry["review_comment_url"] == comment and "timestamp" not in entry
    assert [f["id"] for f in entry["findings"]] == ["R1-F1"]
    assert round_fix_resolutions(entry) == [{"finding_id": "R1-F1", "resolution": "fixed"}]
    assert [r["finding_id"] for r in s.last_fix_resolutions] == ["R1-F1"]


def test_an_older_planned_fix_with_no_history_completes_from_its_plan(tmp_state_dir, monkeypatch):
    """R1-F1, R2-F1: a FIX planned by an older controller for such a round
    (its file relabelled since, the history still empty) completes from the
    persisted plan with no launch, and records its round's entry with the
    FIX's resolutions."""
    from autoforge.engine import ControllerEngine

    gh = FakeGitHub()
    eng = _in_fix(tmp_state_dir, gh, fixer(no_change("R1-F1"), commit=False), origin=True)
    eng.state.review_history = []
    monkeypatch.setattr(ControllerEngine, "_complete_fix", _crash)
    with pytest.raises(KeyboardInterrupt):
        eng.step()
    monkeypatch.undo()
    _pre_history(eng, "21")
    eng2 = _resumed(eng, tmp_state_dir, gh, "never")
    assert eng2.state.completion_context and eng2.state.review_history == []
    out = eng2.step()
    assert out.next_phase == "REVIEW", out.message
    assert "completed from the persisted FIX plan; no fixer launched" in out.message
    assert eng2.provider.calls == []
    s = load_state(eng2.paths.state_file)
    (entry,) = s.review_history
    assert entry["round"] == 1 and entry["result"] == RESULT_NEEDS_FIX
    assert round_fix_resolutions(entry) == [
        {"finding_id": "R1-F1", "resolution": "no_change_with_rationale"}
    ]
    assert [r["resolution"] for r in s.last_fix_resolutions] == ["no_change_with_rationale"]


def test_an_older_fix_state_s_claims_survive_the_next_fix(tmp_state_dir):
    """R2-F1: an older file in FIX for review round 3, reviewed before
    ``review_history`` existed, resumes; its FIX is recorded in round 3's
    entry, and the FIX of round 4 replaces ``last_fix_resolutions`` but not
    round 3's claims. Rounds 1 and 2 predate the history and read as
    unknown, never as rounds whose FIX claimed nothing."""
    gh = FakeGitHub()
    eng = _in_fix(tmp_state_dir, gh, "never", findings=[finding("R3-F1")], origin=True)
    eng.config.workflow.max_review_rounds = 10
    eng.state.review_round = 3
    eng.state.review_history = []
    eng._save()
    _pre_history(eng, "21")
    reviewed = eng.state.reviewed_head_sha
    pushed: dict[int, str] = {}

    def agent(req):
        if req.phase == "REVIEW":
            return block(review_result(4, gh.prs[PR].head_sha, [finding("R4-F1", "second")]))
        prev = reviewed_head_in(req.prompt)
        head = fix_commit(req)
        rnd = 3 if prev == reviewed else 4
        pushed[rnd] = head
        return block(fix_payload(prev, head, [fixed(f"R{rnd}-F1", commit_sha=head)]))

    eng2 = _resumed(eng, tmp_state_dir, gh, agent)
    eng2.config.workflow.max_review_rounds = 10
    assert eng2.state.review_history == []
    assert eng2.step().next_phase == "REVIEW"
    assert eng2.step().next_phase == "FIX"
    assert eng2.step().next_phase == "REVIEW"
    s = load_state(eng2.paths.state_file)
    assert [r["round"] for r in s.review_history] == [3, 4]
    assert fix_resolutions_of_round(s.review_history, 3) == [
        {"finding_id": "R3-F1", "resolution": "fixed", "commit_sha": pushed[3]}
    ]
    assert fix_resolutions_of_round(s.review_history, 4) == [
        {"finding_id": "R4-F1", "resolution": "fixed", "commit_sha": pushed[4]}
    ]
    assert [r["finding_id"] for r in s.last_fix_resolutions] == ["R4-F1"]
    assert fix_resolutions_of_round(s.review_history, 1) is None
    assert fix_resolutions_of_round(s.review_history, 2) is None


def _in_review(tmp_state_dir, gh: FakeGitHub, script):
    eng = make_engine(tmp_state_dir, script, github=gh, origin=True)
    head = publish_pr_head(eng)
    gh.add_pr(head_sha=head)
    eng.config.workflow.max_review_rounds = 10
    eng.state.phase = Phase.REVIEW
    eng.state.current_pr_url = PR
    eng.state.current_branch = BRANCH
    eng.state.current_head_sha = head
    eng.state.current_base_ref = "main"
    eng.state.current_merge_base_sha = eng.origin.merge_base("main", head)
    eng.state.review_round = 0
    return eng


def test_after_two_fix_rounds_state_holds_both_rounds_resolutions(tmp_state_dir):
    """The FIX of round 2 replaces ``last_fix_resolutions`` but not round 1's
    record: each round's entry keeps what its own FIX claimed, with the commit
    the controller published for a ``fixed`` one."""
    gh = FakeGitHub()
    findings = {
        1: [finding("R1-F1", "rename the helper"), finding("R1-F2", "explain the bound")],
        2: [finding("R2-F1", "cover the error path")],
    }
    fixes = {
        1: lambda sha: [fixed("R1-F1", commit_sha=sha), no_change("R1-F2")],
        2: lambda sha: [fixed("R2-F1")],
    }
    rounds = iter([1, 2])
    current: dict[str, int] = {}

    def agent(req):
        if req.phase == "REVIEW":
            current["round"] = next(rounds)
            rnd = current["round"]
            return block(review_result(rnd, gh.prs[PR].head_sha, findings[rnd]))
        reviewed = reviewed_head_in(req.prompt)
        head = fix_commit(req)
        return block(fix_payload(reviewed, head, fixes[current["round"]](head)))

    eng = _in_review(tmp_state_dir, gh, agent)
    assert eng.step().next_phase == "FIX"
    assert eng.step().next_phase == "REVIEW"
    first_fix = gh.prs[PR].head_sha
    assert eng.step().next_phase == "FIX"
    assert eng.step().next_phase == "REVIEW"
    s = load_state(eng.paths.state_file)
    assert [r["round"] for r in s.review_history] == [1, 2]
    assert round_fix_resolutions(s.review_history[0]) == [
        {"finding_id": "R1-F1", "resolution": "fixed", "commit_sha": first_fix},
        {"finding_id": "R1-F2", "resolution": "no_change_with_rationale"},
    ]
    assert round_fix_resolutions(s.review_history[1]) == [
        {"finding_id": "R2-F1", "resolution": "fixed"}
    ]
    assert all(r["fix_resolutions_truncated"] is False for r in s.review_history)
    assert [r["finding_id"] for r in s.last_fix_resolutions] == ["R2-F1"]


def test_a_round_whose_fix_is_not_yet_recorded_has_no_records(tmp_state_dir):
    gh = FakeGitHub()
    eng = _in_review(
        tmp_state_dir,
        gh,
        lambda req: block(review_result(1, gh.prs[PR].head_sha, [finding("R1-F1")])),
    )
    assert eng.step().next_phase == "FIX"
    (entry,) = load_state(eng.paths.state_file).review_history
    assert not any(k.startswith("fix_resolutions") for k in entry)
    assert round_fix_resolutions(entry) == []


def test_the_fixer_helper_still_records_the_round(tmp_state_dir):
    """A FIX completed through the common ``fixer`` script records its round."""
    gh = FakeGitHub()

    def agent(req):
        if req.phase == "REVIEW":
            return block(review_result(1, gh.prs[PR].head_sha, [finding("R1-F1")]))
        return fixer(fixed("R1-F1"))(req)

    eng = _in_review(tmp_state_dir, gh, agent)
    assert eng.step().next_phase == "FIX"
    assert eng.step().next_phase == "REVIEW"
    (entry,) = load_state(eng.paths.state_file).review_history
    assert entry["fix_resolutions"] == [{"finding_id": "R1-F1", "resolution": "fixed"}]
