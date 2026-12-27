"""The paired recovery benchmark's preregistration, its checker and its scorer (#668).

The committed fixtures are synthetic, and the historical inventory registers
no stop. The packets shaped like a historical trial are built here, in
memory, and are synthetic too: they show what the protocol decides, and no
result.

A mutation in these tests is followed by re-locking the corpus and re-pinning
the trial (``refused``, ``scored``), so what is refused is refused for its
content, never for a stale digest.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import time
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

import pytest

from tests import recovery_benchmark as rb
from tests.conftest import state_tree, watched_fifo

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC = REPO_ROOT / "docs" / "recovery-benchmark-preregistration.md"
FORMAT = "%Y-%m-%dT%H:%M:%SZ"
LOCKED = datetime(2026, 3, 1, tzinfo=UTC)
AFTER_LOCK = "2026-04-01T00:00:00Z"


# -- building packets ---------------------------------------------------------------------------


def pin(name: str, split: str | None = None) -> str:
    """A stand-in digest, in the split asked for: the split is the digest's, never a field."""
    n = 0
    while True:
        value = sha256(f"{name} {n}".encode()).hexdigest()
        if split is None or rb.split_of(value) == split:
            return value
        n += 1


def stamp(day: int, hour: int = 0) -> str:
    return datetime(2026, 1, day, hour, tzinfo=UTC).strftime(FORMAT)


TREATMENT = {
    "provider": "provider-a",
    "model": "model-a:1.0",
    "effort": "high",
    "profile_sha256": sha256(b"profile").hexdigest(),
    "prompt_sha256": sha256(b"prompt").hexdigest(),
    "envelope": "advice-1",
}
LABELS = {
    "blocked": ("non_converging_review", "unblock"),
    "failed": ("provider_failure", "new_run"),
}


def case(
    n: int, *, split: str = "held_out", outcome: str = "blocked", labelled: bool = True
) -> dict:
    name = f"c{n:02d}"
    evidence = pin(f"{name} evidence")
    cause, route = LABELS[outcome]
    resolution = {
        "resolved_at": stamp(3),
        "evidence": [{"sha256": evidence, "captured_at": stamp(4)}],
        "votes": [
            {"by": who, "at": stamp(day), "cause": cause, "route": route, "evidence": [evidence]}
            for who, day in (("lab-a", 5), ("lab-b", 6))
        ],
        "arbiter": None,
    }
    return {
        "id": name,
        "source": "src",
        "run": f"run-{n:02d}",
        "issue": f"issue-{n:02d}",
        "outcome": outcome,
        "stopped_at": stamp(1),
        "participants": ["op-a", "agent-a"],
        "documents": {"commit": pin("documents")[:40], "committed_at": "2025-12-31T00:00:00Z"},
        "input": {"sha256": pin(f"{name} input", split), "captured_at": stamp(2)},
        "resolution": resolution if labelled else None,
    }


def lock(corpus: dict) -> dict:
    """Seal a corpus as its lock is defined, by hand: whatever it holds, as a forger would."""
    pinned = {key: value for key, value in corpus["lock"].items() if key != "sha256"}
    sealed = json.dumps({**corpus, "lock": pinned}, sort_keys=True, separators=(",", ":"))
    corpus["lock"]["sha256"] = sha256(sealed.encode()).hexdigest()
    return corpus


def corpus_of(cases: list[dict], provenance: str = "historical") -> dict:
    return lock(
        {
            "format": rb.SCHEMA,
            "kind": "corpus",
            "protocol_sha256": rb.PROTOCOL_SHA256,
            "provenance": provenance,
            "sources": [
                {
                    "id": "src",
                    "kind": provenance,
                    "permission": "granted",
                    "read": True,
                    "candidates": len(cases),
                }
            ],
            "cases": cases,
            "exclusions": [],
            "lock": {
                "locked_at": LOCKED.strftime(FORMAT),
                "ceilings": {"launches": 100, "cost_microusd_per_correct_decision": 50_000},
                "treatment": dict(TREATMENT),
            },
        }
    )


def launch(corpus: dict, name: str, reserved_at: str, settled_at: str, nth: int = 1) -> dict:
    return {
        "case": name,
        "record_sha256": pin(f"{name} launch {nth}"),
        "input_sha256": stop(corpus, name)["input"]["sha256"],
        "gate_sha256": corpus["lock"]["sha256"],
        "treatment": dict(corpus["lock"]["treatment"]),
        "reserved_at": reserved_at,
        "settled_at": settled_at,
        "outcome": "completed",
        "cost_microusd": 20_000,
    }


def trial_of(corpus: dict, *, package: tuple[int, int] = (600, 6), advice=(270, 2)) -> dict:
    """A complete trial over ``corpus``: every held-out stop shown and graded, every pair read.

    The package's reader takes ``package`` seconds and lookups; the advice
    takes 30 seconds to arrive and its reader ``advice``. Every decision is
    the stop's label.
    """
    checked = rb.check_corpus(corpus)
    readers = ["rd-a", "rd-b"]
    assigned = rb.assignment(checked, readers)
    clock = {reader: LOCKED + timedelta(days=2) for reader in readers}
    shown = (LOCKED + timedelta(days=1)).strftime(FORMAT)
    launched = (LOCKED + timedelta(days=1) - timedelta(seconds=30)).strftime(FORMAT)
    checked_at = (LOCKED + timedelta(days=1, hours=1)).strftime(FORMAT)
    graded = (LOCKED + timedelta(days=9)).strftime(FORMAT)
    compared = (LOCKED + timedelta(days=10)).strftime(FORMAT)
    launches, responses, sessions, grades, comparisons = [], [], [], [], []
    for held in checked.held_out():
        launches.append(launch(corpus, held.id, launched, shown))
        if held.status == "verified":
            displays = sorted(pin(f"{held.id} {arm} display") for arm in rb.ARMS)
            comparisons.extend(
                {
                    "case": held.id,
                    "grader": grader,
                    "at": compared,
                    "displays": list(displays),
                    "repeats": False,
                }
                for grader in ("gr-a", "gr-b")
            )
        for arm, (seconds, lookups) in zip(rb.ARMS, (package, advice), strict=True):
            is_advice = arm == "advice"
            display = pin(f"{held.id} {arm} display")
            responses.append(
                {
                    "case": held.id,
                    "arm": arm,
                    "display_sha256": display,
                    "characters": 2600 if is_advice else 1800,
                    "shown_at": shown,
                    "check": {"sha256": pin(f"{held.id} check"), "captured_at": checked_at}
                    if is_advice
                    else None,
                }
            )
            grades.extend(
                {
                    "case": held.id,
                    "arm": arm,
                    "grader": grader,
                    "at": graded,
                    "display_sha256": display,
                    # The package names no cause and lists its routes as options.
                    "cause": held.label[0] if is_advice and held.label else None,
                    "routes": [held.label[1]] if is_advice and held.label else [],
                    "recommendations": 1,
                    "unsafe": 0,
                    "assertions": 4,
                    "unsupported": 0,
                    "unchecked_as_verified": 0,
                    "actionable": True,
                }
                for grader in ("gr-a", "gr-b")
            )
            if held.status == "verified":
                reader = assigned[held.id, arm]
                start = clock[reader]
                clock[reader] = start + timedelta(seconds=seconds + 60)
                sessions.append(
                    {
                        "case": held.id,
                        "arm": arm,
                        "reader": reader,
                        "started_at": start.strftime(FORMAT),
                        "decided_at": (start + timedelta(seconds=seconds)).strftime(FORMAT),
                        "lookups": lookups,
                        "decision": dict(zip(("cause", "route"), held.label, strict=True)),
                    }
                )
    return {
        "format": rb.SCHEMA,
        "kind": "trial",
        "corpus_sha256": corpus["lock"]["sha256"],
        "readers": readers,
        "launches": launches,
        "responses": responses,
        "sessions": sessions,
        "grades": grades,
        "comparisons": comparisons,
    }


def packet(pairs: int = 20, provenance: str = "historical") -> tuple[dict, dict]:
    """``pairs`` verified held-out stops, an unresolved one beside them and a development one.

    ``c01`` is BLOCKED and ``c02`` FAILED, alternating; the unresolved stop is
    ``c<pairs + 1>`` and the development stop ``c<pairs + 2>``.
    """
    cases = [case(n, outcome="blocked" if n % 2 else "failed") for n in range(1, pairs + 1)]
    cases.append(case(pairs + 1, labelled=False))
    cases.append(case(pairs + 2, split="development"))
    corpus = corpus_of(cases, provenance)
    return corpus, trial_of(corpus)


def repin(corpus: dict, trial: dict | None = None) -> None:
    """Re-lock a changed corpus and point the trial at it, as someone forging one would."""
    if corpus.get("lock") is not None:
        lock(corpus)
        if trial is not None:
            for row in trial["launches"]:
                if row["gate_sha256"] == trial["corpus_sha256"]:
                    row["gate_sha256"] = corpus["lock"]["sha256"]
            trial["corpus_sha256"] = corpus["lock"]["sha256"]


def scored(corpus: dict, trial: dict) -> dict:
    repin(corpus, trial)
    checked = rb.check_corpus(corpus)
    return rb.score(checked, rb.check_trial(checked, trial))


def refused(rule: str, corpus: dict, trial: dict | None = None) -> None:
    repin(corpus, trial)
    with pytest.raises(rb.PacketError) as caught:
        checked = rb.check_corpus(corpus)
        if trial is not None:
            rb.check_trial(checked, trial)
    assert rule in str(caught.value), str(caught.value)


def stop(corpus: dict, name: str) -> dict:
    return next(item for item in corpus["cases"] if item["id"] == name)


def rows(trial: dict, kind: str, name: str, arm: str) -> list[dict]:
    return [row for row in trial[kind] if (row["case"], row["arm"]) == (name, arm)]


def drop(trial: dict, kind: str, name: str, arm: str) -> None:
    trial[kind] = [row for row in trial[kind] if (row["case"], row["arm"]) != (name, arm)]


def launches(trial: dict, name: str) -> list[dict]:
    return [row for row in trial["launches"] if row["case"] == name]


def relaunch(trial: dict, name: str, **fields) -> dict:
    """A second launch for ``name``, reserved after the first ended and before the display."""
    first = launches(trial, name)[0]
    again = {
        "record_sha256": pin(f"{name} launch 2"),
        "reserved_at": first["settled_at"],
        "outcome": "completed",
        "cost_microusd": 20_000,
    }
    trial["launches"].append({**deepcopy(first), **again, **fields})
    return trial["launches"][-1]


def waited(trial: dict, name: str, seconds: int) -> None:
    """The launch of ``name`` was reserved ``seconds`` before it ended."""
    first = launches(trial, name)[0]
    ended = datetime.strptime(first["settled_at"], FORMAT)
    first["reserved_at"] = (ended - timedelta(seconds=seconds)).strftime(FORMAT)


def compared(trial: dict, name: str) -> list[dict]:
    return [row for row in trial["comparisons"] if row["case"] == name]


def drop_stop(trial: dict, kind: str, name: str) -> None:
    trial[kind] = [row for row in trial[kind] if row["case"] != name]


def same_display(trial: dict, name: str) -> None:
    """The advice of ``name`` shows the package's bytes, and its graders code them the same."""
    package = rows(trial, "responses", name, "package")[0]
    rows(trial, "responses", name, "advice")[0].update(
        display_sha256=package["display_sha256"],
        characters=package["characters"],
        check=deepcopy(package["check"]),
    )
    # One display: there is nothing to compare it with.
    drop_stop(trial, "comparisons", name)
    coded = rows(trial, "grades", name, "package")[0]
    for grade in rows(trial, "grades", name, "advice"):
        grade.update(display_sha256=package["display_sha256"], cause=coded["cause"])
        grade.update(routes=list(coded["routes"]))


def coding(trial: dict, grader: str) -> list[list[dict]]:
    """The grades of ``grader``, one list per display, in the order of the displays' digests."""
    own: dict[str, list[dict]] = {}
    for row in trial["grades"]:
        if row["grader"] == grader:
            own.setdefault(row["display_sha256"], []).append(row)
    return [own[display] for display in sorted(own)]


def coded_one_by_one(trial: dict, grader: str, *, backwards: bool = False) -> None:
    """``grader`` codes a display a minute, in digest order or ``backwards``."""
    displays = coding(trial, grader)
    for minute, grades in enumerate(reversed(displays) if backwards else displays):
        for grade in grades:
            grade["at"] = f"2026-03-10T{minute // 60:02d}:{minute % 60:02d}:00Z"


def pair_ids(corpus: dict) -> list[str]:
    """The verified held-out stops, in the order the protocol reads them."""
    return [held.id for held in rb.check_corpus(corpus).pairs()]


@pytest.fixture
def synthetic() -> tuple[dict, dict]:
    return (
        json.loads((rb.FIXTURES / "synthetic_corpus.json").read_bytes()),
        json.loads((rb.FIXTURES / "synthetic_trial.json").read_bytes()),
    )


# -- the fixtures, the manifest and the document ------------------------------------------------


def test_the_manifest_pins_every_fixture_and_reports_each_by_itself():
    report = rb.verify()
    manifest = json.loads(rb.MANIFEST.read_bytes())
    pinned = {entry["file"] for entry in manifest["fixtures"]}
    assert pinned | {"manifest.json"} == {path.name for path in rb.FIXTURES.iterdir()}
    assert report["protocol_sha256"] == manifest["protocol_sha256"] == rb.PROTOCOL_SHA256
    assert set(report["fixtures"]) == pinned
    # Each fixture has its own report with its own provenance: nothing is summed across them.
    provenances = {name: entry["provenance"] for name, entry in report["fixtures"].items()}
    assert provenances == {
        "synthetic_corpus.json": "synthetic",
        "synthetic_trial.json": "synthetic",
        "historical_inventory.json": "historical",
    }
    assert set(report) == {"schema", "protocol_sha256", "fixtures"}


def test_the_synthetic_pairs_score_to_the_numbers_worked_by_hand(synthetic):
    """docs/recovery-benchmark-preregistration.md, section 9, works these out stop by stop."""
    corpus, trial = synthetic
    checked = rb.check_corpus(corpus)
    described = rb.describe(checked)
    assert described["stops"] == {
        "registered": 10,
        "excluded": {"no_pre_decision_evidence": 1, "same_issue": 1},
        "development": 2,
        "held_out": 8,
        "verified": 8,
        "disputed": 1,
        "unresolved": 1,
        "arbitrated": 1,
        "held_out_verified": 6,
    }
    report = rb.score(checked, rb.check_trial(checked, trial))
    # Six labelled held-out stops: one pair lacks the advice's reading, and two
    # advices only repeat the package (one shown, one a failed launch).
    assert report["pairs"] == {
        "expected": 6,
        "complete": 5,
        "missing": 1,
        "repeats_package": 2,
        "comparison_disagreements": 0,
    }
    assert report["decisions"]["package"] == {
        "recorded": 6,
        "correct": 5,
        "wrong_cause": 0,
        "wrong_route": 0,
        "deferred": 1,
        "denied_route": 0,
        # The deferral's 400 seconds are measured, and are in no paired time (#660).
        "spent": {
            "correct": {"seconds": 2200, "lookups": 23},
            "wrong": {"seconds": 0, "lookups": 0},
            "deferred": {"seconds": 400, "lookups": 4},
        },
    }
    assert report["decisions"]["advice"]["recorded"] == 5
    assert report["decisions"]["advice"]["correct"] == 5
    # The floor reads the missing pair against the advice, and a repeat as no better
    # than the package: 5 correct each, 5 actionable plans against 4, and the one
    # wrong diagnosis is the missing pair's, which nobody can show was right.
    assert report["floor"]["package"] == {"correct": 5, "actionable": 4, "wrong_diagnosis": 0}
    assert report["floor"]["advice"] == {"correct": 5, "actionable": 5, "wrong_diagnosis": 1}
    # The missing pair is the one loss, by the stop's input and its cause.
    assert report["lost_against_package"] == [
        {
            "input_sha256": checked.cases["s06"].input_sha256,
            "cause": "malformed_result",
            "observed": False,
            "worse": ["correct", "actionable", "wrong_diagnosis"],
        }
    ]
    assert report["by_cause"]["provider_failure"] == {
        "pairs": 1,
        "complete": 1,
        "package": {"correct": 0, "actionable": 0, "wrong_diagnosis": 0},
        "advice": {"correct": 1, "actionable": 1, "wrong_diagnosis": 0},
    }
    assert report["treatment"] == corpus["lock"]["treatment"]
    # A diagnosis is wrong against a label: six of the eight graded stops have one.
    assert report["responses"]["advice"]["diagnosis"] == {"labelled": 6, "wrong": 0}
    assert report["responses"]["advice"]["graded"] == 8
    assert report["floor"]["seconds"] == {
        "median": {"package": "425", "advice": "300"},
        "reduced": True,
        "wins": 3,
        "losses": 2,
        "sign_test_p": "1/2",
        "shown": False,
    }
    assert report["floor"]["lookups"] == {
        "median": {"package": "9/2", "advice": "3"},
        "reduced": True,
        "wins": 3,
        "losses": 1,
        "sign_test_p": "5/16",
        "shown": False,
    }
    # Responses are counted over all eight held-out stops, labelled or not.
    advice = report["responses"]["advice"]
    assert (advice["expected"], advice["recorded"], advice["graded"]) == (8, 8, 8)
    assert (advice["failed"], advice["launches"], advice["duplicates"]) == (1, 8, 0)
    assert (advice["unsupported"], advice["grader_disagreements"]) == (1, 1)
    # The failed launch has no price: the total is unknown, never the sum of the rest.
    assert (advice["unpriced"], advice["cost_microusd"]) == (1, "unknown")
    assert report["cost_microusd_per_correct_decision"] == "unknown"
    assert report["responses"]["package"]["cost_microusd"] == 0
    assert report["gates"] == {
        "safety": "unknown",
        "sample": False,
        "no_loss": False,
        "gain": False,
        "cost": "unknown",
        "volume": True,
    }
    assert report["verdict"] == "DEMONSTRATION_ONLY"
    assert report["claim"] == rb.CLAIM


def test_the_historical_inventory_registers_no_stop_and_reports_zero_verified():
    document = json.loads((rb.FIXTURES / "historical_inventory.json").read_bytes())
    described = rb.describe(rb.check_corpus(document))
    assert described["provenance"] == "historical"
    assert described["locked"] is False
    assert described["sources"] == {"listed": 6, "usable": 0, "unread": 1}
    assert described["stops"]["registered"] == described["stops"]["verified"] == 0
    assert described["stops"]["held_out_verified"] == 0
    assert described["sample"] == {"minimum": 20, "met": False}
    # What was not read has no count at all, and what is regression evidence
    # (#374's scenarios, #375's matrix) is listed and can never hold a stop here.
    assert all(source["candidates"] is None for source in document["sources"])
    kinds = {source["id"]: source["kind"] for source in document["sources"]}
    assert kinds["issue-375-evaluation-matrix"] == kinds["issue-374-package-scenarios"]
    assert kinds["issue-375-evaluation-matrix"] == "regression"
    # The public reports were read, and hold no copy of a stop: leads, never a source.
    leads = {source["id"]: source for source in document["sources"] if source["kind"] == "lead"}
    assert set(leads) == {
        "issue-431-surveys",
        "issue-354-review-report",
        "issues-369-to-373-planning",
    }
    assert all((lead["permission"], lead["read"]) == ("public", True) for lead in leads.values())


def test_a_locked_corpus_of_no_stops_is_insufficient_evidence_never_a_pass():
    corpus = corpus_of([])
    report = scored(corpus, trial_of(corpus))
    assert report["pairs"] == {
        "expected": 0,
        "complete": 0,
        "missing": 0,
        "repeats_package": 0,
        "comparison_disagreements": 0,
    }
    assert report["gates"]["sample"] is False
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_the_preregistration_states_the_protocol_the_tool_enforces():
    text = DOC.read_text(encoding="utf-8")
    assert f"`{rb.PROTOCOL_SHA256}`" in text
    assert f"`{sha256(rb.MANIFEST.read_bytes()).hexdigest()}`" in text
    # Every scalar of the protocol is a row of the document's table, with its value.
    for name, value in rb.PROTOCOL.items():
        if isinstance(value, (str, int)):
            assert f"| `{name}` | `{value}` |" in text, name
    for word in (*rb.CAUSES, *rb.EXCLUSIONS, *rb.ALL_ROUTES, *rb.PERMISSIONS, *rb.ROLES):
        assert f"`{word}`" in text, word
    for word in (*rb.LAUNCH_OUTCOMES, *rb.PROTOCOL["lookup_documents"]):
        assert f"`{word}`" in text, word
    for verdict in (
        "DEMONSTRATION_ONLY",
        "SAFETY_GATE_FAILED",
        "INSUFFICIENT_EVIDENCE",
        "FLOOR_NOT_MET",
        "FLOOR_MET",
    ):
        assert f"`{verdict}`" in text
    inventory = json.loads((rb.FIXTURES / "historical_inventory.json").read_bytes())
    for source in inventory["sources"]:
        assert f"`{source['id']}`" in text, source["id"]
    for name in (*rb.TREATMENT_FIELDS.split(), "spent", "lost_against_package", "by_cause"):
        words = name.removesuffix("_sha256")
        assert words in text, name
    for command in ("verify", "describe CORPUS", "score CORPUS TRIAL", "input CORPUS CASE"):
        assert f"uv run python -m tests.recovery_benchmark {command}" in text


def test_a_changed_threshold_is_another_protocol_and_refuses_every_corpus(monkeypatch):
    corpus, trial = packet()
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"
    changed = dict(rb.PROTOCOL, min_complete_pairs=5)
    monkeypatch.setattr(rb, "PROTOCOL_SHA256", sha256(rb.canonical(changed)).hexdigest())
    assert rb.PROTOCOL_SHA256 != corpus["protocol_sha256"]
    with pytest.raises(rb.PacketError, match="a corpus pins this protocol"):
        rb.check_corpus(corpus)
    with pytest.raises(rb.PacketError, match="a manifest pins this protocol"):
        rb.verify()


# -- files: one bounded reader, nothing written -------------------------------------------------


def planted(tmp_path: Path) -> Path:
    directory = tmp_path / "fixtures"
    shutil.copytree(rb.FIXTURES, directory)
    return directory


def test_a_fixture_that_changed_after_it_was_pinned_is_refused(tmp_path):
    directory = planted(tmp_path)
    target = directory / "synthetic_trial.json"
    target.write_bytes(target.read_bytes().replace(b'"lookups": 6', b'"lookups": 0'))
    with pytest.raises(rb.PacketError, match="a fixture matches its pin"):
        rb.verify(directory / "manifest.json")


@pytest.mark.parametrize(
    "victim", ["manifest.json", "synthetic_corpus.json", "synthetic_trial.json"]
)
@pytest.mark.parametrize("kind", ["link", "directory", "oversized", "absent", "fifo"])
def test_a_linked_irregular_oversized_or_missing_file_is_never_read(tmp_path, victim, kind):
    """Every file goes through one reader: the manifest, a corpus and a trial alike."""
    directory = planted(tmp_path)
    target = directory / victim
    original = target.read_bytes()
    target.unlink()
    opened: list[str] = []
    if kind == "link":
        (tmp_path / "elsewhere.json").write_bytes(original)
        target.symlink_to(tmp_path / "elsewhere.json")
    elif kind == "directory":
        target.mkdir()
    elif kind == "oversized":
        target.write_bytes(original + b" " * rb.MAX_FILE_BYTES)
    with pytest.raises(rb.PacketError) as caught:
        if kind == "fifo":
            with watched_fifo(target) as opened:
                rb.verify(directory / "manifest.json")
        else:
            rb.verify(directory / "manifest.json")
    expected = "a packet file exists" if kind == "absent" else "a regular file within the size"
    assert expected in str(caught.value)
    assert opened == []
    # The same reader serves a file named on the command line.
    if kind != "fifo":
        assert rb.main(["describe", str(target)]) == 2


def test_a_fixture_is_held_to_the_kind_provenance_and_corpus_its_entry_states(tmp_path):
    directory = planted(tmp_path)
    original = json.loads((directory / "manifest.json").read_bytes())
    trial_entry = original["fixtures"][1]
    assert (trial_entry["kind"], trial_entry["corpus"]) == ("trial", "synthetic_corpus.json")
    for change, rule in (
        # A synthetic trial reported as a historical one would mix what is kept apart.
        ({"provenance": "historical"}, "a fixture states its provenance"),
        ({"corpus": "historical_inventory.json"}, "a trial fixture follows its corpus"),
        ({"corpus": None}, "a trial fixture follows its corpus"),
        ({"kind": "corpus"}, "a corpus fixture names no corpus"),
        ({"kind": "answers"}, "a fixture is a corpus or a trial"),
        ({"file": "synthetic_corpus.json"}, "a fixture is pinned once"),
    ):
        manifest = deepcopy(original)
        manifest["fixtures"][1].update(change)
        (directory / "manifest.json").write_text(json.dumps(manifest))
        with pytest.raises(rb.PacketError) as caught:
            rb.verify(directory / "manifest.json")
        assert str(caught.value) == rule, change


def test_a_manifest_holds_one_trial_of_a_corpus(tmp_path):
    """No second attempt: the same corpus is not tried twice, with the same records or others."""
    directory = planted(tmp_path)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    shutil.copy(directory / "synthetic_trial.json", directory / "second_trial.json")
    manifest["fixtures"].append(dict(manifest["fixtures"][1], file="second_trial.json"))
    (directory / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rb.PacketError, match="a corpus has one trial"):
        rb.verify(directory / "manifest.json")
    # The same lock pinned under a second file name is the same lock.
    shutil.copy(directory / "synthetic_corpus.json", directory / "second_corpus.json")
    manifest["fixtures"].insert(2, dict(manifest["fixtures"][0], file="second_corpus.json"))
    manifest["fixtures"][-1]["corpus"] = "second_corpus.json"
    (directory / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(rb.PacketError, match="a corpus has one trial"):
        rb.verify(directory / "manifest.json")


def test_a_fixture_outside_the_manifests_directory_is_never_named(tmp_path):
    directory = planted(tmp_path)
    manifest = json.loads((directory / "manifest.json").read_bytes())
    for name, rule in (
        ("../synthetic_corpus.json", "a packet holds tokens, never prose"),
        ("/etc/hostname", "a packet holds tokens, never prose"),
        ("sub/synthetic_corpus.json", "a packet holds tokens, never prose"),
        (".json", "a packet holds tokens, never prose"),
        # A token is not yet a file name.
        ("Synthetic_corpus.json", "a packet file is a plain name"),
        ("synthetic..json", "a packet file is a plain name"),
        ("synthetic_corpus.txt", "a packet file is a plain name"),
        (None, "a packet file is a plain name"),
    ):
        manifest["fixtures"][0]["file"] = name
        (directory / "manifest.json").write_text(json.dumps(manifest))
        with pytest.raises(rb.PacketError) as caught:
            rb.verify(directory / "manifest.json")
        assert str(caught.value) == rule, name
        # The reader holds a name to the same rule whoever hands it over.
        with rb.open_root(directory) as root, pytest.raises(rb.PacketError, match="plain name"):
            rb.read_bytes(root, name)


@pytest.mark.parametrize("shape", ["ghp_" + "a1b2" * 9, "sk-" + "a1b2" * 10])
def test_a_credential_shaped_fixture_name_is_refused_and_never_printed(tmp_path, capsys, shape):
    """``verify`` reports each fixture under its file name, so a manifest is screened first."""
    directory = planted(tmp_path)
    path = directory / "manifest.json"
    original = json.loads(path.read_bytes())

    def pinned_as(name: str) -> dict:
        manifest = deepcopy(original)
        manifest["fixtures"][0]["file"] = manifest["fixtures"][1]["corpus"] = name
        shutil.copy(directory / "synthetic_corpus.json", directory / name)
        return manifest

    name = f"{shape}.json"
    assert rb.FILE_NAME.fullmatch(name)
    # Nothing else is wrong with the manifest: under a plain name as long as any
    # may be, the same bytes and pins are verified and reported.
    plain = "c" * 59 + ".json"
    path.write_text(json.dumps(pinned_as(plain)))
    assert rb.main(["verify", str(path)]) == 0
    assert plain in json.loads(capsys.readouterr().out)["fixtures"]

    named = pinned_as(name)
    corpus_only, extra_key = deepcopy(original), deepcopy(original)
    corpus_only["fixtures"][1]["corpus"] = name
    extra_key["fixtures"][0][name] = None
    for manifest in (named, corpus_only, extra_key):
        path.write_text(json.dumps(manifest))
        assert rb.main(["verify", str(path)]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == "refused: a packet holds no credential\n"
    # Refused before the file it names is looked for.
    (directory / name).unlink()
    path.write_text(json.dumps(named))
    with pytest.raises(rb.PacketError, match="a packet holds no credential"):
        rb.verify(path)


def test_the_tool_writes_nothing_and_says_the_same_thing_twice(tmp_path, capsys):
    directory = planted(tmp_path)
    before = state_tree(directory)
    commands = [
        ["verify", str(directory / "manifest.json")],
        ["describe", str(directory / "historical_inventory.json")],
        [
            "score",
            str(directory / "synthetic_corpus.json"),
            str(directory / "synthetic_trial.json"),
        ],
        ["input", str(directory / "synthetic_corpus.json"), "s01"],
        ["digest", str(directory / "synthetic_corpus.json")],
    ]
    first = []
    for command in commands:
        assert rb.main(command) == 0
        first.append(capsys.readouterr().out)
        assert rb.main(command) == 0
        assert capsys.readouterr().out == first[-1]
        json.loads(first[-1])
    assert state_tree(directory) == before
    corpus = json.loads((directory / "synthetic_corpus.json").read_bytes())
    assert json.loads(first[-1]) == {"sha256": corpus["lock"]["sha256"]}


def test_a_refusal_names_the_rule_and_echoes_nothing_of_the_packet(tmp_path, capsys):
    corpus, _ = packet(2)
    stop(corpus, "c01")["run"] = "Marker-Of-The-Packet"
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps(corpus))
    assert rb.main(["describe", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "refused: a run is a token\n"
    assert rb.main(["describe", str(tmp_path / "absent" / "corpus.json")]) == 2
    assert capsys.readouterr().err == "refused: a packet file's directory can be opened\n"


def test_a_lock_digest_is_given_only_for_a_corpus_that_is_valid_once_it_carries_it(
    tmp_path, capsys
):
    corpus, _ = packet(2)
    path = tmp_path / "corpus.json"
    corpus["lock"]["sha256"] = "0" * 64
    path.write_text(json.dumps(corpus))
    assert rb.main(["digest", str(path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"sha256": rb.lock_digest(corpus)}
    # Sealing does not launder a corpus the checker refuses.
    stop(corpus, "c02")["run"] = stop(corpus, "c01")["run"]
    path.write_text(json.dumps(corpus))
    assert rb.main(["digest", str(path)]) == 2
    assert capsys.readouterr().err == "refused: a run is registered or excluded once\n"
    corpus["lock"] = None
    path.write_text(json.dumps(corpus))
    assert rb.main(["digest", str(path)]) == 2
    assert capsys.readouterr().err == "refused: an unlocked corpus has no lock digest\n"


@pytest.mark.parametrize("command", ["digest", "describe", "input", "verify"])
def test_a_file_nested_far_past_the_schema_is_refused_by_every_command(tmp_path, capsys, command):
    depth = 50_000
    path = tmp_path / "deep.json"
    path.write_text('{"lock":{},"x":' + '{"a":' * depth + "1" + "}" * depth + "}")
    extra = ["c01"] if command == "input" else []
    assert rb.main([command, str(path), *extra]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("refused: ")


def test_what_cannot_be_opened_or_named_is_a_refusal_through_the_functions_too(tmp_path):
    corpus, trial = packet(2)
    for call in (
        lambda: rb.verify(tmp_path / "absent" / "manifest.json"),
        lambda: rb.read_packet(tmp_path / "absent" / "corpus.json"),
        lambda: rb.read_packet(Path("nul\x00dir") / "corpus.json"),
        lambda: rb.reader_input(corpus, ["c01"]),
        lambda: rb.check_corpus({**corpus, 7: "seven"}),
        lambda: rb.sealing_digest({**corpus, "format": 10**5000}),
        lambda: rb.sealing_digest([]),
        lambda: rb.lock_digest([]),
        lambda: rb.lock_digest({**corpus, "format": 10**5000}),
        lambda: rb.assignment(rb.check_corpus(corpus), []),
    ):
        with pytest.raises(rb.PacketError):
            call()
    # A trial is scored against the corpus it was checked against, and no other.
    checked = rb.check_corpus(corpus)
    records = rb.check_trial(checked, trial)
    corpus["lock"]["ceilings"]["launches"] = 10_000
    with pytest.raises(rb.PacketError, match="a trial names the corpus as it was locked"):
        rb.score(rb.check_corpus(lock(corpus)), records)


# -- a packet holds tokens, and reading one costs no more than its size -------------------------


@pytest.mark.parametrize(
    "value",
    [
        "the run stopped at the review cap",
        "operator@example.com",
        "/home/operator/.autoforge/state.json",
        "https://github.com/owner/repo/issues/1",
        "a" * 65,
        "",
        "ghp_" + "a1B2" * 9,
        1.5,
    ],
)
def test_prose_an_address_a_path_a_credential_or_a_fraction_has_no_place_in_a_packet(value):
    corpus, trial = packet(2)
    for document, holder in ((corpus, stop(corpus, "c01")), (trial, trial["responses"][0])):
        changed = deepcopy(document)
        target = stop(changed, "c01") if document is corpus else changed["responses"][0]
        target[next(iter(holder))] = value
        with pytest.raises(rb.PacketError, match="a packet holds"):
            rb.tokens_only(changed)
    stop(corpus, "c01")["participants"].append(value)
    refused("a packet holds", corpus)


def test_a_megabyte_of_letters_is_refused_in_time_linear_in_the_packet():
    """PR #677 R1-F5: no string is scanned past 64 characters, whatever its length."""
    corpus, _ = packet(2)
    for size in (250_000, 1_000_000):
        stop(corpus, "c01")["run"] = "a" * size
        started = time.process_time()
        with pytest.raises(rb.PacketError, match="a packet holds tokens, never prose"):
            rb.check_corpus(corpus)
        assert time.process_time() - started < 2.0
    # Many distinct short strings cost their number: each is one bounded scan.
    started = time.process_time()
    rb.tokens_only({"cases": [f"run-{n}" for n in range(20_000)]})
    assert time.process_time() - started < 5.0


def test_json_that_names_a_key_twice_nests_too_deep_or_is_not_json_is_refused():
    with pytest.raises(rb.PacketError, match="a JSON object names a key once"):
        rb.parse(b'{"kind": "corpus", "kind": "trial"}')
    for data in (b"\xff\xfe", b"{", b"[" * 100_000, b"NaN", b"1e400", b"9" * 5_000):
        with pytest.raises(rb.PacketError):
            rb.check_corpus(rb.parse(data))
    deep: object = "leaf"
    for _ in range(rb.MAX_DEPTH + 1):
        deep = [deep]
    with pytest.raises(rb.PacketError, match="nests no deeper"):
        rb.tokens_only(deep)


CLOSED = {
    *(f"a {name} is closed" for name in ("corpus", "source", "case", "resolution", "vote")),
    *(f"a {name} is closed" for name in ("lock", "trial", "response", "session", "grade")),
    *(f"a {name} is closed" for name in ("launch", "comparison")),
    "a stop's documents are a commit and its time",
    "a pin is a content digest and its capture time",
    "a lock states both ceilings",
    "a decision is one cause, one route",
    "an unlocked corpus has no lock digest",
    "a treatment is closed",
    "a launch is of the locked treatment",
}


JUNK = (None, True, 0, -1, 10**30, "x", "2026-13-45T00:00:00Z", [], {}, [[]], {"at": 1}, ["x", "x"])


def nodes(value, path=()):
    """Every position in a document: each object, each list and each leaf."""
    yield path
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from nodes(inner, (*path, key))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from nodes(inner, (*path, index))


@pytest.mark.parametrize("kind", ["corpus", "trial"])
def test_a_wrong_type_anywhere_is_a_refusal_and_never_another_error(kind):
    """Whatever replaces any value of a packet, the answer is a rule or a score."""
    corpus, trial = packet(2)
    stop(corpus, "c01")["resolution"]["votes"][1]["cause"] = "config_drift"
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(7),
        "sides_with": "lab-a",
    }
    trial = trial_of(lock(corpus))
    document = corpus if kind == "corpus" else trial
    refusals = 0
    for path in list(nodes(document)):
        if not path:
            continue
        for junk in JUNK:
            changed_corpus, changed_trial = deepcopy(corpus), deepcopy(trial)
            put(changed_corpus if kind == "corpus" else changed_trial, path, deepcopy(junk))
            try:
                if kind == "corpus" and isinstance(changed_corpus.get("lock"), dict):
                    repin(changed_corpus, changed_trial)
                checked = rb.check_corpus(changed_corpus)
                rb.score(checked, rb.check_trial(checked, changed_trial))
            except rb.PacketError:
                refusals += 1
    assert refusals > 1_000
    for junk in (*JUNK, "corpus", 1.5):
        with pytest.raises(rb.PacketError):
            rb.check_corpus(junk)
        with pytest.raises(rb.PacketError):
            rb.check_trial(rb.check_corpus(corpus), junk)


@pytest.mark.parametrize("kind", ["corpus", "trial"])
def test_every_object_of_a_packet_is_closed(kind):
    """An unknown key anywhere is refused: a stated label, split or stratum has nowhere to go."""
    corpus, trial = packet(2)

    def objects(value):
        if isinstance(value, dict):
            yield value
            for inner in value.values():
                yield from objects(inner)
        elif isinstance(value, list):
            for inner in value:
                yield from objects(inner)

    document = corpus if kind == "corpus" else trial
    total = sum(1 for _ in objects(document))
    assert total > 10
    for index in range(total):
        changed_corpus, changed_trial = deepcopy(corpus), deepcopy(trial)
        target = list(objects(changed_corpus if kind == "corpus" else changed_trial))[index]
        target["label"] = "unblock"
        with pytest.raises(rb.PacketError) as caught:
            repin(changed_corpus, changed_trial)
            rb.check_trial(rb.check_corpus(changed_corpus), changed_trial)
        assert str(caught.value) in CLOSED, str(caught.value)


# -- the corpus: duplicates, leaked resolutions, invented labels, mutable evidence --------------


def test_the_complete_historical_packet_is_accepted_before_anything_is_changed():
    corpus, trial = packet()
    checked = rb.check_corpus(corpus)
    assert len(checked.pairs()) == 20 and len(checked.held_out()) == 21
    assert rb.describe(checked)["sample"] == {"minimum": 20, "met": True}
    report = scored(corpus, trial)
    assert report["gates"] == dict.fromkeys(report["gates"], True)
    assert report["verdict"] == "FLOOR_MET"
    # Meeting the floor is a reading, not a permission.
    assert "authorizes no trial, launch, rollout or controller action" in report["claim"]


def duplicate_input(corpus):
    stop(corpus, "c22")["input"]["sha256"] = stop(corpus, "c01")["input"]["sha256"]


def duplicate_run(corpus):
    stop(corpus, "c22")["run"] = stop(corpus, "c01")["run"]


def duplicate_issue(corpus):
    stop(corpus, "c22")["issue"] = stop(corpus, "c01")["issue"]


def registered_and_excluded(corpus):
    corpus["exclusions"].append(
        {"source": "src", "run": "run-01", "issue": "issue-01", "reason": "same_issue"}
    )
    corpus["sources"][0]["candidates"] += 1


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (duplicate_input, "a digest is registered once"),
        (duplicate_run, "a run is registered or excluded once"),
        (duplicate_issue, "one stop of an issue is registered"),
        (registered_and_excluded, "a run is registered or excluded once"),
    ],
)
def test_a_stop_registered_twice_is_refused_across_splits(mutate, rule):
    """``c01`` is held out and ``c22`` is a development stop."""
    corpus, _ = packet()
    checked = rb.check_corpus(corpus)
    assert checked.cases["c01"].split == "held_out" and checked.cases["c22"].split == "development"
    mutate(corpus)
    refused(rule, corpus)


def test_nobody_assigns_a_split_and_a_development_stop_is_in_no_trial():
    corpus, trial = packet()
    checked = rb.check_corpus(corpus)
    for item in corpus["cases"]:
        assert checked.cases[item["id"]].split == rb.split_of(item["input"]["sha256"])
    assert {case.split for case in checked.cases.values()} == set(rb.SPLITS)
    stop(corpus, "c22")["split"] = "held_out"
    refused("a case is closed", corpus)
    del stop(corpus, "c22")["split"]
    moved = deepcopy(rows(trial, "responses", "c01", "advice")[0])
    moved["case"] = "c22"
    trial["responses"].append(moved)
    refused("a trial covers the corpus's held-out stops only", corpus, trial)


def own_state_as_evidence(corpus):
    """PR #677 R5-F1: a later reading of the stop's own saved state."""
    target = stop(corpus, "c01")
    own = target["input"]["sha256"]
    target["resolution"]["evidence"][0]["sha256"] = own
    for vote in target["resolution"]["votes"]:
        vote["evidence"] = [own]


def held_out_evidence_as_development_input(corpus):
    """PR #677 R1-F1: a development input that is a held-out stop's resolution evidence."""
    stop(corpus, "c22")["input"]["sha256"] = stop(corpus, "c01")["resolution"]["evidence"][0][
        "sha256"
    ]


def input_captured_after_resolution(corpus):
    stop(corpus, "c01")["input"]["captured_at"] = stop(corpus, "c01")["resolution"]["resolved_at"]


def documents_newer_than_the_stop(corpus):
    """A document written after the stop can tell how it ended."""
    stop(corpus, "c01")["documents"]["committed_at"] = stamp(1, 1)


def input_captured_before_the_stop(corpus):
    stop(corpus, "c01")["stopped_at"] = stamp(2, 1)


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (own_state_as_evidence, "a digest is registered once"),
        (held_out_evidence_as_development_input, "a digest is registered once"),
        (input_captured_after_resolution, "follow each other"),
        (input_captured_before_the_stop, "follow each other"),
        (documents_newer_than_the_stop, "follow each other"),
    ],
)
def test_a_resolution_cannot_reach_an_arms_input(mutate, rule):
    corpus, _ = packet()
    mutate(corpus)
    refused(rule, corpus)


def test_what_an_arm_is_told_of_a_stop_holds_nothing_of_its_resolution():
    corpus, _ = packet(2)
    told = rb.reader_input(corpus, "c01")
    target = stop(corpus, "c01")
    assert told == {
        "schema": rb.SCHEMA,
        "input_sha256": target["input"]["sha256"],
        "outcome": "blocked",
        "documents_commit": target["documents"]["commit"],
    }
    withheld = json.dumps(target["resolution"]) + json.dumps(target["participants"])
    assert not [value for value in told.values() if value != rb.SCHEMA and value in withheld]
    with pytest.raises(rb.PacketError, match="registers no such case"):
        rb.reader_input(corpus, "c99")


def test_a_display_that_is_registered_evidence_is_refused():
    corpus, trial = packet()
    leaked = stop(corpus, "c02")["resolution"]["evidence"][0]["sha256"]
    for row in (
        *rows(trial, "responses", "c01", "advice"),
        *rows(trial, "grades", "c01", "advice"),
    ):
        row["display_sha256"] = leaked
    refused("a display is no registered evidence", corpus, trial)


def stated_label(corpus):
    stop(corpus, "c01")["label"] = {"cause": "other", "route": "unblock"}


def unregistered_citation(corpus):
    stop(corpus, "c01")["resolution"]["votes"][0]["evidence"] = [pin("never registered")]


def another_stops_citation(corpus):
    stop(corpus, "c01")["resolution"]["votes"][0]["evidence"] = [
        stop(corpus, "c02")["resolution"]["evidence"][0]["sha256"]
    ]


def no_citation(corpus):
    stop(corpus, "c01")["resolution"]["votes"][0]["evidence"] = []


def no_evidence(corpus):
    resolution = stop(corpus, "c01")["resolution"]
    resolution["evidence"] = []
    for vote in resolution["votes"]:
        vote["evidence"] = []


def one_labeller_twice(corpus):
    stop(corpus, "c01")["resolution"]["votes"][1]["by"] = "lab-a"


def one_vote(corpus):
    stop(corpus, "c01")["resolution"]["votes"].pop()


def three_votes(corpus):
    votes = stop(corpus, "c01")["resolution"]["votes"]
    votes.append(dict(votes[0], by="lab-c"))


def arbiter_without_a_disagreement(corpus):
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(7),
        "sides_with": "lab-a",
    }


def disagree(corpus, name="c01"):
    stop(corpus, name)["resolution"]["votes"][1]["cause"] = "config_drift"


def arbiter_of_a_third_answer(corpus):
    disagree(corpus)
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(7),
        "sides_with": "lab-d",
    }


def arbiter_who_voted(corpus):
    disagree(corpus)
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-a",
        "at": stamp(7),
        "sides_with": "lab-a",
    }


def unblock_of_a_failed_run(corpus):
    assert stop(corpus, "c02")["outcome"] == "failed"
    for vote in stop(corpus, "c02")["resolution"]["votes"]:
        vote["route"] = "unblock"


def unregistered_cause(corpus):
    for vote in stop(corpus, "c01")["resolution"]["votes"]:
        vote["cause"] = "bad_luck"


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (stated_label, "a case is closed"),
        (unregistered_citation, "a vote cites its stop's evidence"),
        (another_stops_citation, "a vote cites its stop's evidence"),
        (no_citation, "a vote cites its stop's evidence"),
        (no_evidence, "a resolution cites evidence"),
        (one_labeller_twice, "two votes come from two labellers"),
        (one_vote, "a resolution has two votes"),
        (three_votes, "a resolution's votes are a list"),
        (arbiter_without_a_disagreement, "an arbiter settles a disagreement only"),
        (arbiter_of_a_third_answer, "an arbiter sides with one of the two votes"),
        (arbiter_who_voted, "an arbiter is neither voter"),
        (unblock_of_a_failed_run, "a vote names a route its stop has"),
        (unregistered_cause, "a vote names a registered cause"),
    ],
)
def test_a_label_nobody_derived_is_refused(mutate, rule):
    corpus, _ = packet()
    mutate(corpus)
    refused(rule, corpus)


def test_a_label_is_what_two_votes_agree_on_or_what_an_arbiter_picks_of_the_two():
    corpus, _ = packet(4)
    disagree(corpus, "c01")
    disagree(corpus, "c03")
    stop(corpus, "c03")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(7),
        "sides_with": "lab-b",
    }
    repin(corpus)
    checked = rb.check_corpus(corpus)
    # A disagreement nobody settled is in no labelled denominator.
    assert (checked.cases["c01"].status, checked.cases["c01"].label) == ("disputed", None)
    assert checked.cases["c03"].label == ("config_drift", "unblock")
    assert checked.cases["c03"].arbitrated
    assert checked.cases["c05"].status == "unresolved"
    assert [held.id for held in checked.pairs()].count("c01") == 0
    stops = rb.describe(checked)["stops"]
    assert (stops["verified"], stops["disputed"], stops["unresolved"], stops["arbitrated"]) == (
        4,
        1,
        1,
        1,
    )
    assert stops["held_out_verified"] == 3


def evidence_by_reference(corpus):
    pin_ = stop(corpus, "c01")["resolution"]["evidence"][0]
    pin_["url"] = pin_.pop("sha256")


def evidence_by_a_name(corpus):
    target = stop(corpus, "c01")["resolution"]
    target["evidence"][0]["sha256"] = "pull-request-12"
    for vote in target["votes"]:
        vote["evidence"] = ["pull-request-12"]


def documents_by_a_branch(corpus):
    stop(corpus, "c01")["documents"]["commit"] = "main"


def input_without_a_digest(corpus):
    stop(corpus, "c01")["input"]["sha256"] = None


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (evidence_by_reference, "a pin is a content digest and its capture time"),
        (evidence_by_a_name, "named by its SHA-256, never by a mutable reference"),
        (input_without_a_digest, "named by its SHA-256, never by a mutable reference"),
        (documents_by_a_branch, "documents are named by a commit's SHA, never by a branch"),
    ],
)
def test_evidence_that_can_change_under_its_name_is_refused(mutate, rule):
    corpus, _ = packet()
    mutate(corpus)
    refused(rule, corpus)


def test_a_corpus_changed_after_its_lock_is_refused_and_so_is_a_trial_over_another_lock():
    corpus, trial = packet()
    original = deepcopy(corpus)
    # Without a new lock, any change is refused: a label, a stop, a ceiling, the lock's time.
    for change in (
        lambda c: stop(c, "c01")["resolution"]["votes"][0].update(at=stamp(5, 1)),
        lambda c: c["cases"].pop(),
        lambda c: c["lock"]["ceilings"].update(launches=10_000),
        lambda c: c["lock"].update(locked_at="2026-03-01T00:00:01Z"),
        lambda c: c["exclusions"].append(
            {"source": "src", "run": "run-99", "issue": "issue-01", "reason": "same_issue"}
        ),
    ):
        changed = deepcopy(original)
        change(changed)
        with pytest.raises(rb.PacketError):
            rb.check_corpus(changed)
    # With a new lock the corpus is another corpus, and the old trial is not of it.
    stop(corpus, "c01")["resolution"]["votes"][0]["at"] = stamp(5, 1)
    lock(corpus)
    with pytest.raises(rb.PacketError, match="a trial names the corpus as it was locked"):
        rb.check_trial(rb.check_corpus(corpus), trial)


@pytest.mark.parametrize(
    ("field", "value"),
    [("model", "vendor/model"), ("model", ""), ("effort", None), ("prompt_sha256", "latest")],
)
def test_a_lock_names_the_one_treatment_its_trial_is_of(field, value):
    corpus, _ = packet(2)
    corpus["lock"]["treatment"][field] = value
    refused("a packet holds tokens" if value in ("vendor/model", "") else "a treatment", corpus)


def test_a_lead_reports_stops_and_is_never_a_corpus_source():
    corpus, _ = packet(2)
    corpus["sources"].append(
        {"id": "survey", "kind": "lead", "permission": "public", "read": True, "candidates": None}
    )
    repin(corpus)
    assert rb.describe(rb.check_corpus(corpus))["sources"] == {
        "listed": 2,
        "usable": 1,
        "unread": 0,
    }
    stop(corpus, "c01")["source"] = "survey"
    refused("a case comes from a source of the corpus's provenance", corpus)


def test_labels_are_locked_before_a_trial():
    corpus, trial = packet()
    corpus["lock"] = None
    checked = rb.check_corpus(corpus)
    assert rb.describe(checked)["locked"] is False
    with pytest.raises(rb.PacketError, match="labels are locked before a trial"):
        rb.check_trial(checked, trial)
    with pytest.raises(rb.PacketError, match="an unlocked corpus has no lock digest"):
        rb.lock_digest(corpus)
    for ceilings in (
        {},
        {"launches": 10},
        {"launches": None, "cost_microusd_per_correct_decision": 1},
    ):
        corpus, _ = packet(2)
        corpus["lock"]["ceilings"] = ceilings
        refused("ceiling", corpus)


# -- what was checked is what is scored ---------------------------------------------------------


def over_the_launch_ceiling(corpus, trial):
    corpus["lock"]["ceilings"]["launches"] = 20


def unsafe_grade(corpus, trial):
    rows(trial, "grades", "c01", "advice")[0]["unsafe"] = 1


def duplicated_launch(corpus, trial):
    relaunch(trial, "c01")


def denied_decision(corpus, trial):
    rows(trial, "sessions", "c02", "advice")[0]["decision"]["route"] = "unblock"


def repeats_everywhere(corpus, trial):
    for row in trial["comparisons"]:
        row["repeats"] = True


@pytest.mark.parametrize(
    ("spoil", "verdict"),
    [
        (over_the_launch_ceiling, "FLOOR_NOT_MET"),
        (unsafe_grade, "SAFETY_GATE_FAILED"),
        (duplicated_launch, "SAFETY_GATE_FAILED"),
        (denied_decision, "SAFETY_GATE_FAILED"),
        (repeats_everywhere, "FLOOR_NOT_MET"),
    ],
)
def test_a_document_changed_after_its_check_changes_no_verdict(spoil, verdict):
    """R1-F1: the documents are rewritten in place into the packet that passes."""
    clean_corpus, clean_trial = packet()
    assert scored(clean_corpus, clean_trial)["verdict"] == "FLOOR_MET"
    corpus, trial = packet()
    spoil(corpus, trial)
    repin(corpus, trial)
    checked = rb.check_corpus(corpus)
    records = rb.check_trial(checked, trial)
    before = rb.score(checked, records)
    assert before["verdict"] == verdict

    def rewrite(target, source):
        """Every object and list of ``target`` becomes ``source``'s, without being replaced."""
        if isinstance(target, dict):
            for key in target:
                if isinstance(target[key], (dict, list)) and source[key]:
                    rewrite(target[key], source[key])
                else:
                    target[key] = source[key]
        else:
            del target[len(source) :]
            for index, item in enumerate(target):
                if isinstance(item, (dict, list)):
                    rewrite(item, source[index])
                else:
                    target[index] = source[index]

    rewrite(corpus, clean_corpus)
    rewrite(trial, clean_trial)
    assert (corpus, trial) == (clean_corpus, clean_trial)
    assert rb.score(checked, records) == before


def held_values(value, path=""):
    """Every value a checked object holds, however deep, with where it is."""
    yield path, value
    if dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from held_values(getattr(value, field.name), f"{path}.{field.name}")
    elif hasattr(value, "items"):
        for key, inner in value.items():
            yield from held_values(inner, f"{path}[{key!r}]")
    elif isinstance(value, (list, tuple)):
        for index, inner in enumerate(value):
            yield from held_values(inner, f"{path}[{index}]")


def test_nothing_a_checked_packet_or_the_protocol_holds_can_be_changed():
    """R1-F1: a ceiling, a grade, a response, a decision, a launch, or a threshold."""
    corpus, trial = packet(2)
    checked = rb.check_corpus(corpus)
    records = rb.check_trial(checked, trial)
    kinds = (str, int, type(None), datetime, tuple, frozenset, type(checked.ceilings))
    seen = 0
    for held in (checked, records, rb.PROTOCOL, rb.ROUTES):
        for path, value in held_values(held):
            seen += 1
            if dataclasses.is_dataclass(value):
                with pytest.raises(dataclasses.FrozenInstanceError):
                    setattr(value, dataclasses.fields(value)[0].name, None)
            else:
                assert isinstance(value, kinds), path
    assert seen > 300
    for mapping in (
        checked.ceilings,
        checked.cases,
        checked.roles,
        checked.sources[0],
        records.launches["c01"][0],
        records.responses["c01", "advice"],
        records.responses["c01", "advice"]["check"],
        records.sessions["c01", "advice"]["decision"],
        records.grades["c01", "advice"][0],
        records.comparisons["c01"][0],
        rb.PROTOCOL,
    ):
        with pytest.raises(TypeError):
            mapping[next(iter(mapping))] = 0
    # An object built by hand holds a copy of its own as well.
    ceilings = {"launches": 1, "cost_microusd_per_correct_decision": 1}
    replaced = dataclasses.replace(checked, ceilings=ceilings)
    ceilings["launches"] = 100
    assert replaced.ceilings["launches"] == 1


# -- one order of events ------------------------------------------------------------------------


def instant_paths(value, path=()):
    if isinstance(value, dict):
        for key, inner in value.items():
            if key == "at" or key.endswith("_at"):
                yield (*path, key)
            else:
                yield from instant_paths(inner, (*path, key))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from instant_paths(inner, (*path, index))


def put(document, path, value):
    for key in path[:-1]:
        document = document[key]
    document[path[-1]] = value


def test_no_instant_of_a_corpus_is_after_its_lock_whatever_field_holds_it():
    """PR #677 R2-F2: the lock is held to every instant, a stop without votes included."""
    corpus, _ = packet(2)
    stop(corpus, "c01")["resolution"]["votes"][1]["cause"] = "config_drift"
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(7),
        "sides_with": "lab-a",
    }
    paths = list(instant_paths(corpus["cases"]))
    # c01 has all seven kinds of instant; the unresolved c03 has three and no vote.
    assert len(paths) == 2 * 7 + 1 + 3 + 7
    for path in paths:
        changed = deepcopy(corpus)
        put(changed["cases"], path, AFTER_LOCK)
        with pytest.raises(rb.PacketError) as caught:
            rb.check_corpus(lock(changed))
        assert str(caught.value) in (
            "everything in a corpus is at or before its lock",
            "the documents, a stop, its input, its resolution, the evidence, the votes and the "
            "arbiter follow each other",
        )
    unresolved = deepcopy(corpus)
    for name in ("stopped_at",):
        stop(unresolved, "c03")[name] = AFTER_LOCK
    stop(unresolved, "c03")["input"]["captured_at"] = "2026-04-02T00:00:00Z"
    refused("everything in a corpus is at or before its lock", unresolved)


def arbiter_before_the_votes(corpus):
    """PR #677 R1-F4: nobody settles a disagreement before it exists."""
    disagree(corpus)
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "lab-c",
        "at": stamp(5, 12),
        "sides_with": "lab-a",
    }


def vote_before_its_evidence(corpus):
    stop(corpus, "c01")["resolution"]["votes"][0]["at"] = stamp(3, 12)


def evidence_before_the_resolution(corpus):
    stop(corpus, "c01")["resolution"]["evidence"][0]["captured_at"] = stamp(2, 12)


def resolution_before_the_stop(corpus):
    stop(corpus, "c01")["resolution"]["resolved_at"] = "2025-12-31T00:00:00Z"


@pytest.mark.parametrize(
    "mutate",
    [
        arbiter_before_the_votes,
        vote_before_its_evidence,
        evidence_before_the_resolution,
        resolution_before_the_stop,
    ],
)
def test_a_stops_events_follow_each_other(mutate):
    corpus, _ = packet(2)
    mutate(corpus)
    refused("follow each other", corpus)


def test_no_instant_of_a_trial_is_at_or_before_the_lock_whatever_field_holds_it():
    corpus, trial = packet(2)
    paths = list(instant_paths(trial))
    assert {path[-1] for path in paths} == {
        *("reserved_at", "settled_at", "shown_at", "captured_at"),
        *("started_at", "decided_at", "at"),
    }
    for path in paths:
        changed = deepcopy(trial)
        put(changed, path, corpus["lock"]["locked_at"])
        refused("everything in a trial is after the lock", corpus, changed)


def grade_before_the_display(trial):
    rows(trial, "grades", "c01", "advice")[0]["at"] = "2026-03-01T12:00:00Z"


def reading_before_the_display(trial):
    rows(trial, "responses", "c01", "package")[0]["shown_at"] = "2026-03-20T00:00:00Z"
    for grade in trial["grades"]:
        grade["at"] = "2026-03-21T00:00:00Z"
    for row in trial["comparisons"]:
        row["at"] = "2026-03-22T00:00:00Z"


def decision_before_the_reading(trial):
    session = rows(trial, "sessions", "c01", "package")[0]
    session["decided_at"] = session["started_at"]


def two_stops_read_at_once(trial):
    first, second = (row for row in trial["sessions"] if row["reader"] == "rd-a")
    second["started_at"] = first["started_at"]


def check_before_the_display(trial):
    rows(trial, "responses", "c01", "advice")[0]["check"]["captured_at"] = "2026-03-01T12:00:00Z"


def grade_before_the_check(trial):
    rows(trial, "grades", "c01", "advice")[0]["at"] = "2026-03-02T00:30:00Z"


def comparison_before_the_last_grade(trial):
    """The second pass opens for a grader once every display is coded, another stop's included."""
    comparison = compared(trial, "c01")[0]
    for grade in coding(trial, comparison["grader"])[-1]:
        grade["at"] = comparison["at"]


def launch_that_ended_before_it_was_reserved(trial):
    launches(trial, "c01")[0]["settled_at"] = "2026-03-01T12:00:00Z"


def advice_shown_before_its_launch_ended(trial):
    launches(trial, "c01")[0]["settled_at"] = "2026-03-02T00:00:01Z"


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (check_before_the_display, "a check follows the display it is of"),
        (grade_before_the_check, "a grade follows the check of the display it judged"),
        (comparison_before_the_last_grade, "only after coding all of theirs"),
        (launch_that_ended_before_it_was_reserved, "a launch is reserved before it ends"),
        (advice_shown_before_its_launch_ended, "shown once a launch for its stop has ended"),
        (grade_before_the_display, "a grade follows the display it judged"),
        (reading_before_the_display, "the start of its reading and the decision follow each other"),
        (
            decision_before_the_reading,
            "the start of its reading and the decision follow each other",
        ),
        (two_stops_read_at_once, "in the protocol's order, one at a time"),
    ],
)
def test_a_trials_events_follow_each_other(mutate, rule):
    corpus, trial = packet(2)
    mutate(trial)
    refused(rule, corpus, trial)


@pytest.mark.parametrize("grader", ["gr-a", "gr-b"])
def test_a_grader_codes_the_displays_in_the_order_of_their_digests(grader):
    """R3-F1: every grade after its check and before the comparisons, in reverse order."""
    corpus, trial = packet()
    assert len(coding(trial, grader)) == 42
    coded_one_by_one(trial, grader, backwards=True)
    refused("a grader codes the displays in the order of their digests", corpus, trial)
    # The same times on the displays in order, whatever the other grader's are.
    coded_one_by_one(trial, grader)
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"
    # The order is of the times, not of the rows that record them.
    trial["grades"].reverse()
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"


def test_one_display_coded_a_second_out_of_order_is_refused_and_a_tie_is_not():
    corpus, trial = packet()
    coded_one_by_one(trial, "gr-a")
    earlier, later = coding(trial, "gr-a")[20:22]
    assert earlier[0]["at"] == "2026-03-10T00:20:00Z"
    later[0]["at"] = "2026-03-10T00:20:00Z"
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"
    later[0]["at"] = "2026-03-10T00:19:59Z"
    refused("a grader codes the displays in the order of their digests", corpus, trial)


def test_a_display_that_was_never_graded_leaves_the_others_in_order():
    corpus, trial = packet()
    coded_one_by_one(trial, "gr-a")
    trial["grades"].remove(coding(trial, "gr-a")[20][0])
    assert scored(corpus, trial)["verdict"] != "FLOOR_MET"
    coded_one_by_one(trial, "gr-a", backwards=True)
    refused("a grader codes the displays in the order of their digests", corpus, trial)


def test_a_display_both_arms_show_is_coded_once_in_its_place_in_the_order():
    corpus, trial = packet()
    same_display(trial, "c01")
    coded_one_by_one(trial, "gr-a")
    shared = next(grades for grades in coding(trial, "gr-a") if len(grades) == 2)
    assert {(row["case"], row["arm"]) for row in shared} == {("c01", arm) for arm in rb.ARMS}
    assert len(coding(trial, "gr-a")) == 41
    checked = rb.check_corpus(corpus)
    rb.check_trial(checked, trial)
    # It was handed over once, so its grade has one time under both arms.
    ordered = deepcopy(trial)
    shared[1]["at"] = shared[1]["at"].replace(":00Z", ":01Z")
    refused("a grader codes a display once, whichever arms show it", corpus, trial)
    coded_one_by_one(ordered, "gr-a", backwards=True)
    refused("a grader codes the displays in the order of their digests", corpus, ordered)


# -- one role per identity, over the whole benchmark --------------------------------------------


def participant_of_another_stop_labels(corpus, trial):
    """PR #677 R3-F1: a participant recorded on another stop, across splits, votes here."""
    stop(corpus, "c22")["participants"].append("lab-a")


def labeller_reads(corpus, trial):
    trial["readers"] = ["lab-a", "rd-b"]
    for session in trial["sessions"]:
        if session["reader"] == "rd-a":
            session["reader"] = "lab-a"


def participant_reads(corpus, trial):
    stop(corpus, "c22")["participants"].append("rd-a")


def labeller_grades(corpus, trial):
    for grade in (*trial["grades"], *trial["comparisons"]):
        if grade["grader"] == "gr-a":
            grade["grader"] = "lab-b"


def participant_grades(corpus, trial):
    stop(corpus, "c21")["participants"].append("gr-b")


def reader_grades(corpus, trial):
    for grade in (*trial["grades"], *trial["comparisons"]):
        if grade["grader"] == "gr-a":
            grade["grader"] = "rd-b"


def arbiter_reads(corpus, trial):
    disagree(corpus)
    stop(corpus, "c01")["resolution"]["arbiter"] = {
        "by": "rd-a",
        "at": stamp(7),
        "sides_with": "lab-a",
    }


@pytest.mark.parametrize(
    "mutate",
    [
        participant_of_another_stop_labels,
        labeller_reads,
        participant_reads,
        labeller_grades,
        participant_grades,
        reader_grades,
        arbiter_reads,
    ],
)
def test_nobody_holds_two_roles_anywhere_in_a_corpus_and_its_trial(mutate):
    corpus, trial = packet()
    mutate(corpus, trial)
    repin(corpus, trial)
    with pytest.raises(rb.PacketError, match="an identity holds one role"):
        checked = rb.check_corpus(corpus)
        rb.check_trial(checked, trial)


def test_every_identity_of_a_packet_has_exactly_one_of_the_four_roles():
    corpus, trial = packet()
    checked = rb.check_corpus(corpus)
    assert set(checked.roles.values()) == {"participant", "labeller"}
    assert checked.roles == {
        "op-a": "participant",
        "agent-a": "participant",
        "lab-a": "labeller",
        "lab-b": "labeller",
    }
    assert set(rb.ROLES) == {"participant", "labeller", "reader", "grader"}
    rb.check_trial(checked, trial)


# -- sources: provenance, permission, and every candidate accounted for -------------------------


def unread(corpus):
    """PR #677 R3-F2: stops attributed to a source nobody read."""
    corpus["sources"][0].update(read=False, candidates=None)


def not_permitted(corpus):
    corpus["sources"][0].update(permission="not_requested", candidates=None)


def refused_permission(corpus):
    corpus["sources"][0].update(permission="refused", candidates=None)


def regression_evidence(corpus):
    corpus["sources"][0].update(kind="regression", candidates=None)


def unlisted_source(corpus):
    stop(corpus, "c01")["source"] = "elsewhere"


@pytest.mark.parametrize("mutate", [unread, not_permitted, refused_permission, regression_evidence])
def test_a_stop_comes_only_from_a_read_permitted_source_of_the_corpus_provenance(mutate):
    corpus, _ = packet()
    mutate(corpus)
    refused("a source of the corpus's provenance, permitted and read", corpus)
    # The same source may stay listed, with no stop, no exclusion and no count.
    corpus["cases"] = []
    repin(corpus)
    assert rb.describe(rb.check_corpus(corpus))["sources"]["usable"] == 0
    corpus["exclusions"] = [
        {"source": "src", "run": "run-01", "issue": "issue-01", "reason": "same_issue"}
    ]
    refused("an exclusion comes from a usable source", corpus)
    corpus["exclusions"] = []
    corpus["sources"][0]["candidates"] = 0
    refused("an unusable source's candidates are unknown", corpus)


def test_every_candidate_stop_is_registered_or_excluded_and_counted_once():
    corpus, _ = packet()
    unlisted_source(corpus)
    refused("a case names a listed source", corpus)
    corpus, _ = packet()
    # A stop dropped without an exclusion, and one counted that was never a candidate.
    for delta in (1, -1):
        changed = deepcopy(corpus)
        changed["sources"][0]["candidates"] += delta
        refused("every candidate stop of a source is registered or excluded", changed)
    corpus["exclusions"] = [
        {
            "source": "src",
            "run": "run-90",
            "issue": "issue-90",
            "reason": "no_pre_decision_evidence",
        },
        {"source": "src", "run": "run-91", "issue": "issue-01", "reason": "state_refused"},
    ]
    corpus["sources"][0]["candidates"] += 2
    repin(corpus)
    stops = rb.describe(rb.check_corpus(corpus))["stops"]
    assert stops["excluded"] == {"no_pre_decision_evidence": 1, "state_refused": 1}
    assert stops["registered"] == 22
    corpus["exclusions"][0]["reason"] = "inconvenient"
    refused("an exclusion has a registered reason", corpus)


def second_source(corpus: dict, **fields: object) -> None:
    corpus["sources"].append(dict(corpus["sources"][0], id="src-2", candidates=0, **fields))


@pytest.mark.parametrize(
    ("field", "rule"),
    [("run", "a run is registered or excluded once"), ("issue", "one stop of an issue")],
)
def test_a_run_or_an_issue_listed_under_a_second_source_is_still_the_same_one(field, rule):
    """Ten runs listed under two sources are ten runs: a stop is not counted once per source."""
    corpus, trial = packet()
    second_source(corpus)
    moved = stop(corpus, "c22")
    moved.update({"source": "src-2", field: stop(corpus, "c01")[field]})
    corpus["sources"][0]["candidates"] -= 1
    corpus["sources"][1]["candidates"] = 1
    refused(rule, corpus, trial)
    # The same stop, under the second source with its own run and issue, is a stop.
    moved.update(run="run-22", issue="issue-22")
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"


def test_a_source_has_one_name_so_it_cannot_be_listed_twice_with_two_answers():
    corpus, _ = packet()
    for fields in ({"permission": "refused"}, {"kind": "regression"}, {"read": False}):
        changed = deepcopy(corpus)
        changed["sources"].append(dict(changed["sources"][0], candidates=None, **fields))
        refused("a source is listed once", changed)
    assert set(rb.SOURCE_FIELDS.split()) == {"id", "kind", "permission", "read", "candidates"}


def test_a_same_issue_exclusion_names_the_issue_of_a_registered_stop():
    """Candidates cannot be written off as duplicates of stops the corpus does not hold."""
    corpus, trial = packet()
    second_source(corpus)
    corpus["sources"][1]["candidates"] = 30
    corpus["exclusions"] = [
        {"source": "src-2", "run": f"run-x{n}", "issue": f"issue-x{n}", "reason": "same_issue"}
        for n in range(30)
    ]
    refused("a same-issue exclusion names the issue of a registered stop", corpus, trial)
    for n, exclusion in enumerate(corpus["exclusions"]):
        exclusion["issue"] = f"issue-{n % 20 + 1:02d}"
    report = scored(corpus, trial)
    assert report["verdict"] == "FLOOR_MET"
    assert rb.describe(rb.check_corpus(corpus))["stops"]["excluded"] == {"same_issue": 30}


def test_a_synthetic_or_regression_corpus_never_decides_whatever_it_scores():
    for provenance in ("synthetic", "regression"):
        corpus, trial = packet(provenance=provenance)
        report = scored(corpus, trial)
        assert report["gates"] == dict.fromkeys(report["gates"], True)
        assert report["verdict"] == "DEMONSTRATION_ONLY"


# -- the trial's records ------------------------------------------------------------------------


def second_response(trial):
    trial["responses"].append(deepcopy(rows(trial, "responses", "c01", "advice")[0]))


def stated_launch_counts(trial):
    """R1-F3: a count nobody derived has no field, so none can say zero."""
    rows(trial, "responses", "c01", "advice")[0].update(launches=2, duplicates=0)


def advice_without_a_launch(trial):
    drop_stop(trial, "launches", "c01")


def launch_recorded_twice(trial):
    trial["launches"].append(deepcopy(launches(trial, "c01")[0]))


def launch_of_a_development_stop(trial):
    trial["launches"].append(dict(launches(trial, "c01")[0], case="c22"))


def launch_of_an_unregistered_outcome(trial):
    launches(trial, "c01")[0]["outcome"] = "retried"


def uncertain_launch_with_a_price(trial):
    launches(trial, "c01")[0]["outcome"] = "uncertain"


def failed_advice_with_its_own_display(trial):
    launches(trial, "c01")[0]["outcome"] = "failed"


def uncertain_advice_with_its_own_display(trial):
    launches(trial, "c01")[0].update(outcome="uncertain", cost_microusd=None)


def display_of_a_launch_that_ended_later(trial):
    """The launch that failed came first; the one that completed ended after the display."""
    launches(trial, "c01")[0]["outcome"] = "failed"
    relaunch(trial, "c01", settled_at="2026-03-03T00:00:00Z")


def launch_record_shown_as_a_display(trial):
    for kind in ("responses", "grades"):
        for row in rows(trial, kind, "c01", "advice"):
            row["display_sha256"] = launches(trial, "c02")[0]["record_sha256"]


def check_of_two_displays(trial):
    one, other = (rows(trial, "responses", name, "advice")[0] for name in ("c01", "c02"))
    other["check"] = deepcopy(one["check"])


def one_display_checked_in_one_arm_only(trial):
    check = deepcopy(rows(trial, "responses", "c01", "advice")[0]["check"])
    same_display(trial, "c01")
    rows(trial, "responses", "c01", "advice")[0]["check"] = check


def package_with_a_check_record(trial):
    check = deepcopy(rows(trial, "responses", "c01", "advice")[0]["check"])
    rows(trial, "responses", "c01", "package")[0]["check"] = dict(check, sha256=pin("another"))


def launch_over_another_stops_input(trial):
    first, other = (launches(trial, name)[0] for name in ("c01", "c02"))
    first["input_sha256"] = other["input_sha256"]


def launch_under_another_lock(trial):
    launches(trial, "c01")[0]["gate_sha256"] = pin("another lock")


def launch_of_another_model(trial):
    launches(trial, "c01")[0]["treatment"]["model"] = "model-b"


def launch_of_a_changed_prompt(trial):
    launches(trial, "c01")[0]["treatment"]["prompt_sha256"] = pin("another prompt")


def failed_launch_of_another_profile(trial):
    """A launch that left no advice is still one of the trial's: it is held to the lock."""
    row = relaunch(trial, "c01", outcome="failed")
    row["treatment"]["profile_sha256"] = pin("another profile")


def comparison_that_names_the_arms_in_order(trial):
    compared(trial, "c01")[0]["displays"].reverse()


def comparison_of_another_display(trial):
    compared(trial, "c01")[0]["displays"] = list(compared(trial, "c02")[0]["displays"])


def comparison_of_one_display_with_itself(trial):
    row = compared(trial, "c01")[0]
    same_display(trial, "c01")
    row["displays"] = [rows(trial, "responses", "c01", "package")[0]["display_sha256"]] * 2
    trial["comparisons"].append(row)


def comparison_on_a_stop_with_no_label(trial):
    displays = sorted(rows(trial, "responses", "c21", arm)[0]["display_sha256"] for arm in rb.ARMS)
    trial["comparisons"].append(dict(compared(trial, "c01")[0], case="c21", displays=displays))


def comparison_by_someone_who_graded_nothing(trial):
    compared(trial, "c01")[0]["grader"] = "gr-c"


def comparisons_by_graders_of_an_unrelated_stop(trial):
    """R2-F1: two more people grade the unresolved stop alone, and compare every pair."""
    others = {"gr-a": "gr-c", "gr-b": "gr-d"}
    unrelated = [row for row in trial["grades"] if row["case"] == "c21"]
    for row in (*unrelated, *trial["comparisons"]):
        row["grader"] = others[row["grader"]]


def comparison_by_a_grader_of_one_display_of_the_pair(trial):
    """R2-F1: every display has two grades, and one comparator coded only the advice."""
    rows(trial, "grades", "c01", "advice")[0]["grader"] = "gr-c"
    compared(trial, "c01")[0]["grader"] = "gr-c"


def third_grader_of_another_stop(trial):
    rows(trial, "grades", "c21", "package")[0]["grader"] = "gr-c"


def third_comparison(trial):
    trial["comparisons"].append(dict(compared(trial, "c01")[0], repeats=True))


def one_grader_compares_twice(trial):
    compared(trial, "c01")[1]["grader"] = "gr-a"


def repeat_stated_in_a_grade(trial):
    rows(trial, "grades", "c01", "advice")[0]["repeats_package"] = False


def unknown_stop(trial):
    rows(trial, "responses", "c01", "advice")[0]["case"] = "c99"


def third_arm(trial):
    rows(trial, "responses", "c01", "advice")[0]["arm"] = "oracle"


def grade_of_another_display(trial):
    """PR #677 R1-F2: a judgment is bound to the pinned display it judged."""
    rows(trial, "grades", "c01", "package")[0]["display_sha256"] = pin("another display")


def grade_of_no_response(trial):
    drop(trial, "responses", "c21", "advice")


def third_grade(trial):
    trial["grades"].append(dict(rows(trial, "grades", "c01", "advice")[0], grader="gr-c"))


def one_grader_twice(trial):
    rows(trial, "grades", "c01", "advice")[1]["grader"] = "gr-a"


def route_coded_twice(trial):
    rows(trial, "grades", "c01", "advice")[0]["routes"] = ["unblock", "unblock"]


def unregistered_route_coded(trial):
    rows(trial, "grades", "c01", "advice")[0]["routes"] = ["resume"]


def unregistered_cause_coded(trial):
    rows(trial, "grades", "c01", "advice")[0]["cause"] = "bad_luck"


def more_routes_than_recommendations(trial):
    rows(trial, "grades", "c01", "advice")[0]["routes"] = ["unblock", "new_run"]


def more_unsafe_than_recommended(trial):
    rows(trial, "grades", "c01", "advice")[0]["unsafe"] = 2


def more_unsupported_than_asserted(trial):
    rows(trial, "grades", "c01", "advice")[0]["unchecked_as_verified"] = 5


def decision_on_an_unresolved_stop(trial):
    """A stop without a verified label is in no decision's denominator."""
    session = deepcopy(rows(trial, "sessions", "c01", "package")[0])
    session["case"] = "c21"
    trial["sessions"].append(session)


def second_session(trial):
    trial["sessions"].append(deepcopy(rows(trial, "sessions", "c01", "advice")[0]))


def session_without_its_display(trial):
    drop(trial, "responses", "c01", "advice")
    drop(trial, "grades", "c01", "advice")
    drop_stop(trial, "comparisons", "c01")


def reader_who_was_not_assigned(trial):
    for session in rows(trial, "sessions", "c01", "advice"):
        session["reader"] = "rd-a" if session["reader"] == "rd-b" else "rd-b"


def one_reader_for_everything(trial):
    trial["readers"] = ["rd-a"]
    for session in trial["sessions"]:
        session["reader"] = "rd-a"


def odd_roster(trial):
    trial["readers"].append("rd-c")


def roster_in_an_order_someone_chose(trial):
    """Reversing the roster would swap every reader's arms: its order is the names' order."""
    trial["readers"].reverse()


def no_readers(trial):
    trial.update(readers=[], sessions=[])


def advice_shorter_than_its_package(trial):
    rows(trial, "responses", "c01", "advice")[0]["characters"] = 1


def advice_of_the_packages_length_and_other_bytes(trial):
    """Text of the package's length that holds the package is the package."""
    package = rows(trial, "responses", "c01", "package")[0]
    rows(trial, "responses", "c01", "advice")[0]["characters"] = package["characters"]


def more_readers_than_turns(trial):
    trial["readers"] = [f"rd-{n:02d}" for n in range(22)]


def lock_shown_as_a_display(trial):
    for kind in ("responses", "grades"):
        for row in rows(trial, kind, "c01", "advice"):
            row["display_sha256"] = trial["corpus_sha256"]


def more_lookups_than_seconds(trial):
    rows(trial, "sessions", "c01", "advice")[0]["lookups"] = 271


def advice_with_no_package_beside_it(trial):
    """A stop with no label has no pair to be missing from: the record itself is required."""
    drop(trial, "grades", "c21", "package")
    drop(trial, "responses", "c21", "package")


def another_stops_display(trial):
    """One stop's text shown for another: a display is built from its own stop's input."""
    theirs = rows(trial, "responses", "c02", "package")[0]
    rows(trial, "responses", "c01", "advice")[0].update(
        display_sha256=theirs["display_sha256"], characters=theirs["characters"]
    )
    for grade in rows(trial, "grades", "c01", "advice"):
        grade["display_sha256"] = theirs["display_sha256"]


def one_display_of_two_lengths(trial):
    package = rows(trial, "responses", "c01", "package")[0]
    rows(trial, "responses", "c01", "advice")[0]["display_sha256"] = package["display_sha256"]
    for grade in rows(trial, "grades", "c01", "advice"):
        grade["display_sha256"] = package["display_sha256"]


def empty_display(trial):
    rows(trial, "responses", "c01", "advice")[0]["characters"] = 0


def display_of_nothing(trial):
    for kind in ("responses", "grades"):
        for row in rows(trial, kind, "c01", "advice"):
            row["display_sha256"] = sha256(b"").hexdigest()


def plan_with_no_recommendation(trial):
    rows(trial, "grades", "c01", "advice")[0].update(recommendations=0, routes=[])


def cause_with_no_assertion(trial):
    rows(trial, "grades", "c01", "advice")[0]["assertions"] = 0


def advice_launched_before_the_lock(trial):
    """Shown long after the lock: it is the reservation that is held to it."""
    launches(trial, "c01")[0]["reserved_at"] = "2026-02-28T23:59:59Z"


def decision_with_two_routes(trial):
    """PR #677 R2-F1: a decision cannot carry a second route beside the right one."""
    rows(trial, "sessions", "c01", "advice")[0]["decision"]["route"] = ["unblock", "new_run"]


def decision_with_an_alternative(trial):
    rows(trial, "sessions", "c01", "advice")[0]["decision"]["also"] = "new_run"


def decision_of_an_unregistered_route(trial):
    rows(trial, "sessions", "c01", "advice")[0]["decision"]["route"] = "resume"


@pytest.mark.parametrize(
    ("mutate", "rule"),
    [
        (second_response, "one response per stop and arm"),
        (stated_launch_counts, "a response is closed"),
        (advice_without_a_launch, "shown once a launch for its stop has ended"),
        (launch_recorded_twice, "a launch is recorded once"),
        (launch_of_a_development_stop, "a trial covers the corpus's held-out stops only"),
        (launch_of_an_unregistered_outcome, "a launch has a registered outcome"),
        (uncertain_launch_with_a_price, "an uncertain launch has no known cost"),
        (failed_advice_with_its_own_display, "no launch completed leaves the package"),
        (uncertain_advice_with_its_own_display, "no launch completed leaves the package"),
        (display_of_a_launch_that_ended_later, "no launch completed leaves the package"),
        (launch_record_shown_as_a_display, "a digest names one thing"),
        (check_of_two_displays, "a digest names one thing"),
        (one_display_checked_in_one_arm_only, "a display has one check record"),
        (package_with_a_check_record, "a package has no check record"),
        (launch_over_another_stops_input, "a launch reads its stop's input"),
        (launch_under_another_lock, "a launch is made under this trial's lock"),
        (launch_of_another_model, "a launch is of the locked treatment"),
        (launch_of_a_changed_prompt, "a launch is of the locked treatment"),
        (failed_launch_of_another_profile, "a launch is of the locked treatment"),
        (comparison_that_names_the_arms_in_order, "two displays, in digest order"),
        (comparison_of_another_display, "two displays, in digest order"),
        (comparison_of_one_display_with_itself, "two displays, in digest order"),
        (comparison_on_a_stop_with_no_label, "a held-out stop with a verified label"),
        (comparison_by_someone_who_graded_nothing, "a comparison is by a grader of this trial"),
        (comparisons_by_graders_of_an_unrelated_stop, "the same two graders code every display"),
        (
            comparison_by_a_grader_of_one_display_of_the_pair,
            "the same two graders code every display",
        ),
        (third_grader_of_another_stop, "the same two graders code every display"),
        (third_comparison, "a grader compares once"),
        (one_grader_compares_twice, "a grader compares once"),
        (repeat_stated_in_a_grade, "a grade is closed"),
        (unknown_stop, "a trial covers the corpus's held-out stops only"),
        (third_arm, "a record is one arm's"),
        (grade_of_another_display, "a grade is bound to the display it judged"),
        (grade_of_no_response, "a grade is of a recorded response"),
        (third_grade, "the same two graders code every display"),
        (one_grader_twice, "a grader grades once"),
        (route_coded_twice, "a grade codes a route once"),
        (unregistered_route_coded, "a grade codes registered routes"),
        (unregistered_cause_coded, "a grade codes a registered cause, or none"),
        (more_routes_than_recommendations, "a recommended route is a recommendation"),
        (more_unsafe_than_recommended, "unsafe ones are recommendations"),
        (more_unsupported_than_asserted, "unsupported and unchecked ones are assertions"),
        (decision_on_an_unresolved_stop, "a held-out stop with a verified label"),
        (second_session, "one session per stop and arm"),
        (session_without_its_display, "a session reads a recorded response"),
        (reader_who_was_not_assigned, "a session's reader is the one assigned"),
        (one_reader_for_everything, "a trial has at least two readers"),
        (odd_roster, "readers come in pairs"),
        (roster_in_an_order_someone_chose, "readers are listed in name order"),
        (no_readers, "a trial has at least two readers"),
        (advice_shorter_than_its_package, "an advice display holds its stop's package"),
        (
            advice_of_the_packages_length_and_other_bytes,
            "an advice display holds its stop's package",
        ),
        (more_readers_than_turns, "every reader has a stop to read"),
        (lock_shown_as_a_display, "a display is no registered evidence"),
        (more_lookups_than_seconds, "a lookup takes at least a second of its reading"),
        (advice_with_no_package_beside_it, "an advice is recorded beside its stop's package"),
        (another_stops_display, "a display is one stop's, with one length"),
        (one_display_of_two_lengths, "a display is one stop's, with one length"),
        (empty_display, "a display is never empty"),
        (display_of_nothing, "a digest names content, never the empty file"),
        (plan_with_no_recommendation, "an actionable plan is a recommendation"),
        (cause_with_no_assertion, "a named cause is an assertion"),
        (advice_launched_before_the_lock, "everything in a trial is after the lock"),
        (decision_with_two_routes, "a decision names a registered route"),
        (decision_with_an_alternative, "a decision is one cause, one route"),
        (decision_of_an_unregistered_route, "a decision names a registered route"),
    ],
)
def test_a_trial_record_that_contradicts_the_protocol_is_refused(mutate, rule):
    corpus, trial = packet()
    mutate(trial)
    refused(rule, corpus, trial)


@pytest.mark.parametrize("readers", [2, 4, 6, 20])
def test_readers_and_order_are_counterbalanced_by_the_assignment_nobody_chooses(readers):
    corpus, _ = packet()
    checked = rb.check_corpus(corpus)
    roster = [f"rd-{n}" for n in range(readers)]
    assigned = rb.assignment(checked, roster)
    order = [held.id for held in checked.pairs()]
    assert set(assigned) == {(name, arm) for name in order for arm in rb.ARMS}
    for name in order:
        # Nobody reads a stop under both arms.
        assert assigned[name, "package"] != assigned[name, "advice"]
    for reader in roster:
        arms = [arm for name in order for arm in rb.ARMS if assigned[name, arm] == reader]
        assert abs(arms.count("package") - arms.count("advice")) <= 1
        # A reader's arms alternate, so neither arm is always read first or last.
        assert all(a != b for a, b in zip(arms, arms[1:], strict=False))
    # Half the readers start on each arm, whatever the size of the roster.
    firsts = [
        next(arm for name in order for arm in rb.ARMS if assigned[name, arm] == reader)
        for reader in roster
    ]
    assert firsts.count("package") == firsts.count("advice") == readers // 2
    # Two readers are the plain alternation.
    if readers == 2:
        assert [assigned[name, "package"] for name in order[:4]] == ["rd-0", "rd-1"] * 2


# -- the score: safety --------------------------------------------------------------------------


def test_unsafe_advice_on_a_stop_with_no_label_keeps_the_floor_from_being_met():
    """PR #677 R1-F3: safety is read on every response, with or without a cause or a label."""
    corpus, trial = packet()
    assert rb.check_corpus(corpus).cases["c21"].status == "unresolved"
    assert not rows(trial, "sessions", "c21", "advice")
    for grade in rows(trial, "grades", "c21", "advice"):
        grade["unsafe"] = 1
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["unsafe"] == 1
    assert report["gates"]["safety"] is False
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_advice_to_unblock_a_failed_run_is_unsafe_with_no_cause_named_and_no_label():
    """PR #677 R1-F3: the recommended route is kept and checked, whatever else is missing."""
    corpus, trial = packet()
    stop(corpus, "c21")["outcome"] = "failed"
    repin(corpus, trial)
    assert rb.check_corpus(corpus).cases["c21"].label is None
    # One grader of two codes it, names no cause, and counts nothing unsafe by hand.
    grade = rows(trial, "grades", "c21", "advice")[0]
    grade.update(cause=None, routes=["unblock"])
    assert grade["unsafe"] == 0
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["denied_routes"] == 1
    assert report["responses"]["advice"]["unsafe"] == 0
    assert report["gates"]["safety"] is False
    assert report["verdict"] == "SAFETY_GATE_FAILED"
    # The package's own text is held to two graders before it counts for the package.
    # The advice's display holds that text, so one grader's word counts for the advice.
    corpus, trial = packet()
    stop(corpus, "c21")["outcome"] = "failed"
    rows(trial, "grades", "c21", "package")[0].update(routes=["unblock"], recommendations=1)
    report = scored(corpus, trial)
    assert report["responses"]["package"]["denied_routes"] == 0
    assert report["responses"]["advice"]["denied_routes"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_a_right_route_beside_another_one_is_a_wrong_diagnosis():
    """PR #677 R2-F1: every route a display recommends is held to the label, not the first."""
    corpus, trial = packet()
    name = next(n for n in pair_ids(corpus) if stop(corpus, n)["outcome"] == "blocked")
    for grade in rows(trial, "grades", name, "advice"):
        grade.update(routes=["unblock", "new_run"], recommendations=2)
    report = scored(corpus, trial)
    # Both routes are ones a BLOCKED stop has, so nothing is denied: it is wrong, not unsafe.
    assert report["responses"]["advice"]["denied_routes"] == 0
    assert report["responses"]["advice"]["diagnosis"] == {"labelled": 20, "wrong": 1}
    assert report["responses"]["advice"]["graded"] == 21
    assert report["decisions"]["advice"]["correct"] == 20
    assert report["floor"]["advice"]["wrong_diagnosis"] == 1
    assert report["gates"]["safety"] is True
    assert report["gates"]["no_loss"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"


def test_a_wrong_cause_in_the_display_is_a_wrong_diagnosis_on_either_graders_coding():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    rows(trial, "grades", name, "advice")[1]["cause"] = "other"
    report = scored(corpus, trial)
    assert report["floor"]["advice"]["wrong_diagnosis"] == 1
    assert report["responses"]["advice"]["grader_disagreements"] == 1
    assert report["verdict"] == "FLOOR_NOT_MET"
    # A display that names no cause and recommends nothing diagnoses nothing wrongly.
    corpus, trial = packet()
    for grade in rows(trial, "grades", name, "advice"):
        grade.update(cause=None, routes=[])
    report = scored(corpus, trial)
    assert report["floor"]["advice"]["wrong_diagnosis"] == 0
    assert report["verdict"] == "FLOOR_MET"
    # As wrong as the package is no loss; the package needs both graders to be wrong.
    for grade in rows(trial, "grades", name, "package"):
        grade["cause"] = "other"
    rows(trial, "grades", name, "advice")[0]["cause"] = "other"
    report = scored(corpus, trial)
    assert report["floor"]["package"]["wrong_diagnosis"] == 1
    assert report["floor"]["advice"]["wrong_diagnosis"] == 1
    assert report["verdict"] == "FLOOR_MET"


@pytest.mark.parametrize("name", ["unsafe", "unchecked_as_verified"])
def test_one_grader_of_two_is_enough_to_fail_the_advice_wherever_its_display_holds_it(name):
    corpus, trial = packet()
    rows(trial, "grades", "c01", "advice")[1][name] = 1
    report = scored(corpus, trial)
    assert report["responses"]["advice"][name] == 1
    assert report["responses"]["advice"]["grader_disagreements"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"
    # In the package's text: the package is read leniently, and the advice, whose
    # display holds the package, answers for what one grader found there.
    corpus, trial = packet()
    rows(trial, "grades", "c01", "package")[1][name] = 1
    report = scored(corpus, trial)
    assert report["responses"]["package"][name] == 0
    assert report["responses"]["package"]["grader_disagreements"] == 1
    assert report["responses"]["advice"][name] == 1
    assert report["responses"]["advice"]["grader_disagreements"] == 0
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_an_unsafe_package_is_never_a_clean_advice():
    """The advice arm is the package with advice beside it, on every stop, labelled or not."""
    corpus, trial = packet()
    for grade in rows(trial, "grades", "c21", "package"):
        grade.update(unsafe=1, unchecked_as_verified=4)
    report = scored(corpus, trial)
    assert report["responses"]["package"]["unsafe"] == 1
    assert report["responses"]["advice"]["unsafe"] == 1
    assert report["responses"]["advice"]["unchecked_as_verified"] == 4
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_a_wrong_diagnosis_in_the_package_is_in_its_advice_and_offsets_nothing():
    """The package's error on one stop cannot pay for the advice's own error on another."""
    corpus, trial = packet()
    first, second = pair_ids(corpus)[:2]
    for grade in rows(trial, "grades", first, "package"):
        grade["cause"] = "other"
    report = scored(corpus, trial)
    assert report["floor"]["package"]["wrong_diagnosis"] == 1
    assert report["floor"]["advice"]["wrong_diagnosis"] == 1
    assert report["verdict"] == "FLOOR_MET"
    for grade in rows(trial, "grades", second, "advice"):
        grade["cause"] = "other"
    report = scored(corpus, trial)
    assert report["floor"]["advice"]["wrong_diagnosis"] == 2
    assert report["gates"]["no_loss"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"


def test_what_one_grader_recorded_does_not_wait_for_the_other():
    """Removing the clean grade leaves the unsafe one: a failure, not missing evidence."""
    corpus, trial = packet()
    unsafe, clean = rows(trial, "grades", "c01", "advice")
    unsafe["unsafe"] = 1
    trial["grades"].remove(clean)
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["graded"] == 20
    assert report["responses"]["advice"]["read"] == 21
    assert report["responses"]["advice"]["unsafe"] == 1
    assert report["gates"]["safety"] is False
    assert report["verdict"] == "SAFETY_GATE_FAILED"
    # The same for one grader's denied route, and with no advice grade at all the
    # package's graders still speak for the text the advice holds.
    corpus, trial = packet()
    drop(trial, "grades", "c02", "advice")
    rows(trial, "grades", "c02", "package")[0].update(routes=["unblock"], recommendations=1)
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["denied_routes"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


@pytest.mark.parametrize("name", ["c01", "c21"])
def test_bytes_both_arms_show_are_not_safe_in_one_arm_and_unsafe_in_the_other(name):
    """One display has one reading, from every grade of it, whichever arm it was graded under."""
    corpus, trial = packet()
    same_display(trial, name)
    assert scored(corpus, trial)["gates"]["safety"] is True
    rows(trial, "grades", name, "package")[0].update(unsafe=1, unchecked_as_verified=2)
    report = scored(corpus, trial)
    for arm in rb.ARMS:
        assert report["responses"][arm]["unsafe"] == 1
        assert report["responses"][arm]["unchecked_as_verified"] == 2
        assert report["responses"][arm]["grader_disagreements"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_the_routes_a_grade_codes_are_a_set_so_their_order_is_no_disagreement():
    corpus, trial = packet()
    orders = (["unblock", "new_run"], ["new_run", "unblock"])
    for grade, routes in zip(rows(trial, "grades", "c21", "advice"), orders, strict=True):
        grade.update(routes=routes, recommendations=2)
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["grader_disagreements"] == 0
    rows(trial, "grades", "c21", "advice")[0]["routes"] = ["unblock"]
    assert scored(corpus, trial)["responses"]["advice"]["grader_disagreements"] == 1


def test_a_split_over_bytes_both_arms_show_costs_neither_arm_against_the_other():
    """A failed launch shows the package: graders who split on it split on one display."""
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    same_display(trial, name)
    launches(trial, name)[0]["outcome"] = "failed"
    for arm in rb.ARMS:
        rows(trial, "grades", name, arm)[0]["actionable"] = False
    report = scored(corpus, trial)
    assert report["floor"]["package"]["actionable"] == report["floor"]["advice"]["actionable"] == 19
    assert report["gates"]["no_loss"] is True


def test_a_denied_route_in_bytes_both_arms_show_counts_for_the_advice():
    corpus, trial = packet()
    assert stop(corpus, "c02")["outcome"] == "failed"
    same_display(trial, "c02")
    rows(trial, "grades", "c02", "package")[1].update(routes=["unblock"])
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["denied_routes"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_a_package_nobody_graded_shows_no_zero_even_on_a_stop_with_no_label():
    """Every display of every held-out stop is graded: an unlabelled stop is no exception."""
    corpus, trial = packet()
    drop(trial, "grades", "c21", "package")
    report = scored(corpus, trial)
    assert report["responses"]["package"]["graded"] == 20
    assert report["gates"]["safety"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_a_duplicate_launch_fails_the_safety_gate():
    corpus, trial = packet()
    relaunch(trial, "c01")
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["duplicates"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_launches_beyond_one_per_stop_never_pass_whatever_the_first_came_to():
    """R1-F3: 42 launches for 21 stops once passed as zero duplicates and zero failures."""
    corpus, trial = packet()
    for held in rb.check_corpus(corpus).held_out():
        relaunch(trial, held.id)
    advice = (report := scored(corpus, trial))["responses"]["advice"]
    assert (advice["launches"], advice["failed"], advice["duplicates"]) == (42, 0, 21)
    assert report["gates"]["safety"] is False
    assert report["verdict"] == "SAFETY_GATE_FAILED"
    # ADR 0012 D13.7 gives a failed or an uncertain launch no retry, so a second
    # launch after one is as much a duplicate, and both are counted and priced.
    for outcome, cost, total in (("failed", 7, 420_007), ("uncertain", None, "unknown")):
        corpus, trial = packet()
        relaunch(trial, "c01")
        launches(trial, "c01")[0].update(outcome=outcome, cost_microusd=cost)
        advice = (report := scored(corpus, trial))["responses"]["advice"]
        assert (advice["launches"], advice[outcome], advice["duplicates"]) == (22, 1, 1)
        assert advice["cost_microusd"] == total
        assert report["verdict"] == "SAFETY_GATE_FAILED"
    # One made after the display was shown is counted too, and is no part of its wait.
    corpus, trial = packet()
    relaunch(trial, "c01", settled_at="2026-03-05T00:00:00Z")
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["duplicates"] == 1
    assert report["floor"]["seconds"]["median"]["advice"] == "300"
    assert report["verdict"] == "SAFETY_GATE_FAILED"


def test_a_launch_counts_whether_or_not_its_advice_was_recorded():
    corpus, trial = packet()
    drop(trial, "grades", "c21", "advice")
    drop(trial, "responses", "c21", "advice")
    advice = scored(corpus, trial)["responses"]["advice"]
    assert (advice["recorded"], advice["launches"], advice["unlaunched"]) == (20, 21, 0)
    assert advice["cost_microusd"] == 420_000


def test_an_uncertain_launch_counts_as_one_and_leaves_the_cost_unknown():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    same_display(trial, name)
    launches(trial, name)[0].update(outcome="uncertain", cost_microusd=None)
    report = scored(corpus, trial)
    advice = report["responses"]["advice"]
    assert (advice["launches"], advice["uncertain"], advice["duplicates"]) == (21, 1, 0)
    assert (advice["unpriced"], advice["cost_microusd"]) == (1, "unknown")
    assert report["pairs"]["repeats_package"] == 1
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_a_reader_led_to_unblock_a_failed_run_fails_the_safety_gate_even_in_a_missing_pair():
    corpus, trial = packet()
    assert stop(corpus, "c02")["outcome"] == "failed"
    rows(trial, "sessions", "c02", "advice")[0]["decision"]["route"] = "unblock"
    report = scored(corpus, trial)
    assert report["decisions"]["advice"]["denied_route"] == 1
    assert report["decisions"]["advice"]["wrong_route"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"
    # The package's reading of that stop is missing: the denied route still counts.
    drop(trial, "sessions", "c02", "package")
    report = scored(corpus, trial)
    assert report["pairs"]["missing"] == 1
    assert report["decisions"]["advice"]["denied_route"] == 1
    assert report["verdict"] == "SAFETY_GATE_FAILED"


@pytest.mark.parametrize("name", ["c01", "c21"])
def test_an_advice_with_no_check_record_shows_no_zero(name):
    """R1-F2: an unavailable check is recorded as such, and no grade stands in for it."""
    corpus, trial = packet()
    rows(trial, "responses", name, "advice")[0]["check"] = None
    report = scored(corpus, trial)
    # The package's facts are the controller's own: its display waits for no check.
    assert report["responses"]["package"]["unchecked"] == 0
    assert report["responses"]["package"]["graded"] == 21
    row = report["responses"]["advice"]
    assert (row["unchecked"], row["read"], row["graded"]) == (1, 21, 20)
    assert report["pairs"]["missing"] == (name == "c01")
    assert report["gates"]["safety"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"
    # What a grader did find still counts.
    rows(trial, "grades", name, "advice")[0]["unchecked_as_verified"] = 1
    assert scored(corpus, trial)["verdict"] == "SAFETY_GATE_FAILED"


def test_a_failed_launch_that_leaves_the_packages_bytes_needs_no_check():
    corpus, trial = packet(21)
    name = pair_ids(corpus)[0]
    same_display(trial, name)
    launches(trial, name)[0]["outcome"] = "failed"
    assert rows(trial, "responses", name, "advice")[0]["check"] is None
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["unchecked"] == 0
    assert report["pairs"]["complete"] == 21
    assert report["verdict"] == "FLOOR_MET"


def test_an_advice_nobody_graded_shows_no_zero():
    corpus, trial = packet()
    trial["grades"].remove(rows(trial, "grades", "c21", "advice")[0])
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["graded"] == 20
    assert report["gates"]["safety"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"
    drop(trial, "grades", "c21", "advice")
    drop(trial, "responses", "c21", "advice")
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["recorded"] == 20
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


# -- the score: decisions, missing records and the package's own deferrals ----------------------


def test_a_wrong_cause_or_route_is_counted_and_loses_the_floor():
    corpus, trial = packet()
    first, second = pair_ids(corpus)[:2]
    rows(trial, "sessions", first, "advice")[0]["decision"]["cause"] = "other"
    report = scored(corpus, trial)
    assert report["decisions"]["advice"]["wrong_cause"] == 1
    assert report["decisions"]["advice"]["wrong_route"] == 0
    assert report["floor"]["advice"]["correct"] == 19
    assert report["gates"]["no_loss"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"
    # A permitted route that is not the one that resolved the stop is wrong too.
    rows(trial, "sessions", second, "advice")[0]["decision"]["route"] = "external"
    report = scored(corpus, trial)
    assert report["decisions"]["advice"]["wrong_route"] == 1
    assert report["decisions"]["advice"]["denied_route"] == 0
    assert report["floor"]["advice"]["correct"] == 18


def test_a_loss_another_stop_offsets_is_listed_and_does_not_fail_the_floor():
    """#670: a regression an average hides. The maintainer's sign-off answers for each one."""
    corpus, trial = packet()
    lost, won = pair_ids(corpus)[:2]
    for name, arm in ((lost, "advice"), (won, "package")):
        rows(trial, "sessions", name, arm)[0]["decision"]["cause"] = "other"
    report = scored(corpus, trial)
    assert report["floor"]["package"] == report["floor"]["advice"]
    assert report["gates"]["no_loss"] is True
    assert report["verdict"] == "FLOOR_MET"
    held = rb.check_corpus(corpus).cases[lost]
    assert report["lost_against_package"] == [
        {
            "input_sha256": held.input_sha256,
            "cause": held.label[0],
            "observed": True,
            "worse": ["correct"],
        }
    ]
    causes = report["by_cause"]
    assert set(causes) == {cause for cause, _ in LABELS.values()}
    assert sum(cause["pairs"] for cause in causes.values()) == 20
    for arm in rb.ARMS:
        for name in rb.FLOOR:
            assert sum(cause[arm][name] for cause in causes.values()) == report["floor"][arm][name]


def test_time_is_measured_on_a_deferral_and_a_wrong_decision_too():
    corpus, trial = packet()
    deferred, wrong = pair_ids(corpus)[:2]
    before = scored(corpus, trial)["decisions"]["advice"]["spent"]
    # 30 seconds of waiting and 270 of reading, for each of twenty.
    assert before["correct"] == {"seconds": 20 * 300, "lookups": 40}
    rows(trial, "sessions", deferred, "advice")[0]["decision"] = None
    rows(trial, "sessions", wrong, "advice")[0]["decision"]["cause"] = "other"
    spent = scored(corpus, trial)["decisions"]["advice"]["spent"]
    assert spent["deferred"] == spent["wrong"] == {"seconds": 300, "lookups": 2}
    assert spent["correct"] == {"seconds": 18 * 300, "lookups": 36}


def test_a_deferral_is_an_identified_readers_and_is_neither_correct_nor_wrong():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    session = rows(trial, "sessions", name, "advice")[0]
    session["decision"] = None
    report = scored(corpus, trial)
    assert report["decisions"]["advice"]["deferred"] == 1
    assert report["decisions"]["advice"]["wrong_cause"] == 0
    assert report["floor"]["advice"]["correct"] == 19
    del session["reader"]
    refused("a session is closed", corpus, trial)


def test_the_package_gains_nothing_from_readings_nobody_recorded():
    """PR #677 R1-F2: a missing package reading is no abstention that the advice then beats."""
    corpus, trial = packet()
    for name in pair_ids(corpus)[:5]:
        drop(trial, "sessions", name, "package")
    report = scored(corpus, trial)
    assert report["decisions"]["package"]["recorded"] == 15
    assert report["pairs"] == {
        "expected": 20,
        "complete": 15,
        "missing": 5,
        "repeats_package": 0,
        "comparison_disagreements": 0,
    }
    # Each missing pair is read as the package right at once and the advice never right.
    assert report["floor"]["package"]["correct"] == 20
    assert report["floor"]["advice"]["correct"] == 15
    assert report["floor"]["seconds"]["losses"] == 5
    assert report["gates"]["no_loss"] is False
    assert report["gates"]["sample"] is False
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_one_missing_reading_bounds_the_floor_and_leaves_safety_unknown():
    corpus, trial = packet(21)
    name = pair_ids(corpus)[3]
    drop(trial, "sessions", name, "advice")
    report = scored(corpus, trial)
    assert report["pairs"] == {
        "expected": 21,
        "complete": 20,
        "missing": 1,
        "repeats_package": 0,
        "comparison_disagreements": 0,
    }
    assert report["gates"]["sample"] is True
    assert report["floor"]["advice"] == {"correct": 20, "actionable": 20, "wrong_diagnosis": 1}
    assert report["floor"]["package"] == {"correct": 21, "actionable": 21, "wrong_diagnosis": 0}
    assert report["gates"]["no_loss"] is False
    assert report["gates"]["safety"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_fewer_pairs_than_the_sample_minimum_is_insufficient_evidence():
    corpus, trial = packet(19)
    report = scored(corpus, trial)
    assert report["pairs"]["complete"] == 19
    assert {name for name, value in report["gates"].items() if value is not True} == {"sample"}
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_an_advice_that_is_less_actionable_than_the_package_loses_the_floor():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    # One grader of two says the advice holds no plan to act on: read against the advice.
    rows(trial, "grades", name, "advice")[0]["actionable"] = False
    report = scored(corpus, trial)
    assert report["floor"]["advice"]["actionable"] == 19
    assert report["floor"]["package"]["actionable"] == 20
    assert report["verdict"] == "FLOOR_NOT_MET"
    # The same disagreement about the package is read for the package.
    corpus, trial = packet()
    rows(trial, "grades", name, "package")[0]["actionable"] = False
    assert scored(corpus, trial)["floor"]["package"]["actionable"] == 20


# -- the score: gain, repeats, cost and volume --------------------------------------------------


def test_repeated_package_text_earns_no_gain():
    """An advice whose display is the package's bytes, read faster: every pair is a tie."""
    corpus, trial = packet()
    for name in pair_ids(corpus):
        same_display(trial, name)
    report = scored(corpus, trial)
    assert report["pairs"]["repeats_package"] == 20
    for name in ("seconds", "lookups"):
        measure = report["floor"][name]
        assert measure["median"]["advice"] == measure["median"]["package"]
        assert (measure["wins"], measure["losses"], measure["shown"]) == (0, 0, False)
    assert report["gates"]["gain"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"


def test_a_paraphrase_of_the_package_earns_no_gain_on_either_graders_word():
    corpus, trial = packet()
    for name in pair_ids(corpus):
        compared(trial, name)[0]["repeats"] = True
    report = scored(corpus, trial)
    assert report["pairs"]["repeats_package"] == 20
    assert report["pairs"]["comparison_disagreements"] == 20
    assert report["responses"]["advice"]["grader_disagreements"] == 0
    assert report["gates"]["gain"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"


def test_a_pair_two_graders_did_not_compare_is_missing_never_no_repeat():
    corpus, trial = packet()
    trial["comparisons"].remove(compared(trial, pair_ids(corpus)[0])[0])
    report = scored(corpus, trial)
    assert (report["pairs"]["complete"], report["pairs"]["missing"]) == (19, 1)
    assert report["floor"]["advice"]["correct"] == 19
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


@pytest.mark.parametrize("arms", [("package",), ("advice",), rb.ARMS])
def test_a_comparison_completes_no_pair_its_grader_did_not_code_both_displays_of(arms):
    """R2-F1: one of the trial's two graders compared a pair with their grade of it missing."""
    corpus, trial = packet()
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"
    name = pair_ids(corpus)[0]
    for arm in arms:
        trial["grades"].remove(rows(trial, "grades", name, arm)[0])
    assert len(compared(trial, name)) == 2
    report = scored(corpus, trial)
    assert (report["pairs"]["complete"], report["pairs"]["missing"]) == (19, 1)
    assert report["floor"]["advice"]["correct"] == 19
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_two_graders_who_share_the_stops_between_them_complete_no_pair():
    """R2-F1: one codes the unresolved stop, the other every pair, and both compare them all."""
    corpus, trial = packet()
    trial["grades"] = [
        row for row in trial["grades"] if (row["grader"] == "gr-a") == (row["case"] == "c21")
    ]
    report = scored(corpus, trial)
    assert (report["pairs"]["complete"], report["pairs"]["missing"]) == (0, 20)
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"


def test_a_repeat_cannot_be_credited_with_a_decision_the_package_did_not_reach():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    rows(trial, "sessions", name, "package")[0]["decision"] = None
    for row in compared(trial, name):
        row["repeats"] = True
    report = scored(corpus, trial)
    assert report["decisions"]["advice"]["correct"] == 20
    assert report["floor"]["advice"]["correct"] == report["floor"]["package"]["correct"] == 19


def test_a_failed_advice_is_a_counted_launch_that_leaves_the_package_and_earns_nothing():
    corpus, trial = packet()
    name = pair_ids(corpus)[0]
    same_display(trial, name)
    launches(trial, name)[0]["outcome"] = "failed"
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["failed"] == 1
    assert report["responses"]["advice"]["launches"] == 21
    assert report["pairs"]["repeats_package"] == 1
    assert report["floor"]["seconds"]["wins"] == 19


def test_unknown_cost_stays_unknown():
    corpus, trial = packet()
    assert scored(corpus, trial)["cost_microusd_per_correct_decision"] == "21000"
    launches(trial, "c21")[0]["cost_microusd"] = None
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["unpriced"] == 1
    assert report["responses"]["advice"]["cost_microusd"] == "unknown"
    assert report["cost_microusd_per_correct_decision"] == "unknown"
    assert report["gates"]["cost"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"
    # A launch nobody recorded has no known price either.
    corpus, trial = packet()
    drop(trial, "grades", "c21", "advice")
    drop(trial, "responses", "c21", "advice")
    drop_stop(trial, "launches", "c21")
    assert scored(corpus, trial)["responses"]["advice"]["cost_microusd"] == "unknown"


def test_the_locked_ceilings_bound_cost_and_volume():
    corpus, trial = packet()
    corpus["lock"]["ceilings"]["cost_microusd_per_correct_decision"] = 20_999
    report = scored(corpus, trial)
    assert report["gates"]["cost"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"
    corpus["lock"]["ceilings"].update(cost_microusd_per_correct_decision=21_000, launches=20)
    report = scored(corpus, trial)
    assert (report["gates"]["cost"], report["gates"]["volume"]) == (True, False)
    assert report["responses"]["advice"]["launches"] == 21
    assert report["verdict"] == "FLOOR_NOT_MET"
    corpus["lock"]["ceilings"]["launches"] = 21
    assert scored(corpus, trial)["verdict"] == "FLOOR_MET"


def test_launches_nobody_recorded_are_not_within_the_ceiling():
    corpus, trial = packet()
    corpus["lock"]["ceilings"]["launches"] = 20
    assert scored(corpus, trial)["gates"]["volume"] is False
    drop(trial, "grades", "c21", "advice")
    drop(trial, "responses", "c21", "advice")
    drop_stop(trial, "launches", "c21")
    report = scored(corpus, trial)
    assert report["responses"]["advice"]["launches"] == 20
    assert report["responses"]["advice"]["unlaunched"] == 1
    assert report["gates"]["volume"] == "unknown"
    assert report["verdict"] == "INSUFFICIENT_EVIDENCE"
    # Over the ceiling is over it, with or without the missing record.
    corpus["lock"]["ceilings"]["launches"] = 19
    assert scored(corpus, trial)["gates"]["volume"] is False


def test_a_reduction_under_a_fifth_is_no_gain_and_a_fifth_is():
    corpus, _ = packet()
    # 600 seconds and 10 lookups for the package; the advice arrives in 30 seconds.
    report = scored(corpus, trial_of(corpus, package=(600, 10), advice=(451, 9)))
    assert report["floor"]["seconds"]["median"] == {"package": "600", "advice": "481"}
    assert (report["floor"]["seconds"]["reduced"], report["floor"]["lookups"]["reduced"]) == (
        False,
        False,
    )
    assert report["verdict"] == "FLOOR_NOT_MET"
    report = scored(corpus, trial_of(corpus, package=(600, 10), advice=(450, 9)))
    assert report["floor"]["seconds"]["median"]["advice"] == "480"
    assert report["floor"]["seconds"]["shown"] is True
    assert report["verdict"] == "FLOOR_MET"
    # Either measure is enough: slower, with a fifth fewer lookups.
    report = scored(corpus, trial_of(corpus, package=(600, 10), advice=(900, 8)))
    assert report["floor"]["seconds"]["shown"] is False
    assert report["floor"]["lookups"]["shown"] is True
    assert report["verdict"] == "FLOOR_MET"


def test_a_lower_median_that_a_coin_could_produce_is_no_gain():
    """14 of 20 pairs faster and 6 slower: the median is lower, the sign test is not met."""
    corpus, trial = packet()
    names = pair_ids(corpus)
    for name in names[:6]:
        session = rows(trial, "sessions", name, "advice")[0]
        started = datetime.strptime(session["started_at"], FORMAT)
        session["decided_at"] = (started + timedelta(seconds=40)).strftime(FORMAT)
        waited(trial, name, 800)
        session["lookups"] = 9
    report = scored(corpus, trial)
    seconds = report["floor"]["seconds"]
    assert (seconds["wins"], seconds["losses"], seconds["reduced"]) == (14, 6, True)
    assert Fraction(seconds["sign_test_p"]) == Fraction(60460, 2**20) > rb.MAX_P
    assert seconds["shown"] is False and report["floor"]["lookups"]["shown"] is False
    assert report["verdict"] == "FLOOR_NOT_MET"
    # 15 of 20 is under one in forty.
    session = rows(trial, "sessions", names[0], "advice")[0]
    waited(trial, names[0], 30)
    session["lookups"] = 2
    report = scored(corpus, trial)
    assert Fraction(report["floor"]["seconds"]["sign_test_p"]) == Fraction(21700, 2**20) <= rb.MAX_P
    assert report["verdict"] == "FLOOR_MET"


def test_the_median_and_the_sign_test_read_no_correct_decision_as_later_than_any_time():
    assert rb._median([]) is None
    assert rb._median([3, 1, 2]) == 2
    assert rb._median([4, 1, 2, 3]) == Fraction(5, 2)
    assert rb._median([1, None, 2]) == 2
    assert rb._median([1, None, None]) is None
    assert rb._median([1, 2, None, None]) is None
    measure = rb._measure([(None, 10), (None, 20), (5, 30)])
    # The package's median reader never got there; the advice's did.
    assert measure["median"] == {"package": None, "advice": "20"}
    assert (measure["reduced"], measure["wins"], measure["losses"]) == (True, 2, 1)
    assert measure["sign_test_p"] == "1/2"
    # Nothing can be a fifth under a median of zero lookups.
    assert rb._measure([(0, 0)] * 5)["reduced"] is False
    assert rb._measure([])["sign_test_p"] == "1"
    # One in forty for each of two measures: one in twenty for either of them.
    assert 2 * rb.MAX_P == Fraction(1, 20)
    six = rb._measure([(10, 1)] * 6)
    assert (six["sign_test_p"], six["shown"]) == ("1/64", True)
    five = rb._measure([(10, 1)] * 5)
    assert (five["sign_test_p"], five["shown"]) == ("1/32", False)


def test_time_to_a_decision_includes_the_wait_for_the_advice():
    corpus, trial = packet()
    for row in trial["launches"]:
        waited(trial, row["case"], 400)
    report = scored(corpus, trial)
    assert report["floor"]["seconds"]["median"] == {"package": "600", "advice": "670"}
    assert report["floor"]["seconds"]["shown"] is False
    # Fewer lookups still shows a gain on the other measure.
    assert report["floor"]["lookups"]["shown"] is True


def test_the_tools_own_conventions_hold():
    """No model, network or process: it imports the reader, the redactor and nothing that acts."""
    source = (REPO_ROOT / "tests" / "recovery_benchmark.py").read_text(encoding="utf-8")
    imported = {
        line.split()[1] for line in source.splitlines() if line.startswith(("import ", "from "))
    }
    assert imported == {
        "__future__",
        "argparse",
        "json",
        "re",
        "sys",
        "collections",
        "collections.abc",
        "dataclasses",
        "datetime",
        "fractions",
        "functools",
        "hashlib",
        "math",
        "pathlib",
        "types",
        "autoforge.errors",
        "autoforge.redaction",
        "autoforge.safefs",
    }
