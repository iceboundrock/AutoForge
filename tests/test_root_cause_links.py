"""A REVIEW finding's root-cause links and criterion label (#452).

A finding may name earlier findings of the same PR that share its root cause
(``same_root_cause_as``) and the acceptance criterion or standard it is about
(``criterion``). Both are the reviewer's claims: the parser bounds their
shape, the engine checks every link against the PR's ``review_history``, a
bad value is corrected and never clipped or dropped, ``review_record``
persists both, and the state loader refuses a malformed one while a
finding recorded without them loads as before.
"""

from __future__ import annotations

import json

import pytest

from autoforge import __protocol_version__
from autoforge.effects import review_comment_body
from autoforge.errors import ControlResultValidationError, StateError
from autoforge.loop_guard import (
    MAX_PERSISTED_CRITERION_CHARS,
    RESULT_NEEDS_FIX,
    RESULT_STALE,
    recorded_finding_ids,
    review_record,
    validate_review_history,
)
from autoforge.result_parser import (
    MAX_FINDING_CRITERION_CHARS,
    MAX_FINDING_ID_CHARS,
    MAX_ROOT_CAUSE_LINKS,
    Finding,
    ReviewResult,
)
from autoforge.state import AutoForgeState, load_state, save_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    MERGE_BASE,
    PR,
    SHA_A,
    FakeGitHub,
    block,
    controller_review_comment,
    make_engine,
    review_result,
)


def finding(fid: str, text: str = "fix the typo", **extra) -> dict:
    return {
        "id": fid,
        "classification": "non-blocked",
        "title": "typo",
        "location": "src/x.py:1",
        "required_resolution": text,
        **extra,
    }


def parse(round_: int, *findings: dict) -> ReviewResult:
    return ReviewResult.from_payload(review_result(round_, SHA_A, list(findings)))


def refused(round_: int, *findings: dict) -> str:
    with pytest.raises(ControlResultValidationError) as exc:
        parse(round_, *findings)
    return str(exc.value)


# -- the parser ---------------------------------------------------------------------


def test_a_round_3_finding_may_link_an_earlier_round_and_name_a_criterion():
    res = parse(
        3,
        finding(
            "R3-F1",
            same_root_cause_as=["R2-F2", "R1-F2"],
            criterion="acceptance criterion 4",
        ),
    )
    (f,) = res.findings
    assert f.same_root_cause_as == ("R2-F2", "R1-F2")
    assert f.criterion == "acceptance criterion 4"
    assert f.to_dict()["same_root_cause_as"] == ["R2-F2", "R1-F2"]
    assert f.to_dict()["criterion"] == "acceptance criterion 4"


@pytest.mark.parametrize(
    "extra",
    [{}, {"same_root_cause_as": None, "criterion": None}, {"same_root_cause_as": []}],
    ids=["absent", "null", "empty"],
)
def test_a_finding_without_claims_is_stored_exactly_as_before(extra):
    """The stored form of a finding that makes no claim has none of the keys,
    so open findings, the REVIEW completion context and the comment are what
    a controller before #452 wrote."""
    (f,) = parse(2, finding("R2-F1", **extra)).findings
    assert f.to_dict() == {
        "id": "R2-F1",
        "classification": "non-blocked",
        "required_resolution": "fix the typo",
        "title": "typo",
        "location": "src/x.py:1",
    }


@pytest.mark.parametrize(
    ("links", "needle"),
    [
        (["R3-F1"], "links 'same_root_cause_as' to itself"),
        (["R3-F2"], "which is not a finding of an earlier round"),
        (["R9-F1"], "which is not a finding of an earlier round"),
        (["R4-F1"], "k below 3"),
        (["R2-F2", "R2-F2"], "names R2-F2 twice"),
        (["r2-f2"], "not a finding id of the form R<round>-F<n>"),
        (["R0-F1"], "not a finding id"),
        (["R2-F1\n"], "not a finding id"),
        ([2], "must be a finding id string"),
        ("R2-F2", "must be a list of earlier finding ids"),
        ({"id": "R2-F2"}, "must be a list of earlier finding ids"),
    ],
)
def test_a_link_the_round_cannot_make_is_refused(links, needle):
    message = refused(3, finding("R3-F1", same_root_cause_as=links))
    assert needle in message
    assert message.startswith("REVIEW: finding R3-F1")


def test_more_links_than_the_bound_are_refused_before_any_is_read():
    links = [f"R1-F{n}" for n in range(1, MAX_ROOT_CAUSE_LINKS + 2)]
    links[-1] = "not an id"  # never reached: the count is checked first
    message = refused(3, finding("R3-F1", same_root_cause_as=links))
    assert f"names {MAX_ROOT_CAUSE_LINKS + 1} findings" in message
    assert f"at most {MAX_ROOT_CAUSE_LINKS}" in message
    assert "not an id" not in message
    ok = [f"R1-F{n}" for n in range(1, MAX_ROOT_CAUSE_LINKS + 1)]
    assert len(
        parse(3, finding("R3-F1", same_root_cause_as=ok)).findings[0].same_root_cause_as
    ) == (MAX_ROOT_CAUSE_LINKS)


def test_an_oversized_link_is_refused_by_its_length_and_never_quoted():
    long_id = "R1-F" + "1" * MAX_FINDING_ID_CHARS
    message = refused(3, finding("R3-F1", same_root_cause_as=[long_id]))
    assert f"is {len(long_id)} characters" in message
    assert long_id not in message


@pytest.mark.parametrize(
    ("criterion", "needle"),
    [
        ("x" * (MAX_FINDING_CRITERION_CHARS + 1), f"accepts at most {MAX_FINDING_CRITERION_CHARS}"),
        ("criterion\n4", "control character (U+000A"),
        ("criterion\t4", "control character (U+0009"),
        ("ask @someone", "criterion"),
        (7, "'criterion'"),
    ],
    ids=["long", "newline", "tab", "mention", "not-a-string"],
)
def test_a_criterion_outside_its_rules_is_refused(criterion, needle):
    message = refused(2, finding("R2-F1", criterion=criterion))
    assert needle in message
    assert ("x" * MAX_FINDING_CRITERION_CHARS) not in message


def test_a_criterion_at_the_bound_is_accepted_stripped():
    text = "c" * MAX_FINDING_CRITERION_CHARS
    (f,) = parse(2, finding("R2-F1", criterion=f"  {text} ")).findings
    assert f.criterion == text


def test_the_engine_check_names_a_link_no_recorded_round_raised():
    res = parse(3, finding("R3-F1", same_root_cause_as=["R2-F2"]), finding("R3-F2"))
    assert res.root_cause_link_problem({"R1-F1", "R2-F2"}) is None
    problem = res.root_cause_link_problem({"R1-F1", "R2-F1"})
    assert problem is not None
    assert "finding R3-F1 links 'same_root_cause_as' to R2-F2" in problem
    assert "no earlier review round of this PR raised" in problem


# -- the review comment -------------------------------------------------------------


def test_the_comment_shows_the_claims_and_is_unchanged_without_them():
    plain = parse(3, finding("R3-F1"))
    linked = parse(
        3, finding("R3-F1", same_root_cause_as=["R1-F2", "R2-F2"], criterion="criterion 4")
    )
    before = review_comment_body(plain, SHA_A, "main", MERGE_BASE)
    after = review_comment_body(linked, SHA_A, "main", MERGE_BASE)
    assert "Criterion:" not in before and "Same root cause as:" not in before
    assert (
        "\n\nCriterion: criterion 4\n\nSame root cause as: R1-F2, R2-F2\n\nRequired resolution:"
        in after
    )
    assert after.replace("\n\nCriterion: criterion 4\n\nSame root cause as: R1-F2, R2-F2", "") == (
        before
    )


# -- review history -----------------------------------------------------------------


def _history() -> list[dict]:
    return [
        review_record(1, SHA_A, RESULT_NEEDS_FIX, [finding("R1-F1", "first"), finding("R1-F2")]),
        review_record(2, SHA_A, RESULT_STALE, [finding("R2-F1", "second"), finding("R2-F2")]),
    ]


def test_review_record_keeps_the_claims_and_nothing_else_new():
    linked = finding("R3-F1", same_root_cause_as=["R2-F2"], criterion="criterion 4")
    plain = finding("R3-F2", "another")
    record = review_record(3, SHA_A, RESULT_NEEDS_FIX, [linked, plain])
    assert record["findings"] == [
        {
            "id": "R3-F1",
            "classification": "non-blocked",
            "required_resolution": "fix the typo",
            "same_root_cause_as": ["R2-F2"],
            "criterion": "criterion 4",
        },
        {"id": "R3-F2", "classification": "non-blocked", "required_resolution": "another"},
    ]
    assert "evidence_truncated" not in record
    validate_review_history([*_history(), record])


def test_recorded_ids_are_every_round_s_findings_a_stale_one_included():
    assert recorded_finding_ids(_history()) == {"R1-F1", "R1-F2", "R2-F1", "R2-F2"}
    clean = review_record(3, SHA_A, "clean", [])
    assert recorded_finding_ids([*_history(), clean]) == {"R1-F1", "R1-F2", "R2-F1", "R2-F2"}


def test_a_history_entry_without_the_keys_loads_unchanged():
    history = _history()
    raw = json.loads(json.dumps(history))
    validate_review_history(raw)
    assert raw == history
    assert all("same_root_cause_as" not in f for e in raw for f in e["findings"])


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({"same_root_cause_as": "R1-F1"}, "non-empty list"),
        ({"same_root_cause_as": []}, "non-empty list"),
        ({"same_root_cause_as": [f"R1-F{n}" for n in range(1, 10)]}, "non-empty list"),
        ({"same_root_cause_as": ["R1-F1", "R1-F1"]}, "names a finding twice"),
        ({"same_root_cause_as": ["R3-F1"]}, "not of an earlier round"),
        ({"same_root_cause_as": ["R4-F1"]}, "not of an earlier round"),
        ({"same_root_cause_as": ["bogus"]}, "not a finding id"),
        ({"same_root_cause_as": [None]}, "not a finding id"),
        ({"criterion": ""}, "'criterion' must be"),
        ({"criterion": "   "}, "'criterion' must be"),
        ({"criterion": 4}, "'criterion' must be"),
        ({"criterion": "a\nb"}, "'criterion' must be"),
        ({"criterion": "x" * (MAX_PERSISTED_CRITERION_CHARS + 1)}, "'criterion' must be"),
    ],
)
def test_a_present_malformed_value_fails_loudly(extra, needle):
    entry = review_record(3, SHA_A, RESULT_NEEDS_FIX, [finding("R3-F1")])
    entry["findings"][0].update(extra)
    with pytest.raises(StateError) as exc:
        validate_review_history([*_history(), entry])
    assert "'review_history[2]'.findings[0]" in str(exc.value)
    assert needle in str(exc.value)


def test_a_redacted_criterion_up_to_the_persisted_bound_loads():
    """The engine redacts a finding between the parser and the history, and
    redaction may lengthen it, so the persisted bound is the parser's times
    the growth factor, as for ``required_resolution``."""
    entry = review_record(3, SHA_A, RESULT_NEEDS_FIX, [finding("R3-F1")])
    entry["findings"][0]["criterion"] = "x" * MAX_PERSISTED_CRITERION_CHARS
    validate_review_history([entry])


# -- the engine ---------------------------------------------------------------------


def _round_3(tmp_state_dir, gh: FakeGitHub, script):
    """A run in REVIEW of round 3, whose history holds rounds 1 and 2."""
    eng = make_engine(tmp_state_dir, script, github=gh)
    gh.add_pr(head_sha=SHA_A)
    eng.config.workflow.max_review_rounds = 10
    eng.state.phase = Phase.REVIEW
    eng.state.current_pr_url = PR
    eng.state.current_branch = BRANCH
    eng.state.current_head_sha = SHA_A
    eng.state.current_base_ref = "main"
    eng.state.current_merge_base_sha = MERGE_BASE
    eng.state.review_round = 2
    eng.state.review_history = _history()
    eng._save()
    return eng


def _linked(*links: str) -> dict:
    return finding(
        "R3-F1",
        "cover every inventory entry",
        same_root_cause_as=list(links),
        criterion="acceptance criterion 4",
    )


def test_a_round_3_link_to_a_recorded_finding_is_accepted_and_persisted(tmp_state_dir):
    gh = FakeGitHub()
    eng = _round_3(tmp_state_dir, gh, [block(review_result(3, SHA_A, [_linked("R2-F2")]))])
    assert eng.step().next_phase == "FIX"
    assert len(eng.provider.calls) == 1
    s = load_state(eng.paths.state_file)
    assert s.protocol_version == __protocol_version__ == "22"
    (record,) = [r for r in s.review_history if r["round"] == 3]
    assert record["findings"][0]["same_root_cause_as"] == ["R2-F2"]
    assert record["findings"][0]["criterion"] == "acceptance criterion 4"
    assert s.open_findings[0]["same_root_cause_as"] == ["R2-F2"]
    assert s.open_findings[0]["criterion"] == "acceptance criterion 4"
    body = controller_review_comment(eng, 3).body
    assert "Criterion: acceptance criterion 4" in body
    assert "Same root cause as: R2-F2" in body


@pytest.mark.parametrize(
    ("links", "needle"),
    [
        (["R9-F1"], "which is not a finding of an earlier round"),
        (["R3-F1"], "links 'same_root_cause_as' to itself"),
        (["R1-F7"], "links 'same_root_cause_as' to R1-F7, which no earlier review round"),
    ],
    ids=["future-round", "self", "unknown-id"],
)
def test_a_link_to_no_recorded_finding_gets_a_correction(tmp_state_dir, links, needle):
    """The bad link is sent back through the correction prompt, never clipped
    or dropped: nothing is posted for the refused result, and the corrected
    one is what the round records."""
    gh = FakeGitHub()
    eng = _round_3(
        tmp_state_dir,
        gh,
        [
            block(review_result(3, SHA_A, [_linked(*links)])),
            block(review_result(3, SHA_A, [_linked("R2-F2")])),
        ],
    )
    assert eng.step().next_phase == "FIX"
    first, second = eng.provider.calls
    assert not first.correction
    assert second.correction and needle in second.prompt
    s = load_state(eng.paths.state_file)
    assert s.open_findings[0]["same_root_cause_as"] == ["R2-F2"]
    assert len(gh.comments.get(PR, [])) == 1


def test_a_link_refused_at_the_correction_bound_publishes_nothing(tmp_state_dir):
    gh = FakeGitHub()
    bad = block(review_result(3, SHA_A, [_linked("R1-F7")]))
    eng = _round_3(tmp_state_dir, gh, [bad] * 10)
    with pytest.raises(ControlResultValidationError, match="R1-F7, which no earlier review"):
        eng.step()
    assert gh.comments.get(PR, []) == []
    s = load_state(eng.paths.state_file)
    assert s.review_round == 2 and s.open_findings == []
    assert [r["round"] for r in s.review_history] == [1, 2]


# -- the state file -----------------------------------------------------------------


def _state(**kw) -> AutoForgeState:
    base = dict(
        run_id="af-test-1",
        repository="owner/repo",
        epic_url="https://github.com/owner/repo/issues/1",
        current_issue_url="https://github.com/owner/repo/issues/2",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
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


def test_a_protocol_20_file_loads_unchanged_and_is_relabelled(tmp_path):
    state = _state(
        phase=Phase.FIX,
        review_round=2,
        review_history=_history(),
        open_findings=[finding("R2-F1", "second"), finding("R2-F2")],
    )
    path = _saved(tmp_path, state, "20")
    before = path.read_bytes()
    loaded = load_state(path)
    assert path.read_bytes() == before
    assert loaded.protocol_version == "22"
    # #453: its needs_fix round's FIX resolutions are unknown, and marked so.
    first, stale = state.review_history
    assert loaded.review_history == [{**first, "fix_resolutions_unknown": True}, stale]
    assert loaded.open_findings == state.open_findings
    save_state(loaded, path)
    assert json.loads(path.read_text(encoding="utf-8"))["protocol_version"] == "22"


def test_a_protocol_21_file_keeps_the_claims_it_wrote(tmp_path):
    """Protocol 21 wrote the claims, so the 22 bump (#453) must not refuse them."""
    history = _history()
    history[0]["findings"][0]["criterion"] = "criterion 4"
    state = _state(
        phase=Phase.FIX,
        review_round=2,
        review_history=history,
        open_findings=[_claimed()],
        prior_findings=[_claimed()],
    )
    loaded = load_state(_saved(tmp_path, state, "21"))
    assert loaded.protocol_version == "22"
    assert loaded.review_history[0]["findings"][0]["criterion"] == "criterion 4"
    assert loaded.open_findings == loaded.prior_findings == [_claimed()]


def _claimed() -> dict:
    return finding("R2-F1", same_root_cause_as=["R1-F1"], criterion="criterion 4")


@pytest.mark.parametrize(
    "where", ["open_findings", "prior_findings", "review_history", "completion_context"]
)
@pytest.mark.parametrize("label", ["20", "19"])
def test_an_older_label_carrying_the_claims_is_refused_unchanged(tmp_path, where, label):
    path = _saved(tmp_path, _state(phase=Phase.FIX, review_round=2), label)
    data = json.loads(path.read_text(encoding="utf-8"))
    if label == "19":
        del data["issue_memory"], data["launch_seq"]  # protocol 20's own fields (#317)
    if where == "review_history":
        data["review_history"] = json.loads(json.dumps(_history()))
        data["review_history"][1]["findings"][0]["criterion"] = "criterion 4"
    elif where == "completion_context":
        data["completion_context"] = {"phase": "REVIEW", "findings": [_claimed()]}
    else:
        data[where] = [_claimed()]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    beside = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(StateError) as exc:
        load_state(path)
    assert f"labelled protocol_version {label!r}" in str(exc.value)
    assert "'same_root_cause_as' or 'criterion'" in str(exc.value)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == beside


def test_the_current_protocol_keeps_the_claims_and_refuses_a_malformed_one(tmp_path):
    good = _state(
        phase=Phase.FIX,
        review_round=2,
        open_findings=[_claimed()],
        prior_findings=[_claimed()],
        review_history=_history(),
    )
    path = _saved(tmp_path, good)
    assert load_state(path).open_findings == [_claimed()]
    for name in ("open_findings", "prior_findings"):
        bad = _state(phase=Phase.FIX, review_round=2, **{name: [finding("R2-F1", criterion="")]})
        path = _saved(tmp_path, bad)
        with pytest.raises(StateError) as exc:
            load_state(path)
        assert f"state field {name!r} holds finding R2-F1: 'criterion' must be" in str(exc.value)
    bad = _state(
        phase=Phase.FIX,
        review_round=2,
        open_findings=[finding("R2-F1", same_root_cause_as=["R2-F1"])],
    )
    with pytest.raises(StateError, match="not of an earlier round"):
        load_state(_saved(tmp_path, bad))


def test_a_finding_round_trips_through_the_parser_s_stored_form():
    raw = _linked("R2-F2")
    (f,) = parse(3, raw).findings
    again = Finding.from_payload(f.to_dict(), 3, 0)
    assert again == f
