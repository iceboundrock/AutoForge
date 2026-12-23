"""Named points of a step at which a test may stop, watch or race the controller (#576).

The crash tests are the evidence for ADR 0004's effect order and for recovery:
each one ends the process, or lets someone else write, at one place between two
durable steps. They used to name that place by replacing a private method of
``ControllerEngine``, which says nothing once the method's caller moves (audit
F1). A place that matters is named here instead, and the engine announces it
through the one hook it was constructed with
(``ControllerEngine(crash_point=...)``).

The hook is told what was reached and returns nothing, so it can raise, record
or change the world outside. It cannot skip, repeat or replace the durable step
beside it: unlike a replaced method, it is never the code that saves. The
controller itself runs with :func:`no_crash`; no module of the package passes
another.

Code that leaves ``ControllerEngine`` takes its points with it
(ADR 0016 §8, A2): ``tests/test_engine_seams.py`` drives a step to every member
of :class:`CrashPoint` and fails when one is no longer reached.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum

from .effects import EffectRecord


class CrashPoint(StrEnum):
    """Where a step is, between two durable steps."""

    # A record moves to a new stage (ADR 0004 D4.1). Before: the state, in
    # memory and on disk, still holds the stage before it. After: the move is
    # on disk, and what the record allows next has not begun.
    EFFECT_UNSAVED = "effect-unsaved"
    EFFECT_SAVED = "effect-saved"
    # A phase's plan is on disk and its completion is about to start, in the
    # step that saved it and in every later one that finds it.
    ANALYZE_COMPLETION = "analyze-completion"
    REVIEW_COMPLETION = "review-completion"
    FIX_COMPLETION = "fix-completion"


# The point reached, and the record that moves (``None`` at a completion).
CrashHook = Callable[[CrashPoint, EffectRecord | None], None]


def no_crash(point: CrashPoint, record: EffectRecord | None = None) -> None:
    """The controller's own hook: nothing happens at any point."""
