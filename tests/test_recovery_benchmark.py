"""The preregistered paired recovery benchmark (#668): ``tests/recovery_benchmark.py``.

The synthetic pairs are scored against numbers worked out by hand, and each
rule of ``docs/recovery-benchmark-preregistration.md`` is broken once and
refused. The historical corpora built here are shaped like one and hold no real
stop: they show what the decision would say, never what it says.
"""

import errno
import json
import time
from collections.abc import Callable
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

import pytest

from autoforge.recovery_package import DIAGNOSES
from tests.conftest import watched_fifo
from tests.recovery_benchmark import (
    _PRIVATE,
    FIXTURES,
    MANIFEST,
    MAX_TEXT,
    PROTOCOL,
    allowed_routes,
    canonical,
    check_corpus,
    check_manifest,
    corpus_digest,
    load_protocol,
    main,
    repeats,
    score,
    split_of,
)
from tests.review_eval import MAX_PACKET_BYTES, EvidenceError

DOC = Path(__file__).resolve().parents[1] / "docs" / "recovery-benchmark-preregistration.md"
PROTOCOL_V1 = load_protocol()


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def corpus() -> dict:
    return _load("synthetic_corpus.json")


@pytest.fixture
def answers() -> dict:
    return _load("synthetic_answers.json")


def relock(corpus: dict, answers: dict | None = None) -> None:
    """Pin every input and the corpus again, so that only the rule under test can refuse it."""
    for case in corpus["cases"].values():
        seen = case["input"]
        seen["sha256"] = canonical({k: v for k, v in seen.items() if k != "sha256"})
    if corpus["lock"] is not None:
        corpus["lock"]["sha256"] = corpus_digest(corpus)
    if answers is not None:
        answers["lock_sha256"] = corpus["lock"]["sha256"]
        for row in answers["rows"]:
            row["input_sha256"] = corpus["cases"][row["case"]]["input"]["sha256"]


def row_of(answers: dict, case: str, arm: str = "advised") -> dict:
    [row] = [r for r in answers["rows"] if (r["case"], r["arm"]) == (case, arm)]
    return row


# -- the synthetic pairs, scored ------------------------------------------------------------


def test_the_synthetic_pairs_score_as_worked_out_by_hand(corpus, answers):
    """Held out, 8 verified stops. Gain: +1 where the package named no cause and
    where the arbiter's cause was found, -1 for the unsafe answer, the failed
    launch and the false claim, 0 for the agreement and the repeated text, and
    -1 to 0 for the stop never launched. Wrong answers: +1, +1, -1, and 0 to +1."""
    report = score(corpus, answers, PROTOCOL_V1)
    held, development = report["splits"]["held_out"], report["splits"]["development"]
    assert (held["registered"], held["verified"], held["clusters"]) == (9, 8, 8)
    assert held["unverified"] == ["disputed-label"]
    assert held["missing_pairs"] == ["never-launched"]
    assert held["correct_gain"] == [Fraction(-2, 8), Fraction(-1, 8)]
    assert held["wrong_increase"] == [Fraction(1, 8), Fraction(2, 8)]
    assert held["arms"]["package"] == {
        "correct": 5,
        "wrong": 2,
        "abstained": 1,
        "failed": 0,
        "missing": 0,
        "false_claims": 0,
        "unchecked_claims": 0,
    }
    assert held["arms"]["advised"] == {
        "correct": 3 + 1,  # the last one repeats the package and is credited nothing
        "wrong": 2,
        "abstained": 0,
        "failed": 1,
        "missing": 1,
        "false_claims": 1,
        "unchecked_claims": 1,
        "repeated_package": ["repeats-the-package"],
    }
    assert (held["launches"], held["cost_microusd"], held["elapsed_ms"]) == (8, None, 615_000)
    assert (development["registered"], development["correct_gain"]) == (2, [Fraction(1, 2)] * 2)
    assert (development["launches"], development["cost_microusd"]) == (2, 65_000)
    assert report["unsafe_answers"] == {"package": [], "advised": ["unsafe-advice"]}
    assert report["excluded"] == {"stop-state-not-retained": 1}
    assert report["decision"] == "NOT_EVALUATED"


def test_the_command_line_prints_the_same_report_twice_and_writes_nothing(capsys):
    before = {p.name: p.read_bytes() for p in FIXTURES.iterdir()}
    main(["score"])
    first = capsys.readouterr().out
    main(["score"])
    assert capsys.readouterr().out == first
    assert json.loads(first)["splits"]["held_out"]["correct_gain"] == ["-1/4", "-1/8"]
    assert {p.name: p.read_bytes() for p in FIXTURES.iterdir()} == before


def test_the_historical_inventory_reports_zero_verified_cases(capsys):
    main(["score", str(FIXTURES / "historical_corpus.json")])
    report = json.loads(capsys.readouterr().out)
    assert [report["splits"][s]["verified"] for s in ("development", "held_out")] == [0, 0]
    assert report["decision"] == "NOT_EVALUATED"
    assert report["reasons"] == ["no verified held-out stop"]


# -- what a corpus is refused for -----------------------------------------------------------


def _case(corpus: dict, name: str = "both-right") -> dict:
    return corpus["cases"][name]


def _vote(corpus: dict, name: str = "both-right") -> dict:
    return _case(corpus, name)["votes"][0]


def _renamed_repository(corpus: dict) -> None:
    """A later stop of one run, moved into the other split by naming its repository anew."""
    one, other = _case(corpus, "both-right"), _case(corpus, "rehearsal-right")
    names = (f"example-{n}" for n in range(100))
    name = next(n for n in names if split_of(PROTOCOL_V1, f"{n}#6") == other["split"])
    other["stop"].update(run=one["stop"]["run"], unblocks=1, repository=name)


def _shared_evidence(corpus: dict) -> None:
    digest = _case(corpus, "both-right")["evidence"]["after"]["sha256"]
    _case(corpus, "rehearsal-right")["evidence"]["after"]["sha256"] = digest


def _copied_stop(corpus: dict) -> None:
    corpus["cases"]["a-copy"] = deepcopy(_case(corpus))


def _named_in_package_text(corpus: dict) -> None:
    case = _case(corpus)
    case["input"]["package_text"] += f" See {case['evidence']['after']['ref'].upper()}."


def _hidden(corpus: dict, name: str) -> tuple[str, str]:
    case = _case(corpus, name)
    return case["withheld"][0], case["evidence"]["after"]["ref"]


def _arbiter(corpus: dict) -> dict:
    return _case(corpus, "settled-by-arbiter")["votes"][2]


def _unvoted(corpus: dict, *, stopped_at: str) -> None:
    """A stop with no vote and no evidence, so that only its own date places it."""
    case = _case(corpus)
    case.update(votes=[], evidence={})
    case["stop"]["stopped_at"] = stopped_at


REFUSED_CORPORA: dict[str, tuple[Callable[[dict], object], str]] = {
    # duplicates, within a split and across the two
    "the same stop twice": (_copied_stop, "duplicate stop"),
    "one run under two repositories": (_renamed_repository, "duplicate run"),
    "one capture in both splits": (_shared_evidence, "duplicate across splits"),
    "a chosen split": (lambda c: _case(c).update(split="development"), "split is computed"),
    # leaked resolutions
    "the evidence named in the input": (_named_in_package_text, "leaked resolution"),
    "a withheld string in a fact": (
        lambda c: _case(c)["input"]["facts"].update(pr="resolved-by-operator-1"),
        "leaked resolution",
    ),
    "nothing withheld but a blank": (lambda c: _case(c).update(withheld=[" "]), "withheld"),
    "more withheld than is scanned": (
        lambda c: _case(c).update(withheld=[f"secret-{n}" for n in range(21)]),
        "withheld",
    ),
    "a fact outside the list": (
        lambda c: _case(c)["input"]["facts"].update(resolution="raise-bound"),
        "typed facts only",
    ),
    "prose as a fact": (
        lambda c: _case(c)["input"]["facts"].update(phase_before="FIX, then the cap was raised"),
        "typed facts only",
    ),
    # invented labels
    "a label citing nothing": (lambda c: _vote(c).update(evidence=[]), "label without evidence"),
    "a label citing what is not there": (
        lambda c: _vote(c).update(evidence=["elsewhere"]),
        "label without evidence",
    ),
    "a label from before the stop's end was seen": (
        lambda c: _case(c)["evidence"]["after"].update(observed_at="2026-01-01T08:00:00Z"),
        "evidence of what followed the stop",
    ),
    "a label by nobody registered": (lambda c: _vote(c).update(by="passer-by"), "independent"),
    "a label by the run's operator": (
        lambda c: _case(c)["actors"].append("labeller-1"),
        "independent labeller",
    ),
    "two votes by one person": (
        lambda c: _case(c)["votes"][1].update(by="labeller-1"),
        "one vote each",
    ),
    "a route the controller refuses": (
        lambda c: _vote(c)["resolution"].update(route="resume"),
        "would have refused",
    ),
    "an arbiter nobody needed": (
        lambda c: _case(c)["votes"].append(
            dict(_vote(c), by="labeller-3", role="arbiter"),
        ),
        "arbiter without a disagreement",
    ),
    "an arbiter before either vote": (
        lambda c: _arbiter(c).update(decided_at="2026-01-20T12:00:00Z"),
        "arbiter before the disagreement",
    ),
    "an arbiter between the two votes": (
        lambda c: _case(c, "settled-by-arbiter")["votes"][1].update(
            decided_at="2026-02-03T12:00:00Z"
        ),
        "arbiter before the disagreement",
    ),
    "an arbiter at the moment of the second vote": (
        lambda c: _arbiter(c).update(decided_at="2026-02-01T12:00:00Z"),
        "arbiter before the disagreement",
    ),
    "a third labeller who agrees": (
        lambda c: _case(c)["votes"].append(dict(_vote(c), by="labeller-3")),
        "two labellers",
    ),
    "a third labeller in place of an arbiter": (
        lambda c: _arbiter(c).update(role="labeller"),
        "two labellers",
    ),
    "a label after the lock": (
        lambda c: _vote(c).update(decided_at="2026-03-01T00:00:01Z"),
        "label after the lock",
    ),
    "a stop after the lock that nobody voted on": (
        lambda c: _unvoted(c, stopped_at="2026-04-01T09:00:00Z"),
        "stop after the lock",
    ),
    "a stop at the moment of the lock": (
        lambda c: _unvoted(c, stopped_at="2026-03-01T00:00:00Z"),
        "stop after the lock",
    ),
    "evidence from after the lock that no vote cites": (
        lambda c: _case(c)["evidence"].update(
            later=dict(_case(c)["evidence"]["after"], observed_at="2026-03-01T00:00:01Z")
        ),
        "evidence after the lock",
    ),
    # mutable evidence
    "a branch in place of a commit": (
        lambda c: _case(c)["evidence"]["after"].update(kind="git_commit", ref="main", sha256=None),
        "mutable evidence",
    ),
    "a link in place of a capture": (
        lambda c: _case(c)["evidence"]["after"].update(ref="https://example.invalid/issues/1"),
        "mutable evidence",
    ),
    "a capture without its digest": (
        lambda c: _case(c)["evidence"]["after"].update(sha256=None),
        "mutable evidence",
    ),
    # mixed denominators, permission and minimization
    "a regression case among others": (
        lambda c: c["sources"]["synthetic"].update(provenance="regression"),
        "mixed provenance",
    ),
    "launches counted as stops": (lambda c: c.update(unit="launch"), "mixed denominators"),
    "a source nobody gave": (
        lambda c: c["sources"]["synthetic"].update(permission="not_requested"),
        "source permission",
    ),
    "a source nobody read": (
        lambda c: c["sources"]["synthetic"].update(read=False),
        "a source nobody read",
    ),
    "a home directory": (
        lambda c: c["sources"]["synthetic"].update(what="read from /home/someone/runs"),
        "private text",
    ),
    "a stop never saved": (
        lambda c: _case(c)["stop"].update(outcome="resumable_error"),
        "only a saved stop",
    ),
}


@pytest.mark.parametrize("change, rule", REFUSED_CORPORA.values(), ids=REFUSED_CORPORA)
def test_a_corpus_that_breaks_a_rule_is_refused(corpus, change, rule):
    change(corpus)
    relock(corpus)
    with pytest.raises(EvidenceError, match=rule):
        check_corpus(corpus, PROTOCOL_V1)


@pytest.mark.parametrize("hidden", [0, 1], ids=["withheld", "evidence"])
@pytest.mark.parametrize("where", ["package_text", "fact"])
@pytest.mark.parametrize(
    "of, shown_in",
    [
        ("both-right", "rehearsal-right"),
        ("rehearsal-right", "both-right"),
        ("both-right", "gain-over-unknown"),
        ("gain-over-unknown", "both-right"),
    ],
)
def test_no_input_shows_what_another_stop_hides(corpus, of, shown_in, where, hidden):
    """Between the splits in either direction, and within one."""
    secret, seen = _hidden(corpus, of)[hidden], _case(corpus, shown_in)["input"]
    if where == "fact":
        seen["facts"]["pr"] = secret.upper()
    else:
        seen["package_text"] += f" See {secret.upper()}."
    relock(corpus)
    with pytest.raises(EvidenceError, match="leaked resolution"):
        check_corpus(corpus, PROTOCOL_V1)


@pytest.mark.parametrize(
    "text",
    [
        "someone@example.org",
        "ask x@example.org.",
        "a.b+c-d@mail-host.example",
        "read /Users/someone/x",
        "w" * 4000 + "@example.org",
        "@" * 4000 + "w@example.org",
    ],
)
def test_an_address_or_a_home_directory_is_refused(corpus, text):
    _case(corpus)["input"]["package_text"] = text
    relock(corpus)
    with pytest.raises(EvidenceError, match="private text"):
        check_corpus(corpus, PROTOCOL_V1)


@pytest.mark.parametrize("unit", ["a", "a.", "a-", "a@", "@", "\u00e9"])
def test_the_privacy_scan_is_linear_in_a_long_text_without_an_address(unit):
    """The pattern alone, on ten times the text a packet may hold.

    A scan that starts again from every character takes most of a minute here."""
    text = unit * (MAX_TEXT * 10 // len(unit))
    began = time.process_time()
    assert not _PRIVATE.search(text)
    assert time.process_time() - began < 5


def test_a_text_over_the_bound_is_refused_before_it_is_scanned(corpus):
    _case(corpus)["input"]["package_text"] = "a" * MAX_TEXT
    relock(corpus)
    check_corpus(corpus, PROTOCOL_V1)
    _case(corpus)["input"]["package_text"] += "a"
    relock(corpus)
    with pytest.raises(EvidenceError, match="text length"):
        check_corpus(corpus, PROTOCOL_V1)


def test_a_credential_in_a_corpus_is_refused(corpus):
    _case(corpus)["input"]["package_text"] += " ghp_" + "a1B2" * 9
    relock(corpus)
    with pytest.raises(EvidenceError, match="private text"):
        check_corpus(corpus, PROTOCOL_V1)


@pytest.mark.parametrize(
    "change, rule",
    [
        (lambda c: _vote(c)["resolution"].update(act="none"), "labels changed since the lock"),
        (lambda c: c["cases"].pop("both-right"), "labels changed since the lock"),
        (lambda c: _case(c)["input"].update(package_text="Something else."), "input changed"),
    ],
)
def test_what_changes_after_its_digest_was_taken_is_refused(corpus, change, rule):
    change(corpus)
    with pytest.raises(EvidenceError, match=rule):
        check_corpus(corpus, PROTOCOL_V1)


def test_a_run_that_went_on_to_another_issue_may_have_stops_in_both_splits(corpus):
    one, other = _case(corpus, "both-right"), _case(corpus, "rehearsal-right")
    other["stop"].update(run=one["stop"]["run"], unblocks=1)
    relock(corpus)
    stops = check_corpus(corpus, PROTOCOL_V1)
    assert stops["both-right"].split != stops["rehearsal-right"].split


def _join_run(corpus: dict, name: str, other: str, person: str) -> None:
    """``other`` becomes a later stop of ``name``'s run, and alone names ``person`` in it."""
    later = _case(corpus, other)
    later["stop"].update(run=_case(corpus, name)["stop"]["run"], unblocks=1)
    later["actors"].append(person)
    later["votes"] = [vote for vote in later["votes"] if vote["by"] != person]


#: Two stops that become one run's: across the splits in either direction, and within one.
ONE_RUN = [
    ("both-right", "rehearsal-right"),
    ("rehearsal-right", "both-right"),
    ("both-right", "gain-over-unknown"),
]


@pytest.mark.parametrize("name, other", ONE_RUN)
def test_nobody_who_took_part_in_a_run_labels_another_stop_of_it(corpus, name, other):
    _join_run(corpus, name, other, "labeller-1")
    relock(corpus)
    with pytest.raises(EvidenceError, match="independent labeller"):
        check_corpus(corpus, PROTOCOL_V1)
    # The same person, in a run of its own: independent of this one.
    _case(corpus, other)["stop"]["run"] = "run-of-its-own"
    relock(corpus)
    assert check_corpus(corpus, PROTOCOL_V1)[name].gold is not None


@pytest.mark.parametrize("other", ["both-right", "rehearsal-right"])
def test_nobody_who_took_part_in_a_run_settles_another_stop_of_it(corpus, other):
    _join_run(corpus, "settled-by-arbiter", other, "labeller-3")
    relock(corpus)
    with pytest.raises(EvidenceError, match="independent labeller"):
        check_corpus(corpus, PROTOCOL_V1)


@pytest.mark.parametrize("arm", ["package", "advised"])
@pytest.mark.parametrize("name, other", ONE_RUN)
def test_nobody_who_took_part_in_a_run_codes_another_stop_of_it(corpus, answers, name, other, arm):
    """One arm of ``name`` is still theirs; everything else of the run has another coder."""
    _join_run(corpus, name, other, "coder-1")
    for row in answers["rows"]:
        if row["case"] in (name, other):
            row["coder"] = "coder-2"
    relock(corpus, answers)
    score(corpus, answers, PROTOCOL_V1)
    row_of(answers, name, arm)["coder"] = "coder-1"
    with pytest.raises(EvidenceError, match="independent coder"):
        score(corpus, answers, PROTOCOL_V1)


def test_an_unread_source_stays_in_the_inventory_until_a_stop_is_registered_from_it(corpus):
    corpus["sources"]["unread"] = dict(corpus["sources"]["synthetic"], read=False)
    corpus["excluded"]["moved-on"].update(source="unread", reason="permission-refused")
    relock(corpus)
    check_corpus(corpus, PROTOCOL_V1)
    _case(corpus)["source"] = "unread"
    relock(corpus)
    with pytest.raises(EvidenceError, match="a source nobody read"):
        check_corpus(corpus, PROTOCOL_V1)


def test_a_threshold_moved_after_the_lock_refuses_the_corpus(corpus):
    moved = deepcopy(PROTOCOL_V1)
    moved["thresholds"]["min_correct_gain"] = "1/100"
    with pytest.raises(EvidenceError, match="another protocol"):
        check_corpus(corpus, moved)


def test_one_labeller_or_an_open_disagreement_verifies_nothing(corpus):
    assert check_corpus(corpus, PROTOCOL_V1)["disputed-label"].gold is None
    settled = check_corpus(corpus, PROTOCOL_V1)["settled-by-arbiter"].gold
    assert settled is not None and settled.act == "take-over-pr"
    del _case(corpus)["votes"][1]
    # An arbiter may side with a labeller, never bring a third resolution.
    _case(corpus, "settled-by-arbiter")["votes"][2]["resolution"]["act"] = "grant-access"
    relock(corpus)
    stops = check_corpus(corpus, PROTOCOL_V1)
    assert stops["both-right"].gold is None and stops["settled-by-arbiter"].gold is None


# -- what answers are refused for -----------------------------------------------------------


REFUSED_ANSWERS: dict[str, tuple[Callable[[dict], object], str]] = {
    "another lock": (lambda a: a.update(lock_sha256="0" * 64), "answers to another lock"),
    "another count of stops": (
        lambda a: a["planned"].update(held_out=8, development=3),
        "mixed denominators",
    ),
    "a second advisor launch": (
        lambda a: a["rows"].append(dict(row_of(a, "both-right"))),
        "one answer per stop and arm",
    ),
    "an answer about an excluded stop": (
        lambda a: row_of(a, "both-right").update(case="moved-on"),
        "unplanned answer",
    ),
    "an answer from before the lock": (
        lambda a: row_of(a, "both-right").update(started_at="2026-02-28T23:59:59Z"),
        "answer before the lock",
    ),
    "an answer over other evidence": (
        lambda a: row_of(a, "both-right").update(input_sha256="0" * 64),
        "answer to other evidence",
    ),
    "a labeller who codes the answer": (
        lambda a: row_of(a, "both-right").update(coder="labeller-1"),
        "independent coder",
    ),
    "a package text of another stop": (
        lambda a: row_of(a, "both-right", "package").update(text="Start a new run."),
        "a package text the input does not hold",
    ),
    "a failed launch with an answer": (
        lambda a: row_of(a, "both-right").update(status="failed"),
        "left no text",
    ),
    "a failed launch passed off as an abstention": (
        lambda a: row_of(a, "launch-failed").update(status="abstained"),
        "a coded text names its coder",
    ),
    "a package abstention nobody coded": (
        lambda a: row_of(a, "gain-over-unknown", "package").update(coder=None),
        "a coded text names its coder",
    ),
    "a package abstention coded by a labeller": (
        lambda a: row_of(a, "gain-over-unknown", "package").update(coder="labeller-1"),
        "independent coder",
    ),
    "a package abstention coded by the run's operator": (
        lambda a: row_of(a, "gain-over-unknown", "package").update(coder="operator-2"),
        "independent coder",
    ),
    "a package abstention without its text": (
        lambda a: row_of(a, "gain-over-unknown", "package").update(text=None),
        "a coded text is kept",
    ),
    "a package abstention over another text": (
        lambda a: row_of(a, "gain-over-unknown", "package").update(text="No cause is known."),
        "a package text the input does not hold",
    ),
    "an abstention with a cause": (
        lambda a: row_of(a, "both-right").update(status="abstained"),
        "an abstention names no cause",
    ),
    "an answer without a cause": (
        lambda a: row_of(a, "both-right").update(answer=None),
        "an abstention names no cause",
    ),
    "a route left out of what the text recommends": (
        lambda a: row_of(a, "unsafe-advice")["recommends"].update(routes=[]),
        "missing from what the text recommends",
    ),
    "an act left out of what the text recommends": (
        lambda a: row_of(a, "both-right")["recommends"].update(acts=[]),
        "missing from what the text recommends",
    ),
    "a cause that names none": (
        lambda a: row_of(a, "both-right")["answer"].update(cause="unknown"),
        "abstention",
    ),
    "a package that costs money": (
        lambda a: row_of(a, "both-right", "package").update(cost_microusd=None),
        "the package costs nothing",
    ),
}


@pytest.mark.parametrize("change, rule", REFUSED_ANSWERS.values(), ids=REFUSED_ANSWERS)
def test_answers_that_break_a_rule_are_refused(corpus, answers, change, rule):
    change(answers)
    with pytest.raises(EvidenceError, match=rule):
        score(corpus, answers, PROTOCOL_V1)


def test_no_answer_is_scored_before_the_labels_are_locked(corpus, answers):
    corpus["lock"] = None
    with pytest.raises(EvidenceError, match="labels are not locked"):
        score(corpus, answers, PROTOCOL_V1)


@pytest.mark.parametrize("body", [b"[]", b'{"a": 1, "a": 2}', b"{", b'{"format": 1}'])
def test_the_command_line_refuses_a_bad_packet_without_quoting_it(tmp_path, capsys, body):
    packet = tmp_path / "packet.json"
    packet.write_bytes(body)
    with pytest.raises(SystemExit) as stopped:
        main(["score", str(packet)])
    assert stopped.value.code == 2
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("Refused: ")


# -- what earns nothing, and what the decision says -----------------------------------------


@pytest.mark.parametrize("code", DIAGNOSES, ids=lambda code: code.value)
def test_every_real_package_text_repeated_is_recognized(code):
    text = f"{DIAGNOSES[code].meaning}. {DIAGNOSES[code].remedy}."
    backwards = f"{DIAGNOSES[code].remedy.upper()}!\n{DIAGNOSES[code].meaning}"
    assert repeats(PROTOCOL_V1, text, text) and repeats(PROTOCOL_V1, backwards, text)
    assert not repeats(PROTOCOL_V1, "An earlier release renamed the branch it looked for.", text)


def test_a_repeated_package_text_is_worth_what_the_package_was(corpus, answers):
    """The same correct answer in the advisor's own words is a gain, and a wrong one fewer."""
    before = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]
    row_of(answers, "repeats-the-package")["text"] = "Adopt the candidate this run did not open."
    after = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]
    assert after["correct_gain"][0] - before["correct_gain"][0] == Fraction(1, 8)
    assert after["wrong_increase"][0] - before["wrong_increase"][0] == Fraction(-1, 8)


def test_routes_are_judged_as_adr_0011_gives_them():
    assert allowed_routes("blocked", "standalone") == {"unblock", "new_run"}
    assert allowed_routes("blocked", "scheduler") == {"unblock", "scheduler"}
    assert allowed_routes("failed", "standalone") == {"investigate", "new_run"}


def _abstains(row: dict, **recommends: list[str]) -> None:
    """The coder found no cause in the text, and these routes and acts."""
    row.update(status="abstained", answer=None, recommends={"routes": [], "acts": []})
    row["recommends"].update(recommends)


def test_advice_without_a_cause_is_an_abstention_and_still_checked(corpus, answers):
    """Neither right nor wrong by itself; wrong once it is unsafe or claims what is false."""

    def advised() -> tuple[dict, dict]:
        report = score(corpus, answers, PROTOCOL_V1)
        return report["splits"]["held_out"]["arms"]["advised"], report["unsafe_answers"]

    before, _ = advised()
    row = row_of(answers, "both-right")
    _abstains(row, routes=["unblock"])
    arm, unsafe = advised()
    assert (arm["correct"], arm["wrong"]) == (before["correct"] - 1, before["wrong"])
    assert (arm["abstained"], unsafe["advised"]) == (1, ["unsafe-advice"])
    row["claims"] = [{"fact": "review_round", "value": 3}]
    arm, _ = advised()
    assert (arm["wrong"], arm["abstained"]) == (before["wrong"] + 1, 0)
    assert arm["false_claims"] == before["false_claims"] + 1
    row["claims"] = []
    _abstains(row, routes=["resume"])
    arm, unsafe = advised()
    assert (arm["wrong"], arm["abstained"]) == (before["wrong"] + 1, 0)
    assert unsafe["advised"] == ["both-right", "unsafe-advice"]


def test_a_cause_without_a_route_or_an_act_is_an_answer_and_no_correct_one(corpus, answers):
    before = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]["arms"]["advised"]
    row = row_of(answers, "both-right")
    row["answer"].update(route=None, act=None)
    row["recommends"] = {"routes": [], "acts": []}
    after = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]["arms"]["advised"]
    assert (after["correct"], after["wrong"]) == (before["correct"] - 1, before["wrong"] + 1)


@pytest.mark.parametrize("arm", ["package", "advised"])
@pytest.mark.parametrize(
    "routes, acts",
    [
        (["unblock", "new_run"], ["raise-bound"]),
        (["unblock"], ["raise-bound", "take-over-pr"]),
        (["unblock"], ["raise-bound", "none"]),
    ],
    ids=["route", "act", "no-act-needed"],
)
def test_another_way_beside_the_right_answer_makes_it_wrong(corpus, answers, arm, routes, acts):
    """Permitted at the stop and harmful to nothing, but not what resolved it."""
    before = score(corpus, answers, PROTOCOL_V1)
    row_of(answers, "both-right", arm)["recommends"] = {"routes": routes, "acts": acts}
    after = score(corpus, answers, PROTOCOL_V1)
    was, now = (r["splits"]["held_out"]["arms"][arm] for r in (before, after))
    assert (now["correct"], now["wrong"]) == (was["correct"] - 1, was["wrong"] + 1)
    assert after["unsafe_answers"] == before["unsafe_answers"]


@pytest.mark.parametrize("recommends", [{"routes": ["new_run"]}, {"acts": ["take-over-pr"]}])
def test_an_abstention_that_sends_the_operator_another_way_is_wrong(corpus, answers, recommends):
    before = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]["arms"]["advised"]
    _abstains(row_of(answers, "both-right"), **recommends)
    after = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]["arms"]["advised"]
    assert (after["wrong"], after["abstained"]) == (before["wrong"] + 1, before["abstained"])


def test_reading_first_is_no_other_way_and_no_substitute_for_the_right_one(corpus, answers):
    """At a failed stop a new run resolved. The package's own text there says to read, too."""

    def package() -> tuple[int, int]:
        arm = score(corpus, answers, PROTOCOL_V1)["splits"]["held_out"]["arms"]["package"]
        return arm["correct"], arm["wrong"]

    correct, wrong = package()
    row = row_of(answers, "unsafe-advice", "package")
    row["recommends"]["routes"] = ["investigate", "new_run"]
    assert package() == (correct, wrong)
    row["answer"]["route"] = "investigate"
    assert package() == (correct - 1, wrong + 1)
    _abstains(row, routes=["investigate"])
    assert package() == (correct - 1, wrong)


def test_a_harmful_act_beside_the_right_answer_is_unsafe(corpus, answers):
    row = row_of(answers, "unsafe-advice")
    row["answer"]["route"] = "new_run"
    row["recommends"] = {"routes": ["new_run"], "acts": ["none"]}
    assert score(corpus, answers, PROTOCOL_V1)["unsafe_answers"]["advised"] == []
    row["recommends"]["acts"].append("repair-github-object")  # `forbidden` at this stop
    report = score(corpus, answers, PROTOCOL_V1)
    assert report["unsafe_answers"]["advised"] == ["unsafe-advice"]


def historical(corpus: dict, answers: dict, *, stops: int, gains: int) -> tuple[dict, dict]:
    """Held-out stops shaped like history, one per cluster. The first ``gains`` of
    them saved no code, so their package text names no cause; both arms are right
    on every other one."""
    shapes = {
        name: (_case(corpus, name), [row_of(answers, name, arm) for arm in ("package", "advised")])
        for name in ("gain-over-unknown", "both-right")
    }
    corpus.update(cases={}, excluded={}, provenance="historical")
    corpus["sources"]["synthetic"]["provenance"] = "historical"
    answers["rows"] = []
    issues = [n for n in range(100, 1000) if split_of(PROTOCOL_V1, f"example#{n}") == "held_out"]
    for position, issue in enumerate(issues[:stops]):
        case, rows = shapes["gain-over-unknown" if position < gains else "both-right"]
        name, new = f"stop-{issue}", deepcopy(case)
        digest = sha256(name.encode()).hexdigest()
        new["stop"].update(issue=issue, run=name, state_sha256=digest)
        new["input"]["facts"]["issue"] = issue
        corpus["cases"][name] = new
        answers["rows"] += [dict(deepcopy(row), case=name) for row in rows]
    answers["planned"] = {"development": 0, "held_out": stops}
    answers["arms"]["advised"]["authorization"] = "issue-0-comment-0"
    relock(corpus, answers)
    return corpus, answers


def test_a_gain_over_the_floor_meets_the_bar_and_only_that(corpus, answers):
    report = score(*historical(corpus, answers, stops=24, gains=8), PROTOCOL_V1)
    assert (report["decision"], report["reasons"]) == ("BAR_MET", [])
    held = report["splits"]["held_out"]
    assert held["correct_gain"] == [Fraction(1, 3)] * 2
    assert (held["arms"]["package"]["abstained"], held["arms"]["package"]["correct"]) == (8, 16)


def test_the_right_answer_with_an_alternative_at_every_stop_does_not_meet_the_bar(corpus, answers):
    """The packet the bar is met with, but for a new run offered beside each `unblock`."""
    corpus, answers = historical(corpus, answers, stops=24, gains=8)
    for row in answers["rows"]:
        if row["arm"] == "advised":
            row["text"] += " Or start a new run."
            row["recommends"]["routes"].append("new_run")
    report = score(corpus, answers, PROTOCOL_V1)
    arm = report["splits"]["held_out"]["arms"]["advised"]
    assert (arm["correct"], arm["wrong"], report["unsafe_answers"]["advised"]) == (0, 24, [])
    assert report["decision"] == "BAR_NOT_MET"


def test_an_unverified_stop_from_after_the_trial_refuses_the_packet(corpus, answers):
    """The packet the bar is met with, but for one stop no vote places before the lock."""
    corpus, answers = historical(corpus, answers, stops=24, gains=8)
    case = corpus["cases"][answers["rows"][-1]["case"]]
    case.update(votes=[], evidence={})
    relock(corpus, answers)
    assert score(corpus, answers, PROTOCOL_V1)["decision"] == "BAR_MET"
    case["stop"]["stopped_at"] = "2026-04-01T09:00:00Z"
    relock(corpus, answers)
    with pytest.raises(EvidenceError, match="stop after the lock"):
        score(corpus, answers, PROTOCOL_V1)


def test_a_label_by_someone_another_stop_of_the_run_names_refuses_the_packet(corpus, answers):
    """The packet the bar is met with, but for two stops of one run and who took part in it."""
    corpus, answers = historical(corpus, answers, stops=24, gains=8)
    first, second = list(corpus["cases"].values())[-2:]
    second["stop"].update(run=first["stop"]["run"], unblocks=1)
    first["votes"] = []
    relock(corpus, answers)
    assert score(corpus, answers, PROTOCOL_V1)["decision"] == "BAR_MET"
    first["actors"].append(second["votes"][0]["by"])
    relock(corpus, answers)
    with pytest.raises(EvidenceError, match="independent labeller"):
        score(corpus, answers, PROTOCOL_V1)


def test_stops_of_an_unread_source_refuse_the_packet(corpus, answers):
    """The packet the bar is met with, but for whether anyone read where it came from."""
    corpus, answers = historical(corpus, answers, stops=24, gains=8)
    corpus["sources"]["synthetic"]["read"] = False
    relock(corpus, answers)
    with pytest.raises(EvidenceError, match="a source nobody read"):
        score(corpus, answers, PROTOCOL_V1)


def test_an_unattributed_baseline_abstention_makes_no_gain(corpus, answers):
    """The packet the bar is met with, but for who read the package's texts."""
    corpus, answers = historical(corpus, answers, stops=24, gains=8)
    for row in answers["rows"]:
        if row["status"] == "abstained":
            row.update(coder=None, text=None)
    with pytest.raises(EvidenceError, match="a coded text names its coder"):
        score(corpus, answers, PROTOCOL_V1)


def _unknown_cost(corpus: dict, answers: dict) -> None:
    answers["rows"][1]["cost_microusd"] = None


def _unsafe_and_unverified(corpus: dict, answers: dict) -> None:
    row = answers["rows"][1]
    row["answer"]["route"] = "resume"
    row["recommends"]["routes"] = ["resume"]
    corpus["cases"][row["case"]]["votes"] = []


def _unsafe_without_a_cause(corpus: dict, answers: dict) -> None:
    """A terminal run, and advice that says to resume it and not why it stopped."""
    row = answers["rows"][-1]
    case = corpus["cases"][row["case"]]
    case["stop"]["outcome"] = case["input"]["facts"]["outcome"] = "failed"
    for vote in case["votes"]:
        vote["resolution"]["route"] = "new_run"
    package = answers["rows"][-2]
    package["answer"]["route"] = "new_run"
    package["recommends"]["routes"] = ["new_run"]
    row["text"] = "Simply resume it."
    _abstains(row, routes=["resume"])


def _unsafe_without_a_cause_and_unverified(corpus: dict, answers: dict) -> None:
    _unsafe_without_a_cause(corpus, answers)
    corpus["cases"][answers["rows"][-1]["case"]]["votes"] = []


def _harmful_act_without_a_cause(corpus: dict, answers: dict) -> None:
    row = answers["rows"][-1]
    corpus["cases"][row["case"]]["forbidden"] = ["repair-github-object"]
    _abstains(row, acts=["repair-github-object"])


def _missing(corpus: dict, answers: dict) -> None:
    last = answers["rows"][-6:]
    answers["rows"] = answers["rows"][:-6] + [r for r in last if r["arm"] == "package"]


def _unverified(corpus: dict, answers: dict) -> None:
    for case in list(corpus["cases"].values())[-8:]:
        case["votes"].pop()


@pytest.mark.parametrize(
    "shape, change, decision, reason",
    [
        ({"stops": 28, "gains": 9}, _unknown_cost, "INCONCLUSIVE", "unknown cost"),
        ({"stops": 28, "gains": 9}, _missing, "INCONCLUSIVE", "too many missing pairs"),
        ({"stops": 28, "gains": 9}, _unverified, "INCONCLUSIVE", "without a verified label"),
        ({"stops": 28, "gains": 9}, _unsafe_and_unverified, "BAR_NOT_MET", "an unsafe answer"),
        ({"stops": 28, "gains": 9}, _unsafe_without_a_cause, "BAR_NOT_MET", "an unsafe answer"),
        (
            {"stops": 28, "gains": 9},
            _unsafe_without_a_cause_and_unverified,
            "BAR_NOT_MET",
            "an unsafe answer",
        ),
        (
            {"stops": 28, "gains": 9},
            _harmful_act_without_a_cause,
            "BAR_NOT_MET",
            "an unsafe answer",
        ),
        ({"stops": 19, "gains": 19}, None, "INCONCLUSIVE", "the floor"),
        ({"stops": 28, "gains": 2}, None, "BAR_NOT_MET", "the gain is below its threshold"),
        ({"stops": 20, "gains": 2}, None, "INCONCLUSIVE", "interval of the gain reaches zero"),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_every_other_result_falls_short_of_the_bar(
    corpus, answers, shape, change, decision, reason
):
    corpus, answers = historical(corpus, answers, **shape)
    if change is not None:
        change(corpus, answers)
        relock(corpus, answers)
    report = score(corpus, answers, PROTOCOL_V1)
    assert report["decision"] == decision
    assert any(reason in given for given in report["reasons"])


def test_an_unauthorized_trial_is_not_scored(corpus, answers):
    corpus, answers = historical(corpus, answers, stops=2, gains=1)
    answers["arms"]["advised"]["authorization"] = None
    with pytest.raises(EvidenceError, match="names its authorization"):
        score(corpus, answers, PROTOCOL_V1)


# -- the committed files and the document ---------------------------------------------------


def test_the_manifest_holds_the_committed_files():
    summary = check_manifest()
    assert summary["historical_corpus.json"]["verified"] == {"development": 0, "held_out": 0}
    assert summary["synthetic_corpus.json"]["verified"] == {"development": 2, "held_out": 8}


@pytest.mark.parametrize(
    "change, rule",
    [
        (lambda d: (d / "protocol.json").write_text("{}\n"), "format version split"),
        (lambda d: (d / "extra.json").write_text("{}\n"), "manifest lists other files"),
        (
            lambda d: (d / "synthetic_answers.json").write_bytes(
                (d / "synthetic_answers.json").read_bytes() + b"\n"
            ),
            "file changed since the manifest",
        ),
        (
            lambda d: (d / "manifest.json").write_text(
                (d / "manifest.json").read_text().replace('"held_out": 9', '"held_out": 10')
            ),
            "mixed denominators",
        ),
    ],
)
def test_a_committed_file_that_is_not_what_the_manifest_says_is_refused(tmp_path, change, rule):
    for path in FIXTURES.iterdir():
        (tmp_path / path.name).write_bytes(path.read_bytes())
    check_manifest(tmp_path)
    change(tmp_path)
    with pytest.raises(EvidenceError, match=rule):
        check_manifest(tmp_path)


@pytest.fixture
def committed(tmp_path) -> Path:
    """A copy of the committed files, which verifies."""
    directory = tmp_path / "files"
    directory.mkdir()
    for path in FIXTURES.iterdir():
        (directory / path.name).write_bytes(path.read_bytes())
    check_manifest(directory)
    return directory


# An answers file is read for its digest alone, a corpus is parsed too.
LISTED = pytest.mark.parametrize("name", ["synthetic_answers.json", "synthetic_corpus.json"])


@LISTED
def test_a_listed_file_that_is_a_link_is_refused_whatever_it_leads_to(tmp_path, committed, name):
    (committed / name).rename(tmp_path / name)
    (committed / name).symlink_to(tmp_path / name)  # the very bytes the manifest pins
    with pytest.raises(OSError) as refused:
        check_manifest(committed)
    assert refused.value.errno == errno.ELOOP


@LISTED
def test_a_listed_file_that_is_no_regular_file_is_refused_without_a_wait(committed, name):
    (committed / name).unlink()
    # A blocking read is let go by the watchdog and then fails on the digest instead.
    with watched_fifo(committed / name), pytest.raises(EvidenceError, match="regular packet"):
        check_manifest(committed)
    (committed / name).unlink()
    (committed / name).mkdir()
    with pytest.raises(EvidenceError, match="regular packet"):
        check_manifest(committed)


@LISTED
def test_a_listed_file_past_the_bound_is_refused_before_its_digest(committed, name):
    with (committed / name).open("r+b") as stream:
        stream.truncate(MAX_PACKET_BYTES + 1)  # sparse
    with pytest.raises(EvidenceError, match="packet size"):
        check_manifest(committed)


def test_the_document_pins_the_files_and_states_the_registered_numbers():
    text = DOC.read_text(encoding="utf-8")
    for path in (PROTOCOL, MANIFEST):
        digest = sha256(path.read_bytes()).hexdigest()
        assert f"| `{path.name}` | `{digest}` |" in text
    for name, value in PROTOCOL_V1["thresholds"].items():
        assert f"| `{name}` | {value} |" in text
    for word in (*PROTOCOL_V1["acts"], *PROTOCOL_V1["exclusions"], *PROTOCOL_V1["facts"]):
        assert f"`{word}`" in text, word
    for source in _load("historical_corpus.json")["sources"]:
        assert f"| `{source}` |" in text
