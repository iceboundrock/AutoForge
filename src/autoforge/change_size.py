"""A candidate's changed-lines count, the shadow budget's measure (#624, ADR 0016 D5).

What the controller measures of a slice's size, from ``git diff-tree
--numstat -z -M`` between the slice's base and the candidate
(:func:`autoforge.materialize.diff_numstat`), and nothing more. It is a
fact shown to REVIEW and FIX, written into the PR's verification section
and recorded in the run log for #617's scorecard. It stops nothing: no
threshold is set here, and a budget becomes a stop only once ADR 0011 has
its code (``slice-over-budget``) and #617 has measured it (ADR 0016 D5).

The count does not reward cutting one coherent change into fragments, so
three kinds of change are counted apart from the reviewable lines:

- **lockfiles** (``uv.lock``, ``package-lock.json``, ``go.sum``, ...), by
  file name;
- **generated files** (``*.min.js``, ``*_pb2.py``, ``*.pb.go``, ...), by
  a fixed list of name patterns: the candidate's own ``.gitattributes`` is
  not read, so the candidate cannot declare its code generated;
- **moves**: git's rename detection pairs a moved file with its source,
  and only the lines the move changed are counted. A move that changed
  nothing counts no line.

A binary file has no line count and is counted as a file. Pure: no git, no
I/O; a malformed listing is a :class:`ValueError` for the caller to report.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from fnmatch import fnmatchcase
from posixpath import basename


class Category(Enum):
    """How a changed file's lines are counted."""

    COUNTED = "counted"
    LOCKFILE = "lockfile"
    GENERATED = "generated"
    BINARY = "binary"


# Lockfiles by file name: a dependency manager writes them whole.
LOCKFILE_NAMES = frozenset(
    {
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "pdm.lock",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lockb",
        "bun.lock",
        "Cargo.lock",
        "go.sum",
        "Gemfile.lock",
        "composer.lock",
        "flake.lock",
        "mix.lock",
        "pubspec.lock",
        "Podfile.lock",
        "Package.resolved",
        "packages.lock.json",
        "gradle.lockfile",
    }
)

# Generated files by name pattern, matched against the file name.
GENERATED_PATTERNS = (
    "*.min.js",
    "*.min.css",
    "*.js.map",
    "*.css.map",
    "*_pb2.py",
    "*_pb2.pyi",
    "*_pb2_grpc.py",
    "*.pb.go",
    "*.pb.cc",
    "*.pb.h",
    "*.g.dart",
    "*.freezed.dart",
    "*.generated.*",
)


def category_of(path: str, binary: bool = False) -> Category:
    """How ``path``'s lines are counted; a binary file is :attr:`Category.BINARY`."""
    name = basename(path)
    if name in LOCKFILE_NAMES:
        return Category.LOCKFILE
    if any(fnmatchcase(name, pattern) for pattern in GENERATED_PATTERNS):
        return Category.GENERATED
    return Category.BINARY if binary else Category.COUNTED


@dataclass(frozen=True)
class ChangedFile:
    """One entry of the listing: ``old_path`` is a rename's source, else ``""``.

    ``added`` and ``deleted`` are ``None`` for a binary file.
    """

    path: str
    old_path: str
    added: int | None
    deleted: int | None
    category: Category

    @property
    def lines(self) -> int:
        return (self.added or 0) + (self.deleted or 0)

    @property
    def moved(self) -> bool:
        return bool(self.old_path)


def _count(field: str) -> int | None:
    if field == "-":
        return None
    if not field.isdigit():
        raise ValueError(f"a numstat count is {field!r}, not a number or '-'")
    return int(field)


def parse_numstat(raw: str) -> tuple[ChangedFile, ...]:
    """The entries of ``git diff-tree -r -z --numstat -M`` output, in its order.

    An entry is ``<added>\\t<deleted>\\t<path>\\0``, or for a rename
    ``<added>\\t<deleted>\\t\\0<source>\\0<destination>\\0``; ``-`` counts
    are a binary file's. Anything else is a :class:`ValueError`.
    """
    fields = raw.split("\0")
    if fields and fields[-1] == "":
        fields.pop()
    found: list[ChangedFile] = []
    i = 0
    while i < len(fields):
        head = fields[i].split("\t", 2)
        if len(head) != 3:
            raise ValueError(f"a numstat entry is {fields[i][:200]!r}")
        added, deleted = _count(head[0]), _count(head[1])
        if (added is None) != (deleted is None):
            raise ValueError(f"a numstat entry counts {head[0]!r} and {head[1]!r}")
        if head[2]:
            old, path, i = "", head[2], i + 1
        elif i + 2 < len(fields):
            old, path, i = fields[i + 1], fields[i + 2], i + 3
        else:
            raise ValueError("a rename's numstat entry ends before its two paths")
        if not path or (head[2] == "" and not old):
            raise ValueError("a numstat entry names an empty path")
        found.append(ChangedFile(path, old, added, deleted, category_of(path, added is None)))
    return tuple(found)


@dataclass(frozen=True)
class ChangeSize:
    """What a slice changed, counted (ADR 0016 D5): the shadow budget's measure."""

    files: tuple[ChangedFile, ...]

    def _lines(self, category: Category) -> int:
        return sum(f.lines for f in self.files if f.category is category)

    @property
    def added(self) -> int:
        """Lines added in counted files."""
        return sum(f.added or 0 for f in self.files if f.category is Category.COUNTED)

    @property
    def deleted(self) -> int:
        """Lines deleted in counted files."""
        return sum(f.deleted or 0 for f in self.files if f.category is Category.COUNTED)

    @property
    def counted(self) -> int:
        """The changed lines the budget counts: added plus deleted, in counted files."""
        return self.added + self.deleted

    @property
    def lockfile_lines(self) -> int:
        return self._lines(Category.LOCKFILE)

    @property
    def generated_lines(self) -> int:
        return self._lines(Category.GENERATED)

    @property
    def binary_files(self) -> int:
        return sum(1 for f in self.files if f.category is Category.BINARY)

    @property
    def moved_files(self) -> int:
        return sum(1 for f in self.files if f.moved)

    @property
    def pure_moves(self) -> int:
        """Moves that changed no line."""
        return sum(1 for f in self.files if f.moved and f.lines == 0)

    def paths(self) -> tuple[str, ...]:
        """Every path the change touches: both ends of a move, each once, sorted."""
        return tuple(sorted({p for f in self.files for p in (f.path, f.old_path) if p}))

    def text(self) -> str:
        """One line of facts, the counted lines first."""
        parts = [
            f"{len(self.files)} file(s) changed",
            f"{self.counted} counted line(s) (+{self.added} / -{self.deleted})",
        ]
        if self.lockfile_lines:
            parts.append(f"{self.lockfile_lines} lockfile line(s) not counted")
        if self.generated_lines:
            parts.append(f"{self.generated_lines} generated line(s) not counted")
        if self.moved_files:
            parts.append(
                f"{self.moved_files} moved file(s), {self.pure_moves} of them unchanged, "
                "counted by their changed lines only"
            )
        if self.binary_files:
            parts.append(f"{self.binary_files} binary file(s) without a line count")
        return "; ".join(parts)

    def to_dict(self) -> dict[str, int]:
        """The run log's record of the measure (#617 reads it; never state)."""
        return {
            "files": len(self.files),
            "counted_lines": self.counted,
            "added": self.added,
            "deleted": self.deleted,
            "lockfile_lines": self.lockfile_lines,
            "generated_lines": self.generated_lines,
            "moved_files": self.moved_files,
            "pure_moves": self.pure_moves,
            "binary_files": self.binary_files,
        }
