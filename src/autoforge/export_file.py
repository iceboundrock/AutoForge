"""Writes one new file where the operator asked for it, whole or not at all (#663).

``advise --export-prompt --output FILE`` is the one command that writes to a
path the operator types. The file is made by
:meth:`autoforge.safefs.SafeRoot.create_exclusive`: complete and fsynced
before it has a name, private (0600), and never in place of an existing
entry, a link included. The name is made durable last: when that alone fails,
the whole file stays where it is and the error says so. Its directory is
reached one component at a time from ``/`` or the working directory without
following a symbolic link, is never created, and stays the directory that was
checked.

A runtime directory of AutoForge and a git directory are refused: a file
there could be read as state, a reference or an agent's work. Where the
directory lies is decided on the open descriptor, by the identity of each
directory above it, so another spelling or a bind mount hides nothing.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from .errors import StateError
from .safefs import SafeRoot, UndurableNameError

#: Names that are git's or AutoForge's wherever they stand in the path.
_RESERVED = frozenset({".git", ".autoforge"})


def write_new_file(output: str, data: bytes, *, runtime: Iterable[str | Path] = ()) -> Path:
    """Create ``output`` holding exactly ``data`` and return its absolute path.

    ``runtime`` names the directories in use by this run; one that does not
    exist is skipped. Raises :class:`~autoforge.errors.StateError` for any
    other outcome, with nothing written but in one case: the file was
    published and its directory could not be fsynced. That error says that
    the file is there; it is complete and is not removed.
    """
    parts = [part for part in output.split("/") if part not in ("", ".")]
    if "\0" in output or not parts or output.endswith(("/", "/.")):
        raise _refused(output, "it names no file")
    if ".." in parts:
        raise _refused(output, "it contains '..'; name the directory by its real path")
    try:
        with SafeRoot.open("/" if output.startswith("/") else os.getcwd()) as root:
            directory = root.subroot("/".join(parts[:-1])) if parts[:-1] else root.dup()
        with directory:
            _refuse_reserved(output, directory, parts[-1], runtime)
            directory.create_exclusive(parts[-1], data, mode=0o600)
            return directory.path / parts[-1]
    except UndurableNameError as exc:
        raise StateError(
            f"exported to {output!r}, but a crash of this machine could still lose the file: "
            f"{exc}. The file is there and complete; a new export needs another name"
        ) from exc
    except FileExistsError:
        raise _refused(
            output, "it already exists, and an export never replaces anything; name a new file"
        ) from None
    except FileNotFoundError:
        raise _refused(output, "its directory does not exist, and is not created") from None
    except OSError as exc:
        raise _refused(output, f"its directory cannot be checked ({exc.strerror})") from exc


def _refused(output: str, why: str) -> StateError:
    return StateError(f"cannot export to {output!r}: {why}. Nothing was written")


def _refuse_reserved(
    output: str, directory: SafeRoot, name: str, runtime: Iterable[str | Path]
) -> None:
    folded = [part.casefold() for part in (*directory.path.parts, name)]
    if _RESERVED & set(folded) or folded[-1].startswith(".git"):
        raise _refused(output, "it is a name of git's or in AutoForge's runtime directory")
    used = set()
    for path in runtime:
        try:
            found = os.stat(path)
        except OSError:
            continue
        used.add((found.st_dev, found.st_ino))
    step, below = ".", None
    while True:
        found = os.stat(step, dir_fd=directory.fd)
        identity = (found.st_dev, found.st_ino)
        if identity == below:  # the parent of the root is the root
            return
        if identity in used:
            raise _refused(output, "it is inside a directory AutoForge uses for its runs")
        if all(_exists(f"{step}/{entry}", directory.fd) for entry in ("HEAD", "objects", "refs")):
            raise _refused(output, "it is inside a git directory")
        step, below = f"{step}/..", identity


def _exists(path: str, dir_fd: int) -> bool:
    try:
        os.stat(path, dir_fd=dir_fd)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True
