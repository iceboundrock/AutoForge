"""The controller/state protocol compatibility preflight (#265, #637).

What the loader decides from a state file's ``protocol_version`` alone
(:func:`autoforge.state.protocol_support`): protocol 23 is a baseline, so
the current label is read and every other is refused by its class, an older
AutoForge's, a newer one's or no protocol's, the file unchanged. What its
refusal says about the running controller (:mod:`autoforge.provenance`) and
about what the operator does next, and that the controller it names is the
code actually imported, not the checkout the test runs from.
The commands' use of it is in ``tests/test_cli.py``, the scheduler's in
``tests/test_epic_commands.py`` and ``tests/test_worker.py``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import autoforge
from autoforge import __protocol_version__
from autoforge.errors import StateError, StateProtocolError
from autoforge.provenance import (
    MAX_PATH_CHARS,
    MAX_REFUSAL_CHARS,
    OLDER_RUNBOOK,
    ControllerIdentity,
    command_words,
    mismatch_lines,
    older_run_advice,
    protocol_ranges,
    refusal_headline,
    refusal_report,
    shown,
    shown_path,
)
from autoforge.state import (
    OLDER_PROTOCOLS,
    SUPPORTED_PROTOCOLS,
    AutoForgeState,
    ProtocolSupport,
    load_state,
    protocol_support,
    save_state,
)
from autoforge.transitions import Phase

from .conftest import GOOGLE_API_KEY, GOOGLE_KEY_BODY, git_repo

SRC = Path(autoforge.__file__).resolve().parent


def _state(**kw) -> AutoForgeState:
    base = dict(
        run_id="af-20261021T164241Z-60c7a5",
        repository="owner/repo",
        epic_url="https://github.com/owner/repo/issues/1",
        current_issue_url="https://github.com/owner/repo/issues/2",
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
        phase=Phase.REVIEW,
    )
    base.update(kw)
    return AutoForgeState(**base)


def _saved(tmp_path: Path, **changes: object) -> Path:
    """A state this controller saved, then ``changes`` written over its JSON."""
    path = tmp_path / "state.json"
    save_state(_state(), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.update(changes)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


# -- the classification ------------------------------------------------------------------


# Every label an earlier AutoForge wrote: 1 to 23 without 6, which #23 skipped.
OLDER_LABELS = [str(n) for n in range(1, 24) if n != 6]


def test_the_loader_reads_protocol_24_alone_and_knows_every_older_label():
    """Protocol 23 is a baseline (#637): the one label the loader has a rule
    for is its own, and the labels it refuses as an older AutoForge's are
    exactly those earlier versions wrote. A later protocol moves the first
    pin with its own bump; the older set is fixed by the baseline."""
    assert __protocol_version__ == "24"
    assert SUPPORTED_PROTOCOLS == frozenset({"24"})
    assert protocol_ranges(SUPPORTED_PROTOCOLS) == "24"
    assert sorted(OLDER_PROTOCOLS, key=int) == OLDER_LABELS
    assert "6" not in OLDER_PROTOCOLS and not (OLDER_PROTOCOLS & SUPPORTED_PROTOCOLS)


@pytest.mark.parametrize(
    ("label", "support"),
    [
        ("24", ProtocolSupport.CURRENT),
        *((label, ProtocolSupport.OLDER) for label in OLDER_LABELS),
        ("25", ProtocolSupport.NEWER),
        ("99", ProtocolSupport.NEWER),
        ("999999999", ProtocolSupport.NEWER),
        ("6", ProtocolSupport.UNKNOWN),
        ("0", ProtocolSupport.UNKNOWN),
        ("013", ProtocolSupport.UNKNOWN),
        ("022", ProtocolSupport.UNKNOWN),
        ("15.0", ProtocolSupport.UNKNOWN),
        ("999.0", ProtocolSupport.UNKNOWN),
        (" 15", ProtocolSupport.UNKNOWN),
        ("15\n", ProtocolSupport.UNKNOWN),
        ("-15", ProtocolSupport.UNKNOWN),
        ("1234567890", ProtocolSupport.UNKNOWN),
        ("", ProtocolSupport.UNKNOWN),
        (14, ProtocolSupport.UNKNOWN),
        (22, ProtocolSupport.UNKNOWN),
        (23, ProtocolSupport.UNKNOWN),
        (None, ProtocolSupport.UNKNOWN),
        (True, ProtocolSupport.UNKNOWN),
        (["15"], ProtocolSupport.UNKNOWN),
        ({"v": "15"}, ProtocolSupport.UNKNOWN),
    ],
    ids=repr,
)
def test_protocol_support_classifies_a_label_by_itself(label, support):
    assert protocol_support(label) is support
    assert support.supported is (support is ProtocolSupport.CURRENT)
    assert [s.value for s in ProtocolSupport] == [
        "supported-current",
        "unsupported-older",
        "unsupported-newer",
        "unsupported-unknown",
    ]


# -- the refusal -------------------------------------------------------------------------


def test_a_newer_label_is_refused_before_its_phase_and_fields_are_read(tmp_path):
    """A newer controller may add a phase and fields: its file is reported as a
    newer protocol, never as an unknown phase or unknown fields, and the
    refusal names the file and this controller. The file is left byte for
    byte, and nothing is created beside it."""
    path = _saved(
        tmp_path,
        protocol_version="25",
        phase="A_PHASE_OF_PROTOCOL_25",
        a_field_of_protocol_25={"x": 1},
        controller_version="0.2.0",
    )
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert isinstance(exc, StateError)
    assert str(exc).startswith(
        f"state file {path}: unsupported protocol_version '25' (controller speaks '24'): "
        "a newer AutoForge wrote it, and this controller, autoforge "
    )
    assert "unknown phase" not in str(exc) and "unknown field" not in str(exc)
    assert exc.headline == (
        "unsupported protocol_version '25' (controller speaks '24'): a newer AutoForge wrote it"
    )
    assert (exc.label, exc.support, exc.newer, exc.older) == (
        "'25'",
        "unsupported-newer",
        "25",
        "",
    )
    assert OLDER_RUNBOOK not in str(exc)
    assert (exc.run_id, exc.written_by, exc.path) == (
        "af-20261021T164241Z-60c7a5",
        "0.2.0",
        str(path),
    )
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


@pytest.mark.parametrize("label", ["6", "0", "19.0", 19, None, ["19"]], ids=repr)
def test_an_unknown_label_is_refused_as_no_protocol_and_left_unchanged(tmp_path, label):
    path = _saved(tmp_path, protocol_version=label, phase="NOT_A_PHASE")
    before = path.read_bytes()
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert f"unsupported protocol_version {label!r} (controller speaks '24')" in str(exc)
    assert "no AutoForge protocol has that label" in str(exc)
    assert "an older AutoForge wrote it" not in str(exc) and OLDER_RUNBOOK not in str(exc)
    assert (exc.support, exc.newer, exc.older) == ("unsupported-unknown", "", "")
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


@pytest.mark.parametrize("label", OLDER_LABELS)
def test_an_older_label_is_refused_as_an_older_autoforges_and_left_unchanged(tmp_path, label):
    """#637: a file an earlier AutoForge wrote is refused by its label, before
    its phase and fields are read, as what it is: never migrated, never
    reported as corruption (an unknown phase, unknown or missing fields),
    as a newer file or as a label no protocol has. The refusal says an older
    AutoForge wrote it and what the operator does next, and the file is left
    byte for byte, the same inode and time, with nothing created beside it."""
    path = _saved(
        tmp_path,
        protocol_version=label,
        phase="A_PHASE_ONLY_AN_OLDER_PROTOCOL_HAD",
        issue_memory={"enabled": True},
        feature_spec_path="spec.md",
        controller_version="0.1.0a1.dev0",
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["stop_code"], data["launch_seq"]  # fields its protocol may never have written
    path.write_text(json.dumps(data), encoding="utf-8")
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert isinstance(exc, StateError)
    assert exc.headline == (
        f"unsupported protocol_version {label!r} (controller speaks '24'): "
        "an older AutoForge wrote it"
    )
    assert str(exc).startswith(f"state file {path}: {exc.headline}, and this controller, ")
    assert "reads protocol 24 and migrates nothing; " in str(exc)
    assert older_run_advice() in str(exc)
    assert str(exc).endswith("; it is refused and left unchanged")
    for other in ("unknown phase", "unknown field", "missing required", "a newer AutoForge"):
        assert other not in str(exc), other
    assert "no AutoForge protocol has that label" not in str(exc)
    assert (exc.label, exc.support, exc.older, exc.newer) == (
        repr(label),
        "unsupported-older",
        label,
        "",
    )
    assert (exc.run_id, exc.written_by) == ("af-20261021T164241Z-60c7a5", "0.1.0a1.dev0")
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_an_older_file_is_refused_whatever_else_it_holds(tmp_path):
    """The label decides alone: an older file that happens to hold exactly
    this protocol's fields is still an older AutoForge's, and is not loaded."""
    path = _saved(tmp_path, protocol_version="22")
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    assert refused.value.older == "22"
    with pytest.raises(StateProtocolError):
        AutoForgeState.from_dict(json.loads(path.read_text(encoding="utf-8")))


def _sentences(text: str) -> list[str]:
    """``text`` cut into its sentences and clauses: at a newline, and at a
    ``.`` or ``;`` followed by a space (``docs/usage.md`` stays whole)."""
    return [part for part in re.split(r"\n|(?<=[.;])\s+", text) if part.strip()]


def _archives_only_with_its_condition(text: str) -> None:
    """``text`` names the runbook, and every sentence of it that speaks of
    archiving names the runbook too: never an archive without the
    reconciliation that must come first."""
    assert OLDER_RUNBOOK in text, text
    for sentence in _sentences(text):
        if "archiv" in sentence.lower():
            assert OLDER_RUNBOOK in sentence, sentence


def test_the_advice_for_an_older_run_never_offers_archiving_without_its_condition(
    tmp_path, monkeypatch, capsys
):
    """Every report of an older run uses this one sentence. It names finishing
    and archiving with the version that wrote the run, makes archiving
    conditional on the runbook's reconciliation, and points at the runbook
    for the procedure and for when to stop: 'epic archive' completes no
    pending effect, so it is never named as a way out on its own (the
    runtime form of PR #638's R1-F2 and R5-F2).

    The invariant over every operator-facing text about an older run (#637):
    the loader's refusal, the command diagnostic, the scheduler's admission
    refusal for an older standalone state, the ``epic status`` row of an
    older namespace and the ``epic archive`` refusal each name the runbook,
    and none speaks of archiving in a sentence that does not."""
    from autoforge.ownership import admission_refusal, standalone_hold

    from .test_epic_commands import Epic, _a_namespace_state_labelled, _bind
    from .test_scheduler import EPIC, Bench, R, _admitted_but_never_spawned

    advice = older_run_advice()
    assert OLDER_RUNBOOK == "'Upgrading to protocol 23' in docs/usage.md"
    assert advice == (
        "finish the run with the AutoForge version that wrote it, or archive it with that "
        "version only after the reconciliation 'Upgrading to protocol 23' in docs/usage.md "
        "requires, which also says when to stop instead"
    )
    assert OLDER_RUNBOOK in advice and "reconciliation" in advice
    assert "epic archive" not in advice and "--force" not in advice
    for word in ("delete", "edit", "restore", "backup", "convert", "migrate"):
        assert word not in advice, word

    texts: dict[str, str] = {"advice": advice}
    exc = _refusal(tmp_path, protocol_version="22", issue_memory={})
    texts["loader"] = str(exc)
    texts["loader reason"] = exc.reason
    texts["diagnostic"] = "\n".join(
        mismatch_lines(exc, identity=ControllerIdentity.current(), reads="24", cwd="/w", flags=())
    )
    standalone = tmp_path / "standalone"
    standalone.mkdir()
    (standalone / "state.json").write_bytes((tmp_path / "state.json").read_bytes())
    hold = standalone_hold(standalone)
    assert hold.older_protocol == "22" and hold.blocks_admission
    texts["admission refusal"] = admission_refusal(hold)

    b = Bench(tmp_path / "bench")
    try:
        e = Epic(b, monkeypatch, capsys)
        b.issue(2)
        _bind(b, 2, issue_id=b.graph.issue(2, R).id)
        _a_namespace_state_labelled(b, 2, "22")
        code, _ = e.status()
        assert code == 1
        row = e.rows()[2]
        assert row["classification"] == "uncertain(state-corrupt)" and row["next"] == []
        texts["epic status row"] = row["detail"]
        code, out, _ = e.cli("epic", "status", EPIC)
        (texts["epic status line"],) = [
            line for line in out.splitlines() if line.startswith("  #2 ")
        ]
        b.graph.child(3)
        _admitted_but_never_spawned(b, 3, b.graph.issue(3, R).id)
        _a_namespace_state_labelled(b, 3, "22")
        code, _, err = e.cli("epic", "archive", EPIC, "3")
        assert code == 2 and "nothing was archived" in err
        texts["epic archive refusal"] = err
    finally:
        b.reap()

    for name, text in texts.items():
        assert "--force" not in text, name
        _archives_only_with_its_condition(text)


def test_the_current_label_still_meets_the_loaders_own_checks(tmp_path):
    """Classification only admits the label to the loader's rules: an unknown
    phase is still an unknown phase, and an unknown field an unknown field."""
    path = _saved(tmp_path, phase="NOT_A_PHASE")
    with pytest.raises(StateError, match="state file has unknown phase 'NOT_A_PHASE'") as refused:
        load_state(path)
    assert not isinstance(refused.value, StateProtocolError)
    path = _saved(tmp_path, a_field_of_protocol_25=1)
    with pytest.raises(StateError, match="unknown field") as refused:
        load_state(path)
    assert not isinstance(refused.value, StateProtocolError)


def test_a_file_without_a_label_is_corrupt_not_read_as_the_current_protocol(tmp_path):
    """Every save writes the label, so a file without one is not this
    protocol's: it is refused as corruption, not by a protocol class, and
    left unchanged."""
    path = _saved(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["protocol_version"]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(StateError, match="missing required field 'protocol_version'") as refused:
        load_state(path)
    assert not isinstance(refused.value, StateProtocolError)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_an_unread_label_is_refused_before_the_mode(tmp_path):
    """PR #639 R1-F1: a label this controller does not read is refused by its
    class before the mode is read, so a LOCAL file an older AutoForge wrote
    is that older run's, never an unknown mode that ``run --force`` or
    ``epic archive`` may move aside as a corrupt state. Under this
    controller's own label, or none, a LOCAL file is still an unknown mode
    (ADR 0009 D4). Either way the file is left unchanged."""
    expected = {
        "22": ("unsupported-older", "22"),
        "12": ("unsupported-older", "12"),
        "1": ("unsupported-older", "1"),
        "25": ("unsupported-newer", ""),
        "6": ("unsupported-unknown", ""),
    }
    for label, (support, older) in expected.items():
        path = _saved(tmp_path, protocol_version=label, mode="LOCAL")
        before = path.read_bytes()
        with pytest.raises(StateProtocolError) as refused:
            load_state(path)
        assert (refused.value.support, refused.value.older) == (support, older), label
        assert "unknown mode" not in str(refused.value)
        assert path.read_bytes() == before
    for label in ("24", None):
        path = _saved(tmp_path, protocol_version=label, mode="LOCAL")
        if label is None:
            data = json.loads(path.read_text(encoding="utf-8"))
            del data["protocol_version"]
            path.write_text(json.dumps(data), encoding="utf-8")
        before = path.read_bytes()
        with pytest.raises(StateError) as refused:
            load_state(path)
        assert str(refused.value) == "state file has unknown mode 'LOCAL'"
        assert not isinstance(refused.value, StateProtocolError)
        assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_a_refusal_shows_the_file_only_bounded_and_in_the_shape_a_controller_writes(tmp_path):
    """The label is shown as a bounded repr, so a control character or an
    escape sequence cannot forge a line; a run id or a writer version that a
    controller would not write is not shown at all."""
    path = _saved(
        tmp_path,
        protocol_version="14\n\x1b[31m" + "9" * 10_000,
        run_id="../../etc",
        controller_version="0.2.0\nautoforge: forged",
    )
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert len(exc.label) <= 64 and exc.label.endswith("[... cut]")
    assert "\n" not in str(exc) and "\x1b" not in str(exc)
    assert (exc.run_id, exc.written_by) == ("", "")
    assert len(str(exc)) < len(str(path)) + 2 * MAX_PATH_CHARS + 600


# -- the controller it names --------------------------------------------------------------


def test_the_identity_is_the_imported_package_and_the_running_interpreter():
    identity = ControllerIdentity.current()
    assert identity.module == os.path.abspath(autoforge.__file__)
    assert identity.python == sys.executable
    assert (identity.version, identity.protocol, identity.prompt_version) == (
        autoforge.__version__,
        autoforge.__protocol_version__,
        autoforge.__prompt_version__,
    )
    assert identity.summary() == (
        f"autoforge {autoforge.__version__} (protocol 24) imported from "
        f"{os.path.abspath(autoforge.__file__)}, python {sys.executable}"
    )


def test_a_refusal_names_whatever_package_was_imported(tmp_path, monkeypatch):
    """The import path shown is the package object's own ``__file__`` at the
    moment of the refusal, not a path the controller assumes."""
    elsewhere = "/opt/another-install/site-packages/autoforge/__init__.py"
    monkeypatch.setattr(sys.modules["autoforge"], "__file__", elsewhere)
    monkeypatch.setattr(sys, "executable", "/opt/another-install/bin/python3")
    for label in ("25", "22"):
        path = _saved(tmp_path, protocol_version=label)
        with pytest.raises(StateProtocolError) as refused:
            load_state(path)
        assert f"imported from {elsewhere}, python /opt/another-install/bin/python3" in str(
            refused.value
        )


def test_shown_path_is_one_bounded_redacted_line():
    assert shown_path("") == shown_path(None) == "(unknown)"
    assert shown_path("/a/b") == "/a/b"
    assert shown_path("/a\nb") == repr("/a\nb")
    assert shown_path("/a‮b") == repr("/a‮b")
    long = "/" + "x" * (2 * MAX_PATH_CHARS)
    assert len(shown_path(long)) == MAX_PATH_CHARS and shown_path(long).endswith("[... cut]")
    assert GOOGLE_KEY_BODY not in shown_path(f"/home/{GOOGLE_API_KEY}/autoforge")


_CUT = " [... cut]"


def _crossing(limit: int, *, before: str = "", quoted: bool = False) -> str:
    """A text whose credential starts before ``limit``'s cut and ends after it."""
    lead = len(before) + (1 if quoted else 0)
    pad = (limit - len(_CUT)) - lead - 12  # the key's first 12 characters fall before the cut
    text = before + "x" * (pad - 1) + "/" + GOOGLE_API_KEY + "/state.json"
    shown_form = repr(text) if quoted else text
    start = shown_form.index("AIza")
    assert start < limit - len(_CUT) < start + len(GOOGLE_API_KEY)
    return text


def test_a_credential_crossing_the_cut_is_redacted_whole_before_it(tmp_path):
    """#265 R1-F2: a value is redacted whole, then cut. Cutting first would
    leave the key's first characters, no longer a shape the redaction knows,
    on the line: a path, a protocol label and a refusal's message alike."""
    path = _crossing(MAX_PATH_CHARS, before="/home/")
    for text in (shown_path(path), shown(path, MAX_PATH_CHARS)):
        assert len(text) <= MAX_PATH_CHARS and text.endswith("[... cut]")
        assert "AIza" not in text and "SyFAKE" not in text
    label = _crossing(64, before="14 ", quoted=True)
    exc = _refusal(tmp_path, protocol_version=label)
    assert len(exc.label) <= 64 and exc.label.endswith("[... cut]")
    assert exc.label.startswith("'14 xxx")
    for text in (exc.label, exc.headline, exc.reason, str(exc)):
        assert "AIza" not in text and "SyFAKE" not in text
    lines = mismatch_lines(
        exc, identity=ControllerIdentity.current(), reads="1-5 and 7-19", cwd=path, flags=()
    )
    text = "\n".join([refusal_headline(exc), *lines])
    assert "AIza" not in text and "SyFAKE" not in text


def test_the_headline_names_the_state_file_on_one_bounded_line(tmp_path):
    """#265 R1-F3: the headline is the diagnostic's first line, and the state
    file's path in it, newline, escape or length and all, is shown like every
    other path (``shown_path``): it cannot start a forged line, emit a
    terminal control sequence or run on."""
    exc = _refusal(tmp_path, protocol_version="25")
    for path in (
        "/srv/state\nautoforge: error: forged/state.json",
        "/srv/\x1b]0;title\x07\x1b[2J/state.json",
        "/srv/" + "p" * (3 * MAX_PATH_CHARS) + "/state.json",
    ):
        headline = refusal_headline(exc.at(path))
        assert headline.startswith("autoforge: error: state file ")
        assert headline.isprintable() and "\x1b" not in headline and "\n" not in headline
        assert len(headline) <= MAX_PATH_CHARS + 200
        assert shown_path(path) in headline
        assert headline.endswith(exc.headline)
        assert shown_path(path) in str(exc.at(path, shown=shown_path(path)))


@pytest.mark.parametrize(
    "label", ["25", "25" + "9" * 10_000, "22"], ids=["newer", "longest", "older"]
)
def test_a_scheduler_report_keeps_the_controller_however_long_every_path(
    tmp_path, monkeypatch, label
):
    """#265 R3-F1: :func:`refusal_report` is what every scheduler report keeps
    of a refusal. With every part at its longest (the label cut to 64
    characters, and an import path, an interpreter and a state file each
    cut to MAX_PATH_CHARS), the refusal and the controller that refused it
    come first and whole, the state file last on a budget of its own, and
    the line is under MAX_REFUSAL_CHARS, so that bound never cuts it."""
    module = "/opt/" + "m" * (2 * MAX_PATH_CHARS) + "/autoforge/__init__.py"
    python = "/opt/" + "p" * (2 * MAX_PATH_CHARS) + "/bin/python3"
    monkeypatch.setattr(sys.modules["autoforge"], "__file__", module)
    monkeypatch.setattr(sys, "executable", python)
    exc = _refusal(tmp_path, protocol_version=label)
    state = "/srv/" + "s" * (3 * MAX_PATH_CHARS) + "/state.json"
    report = refusal_report(exc.at(state, shown=shown_path(state)))
    provenance = f"imported from {shown_path(module)}, python {shown_path(python)}"
    assert report == f"{exc.reason}; state file {shown_path(state)}"
    assert report.startswith(f"{exc.headline}, and this controller, autoforge ")
    assert "(protocol 24)" in report and provenance in report
    assert f"reads protocol {protocol_ranges(SUPPORTED_PROTOCOLS)}" in report
    assert (older_run_advice() in report) is (label == "22")
    assert report.index(provenance) < report.index("; state file ")
    assert len(report) < MAX_REFUSAL_CHARS - 500, len(report)
    # The standalone state's form: its report names the file itself.
    assert refusal_report(exc.at(state), name_state=False) == exc.reason


def test_a_flag_value_not_safe_to_repeat_is_a_labelled_placeholder():
    """#265 R1-F3: a recovery command repeats a flag value only when it is
    the value typed, printable, bounded and nothing the redaction changes;
    shell quoting alone keeps a word one argument, not one safe line."""
    words, held = command_words(("--config", "my config.yaml", "--state-dir", ".autoforge/x"))
    assert (words, held) == (["--config", "'my config.yaml'", "--state-dir", ".autoforge/x"], False)
    for bad in (
        "cfg\nautoforge: error: forged",
        "cfg\x1b[31m.yaml",
        "cfg\u202e.yaml",
        "c" * (MAX_PATH_CHARS + 1),
        f"/home/{GOOGLE_API_KEY}.yaml",
    ):
        words, held = command_words(("--config", bad, "--state-dir", "sd"))
        assert held
        assert words == [
            "--config",
            "<the --config value this command was given>",
            "--state-dir",
            "sd",
        ]
        words, held = command_words(("--config", "c.yaml", "--state-dir", bad))
        assert held and words[-1] == "<the --state-dir value this command was given>"


@pytest.mark.parametrize(
    "value",
    [
        "sd\nautoforge: error: forged",
        "sd\x1b[2J\x1b[31m",
        "s" * (4 * MAX_PATH_CHARS),
        f"/home/{GOOGLE_API_KEY}",
    ],
    ids=["newline", "escape", "long", "credential"],
)
def test_the_recovery_guidance_is_bounded_and_escaped_line_by_line(tmp_path, value):
    exc = _refusal(tmp_path, protocol_version="25")
    identity = ControllerIdentity("0.1.0", "19", "v18", "/src/autoforge/__init__.py", "/py")
    lines = mismatch_lines(
        exc.at(value),
        identity=identity,
        reads="1-5 and 7-19",
        cwd=value,
        flags=("--config", value, "--state-dir", value),
    )
    for line in lines:
        assert line.isprintable() and "\x1b" not in line, line
        assert len(line) <= 2 * MAX_PATH_CHARS + 300, len(line)
        assert not line.startswith("autoforge: error: forged")
        assert "AIza" not in line and GOOGLE_KEY_BODY not in line
    command = next(line for line in lines if "<an autoforge that speaks protocol 25>" in line)
    assert command.strip() == (
        "<an autoforge that speaks protocol 25> --config <the --config value this command was "
        "given> --state-dir <the --state-dir value this command was given> status"
    )
    assert any("put back the value you typed" in line for line in lines)


def _refusal(tmp_path: Path, **changes: object) -> StateProtocolError:
    with pytest.raises(StateProtocolError) as refused:
        load_state(_saved(tmp_path, **changes))
    return refused.value


def test_the_diagnostic_of_a_newer_label_names_a_controller_to_use_by_placeholder(tmp_path):
    exc = _refusal(tmp_path, protocol_version="25", controller_version="0.2.0")
    identity = ControllerIdentity("0.1.0", "19", "v18", "/src/autoforge/__init__.py", "/py")
    lines = mismatch_lines(
        exc,
        identity=identity,
        reads="1-5 and 7-19",
        cwd="/work/repo",
        flags=("--config", "my config.yaml", "--state-dir", ".autoforge/x"),
    )
    text = "\n".join(lines)
    assert lines[0] == "AutoForge controller/state protocol mismatch"
    assert f"  state:      {exc.path} (protocol_version '25')" in lines
    assert (
        "  recorded:   run af-20261021T164241Z-60c7a5, written by autoforge 0.2.0 "
        "(as the file says; it was not loaded)"
    ) in lines
    assert "  controller: autoforge 0.1.0, protocol 19 (reads 1-5 and 7-19), prompt v18" in lines
    assert "  import:     /src/autoforge/__init__.py" in lines
    assert "  python:     /py" in lines
    assert "  cwd:        /work/repo" in lines
    assert (
        "                <an autoforge that speaks protocol 25> --config 'my config.yaml' "
        "--state-dir .autoforge/x status"
    ) in lines
    for advice in ("--force", "edit the", "downgrade", "install", "checkout", "PYTHONPATH"):
        assert advice not in text, advice
    assert "Leave the state file as it is" in text
    assert "<the --" not in text and "put back" not in text  # every flag was shown as typed


@pytest.mark.parametrize("label", ["22", "12", "1"])
def test_the_diagnostic_of_an_older_label_points_at_the_version_that_wrote_it(tmp_path, label):
    """#637: an older AutoForge's run is finished or archived with the version
    that wrote it, so the diagnostic names that version by a placeholder, the
    command to start with, and the runbook through the one advice sentence.
    It offers no edit, no ``--force`` and no bare archive, and nothing a
    newer or an unknown label is told."""
    exc = _refusal(tmp_path, protocol_version=label, controller_version="0.1.0a1.dev0")
    lines = mismatch_lines(
        exc,
        identity=ControllerIdentity.current(),
        reads="24",
        cwd="/work/repo",
        flags=("--config", "my config.yaml", "--state-dir", ".autoforge/x"),
    )
    text = "\n".join(lines)
    assert f"  state:      {exc.path} (protocol_version {label!r})" in lines
    assert "written by autoforge 0.1.0a1.dev0 (as the file says; it was not loaded)" in text
    assert "(reads 24)" in text
    assert (
        "  next:       an older AutoForge wrote this run, and this controller migrates "
        f"nothing: {older_run_advice()}. With that version, from the cwd above and with this "
        "command's --config and --state-dir, start with:"
    ) in lines
    assert (
        f"                <the autoforge that wrote this run, protocol {label}> --config "
        "'my config.yaml' --state-dir .autoforge/x status"
    ) in lines
    assert (
        "              Leave the state file as it is: no edit of it, and no newer controller, "
        "continues this run."
    ) in lines
    for advice in ("--force", "edit the", "epic archive", "restore", "backup", "PYTHONPATH"):
        assert advice not in text, advice
    assert "a newer controller wrote" not in text and "no AutoForge protocol" not in text


def test_the_diagnostic_of_an_unknown_label_names_no_controller_to_use(tmp_path):
    """#265 R1-F4: nor any way to set the file aside: no ``run --force``, no
    repair and no edit, for a label no protocol has either."""
    exc = _refusal(tmp_path, protocol_version="6")
    lines = mismatch_lines(
        exc, identity=ControllerIdentity.current(), reads="1-5 and 7-19", cwd="/w", flags=()
    )
    text = "\n".join(lines)
    assert "speaks protocol" not in text and "<an autoforge" not in text
    assert "no AutoForge protocol has this label" in text
    assert "an older AutoForge" not in text and OLDER_RUNBOOK not in text
    assert "recorded:" in text  # the run id has a controller's shape
    for advice in ("--force", "repair", "edit the", "unreadable", "downgrade", "install"):
        assert advice not in text, advice
    assert "Leave the state file as it is" in text


@pytest.mark.parametrize("label", ["25", "6", "22"])
def test_the_result_line_claims_only_what_holds_before_and_under_the_lock(tmp_path, label):
    """#265 R1-F5: the same diagnostic is printed for a refusal before the
    lock and for one under it, where taking the lock may already have
    written its PID record, so it claims no more than both established."""
    exc = _refusal(tmp_path, protocol_version=label)
    lines = mismatch_lines(
        exc, identity=ControllerIdentity.current(), reads="1-5 and 7-19", cwd="/w", flags=()
    )
    assert (
        "  result:     refused: the state file and its run logs were not rewritten, the agent "
        "worktree was not touched, no agent was launched and nothing was written to GitHub"
    ) in lines
    assert "before anything was written" not in "\n".join(lines)


def test_a_secret_shaped_run_id_or_flag_never_reaches_the_diagnostic(tmp_path):
    exc = _refusal(tmp_path, protocol_version="25", run_id=GOOGLE_API_KEY)
    lines = mismatch_lines(
        exc,
        identity=ControllerIdentity.current(),
        reads="1-5 and 7-19",
        cwd="/w",
        flags=("--config", f"/home/{GOOGLE_API_KEY}.yaml"),
    )
    assert GOOGLE_KEY_BODY not in "\n".join(lines)


# -- a controller imported from somewhere else ---------------------------------------------


def _older_copy(tmp_path: Path) -> Path:
    """This package copied outside the checkout and labelled one protocol older.

    The #243/#254 incident in miniature: a controller that speaks protocol
    23 meets a state this one (24) wrote. The copy's own loader classifies 24
    as newer, exactly as a protocol-10 controller classified 11.
    """
    root = tmp_path / "older-install"
    shutil.copytree(SRC, root / "autoforge", ignore=shutil.ignore_patterns("__pycache__"))
    init = root / "autoforge" / "__init__.py"
    text = init.read_text(encoding="utf-8")
    assert '__protocol_version__ = "24"' in text
    init.write_text(text.replace('"24"', '"23"'), encoding="utf-8")
    return root


def test_an_older_controller_imported_from_elsewhere_names_itself_and_writes_nothing(tmp_path):
    """End to end in a process of its own: ``status`` and ``resume`` under the
    older copy refuse the protocol-24 state with exit 2, name the copy's
    ``__init__.py`` and the interpreter, not this checkout, and leave the
    state directory and the git directory as they were."""
    copy = _older_copy(tmp_path)
    repo = git_repo(tmp_path / "repo")
    state_dir = repo / ".autoforge"
    state_dir.mkdir()
    save_state(_state(), state_dir / "state.json")

    def tree() -> dict[str, bytes]:
        out = {}
        for base in (state_dir, repo / ".git"):
            for directory, _, files in os.walk(base):
                for name in files:
                    p = Path(directory) / name
                    out[str(p)] = p.read_bytes()
        return out

    before = tree()
    for words in (["status"], ["resume"], ["resume", "--dry-run"]):
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from autoforge.cli import main; sys.exit(main(sys.argv[2:]))",
                str(copy),
                "--state-dir",
                ".autoforge",
                *words,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 2, proc.stderr
        assert proc.stdout == ""
        err = proc.stderr
        assert (
            "unsupported protocol_version '24' (controller speaks '23'): a newer AutoForge wrote it"
        ) in err
        assert f"  import:     {copy / 'autoforge' / '__init__.py'}" in err
        assert str(SRC) not in err
        assert f"  python:     {sys.executable}" in err
        assert f"  cwd:        {repo}" in err
        assert "  controller: autoforge" in err and "protocol 23 (reads 23)" in err
        assert "<an autoforge that speaks protocol 24> --state-dir .autoforge status" in err
        assert tree() == before, words


@pytest.mark.parametrize("label", ["22", "12", "1"])
def test_every_command_refuses_an_older_run_and_writes_nothing(tmp_path, label):
    """#637, end to end in a process of its own: this controller meets a state
    an older AutoForge wrote. ``status``, ``step``, ``resume``, ``unblock``
    and ``run``, their dry runs included, exit 2 with the older-protocol
    diagnostic and the advice, launch nothing, and leave the state
    directory and the git directory byte for byte: no migration, no
    quarantine, no file beside the state."""
    repo = git_repo(tmp_path / "repo")
    state_dir = repo / ".autoforge"
    state_dir.mkdir()
    state_file = state_dir / "state.json"
    save_state(_state(), state_file)
    data = json.loads(state_file.read_text(encoding="utf-8"))
    data.update(protocol_version=label, issue_memory={})
    state_file.write_text(json.dumps(data), encoding="utf-8")

    def tree() -> dict[str, tuple[bytes, int]]:
        out = {}
        for base in (state_dir, repo / ".git"):
            for directory, _, files in os.walk(base):
                for name in files:
                    p = Path(directory) / name
                    out[str(p)] = (p.read_bytes(), p.stat().st_mtime_ns)
        return out

    before = tree()
    issue = "https://github.com/owner/repo/issues/2"
    for words in (
        ["status"],
        ["status", "--json"],
        ["step"],
        ["step", "--dry-run"],
        ["resume"],
        ["resume", "--dry-run"],
        ["unblock", "--reason", "x"],
        ["unblock", "--reason", "x", "--dry-run"],
        ["run", "--issue", issue],
    ):
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from autoforge.cli import main; sys.exit(main(sys.argv[2:]))",
                str(SRC.parent),
                "--state-dir",
                ".autoforge",
                *words,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert proc.returncode == 2, (words, proc.stderr)
        assert proc.stdout == "", words
        err = proc.stderr
        assert (
            f"unsupported protocol_version {label!r} (controller speaks '24'): "
            "an older AutoForge wrote it"
        ) in err, words
        assert older_run_advice() in err, words
        assert (
            f"<the autoforge that wrote this run, protocol {label}> --state-dir .autoforge status"
        ) in err, words
        assert "--force" not in err and "epic archive" not in err, words
        assert tree() == before, words
