"""The ``sandbox.mode`` a run is pinned to across its commands (#280, #682).

A run records the mode it is created under, and every later ``resume``,
``step`` and ``unblock`` compares its own with it before any phase executes
(:mod:`autoforge.sandbox_pin`,
:meth:`ControllerEngine.check_run_configuration`). Since the outer sandbox
was removed (#682), a pin to ``required`` or ``preferred`` is refused
whatever the command says, and only ``disabled`` runs continue. The CLI
end to end is in ``tests/test_cli.py``; the state boundary (protocol 12)
in ``tests/test_state.py``; where a configuration file may lie in
``tests/test_sandbox_policy.py``.
"""

from __future__ import annotations

import json

import pytest

from autoforge.config import (
    SANDBOX_DISABLED,
    SANDBOX_PREFERRED,
    SANDBOX_REQUIRED,
    AutoForgeConfig,
    default_config,
)
from autoforge.engine import ControllerEngine
from autoforge.errors import ConfigurationDriftError, ConfigurationError, StateError
from autoforge.providers import ProviderRegistry, ScriptedProvider
from autoforge.sandbox_pin import (
    PIN_SCHEMA,
    SOURCE_ACCEPTED,
    SOURCE_CREATED,
    SOURCE_STRENGTHENED,
    SOURCE_UPGRADED,
    SandboxPin,
    mode_strength,
)
from autoforge.state import load_state

from .conftest import FakeGitHub, make_engine

AT = "2026-10-24T00:00:00+00:00"


def _cfg(mode: str) -> AutoForgeConfig:
    cfg = default_config()
    cfg.sandbox.mode = mode
    return cfg


def _pin(**over) -> dict:
    record = SandboxPin(mode=SANDBOX_REQUIRED, source=SOURCE_CREATED, recorded_at=AT).to_dict()
    record.update(over)
    return record


# -- the value ---------------------------------------------------------------------


def test_strength_is_what_a_launch_of_the_run_gets():
    """``preferred`` never runs a launch unenforced (ADR 0005 D12.2, ADR 0009 D7):
    it is as strong as ``required``."""
    assert [mode_strength(m) for m in ("disabled", "preferred", "required")] == [0, 1, 1]


@pytest.mark.parametrize(
    ("pinned", "mode", "direction"),
    [
        (SANDBOX_REQUIRED, SANDBOX_DISABLED, -1),
        (SANDBOX_PREFERRED, SANDBOX_DISABLED, -1),
        (SANDBOX_DISABLED, SANDBOX_PREFERRED, 1),
        (SANDBOX_DISABLED, SANDBOX_REQUIRED, 1),
        (SANDBOX_REQUIRED, SANDBOX_PREFERRED, 0),
        (SANDBOX_PREFERRED, SANDBOX_REQUIRED, 0),
        (SANDBOX_REQUIRED, SANDBOX_REQUIRED, 0),
        (SANDBOX_DISABLED, SANDBOX_DISABLED, 0),
    ],
)
def test_direction_compares_strength_not_names(pinned, mode, direction):
    pin = SandboxPin(mode=pinned, source=SOURCE_CREATED, recorded_at=AT)
    assert pin.direction(mode) == direction


def test_the_record_round_trips():
    pin = SandboxPin(mode=SANDBOX_PREFERRED, source=SOURCE_ACCEPTED, recorded_at=AT)
    assert pin.to_dict() == {
        "schema": PIN_SCHEMA,
        "mode": "preferred",
        "source": "accepted",
        "recorded_at": AT,
    }
    assert SandboxPin.from_dict(json.loads(json.dumps(pin.persisted()))) == pin
    assert pin.describe() == f"preferred (accepted {AT})"


@pytest.mark.parametrize(
    ("record", "needle"),
    [
        (_pin(schema=2), "schema 2 is not 1"),
        ({k: v for k, v in _pin().items() if k != "schema"}, "schema None is not 1"),
        ({**_pin(), "backend": "bwrap"}, "must hold exactly"),
        ({k: v for k, v in _pin().items() if k != "source"}, "must hold exactly"),
        ([], "must hold exactly"),
        (_pin(mode="off"), "mode must be one of disabled, preferred, required"),
        (_pin(mode=None), "mode must be one of"),
        (_pin(source="edited"), "source must be one of"),
        (_pin(recorded_at=""), "recorded_at must be a non-empty string"),
        (_pin(recorded_at="x" * 65), "recorded_at must be a non-empty string"),
        (_pin(recorded_at=7), "recorded_at must be a non-empty string"),
    ],
)
def test_a_malformed_record_is_refused(record, needle):
    with pytest.raises(StateError, match=needle):
        SandboxPin.from_dict(record)


def test_the_schema_is_pinned():
    """Bumping it is a deliberate change: a new schema's parser must still read this one."""
    assert PIN_SCHEMA == 1


# -- the engine: a REMOTE run ------------------------------------------------------


def _created(tmp_path, mode: str) -> ControllerEngine:
    """A REMOTE run created under ``mode``, its pin recorded and saved."""
    eng = make_engine(tmp_path / ".autoforge", cfg=_cfg(mode))
    eng.cli_global_flags = ("--state-dir", "sd")
    eng.record_run_configuration()
    eng.save()
    return eng


def _invocation(eng: ControllerEngine, mode: str) -> ControllerEngine:
    """A later command on ``eng``'s run under ``mode``, otherwise the same configuration."""
    provider = ScriptedProvider(None)
    later = ControllerEngine(
        config=_cfg(mode),
        state_dir=eng.paths.state_dir,
        workdir=eng.workdir,
        github=FakeGitHub(),
        providers=ProviderRegistry(overrides={"claude": provider, "opencode": provider}),
    )
    later.cli_global_flags = ()
    later.load()
    return later


def _events(eng: ControllerEngine) -> list[dict]:
    path = eng.paths.logs_dir / eng.state.run_id / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_a_run_pins_the_mode_it_is_created_under(tmp_path):
    eng = _created(tmp_path, SANDBOX_REQUIRED)
    pin = SandboxPin.from_dict(load_state(eng.paths.state_file).sandbox_pin)
    assert (pin.mode, pin.source) == (SANDBOX_REQUIRED, SOURCE_CREATED)


@pytest.mark.parametrize("pinned", [SANDBOX_REQUIRED, SANDBOX_PREFERRED])
@pytest.mark.parametrize("mode", [SANDBOX_DISABLED, SANDBOX_REQUIRED])
def test_a_run_pinned_to_a_removed_mode_is_refused_whatever_the_command_says(
    tmp_path, pinned, mode
):
    """#682: a pin to ``required`` or ``preferred`` names a mode the outer
    sandbox's removal took. Every command on the run is refused with nothing
    written: under ``disabled``, under the pinned mode itself (which only code
    can still set), with ``--accept-config-change`` and in a dry run."""
    eng = _created(tmp_path, pinned)
    before = eng.paths.state_file.read_bytes()
    for accept_change in (False, True):
        for dry_run in (False, True):
            later = _invocation(eng, mode)
            with pytest.raises(ConfigurationError) as exc:
                later.check_run_configuration(
                    ("resume",), accept_change=accept_change, dry_run=dry_run
                )
            assert not isinstance(exc.value, ConfigurationDriftError)
            message = str(exc.value)
            assert f"is pinned to sandbox.mode {pinned} (created " in message
            assert "a mode removed with the outer sandbox (#682)" in message
            assert "'resume' refuses before any phase executes; nothing was written" in message
            assert "--accept-config-change does not apply" in message
            # The restart is spelled for this run, with this process's flags (none here).
            state = later.state
            number = state.current_issue_url.rsplit("/", 1)[-1]
            assert (
                f"'autoforge run --force --epic {state.epic_url} --issue "
                f"{state.current_issue_url}' for a standalone run, or 'autoforge epic archive "
                f"{state.epic_url} {number}' if this state directory is a scheduler "
                "namespace's"
            ) in message
    assert eng.paths.state_file.read_bytes() == before
    assert _events(eng) == []


def test_a_removed_pin_restart_keeps_the_flags_that_selected_the_run(tmp_path):
    """#682 (PR #683 R1): ``run --force`` replaces the checkpoint of the state
    directory it selects, so the restart a refusal names repeats ``--config``
    and ``--state-dir`` as given; ``epic archive`` takes no ``--state-dir``,
    and a scheduler namespace's run is offered only that."""
    eng = _created(tmp_path, SANDBOX_REQUIRED)
    later = _invocation(eng, SANDBOX_DISABLED)
    later.cli_global_flags = ("--config", "my conf.yaml", "--state-dir", "custom/sd")
    state = later.state
    number = state.current_issue_url.rsplit("/", 1)[-1]
    with pytest.raises(ConfigurationError) as exc:
        later.check_run_configuration(("step",))
    message = str(exc.value)
    assert (
        f"'autoforge --config 'my conf.yaml' --state-dir custom/sd run --force --epic "
        f"{state.epic_url} --issue {state.current_issue_url}' for a standalone run"
    ) in message
    assert f"'autoforge --config 'my conf.yaml' epic archive {state.epic_url} {number}'" in message
    later.continue_command = ("--config", "my conf.yaml", "epic", "resume", state.epic_url)
    with pytest.raises(ConfigurationError) as exc:
        later.check_run_configuration(("epic", "resume", state.epic_url))
    message = str(exc.value)
    assert "run --force" not in message
    assert (
        f"'autoforge --config 'my conf.yaml' epic archive {state.epic_url} {number}' releases "
        "the issue for the scheduler"
    ) in message


def test_a_removed_pin_is_refused_before_a_drifted_configuration_is_offered(tmp_path):
    """#682: the run cannot continue, so a profile change beside the pin is not
    offered for acceptance either; nothing is logged."""
    eng = _created(tmp_path, SANDBOX_REQUIRED)
    later = _invocation(eng, SANDBOX_DISABLED)
    later.config.profiles["fix"].model = "opus"
    with pytest.raises(ConfigurationError) as exc:
        later.check_run_configuration(("resume",), accept_change=True)
    assert not isinstance(exc.value, ConfigurationDriftError)
    assert "profiles.fix.model" not in str(exc.value)
    assert _events(later) == []


@pytest.mark.parametrize(
    "source", [SOURCE_CREATED, SOURCE_UPGRADED, SOURCE_STRENGTHENED, SOURCE_ACCEPTED]
)
def test_a_removed_pin_of_every_source_still_loads_and_is_refused(tmp_path, source):
    """#682 changes no protocol: a pin saved under any source still loads, and
    only the engine's check refuses it."""
    eng = _created(tmp_path, SANDBOX_DISABLED)
    eng.state.sandbox_pin = _pin(source=source)
    eng.save()
    assert load_state(eng.paths.state_file).sandbox_pin["mode"] == SANDBOX_REQUIRED
    with pytest.raises(ConfigurationError, match=r"a mode removed with the outer sandbox"):
        _invocation(eng, SANDBOX_DISABLED).check_run_configuration(("step",))


def test_a_disabled_run_passes(tmp_path):
    eng = _created(tmp_path, SANDBOX_DISABLED)
    assert _invocation(eng, SANDBOX_DISABLED).check_run_configuration(("resume",)) == ""


def test_a_run_without_a_pin_is_not_checked_and_pins_its_mode(tmp_path):
    """A run created without a pin (an empty ``sandbox_pin``, which protocol
    23 still loads on purpose, #637) is not checked, and pins its mode."""
    eng = _created(tmp_path, SANDBOX_DISABLED)
    eng.state.sandbox_pin = {}
    eng.save()
    dry = _invocation(eng, SANDBOX_DISABLED).check_run_configuration(("resume",), dry_run=True)
    assert "[dry-run] run " in dry and "has no sandbox pin (it was created without one)" in dry
    assert "without --dry-run this command pins it to sandbox.mode disabled" in dry
    later = _invocation(eng, SANDBOX_DISABLED)
    notice = later.check_run_configuration(("resume",))
    assert "had no sandbox pin (it was created without one)" in notice
    assert "it is pinned to sandbox.mode disabled with its next save" in notice
    later.save()
    saved = SandboxPin.from_dict(load_state(eng.paths.state_file).sandbox_pin)
    assert (saved.mode, saved.source) == (SANDBOX_DISABLED, SOURCE_UPGRADED)
