"""The strict field checks of the records the controller persists (audit F9, #576).

A record read back after a crash decides what is sent next, so its loader
takes exactly the fields it wrote, at their types and within their bounds, and
refuses anything else with a :class:`~autoforge.errors.StateError` naming the
field. Each loader used to carry its own copy of these checks, and two of them
*returned* the error for the caller to raise, so a check whose caller left out
``raise`` would have refused nothing. Here every refusal is raised by
:func:`fail`, which cannot return: a caller has nothing to forget.

``what`` names the field, as the message should. A loader whose checks word
their refusals in their own way (``auto_recovery``, ``delivered_result``) still
refuses through :func:`fail`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import NoReturn

from .errors import StateError


def fail(what: str, message: str) -> NoReturn:
    """Refuse the record: ``what`` is the field, ``message`` what is wrong with it.

    The error stands alone: inside an ``except`` it is not chained to the
    lookup or parse error that revealed the bad value.
    """
    raise StateError(f"{what} {message}") from None


def exact(raw: object, keys: Iterable[str], what: str, optional: Sequence[str] = ()) -> dict:
    """``raw``, an object holding every one of ``keys`` and nothing else but ``optional``."""
    if not isinstance(raw, dict):
        fail(what, f"must be an object, got {type(raw).__name__}")
    wanted = tuple(keys)
    unknown = sorted(str(k) for k in raw if k not in wanted and k not in optional)
    if unknown:
        fail(what, f"has unknown key(s) {unknown}")
    missing = [k for k in wanted if k not in raw]
    if missing:
        fail(what, f"is missing key(s) {missing}")
    return raw


def string(value: object, what: str, max_chars: int) -> str:
    """``value``, a string of at most ``max_chars`` characters."""
    if not isinstance(value, str):
        fail(what, f"must be a string, got {type(value).__name__}")
    if len(value) > max_chars:
        fail(what, f"is {len(value)} characters, over its bound of {max_chars}")
    return value


def integer(value: object, what: str, minimum: int = 0, maximum: int | None = None) -> int:
    """``value``, an integer (a boolean is none) from ``minimum`` to ``maximum``."""
    if not isinstance(value, int) or isinstance(value, bool):
        fail(what, f"must be an integer, got {type(value).__name__}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f">= {minimum}" if maximum is None else f"in [{minimum}, {maximum}]"
        fail(what, f"must be {bound}, got {value}")
    return value


def boolean(value: object, what: str) -> bool:
    """``value``, ``true`` or ``false`` and nothing that merely tests as one."""
    if not isinstance(value, bool):
        fail(what, f"must be a boolean, got {type(value).__name__}")
    return value
