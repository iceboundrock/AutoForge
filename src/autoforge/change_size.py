"""The size of a change between two commits, as git counts it (#624, ADR 0016 D5).

A pure reading of one ``git diff-tree -r -z -M --raw --numstat`` answer
(:func:`autoforge.materialize.read_diff` runs it): :func:`parse_diff` turns
it into one :class:`ChangedFile` per path, :func:`measure` into a
:class:`ChangeSize`. Nothing here reads git, GitHub or the state.

The measure is a **shadow**: it is recorded and shown, and nothing stops on
it. A budget that stops a run waits for ADR 0011's ``slice-over-budget``
code and for #617's measurements; no threshold is defined here.

What the count keeps apart, so that a later budget does not reward cutting
one coherent change into fragments:

- **Lockfiles** and **generated files**, by name only (:func:`category`).
  Their lines are counted, in totals of their own, and are not part of
  :attr:`ChangeSize.budget_lines`. The names are conventions: a file that is
  generated but not named like one counts as authored, and nothing reads
  ``.gitattributes``, which the candidate could edit.
- **Moves.** Rename detection is on, so a renamed file contributes only the
  lines that changed in it. A rename whose blob is the same object on both
  sides is a move with no content change (:attr:`ChangedFile.unchanged`),
  read from the object ids git names and never inferred from line counts.
- **Binary files.** Git counts no lines for them. They are counted as files,
  in whatever category their name puts them, so a binary lockfile is both a
  lockfile and a binary file, and a renamed binary whose content changed is
  not a move.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

AUTHORED = "authored"
LOCKFILE = "lockfile"
GENERATED = "generated"

# Dependency lockfiles, by file name in any directory, compared in lower case.
LOCKFILE_NAMES = frozenset(
    {
        "uv.lock",
        "poetry.lock",
        "pdm.lock",
        "pipfile.lock",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
        "cargo.lock",
        "go.sum",
        "gemfile.lock",
        "composer.lock",
        "flake.lock",
        "packages.lock.json",
        "gradle.lockfile",
        "podfile.lock",
        "mix.lock",
        "pubspec.lock",
    }
)
# Generated files, by convention: a directory any tool writes whole, or a
# name a generator gives its output.
GENERATED_DIRS = frozenset({"node_modules", "vendor", "dist", "__snapshots__", "__generated__"})
GENERATED_NAME_RE = re.compile(
    r"\.min\.(?:js|css)\Z|\.(?:js|css)\.map\Z|\.snap\Z|_pb2(?:_grpc)?\.pyi?\Z|\.pb\.go\Z"
    r"|\.generated\.[a-z0-9]+\Z|\.g\.dart\Z"
)

_RAW_RE = re.compile(r":[0-7]{6} [0-7]{6} ([0-9a-f]{40,64}) ([0-9a-f]{40,64}) ([A-Z])[0-9]*\Z")
_COUNTS_RE = re.compile(r"(-|[0-9]+)\t(-|[0-9]+)\t(.*)\Z", re.DOTALL)
_TWO_PATHS = frozenset({"R", "C"})


@dataclass(frozen=True)
class ChangedFile:
    """One path of a diff: where it is, how it changed and what git counted.

    ``path`` is the path after the change, or the removed path of a
    deletion; ``old_path`` is set for a rename or copy only. ``added`` and
    ``deleted`` are ``None`` when git counts no lines (a binary file).
    """

    path: str
    old_path: str
    status: str
    added: int | None
    deleted: int | None
    unchanged: bool

    @property
    def binary(self) -> bool:
        return self.added is None or self.deleted is None

    @property
    def paths(self) -> tuple[str, ...]:
        """Every path the change touches: both sides of a rename."""
        return (self.old_path, self.path) if self.old_path else (self.path,)


def parse_diff(text: str) -> tuple[ChangedFile, ...]:
    """The files of one ``diff-tree -r -z -M --raw --numstat`` answer, in git's order.

    The raw entries come first and name each file's object ids and status;
    the numstat entries follow in the same order with the line counts. Text
    that is not that shape, or whose two halves name different files, is a
    ``ValueError``: a diff the controller cannot read is never counted as
    an empty one.
    """
    tokens = text.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    raw: list[tuple[str, str, str, bool]] = []
    position = 0
    while position < len(tokens) and tokens[position].startswith(":"):
        match = _RAW_RE.match(tokens[position])
        if match is None:
            raise ValueError("a raw diff entry is not in git's format")
        old_id, new_id, status = match.groups()
        width = 2 if status in _TWO_PATHS else 1
        names = tokens[position + 1 : position + 1 + width]
        if len(names) != width or not all(names):
            raise ValueError("a raw diff entry names no path")
        old_path, path = (names[0], names[1]) if width == 2 else ("", names[0])
        raw.append((path, old_path, status, status == "R" and old_id == new_id))
        position += 1 + width
    files: list[ChangedFile] = []
    for path, old_path, status, unchanged in raw:
        match = _COUNTS_RE.match(tokens[position]) if position < len(tokens) else None
        if match is None:
            raise ValueError("a numstat entry is missing or not in git's format")
        added, deleted, inline = match.groups()
        if (added == "-") != (deleted == "-"):
            raise ValueError("a numstat entry counts one side of a binary file")
        names = [inline] if inline else tokens[position + 1 : position + 3]
        if names != ([old_path, path] if old_path else [path]):
            raise ValueError("the numstat entries do not name the raw entries' files")
        position += 1 if inline else 3
        files.append(
            ChangedFile(
                path=path,
                old_path=old_path,
                status=status,
                added=None if added == "-" else int(added),
                deleted=None if deleted == "-" else int(deleted),
                unchanged=unchanged,
            )
        )
    if position != len(tokens):
        raise ValueError("the diff holds entries after its last numstat entry")
    return tuple(files)


def is_lockfile(path: str) -> bool:
    return path.lower().rpartition("/")[2] in LOCKFILE_NAMES


def category(path: str) -> str:
    """``lockfile``, ``generated`` or ``authored``, from the path's name alone."""
    lowered = path.lower()
    if is_lockfile(lowered):
        return LOCKFILE
    directories = lowered.split("/")[:-1]
    if GENERATED_DIRS.intersection(directories) or GENERATED_NAME_RE.search(lowered):
        return GENERATED
    return AUTHORED


@dataclass(frozen=True)
class Lines:
    """The files of one category and the text lines git counted in them."""

    files: int = 0
    added: int = 0
    deleted: int = 0


@dataclass(frozen=True)
class ChangeSize:
    """What a diff changes, by category; binary files and moves counted independently.

    Every file is in exactly one of ``authored``, ``lockfiles`` and
    ``generated``. ``binary_files`` and ``moved_files`` count files of any
    category, so neither is a fourth category.
    """

    files: int
    authored: Lines
    lockfiles: Lines
    generated: Lines
    moved_files: int
    binary_files: int

    @property
    def budget_lines(self) -> int:
        """Lines added plus lines deleted in authored files: what a budget would count."""
        return self.authored.added + self.authored.deleted

    def to_dict(self) -> dict[str, int]:
        """Flat integers for a run log line."""
        flat = {"files": self.files, "budget_lines": self.budget_lines}
        for name in ("authored", "lockfiles", "generated"):
            lines: Lines = getattr(self, name)
            flat.update(
                {
                    f"{name}_files": lines.files,
                    f"{name}_added": lines.added,
                    f"{name}_deleted": lines.deleted,
                }
            )
        flat.update({"moved_files": self.moved_files, "binary_files": self.binary_files})
        return flat

    def describe(self) -> str:
        """One sentence for a reader, every number named."""
        parts = [
            f"{self.files} file(s) changed",
            f"authored: {_lines(self.authored)}",
            f"lockfiles: {_lines(self.lockfiles)}",
            f"generated: {_lines(self.generated)}",
            f"{self.moved_files} file(s) moved with no content change",
            f"{self.binary_files} binary file(s), for which git counts no lines",
        ]
        return "; ".join(parts)


def _lines(lines: Lines) -> str:
    return f"{lines.files} file(s), +{lines.added} -{lines.deleted} lines"


def measure(files: Iterable[ChangedFile]) -> ChangeSize:
    """The :class:`ChangeSize` of ``files``. A rename is categorized by its new path."""
    totals = {AUTHORED: [0, 0, 0], LOCKFILE: [0, 0, 0], GENERATED: [0, 0, 0]}
    count = moved = binary = 0
    for changed in files:
        count += 1
        total = totals[category(changed.path)]
        total[0] += 1
        total[1] += changed.added or 0
        total[2] += changed.deleted or 0
        moved += changed.unchanged
        binary += changed.binary
    return ChangeSize(
        files=count,
        authored=Lines(*totals[AUTHORED]),
        lockfiles=Lines(*totals[LOCKFILE]),
        generated=Lines(*totals[GENERATED]),
        moved_files=moved,
        binary_files=binary,
    )
