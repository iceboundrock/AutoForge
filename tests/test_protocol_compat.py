"""The controller/state protocol compatibility preflight (#265).

What the loader decides from a state file's ``protocol_version`` alone
(:func:`autoforge.state.protocol_support`), what its refusal says about the
running controller (:mod:`autoforge.provenance`), and that the controller it
names is the code actually imported, not the checkout the test runs from.
The commands' use of it is in ``tests/test_cli.py``, the scheduler's in
``tests/test_epic_commands.py`` and ``tests/test_worker.py``.
"""

from __future__ import annotations

import json
import os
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
    ControllerIdentity,
    command_words,
    mismatch_lines,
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


def test_the_supported_label_is_the_current_one_and_nothing_else():
    """#637: protocol 23 is a baseline. The loader reads its own label only;
    every label an older controller wrote (1 to 22, 6 skipped for good) is an
    older protocol it refuses. A new protocol moves this pin with its own bump."""
    assert __protocol_version__ == "23"
    assert SUPPORTED_PROTOCOLS == {"23"}
    assert protocol_ranges(SUPPORTED_PROTOCOLS) == "23"
    assert sorted(OLDER_PROTOCOLS, key=int) == [str(n) for n in range(1, 23) if n != 6]
    assert protocol_ranges(OLDER_PROTOCOLS) == "1-5 and 7-22"


@pytest.mark.parametrize(
    ("label", "support"),
    [
        ("23", ProtocolSupport.CURRENT),
        *((str(n), ProtocolSupport.OLDER) for n in range(1, 23) if n != 6),
        ("24", ProtocolSupport.NEWER),
        ("99", ProtocolSupport.NEWER),
        ("999999999", ProtocolSupport.NEWER),
        ("6", ProtocolSupport.UNKNOWN),
        ("0", ProtocolSupport.UNKNOWN),
        ("013", ProtocolSupport.UNKNOWN),
        ("023", ProtocolSupport.UNKNOWN),
        ("15.0", ProtocolSupport.UNKNOWN),
        ("23.0", ProtocolSupport.UNKNOWN),
        ("999.0", ProtocolSupport.UNKNOWN),
        (" 15", ProtocolSupport.UNKNOWN),
        ("23\n", ProtocolSupport.UNKNOWN),
        ("-15", ProtocolSupport.UNKNOWN),
        ("1234567890", ProtocolSupport.UNKNOWN),
        ("", ProtocolSupport.UNKNOWN),
        (14, ProtocolSupport.UNKNOWN),
        (23, ProtocolSupport.UNKNOWN),
        (None, ProtocolSupport.UNKNOWN),
        (True, ProtocolSupport.UNKNOWN),
        (["23"], ProtocolSupport.UNKNOWN),
        ({"v": "15"}, ProtocolSupport.UNKNOWN),
    ],
    ids=repr,
)
def test_protocol_support_classifies_a_label_by_itself(label, support):
    assert protocol_support(label) is support
    assert support.supported is (label == "23")
    assert ProtocolSupport.OLDER.value == "unsupported-older"


# -- the refusal -------------------------------------------------------------------------


def test_a_newer_label_is_refused_before_its_phase_and_fields_are_read(tmp_path):
    """A newer controller may add a phase and fields: its file is reported as a
    newer protocol, never as an unknown phase or unknown fields, and the
    refusal names the file and this controller. The file is left byte for
    byte, and nothing is created beside it."""
    path = _saved(
        tmp_path,
        protocol_version="24",
        phase="A_PHASE_OF_PROTOCOL_24",
        a_field_of_protocol_24={"x": 1},
        controller_version="0.2.0",
    )
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert isinstance(exc, StateError)
    assert str(exc).startswith(
        f"state file {path}: unsupported protocol_version '24' (controller speaks '23'): "
        "a newer AutoForge wrote it, and this controller, autoforge "
    )
    assert "unknown phase" not in str(exc) and "unknown field" not in str(exc)
    assert exc.headline == (
        "unsupported protocol_version '24' (controller speaks '23'): a newer AutoForge wrote it"
    )
    assert (exc.label, exc.support, exc.newer, exc.older) == (
        "'24'",
        "unsupported-newer",
        "24",
        "",
    )
    assert (exc.run_id, exc.written_by, exc.path) == (
        "af-20261021T164241Z-60c7a5",
        "0.2.0",
        str(path),
    )
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


@pytest.mark.parametrize("label", ["6", "0", "19.0", "023", 19, 23, None, ["19"]], ids=repr)
def test_an_unknown_label_is_refused_as_no_protocol_and_left_unchanged(tmp_path, label):
    path = _saved(tmp_path, protocol_version=label, phase="NOT_A_PHASE")
    before = path.read_bytes()
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert f"unsupported protocol_version {label!r} (controller speaks '23')" in str(exc)
    assert "no AutoForge protocol has that label" in str(exc)
    assert (exc.support, exc.newer, exc.older) == ("unsupported-unknown", "", "")
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "label", [str(n) for n in range(1, 23) if n != 6], ids=lambda label: f"label-{label}"
)
def test_an_older_label_is_refused_before_its_phase_and_fields_are_read(tmp_path, label):
    """#637: protocol 23 migrates no older file. Whatever an older controller
    wrote (a phase, a field or a mode this one no longer knows, or a field
    missing), the file is reported as an older protocol, naming this
    controller and what to do, never as corruption, and left as it was."""
    path = _saved(
        tmp_path,
        protocol_version=label,
        phase="A_PHASE_OF_AN_OLDER_PROTOCOL",
        issue_memory={},
        mode="LOCAL",
        controller_version="0.1.0a1.dev0",
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["launch_seq"]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
    with pytest.raises(StateProtocolError) as refused:
        load_state(path)
    exc = refused.value
    assert str(exc).startswith(
        f"state file {path}: unsupported protocol_version {label!r} (controller speaks '23'): "
        "an older AutoForge wrote it, and this controller does not migrate it; finish or "
        "archive the run with the AutoForge that wrote it, and this controller, autoforge "
    )
    for corruption in ("unknown phase", "unknown field", "unknown mode", "missing required"):
        assert corruption not in str(exc)
    assert (exc.support, exc.older, exc.newer) == ("unsupported-older", label, "")
    assert (exc.run_id, exc.written_by) == ("af-20261021T164241Z-60c7a5", "0.1.0a1.dev0")
    assert str(exc).endswith("reads protocols 23; it is refused and left unchanged")
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_the_current_label_still_meets_the_loaders_own_checks(tmp_path):
    """Classification only admits the label to the loader's rules: an unknown
    phase is still an unknown phase, an unknown field still an unknown field,
    and an unknown mode still an unknown mode."""
    for changes, needle in (
        ({"phase": "NOT_A_PHASE"}, "state file has unknown phase 'NOT_A_PHASE'"),
        ({"a_field_of_protocol_24": 1}, "unknown field"),
        ({"mode": "LOCAL"}, "state file has unknown mode 'LOCAL'"),
    ):
        path = _saved(tmp_path, protocol_version="23", **changes)
        with pytest.raises(StateError, match=needle) as refused:
            load_state(path)
        assert not isinstance(refused.value, StateProtocolError)


def test_a_file_without_a_label_is_corrupt_not_read_as_current(tmp_path):
    """#637: every controller labels its file; one without a label is
    corruption, never a protocol refusal and never read as protocol 23."""
    path = _saved(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["protocol_version"]
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(StateError, match="missing required field 'protocol_version'") as refused:
        load_state(path)
    assert not isinstance(refused.value, StateProtocolError)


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
        f"autoforge {autoforge.__version__} (protocol 23) imported from "
        f"{os.path.abspath(autoforge.__file__)}, python {sys.executable}"
    )


def test_a_refusal_names_whatever_package_was_imported(tmp_path, monkeypatch):
    """The import path shown is the package object's own ``__file__`` at the
    moment of the refusal, not a path the controller assumes."""
    elsewhere = "/opt/another-install/site-packages/autoforge/__init__.py"
    monkeypatch.setattr(sys.modules["autoforge"], "__file__", elsewhere)
    monkeypatch.setattr(sys, "executable", "/opt/another-install/bin/python3")
    path = _saved(tmp_path, protocol_version="24")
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
    exc = _refusal(tmp_path, protocol_version="24")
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
    "label", ["24", "24" + "9" * 10_000, "22"], ids=["newer", "longest", "older"]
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
    assert "(protocol 23)" in report and provenance in report
    assert f"reads protocols {protocol_ranges(SUPPORTED_PROTOCOLS)}" in report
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
    exc = _refusal(tmp_path, protocol_version="24")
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
    command = next(line for line in lines if "<an autoforge that speaks protocol 24>" in line)
    assert command.strip() == (
        "<an autoforge that speaks protocol 24> --config <the --config value this command was "
        "given> --state-dir <the --state-dir value this command was given> status"
    )
    assert any("put back the value you typed" in line for line in lines)


def _refusal(tmp_path: Path, **changes: object) -> StateProtocolError:
    with pytest.raises(StateProtocolError) as refused:
        load_state(_saved(tmp_path, **changes))
    return refused.value


def test_the_diagnostic_of_a_newer_label_names_a_controller_to_use_by_placeholder(tmp_path):
    exc = _refusal(tmp_path, protocol_version="24", controller_version="0.2.0")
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
    assert f"  state:      {exc.path} (protocol_version '24')" in lines
    assert (
        "  recorded:   run af-20261021T164241Z-60c7a5, written by autoforge 0.2.0 "
        "(as the file says; it was not loaded)"
    ) in lines
    assert "  controller: autoforge 0.1.0, protocol 19 (reads 1-5 and 7-19), prompt v18" in lines
    assert "  import:     /src/autoforge/__init__.py" in lines
    assert "  python:     /py" in lines
    assert "  cwd:        /work/repo" in lines
    assert (
        "                <an autoforge that speaks protocol 24> --config 'my config.yaml' "
        "--state-dir .autoforge/x status"
    ) in lines
    for advice in ("--force", "edit the", "downgrade", "install", "checkout", "PYTHONPATH"):
        assert advice not in text, advice
    assert "Leave the state file as it is" in text
    assert "<the --" not in text and "put back" not in text  # every flag was shown as typed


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
    assert "recorded:" in text  # the run id has a controller's shape
    for advice in ("--force", "repair", "edit the", "unreadable", "downgrade", "install"):
        assert advice not in text, advice
    assert "Leave the state file as it is" in text


@pytest.mark.parametrize("label", ["22", "1"])
def test_the_diagnostic_of_an_older_label_says_to_finish_or_retire_it_with_its_writer(
    tmp_path, label
):
    """#637: an older controller's file is not migrated, and the diagnostic
    says so: finish or retire the run with the controller that wrote it, as
    docs/usage.md's upgrade section describes, then start a new run. It names
    no controller to run this file with, and no way to set it aside or edit
    it into this protocol."""
    exc = _refusal(tmp_path, protocol_version=label, controller_version="0.1.0a1.dev0")
    lines = mismatch_lines(
        exc, identity=ControllerIdentity.current(), reads="23", cwd="/w", flags=()
    )
    text = "\n".join(lines)
    assert f"  state:      {exc.path} (protocol_version {label!r})" in lines
    assert (
        "  recorded:   run af-20261021T164241Z-60c7a5, written by autoforge 0.1.0a1.dev0 "
        "(as the file says; it was not loaded)"
    ) in lines
    assert f"an older controller wrote this run, under protocol {label}" in text
    assert "migrates no older file" in text
    assert "'Upgrading to protocol 23' in docs/usage.md" in text
    assert "Leave the state file as it is" in text
    assert "speaks protocol" not in text and "<an autoforge" not in text
    assert "no AutoForge protocol has this label" not in text
    for advice in ("--force", "repair", "edit the", "unreadable", "downgrade", "install"):
        assert advice not in text, advice


@pytest.mark.parametrize("label", ["24", "6", "22"])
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
    exc = _refusal(tmp_path, protocol_version="24", run_id=GOOGLE_API_KEY)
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
    22 meets a state this one (23) wrote. The copy's own loader classifies 23
    as newer, exactly as a protocol-10 controller classified 11.
    """
    root = tmp_path / "older-install"
    shutil.copytree(SRC, root / "autoforge", ignore=shutil.ignore_patterns("__pycache__"))
    init = root / "autoforge" / "__init__.py"
    text = init.read_text(encoding="utf-8")
    assert '__protocol_version__ = "23"' in text
    init.write_text(text.replace('"23"', '"22"'), encoding="utf-8")
    return root


def test_an_older_controller_imported_from_elsewhere_names_itself_and_writes_nothing(tmp_path):
    """End to end in a process of its own: ``status`` and ``resume`` under the
    older copy refuse the protocol-23 state with exit 2, name the copy's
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
            "unsupported protocol_version '23' (controller speaks '22'): a newer AutoForge wrote it"
        ) in err
        assert f"  import:     {copy / 'autoforge' / '__init__.py'}" in err
        assert str(SRC) not in err
        assert f"  python:     {sys.executable}" in err
        assert f"  cwd:        {repo}" in err
        assert "  controller: autoforge" in err and "protocol 22 (reads 22)" in err
        assert "<an autoforge that speaks protocol 23> --state-dir .autoforge status" in err
        assert tree() == before, words


def test_this_controller_refuses_an_older_run_and_writes_nothing(tmp_path):
    """#637 end to end, in a process of its own: ``status`` and ``resume`` refuse
    a state an older controller wrote (labelled 22, carrying Issue Working
    Memory's field) with exit 2 and the older-protocol diagnostic, and leave
    the state directory and the git directory as they were: no migration, no
    quarantine, no relabel."""
    repo = git_repo(tmp_path / "repo")
    state_dir = repo / ".autoforge"
    state_dir.mkdir()
    path = _saved(state_dir, protocol_version="22", issue_memory={})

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
        assert proc.returncode == 2, proc.stderr
        assert proc.stdout == ""
        err = proc.stderr
        assert (
            "unsupported protocol_version '22' (controller speaks '23'): an older AutoForge "
            "wrote it"
        ) in err
        assert "an older controller wrote this run, under protocol 22" in err
        assert "protocol 23 (reads 23)" in err
        assert tree() == before, words
        assert path.exists()


_USAGE = Path(__file__).resolve().parent.parent / "docs" / "usage.md"
_UPGRADE_HEADING = "### Upgrading to protocol 23"
_UPGRADE_LINK = "(#upgrading-to-protocol-23)"
_RESTORE_WORDS = ("restore", "restoring")
_BACKUP_WORDS = ("backup", "copy", "copies")


def _upgrade_section(text: str) -> str:
    start = text.index(_UPGRADE_HEADING)
    end = text.index("\n### ", start + len(_UPGRADE_HEADING))
    return text[start:end]


def _paragraphs(text: str) -> list[str]:
    return [" ".join(p.split()) for p in text.split("\n\n") if p.strip()]


def _is_restore_advice(paragraph: str) -> bool:
    low = paragraph.lower()
    return any(w in low for w in _RESTORE_WORDS) and any(w in low for w in _BACKUP_WORDS)


def test_the_upgrade_runbook_restores_nothing_from_a_copy():
    """#637 R2-F1 to R4-F1, the class: every attempt to prove a backup the
    run's latest state left a writer out (the run log is written after the
    save, GitHub shows only what was sent, linked worktrees share the
    scheduler's namespaces), so the runbook offers no restore at all. A
    damaged state, claim or binding, and every copy, go to the safe stop."""
    section = " ".join(_upgrade_section(_USAGE.read_text(encoding="utf-8")).split())
    assert "**A backup is evidence, not the run's state.**" in section
    assert "The upgrade restores nothing from a copy" in section
    assert "saves a decision before it writes the run-log line about it" in section
    assert "GitHub shows only what was sent" in section
    assert "take the safe stop" in section
    for name in ("`state.json`", "`claim.json`", "`binding.json`"):
        assert name in section, name
    # The freshness proofs of R2-F1 and R3-F1 are gone, not patched.
    assert "proven current" not in section
    assert "The run did nothing after it" not in section


def test_the_upgrade_runbook_scopes_writers_to_the_repository():
    """#637 R4-F1: linked worktrees share the git common dir, where the
    scheduler's namespaces and the repository lock live, so 'no AutoForge
    process runs' is a claim about the repository, never one checkout."""
    section = " ".join(_upgrade_section(_USAGE.read_text(encoding="utf-8")).split())
    assert "No AutoForge process runs against the repository" in section
    assert "in any linked worktree of it" in section
    assert "runs in the checkout" not in section


def test_no_restore_advice_offers_a_backup_as_the_runs_state():
    """#637, the class rather than the instance: no paragraph of
    docs/usage.md outside the upgrade section advises restoring a backup
    without pointing to it, and no source refusal says 'restore from
    backup' or offers a 'proven' backup."""
    text = _USAGE.read_text(encoding="utf-8")
    section = _upgrade_section(text)
    outside = text.replace(section, "")
    stray = [p for p in _paragraphs(outside) if _is_restore_advice(p) and _UPGRADE_LINK not in p]
    assert stray == []
    for source in sorted(SRC.rglob("*.py")):
        for line in source.read_text(encoding="utf-8").splitlines():
            stripped = line.strip().lower()
            if stripped.startswith("#"):
                continue
            if "restore from backup" in stripped or "backup proven current" in stripped:
                pytest.fail(f"{source.name}: restore advice: {line.strip()}")


def test_a_corrupt_state_refusal_offers_no_restore(tmp_path):
    """#637: the corrupt-state refusal keeps the file for a maintainer and
    offers no backup as the run's state."""
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(StateError) as info:
        load_state(path)
    message = str(info.value)
    assert "restore from backup" not in message
    assert "proven current" not in message
    assert "keep it for review, restore no backup" in message
    assert "'Upgrading to protocol 23'" in message
    assert path.read_bytes() == before
