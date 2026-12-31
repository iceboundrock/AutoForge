"""What the controller relies on, compared around each agent launch (#682).

An agent runs as the operator, so nothing keeps it from writing the files
the controller decides by. This module detects that; it prevents nothing. A
:class:`RecordWatch` reads the set right before an adapter runs its CLI and
right after, and :func:`record_changes` names what differs. Any difference
is a stop (``BLOCKED``, ``record-drift``), as a checkout that moved is.

**The set:**

- the run's ``state.json``, which also holds the effect journal;
- the configuration file the command was given;
- every local branch (``refs/heads/*``) there was when the invocation began,
  but the one the operator's checkout is on, whose move is the checkout's
  own (``checkout-drift``);
- the worktree registry: which working tree and common dir each entry
  ``<common>/worktrees/<id>`` names.

**Why nothing of the controller's own is excluded.** The controller writes
none of these while the adapter runs: the attempt is saved before the first
reading, and the reply it may keep (#479), the strict import and every
effect come after the second. What it does write during a launch (the run
log's step directory) is not in the set, and neither is a scheduler's
``claim.json``, which the scheduler writes beside a running worker. One
other writer is legitimate: beside a scheduler's worker, another issue's
worker may register its own worktree, so an entry that *appears* is accepted
when the worker's own predicate says it is one of those (``sibling``;
:func:`autoforge.worker.sibling_worktree`).

**Branches the agent makes.** The prompts forbid them, and a candidate on one
is refused and corrected (the agent detaches and reports again), so a branch
that was not there when the invocation began is no record the controller
relied on: it may appear, move or go, in that launch or in a correction.

**What it does not see:** a change undone before the launch ended (the
comparison is of contents, and the controller reads none of these files in
between); a launch the controller did not outlive, or that ``Ctrl-C`` ended,
since the first reading is held in memory; a process that outlives its
launch; new content of the same size in a configuration file past
:data:`MAX_WATCHED_BYTES`; and what is outside the set. The operator's ``gh`` and git
configuration are outside it on purpose: ``gh`` and the operator's other
tools rewrite them in ordinary use, which would stop runs nobody touched.

Reads only, and decides nothing: the engine owns the stop.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from .agent_worktree import registry_pointers
from .errors import AutoForgeError, RecordDriftError, VerificationError
from .git_workspace import GitWorkspace
from .redaction import quoted
from .safefs import SafeRoot

_Result = TypeVar("_Result")

ABSENT = "absent"

# How many changes a reason spells out; the rest are counted.
MAX_NAMED_CHANGES = 6
_READ_CHUNK_BYTES = 1024 * 1024
# A watched file is a small document. One past this is recorded by its size
# alone, so a file grown to fill a disk is never read whole.
MAX_WATCHED_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class Records:
    """One reading of the set: each item's name to a fact that two readings compare."""

    files: Mapping[str, str]
    checked_out: str
    branches: Mapping[str, str]
    worktrees: Mapping[str, tuple[str, str]]


def _content(fd: int) -> str:
    """What the open file holds: its digest, or its size past the bound."""
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        return "not a regular file"
    if st.st_size > MAX_WATCHED_BYTES:
        return f"{st.st_size} bytes"
    digest = hashlib.sha256()
    while chunk := os.read(fd, _READ_CHUNK_BYTES):
        digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def file_fact(name: str | Path, *, dir_fd: int | None = None, follow: bool = False) -> str:
    """What is at ``name``: absent, a link, another file type, or the content's digest.

    ``follow`` is for the operator's configuration file alone, which may be a
    link of their own; a record of the controller's never is. A FIFO is
    opened without waiting for its writer. A file that cannot be read is a
    :class:`VerificationError`, never a fact.
    """
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | (0 if follow else os.O_NOFOLLOW)
    try:
        fd = os.open(name, flags, dir_fd=dir_fd)
    except FileNotFoundError:
        return ABSENT
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return "a link"
        if exc.errno == errno.ENXIO:
            return "not a regular file"  # a socket
        raise VerificationError(f"{name} cannot be read ({exc.strerror})") from exc
    try:
        return _content(fd)
    except OSError as exc:
        raise VerificationError(f"{name} cannot be read ({exc.strerror})") from exc
    finally:
        os.close(fd)


@dataclass
class RecordWatch:
    """The set one invocation's launches are watched by, and how each part is read.

    ``state_root`` is the engine's held state directory, asked again for each
    reading, so a directory put in its place is refused rather than read.
    ``config_file`` is the operator's ("" for the built-in defaults).
    ``sibling`` says whether a working tree's root is one another worker
    creates; ``None`` when there are no other workers. ``unblock`` and
    ``resume`` are the commands a reason ends with.
    """

    workspace: GitWorkspace
    state_root: Callable[[], SafeRoot]
    state_name: str
    unblock: str
    resume: str
    config_file: str = ""
    sibling: Callable[[Path], bool] | None = None
    # The branches of the first reading; a later one is an agent's.
    _branches: frozenset[str] | None = field(default=None, init=False, repr=False)

    def launch(
        self, phase: str, launch: Callable[[], _Result]
    ) -> tuple[_Result, RecordDriftError | None]:
        """``launch()``, and the stop owed when a record changed during it.

        Called with nothing but the CLI's run inside ``launch``, so the two
        readings are the last thing before it and the first after. A launch
        that raised is compared too, whatever it raised (an interrupt
        excepted), and a change then replaces its error.
        """
        before = self.read()

        def drift(outcome: str) -> RecordDriftError | None:
            changes = self.changes(before)
            if not changes:
                return None
            return RecordDriftError(
                record_drift_reason(phase, changes, outcome, self.unblock, self.resume)
            )

        try:
            result = launch()
        except Exception as exc:
            found = drift(f"The launch itself ended with {type(exc).__name__}: {exc}")
            if found is not None:
                raise found from exc
            raise
        return result, drift("The launch's result was neither read nor applied")

    def read(self) -> Records:
        """The set as it is now; a part that cannot be read is an :class:`AutoForgeError`."""
        root = self.state_root()
        files = {
            f"the run's {root.path / self.state_name}": file_fact(self.state_name, dir_fd=root.fd)
        }
        if self.config_file:
            files[f"the configuration file {self.config_file}"] = file_fact(
                self.config_file, follow=True
            )
        branches = self.workspace.branches()
        if self._branches is None:
            self._branches = frozenset(branches)
        return Records(
            files=files,
            checked_out=self.workspace.branch(),
            branches={name: at for name, at in branches.items() if name in self._branches},
            worktrees=registry_pointers(self.workspace.git_dirs()[-1]),
        )

    def changes(self, before: Records) -> str:
        """What changed since ``before``, for a reason; "" when nothing did.

        A set that was read before the launch and cannot be read after it is
        a change too: whatever made it unreadable happened in between.
        """
        try:
            now = self.read()
        except (AutoForgeError, OSError) as exc:
            return f"they could be read before the launch and cannot be now ({exc})"
        return named(record_changes(before, now, sibling=self.sibling))


def _file_changes(before: Mapping[str, str], now: Mapping[str, str]) -> Iterable[str]:
    for name, was in before.items():
        fact = now.get(name, ABSENT)
        if fact == was:
            continue
        if was == ABSENT:
            yield f"{name} appeared"
        elif fact == ABSENT:
            yield f"{name} was removed"
        elif fact.startswith("sha256:"):
            yield f"{name} was rewritten"
        else:
            yield f"{name} was replaced ({fact})"


def _branch_changes(
    before: Mapping[str, str], now: Mapping[str, str], checked_out: str
) -> Iterable[str]:
    for name in sorted((before.keys() | now.keys()) - {checked_out}):
        was, value = before.get(name), now.get(name)
        if was == value:
            continue
        shown = f"the local branch {quoted(name)}"
        if value is None:
            yield f"{shown} was deleted (it was at {quoted(was)})"
        else:
            yield f"{shown} moved from {quoted(was)} to {quoted(value)}"


def _worktree_changes(
    before: Mapping[str, tuple[str, str]],
    now: Mapping[str, tuple[str, str]],
    sibling: Callable[[Path], bool] | None,
) -> Iterable[str]:
    for name in sorted(before.keys() | now.keys()):
        was, value = before.get(name), now.get(name)
        if was == value:
            continue
        shown = f"the worktree registry's entry {quoted(name)}"
        if value is None:
            yield f"{shown} was removed (it named {quoted(was[0] if was else '')})"
        elif was is None:
            if sibling is not None and sibling(Path(value[0])):
                continue  # another issue's worker created its worktree
            yield f"{shown} appeared, naming {quoted(value[0])}"
        else:
            yield f"{shown} was rewritten"


def record_changes(
    before: Records, now: Records, *, sibling: Callable[[Path], bool] | None = None
) -> list[str]:
    """Each difference between two readings, in words, files first."""
    return [
        *_file_changes(before.files, now.files),
        *_branch_changes(before.branches, now.branches, before.checked_out),
        *_worktree_changes(before.worktrees, now.worktrees, sibling),
    ]


def named(changes: list[str]) -> str:
    """``changes`` as one clause, the first few spelled out and the rest counted."""
    shown = changes[:MAX_NAMED_CHANGES]
    if len(changes) > len(shown):
        shown.append(f"{len(changes) - len(shown)} more")
    return "; ".join(shown)


def record_drift_reason(phase: str, changes: str, outcome: str, unblock: str, resume: str) -> str:
    """The block reason: what changed, what became of the launch, and what to run next."""
    return (
        f"records the controller relies on changed while the {phase} agent ran: {changes}. "
        "The controller writes none of them during a launch and cannot tell an agent's change "
        "from an operator's. Nothing was rolled back, except that saving this stop replaces "
        f"state.json with the state the controller held. {outcome}.\n"
        f"  unblock:   {unblock}\n"
        f"  resume:    {resume}\n"
        "Inspect and repair what is named above before you run either: the next command reads "
        "the configuration file as it is now, and takes branches and worktrees as it finds them."
    )


def checkout_drift(before: tuple[str, str], now: tuple[str, str]) -> str:
    """How the operator's checkout (its HEAD and branch) moved between two readings, or ""."""
    (head, branch), (now_head, now_branch) = before, now
    drift: list[str] = []
    if now_head != head:
        drift.append(f"HEAD moved from {head[:12] or '(unborn)'} to {now_head[:12] or '(unborn)'}")
    if now_branch != branch:
        drift.append(
            f"the checked-out branch changed from {branch or '(detached HEAD)'} to "
            f"{now_branch or '(detached HEAD)'}"
        )
    return " and ".join(drift)


def checkout_drift_reason(
    phase: str,
    drift: str,
    outcome: str,
    *,
    checkout: str,
    worktree: str,
    unblock: str,
    resume: str,
) -> str:
    """The block reason for a checkout that moved: what moved, and what to run next.

    A BLOCKED run is not resumed (``resume`` refuses a terminal phase), so
    "inspect, then 'resume'" would be wrong here (#189): a run leaves BLOCKED
    through ``unblock``, which re-inspects GitHub and re-enters a phase, and
    then resumes.
    """
    return (
        f"the checkout the controller is run from ({checkout}) moved "
        f"while {phase} ran: {drift}. Agents work only in the per-issue worktree "
        f"({worktree}); the controller never commits to, checks out, "
        "resets or switches branches in the checkout it is run from and requires the "
        "same of the agents it launches, because it cannot tell an agent's commit from "
        "an operator's. Nothing was rolled back -- the controller never undoes a git "
        f"operation it did not perform. {outcome}.\n"
        f"  checkout:  {checkout}\n"
        f"  unblock:   {unblock}\n"
        f"  resume:    {resume}\n"
        "Inspect the checkout and the agent's GitHub work first: 'unblock' re-inspects "
        "GitHub and re-enters a phase, and only then does 'resume' continue the run."
    )
