"""The outer sandbox's mode a run is pinned to across its commands (#280).

Why this module exists
----------------------

Every command reads the configuration again, and ``sandbox.mode`` used to
be read at the step that used it: a run started under ``required`` resumed
under ``disabled`` with no notice (ADR 0005 D12.3 and D15.3 before #280).
Two things made that a hole rather than a convenience. A command run
without ``--config`` falls back to the built-in default, ``disabled``. And
a configuration file a sandboxed agent could rewrite let it switch the
sandbox off for every later launch, while the controller's own GitHub
command and ``doctor``'s agent checks ran on what the file said. The
placement rule (:func:`autoforge.sandbox_policy.config_file_problem`)
keeps such a file out of every tree a launch writes; this pin makes a
weaker mode, however it came about, a decision the operator takes in the
open.

The rule since the outer sandbox's removal (#682)
--------------------------------------------------

A configuration can name only ``disabled`` now, so every new run pins it.
A run pinned to ``required`` or ``preferred`` is refused by every ``step``,
``resume`` and ``unblock``, and by a scheduler's worker, in every phase and
before anything else they do with the run (:func:`removed_mode_refusal`),
whatever the command says: continuing under ``disabled`` would be the downgrade this
module exists to keep from happening unseen, and no configuration can
restore the pinned mode. The loader still reads every mode and every
source, so such a run is shown and abandoned, and no protocol changes. The
rest of this section is the rule as #280 made it; its downgrade and
strengthen branches can no longer be reached from a configuration file.

A run records the mode it is created under (``state.sandbox_pin``). Each
``step``, ``resume`` and ``unblock``, and a scheduler worker resuming an
issue, compares the mode it would run under with the pin before any phase
executes (:meth:`autoforge.engine.ControllerEngine.check_run_configuration`):

- **weaker:** refused, with nothing written, unless the operator passes
  ``--accept-config-change``; the change is then written to the run log
  first, and the run is pinned to the weaker mode (``accepted``);
- **stronger:** the run is pinned to it (``strengthened``) with the
  command's next save, so going back is a downgrade like any other;
- **as strong:** nothing changes.

Strength is what a launch of the run gets (:func:`mode_strength`):
``disabled`` is logical isolation only, and ``required`` never runs a launch
unenforced, which is also what ``preferred`` does (ADR 0005 D12.2, ADR 0009
D7). ``required`` and ``preferred`` are therefore one strength, and moving
between them changes nothing.

The pin holds configuration, never enforcement. Whether a launch ran inside
the sandbox stays the run log's (ADR 0005 D16.1), and the host's capability
may change between commands without touching the pin: under ``required``
an incapable host is refused at the gate, as before.

It sits beside the run's recorded configuration rather than inside it. The
recorded configuration refuses any schema but its own; the pin refuses only
a weaker mode, and it must load in every run created before it existed.

The record
----------

``{"schema": 1, "mode": ..., "source": ..., "recorded_at": ...}``, or
``{}`` for a run created without one: such a run is not checked, and its
first ``step``, ``resume`` or ``unblock`` pins the mode it runs under
(``upgraded``), saved with that command's next save. ``run`` and a
scheduler's worker pin every run they create before its first save; the
empty record stays loadable because the engine's run creation does not
require the pin (#637).

A later sandbox fact (the backend of a REMOTE run, #273) is added to this
record under a new schema whose parser still reads schema 1, the new fact
absent and pinned by the next command (``upgraded``), so that a run created
before it stays loadable. That is the rule a fact added here follows; a
schema the parser does not know is refused.
"""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .config import SANDBOX_MODES, SANDBOX_PREFERRED, SANDBOX_REMOVED_MODES, SANDBOX_REQUIRED
from .errors import ConfigurationError, StateError

if TYPE_CHECKING:
    from .state import AutoForgeState

#: Schema of the persisted pin. A sandbox fact added later takes a new
#: schema whose parser also reads this one (see "The record" above).
PIN_SCHEMA = 1

#: How the pin came to be: ``created`` by ``run`` (or a scheduler's worker);
#: ``upgraded`` by the first command that found a run without one;
#: ``strengthened`` by a command under a stronger mode;
#: ``accepted`` by an operator's ``--accept-config-change`` under a weaker one.
SOURCE_CREATED = "created"
SOURCE_UPGRADED = "upgraded"
SOURCE_STRENGTHENED = "strengthened"
SOURCE_ACCEPTED = "accepted"
SOURCES = (SOURCE_CREATED, SOURCE_UPGRADED, SOURCE_STRENGTHENED, SOURCE_ACCEPTED)

#: What a refusal, a notice and the run log call the pinned value.
MODE_KEY = "sandbox.mode"

_RECORD_KEYS = ("schema", "mode", "source", "recorded_at")
_MAX_TIMESTAMP_CHARS = 64


def mode_strength(mode: str) -> int:
    """What ``mode`` gives a launch of the run, as an order.

    0: logical isolation only (``disabled``). 1: never run unenforced
    (``required``, and ``preferred``, which means ``required``: ADR 0005
    D12.2, ADR 0009 D7).
    """
    if mode in (SANDBOX_REQUIRED, SANDBOX_PREFERRED):
        return 1
    return 0


@dataclass(frozen=True)
class SandboxPin:
    """The mode a run is pinned to, and where and when that was decided."""

    mode: str
    source: str
    recorded_at: str

    def direction(self, mode: str) -> int:
        """-1 when ``mode`` is weaker than the pin, 1 when stronger, 0 when as strong."""
        now, pinned = mode_strength(mode), mode_strength(self.mode)
        return (now > pinned) - (now < pinned)

    @property
    def removed(self) -> bool:
        """The pin names a mode the outer sandbox's removal took (#682)."""
        return self.mode in SANDBOX_REMOVED_MODES

    def describe(self) -> str:
        """The pin as ``status`` and a refusal show it."""
        return f"{self.mode} ({self.source} {self.recorded_at})"

    def to_dict(self) -> dict:
        return {
            "schema": PIN_SCHEMA,
            "mode": self.mode,
            "source": self.source,
            "recorded_at": self.recorded_at,
        }

    def persisted(self) -> dict:
        """:meth:`to_dict`, for the state file: ConfigurationError unless :meth:`from_dict`
        reads it back, so no pin that would make the run unloadable is written."""
        data = self.to_dict()
        try:
            SandboxPin.from_dict(data)
        except StateError as exc:
            raise ConfigurationError(
                f"{exc}: a run pins its sandbox.mode in its state file, which could not be "
                "loaded again otherwise (#280)"
            ) from None
        return data

    @classmethod
    def from_dict(cls, data: Any) -> SandboxPin:
        """Parse a persisted pin strictly; StateError on any other shape."""
        if isinstance(data, dict) and data.get("schema") != PIN_SCHEMA:
            raise StateError(
                f"schema {data.get('schema')!r:.40} is not {PIN_SCHEMA}, the one this "
                "controller reads"
            )
        if not isinstance(data, dict) or sorted(data) != sorted(_RECORD_KEYS):
            raise StateError(f"the sandbox pin must hold exactly {', '.join(_RECORD_KEYS)}")
        mode, source, at = data["mode"], data["source"], data["recorded_at"]
        if mode not in SANDBOX_MODES:
            raise StateError(f"mode must be one of {', '.join(SANDBOX_MODES)}")
        if source not in SOURCES:
            raise StateError(f"source must be one of {', '.join(SOURCES)}")
        if not isinstance(at, str) or not at or len(at) > _MAX_TIMESTAMP_CHARS:
            raise StateError(
                f"recorded_at must be a non-empty string of at most {_MAX_TIMESTAMP_CHARS} "
                "characters"
            )
        return cls(mode=mode, source=source, recorded_at=at)


def removed_pin(state: AutoForgeState) -> SandboxPin | None:
    """``state``'s pin when it names a mode the outer sandbox's removal took (#682), else None.

    The one test of a run no command continues: what refuses such a run
    (:func:`refuse_removed_pin`) and what advises about it (the stop's routes,
    ``status``'s recovery package, ``epic status``) all ask it, so advice cannot
    name a command that refuses.
    """
    if not state.sandbox_pin:
        return None
    pin = SandboxPin.from_dict(state.sandbox_pin)
    return pin if pin.removed else None


def removed_mode_refusal(pin: SandboxPin, run_id: str, words: Sequence[str], restart: str) -> str:
    """Why ``words`` refuses a run pinned to a mode the outer sandbox's removal took (#682).

    No configuration can name the mode any more, and continuing under
    ``disabled`` would give the run's later launches less containment than
    its earlier ones without the decision this module exists for, so
    ``--accept-config-change`` does not apply: the run is abandoned.
    ``restart`` says how (:func:`restart_command`).
    """
    command = " ".join(words[: 2 if words[0] == "epic" else 1]) if words else "this command"
    return (
        f"run {run_id} is pinned to sandbox.mode {pin.describe()}, a mode removed with the "
        f"outer sandbox (#682), so '{command}' refuses before any phase executes; nothing "
        "was written, and --accept-config-change does not apply. Abandon the run and start "
        f"a new one: {restart}. The run's pull request and branch on GitHub are left as "
        "they are."
    )


def restart_command(state: AutoForgeState, cli_flags: Sequence[str], *, scheduler: bool) -> str:
    """How the operator abandons ``state``'s run for a new one, each command quoted for a shell.

    ``cli_flags`` are the global flags this process was given, as typed
    (:attr:`autoforge.engine.ControllerEngine.cli_global_flags`, #189). A
    scheduler namespace's run (``scheduler``) is released by ``epic
    archive``, which takes ``--config`` but no ``--state-dir``. Any other run
    is replaced by ``run --force`` with every flag: ``--force`` replaces the
    checkpoint of the state directory it selects, so a command without the
    ``--state-dir`` or ``--config`` that selected this run would replace
    another run and leave this one. A standalone command does not know
    whether its state directory is a namespace's, so it names both.
    """
    epic = state.epic_url or "<EPIC_URL>"
    issue = state.current_issue_url or "<ISSUE_URL>"
    number = issue.rstrip("/").rsplit("/", 1)[-1]
    flags = list(cli_flags)
    if "--state-dir" in flags:
        at = flags.index("--state-dir")
        del flags[at : at + 2]
    archive = shlex.join(["autoforge", *flags, "epic", "archive", epic, number])
    if scheduler:
        return f"'{archive}' releases the issue for the scheduler"
    run = shlex.join(["autoforge", *cli_flags, "run", "--force", "--epic", epic, "--issue", issue])
    return (
        f"'{run}' for a standalone run, or '{archive}' if this state directory is a "
        "scheduler namespace's"
    )


def refuse_removed_pin(
    state: AutoForgeState, words: Sequence[str], cli_flags: Sequence[str], *, scheduler: bool
) -> None:
    """ConfigurationError when ``state``'s run is pinned to a removed ``sandbox.mode`` (#682).

    ``step``, ``resume``, ``unblock`` and ``rebind-epic`` call it right after they load the
    run, in a dry run too and before any phase-specific answer (a held
    ``READY_FOR_MERGE``, a terminal phase), so no command reports success
    for, or names, a continuation that must be refused; a scheduler's worker
    calls it in every phase, ``epic recheck`` before it reads the PR, and
    :meth:`autoforge.engine.ControllerEngine.check_run_configuration` for
    every other caller. Reads ``state`` only; writes nothing.
    """
    pin = removed_pin(state)
    if pin is not None:
        restart = restart_command(state, cli_flags, scheduler=scheduler)
        raise ConfigurationError(removed_mode_refusal(pin, state.run_id, words, restart))
