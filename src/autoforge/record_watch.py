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

Reads only, and decides nothing: the engine owns the stop and every write it
takes (a directory moved aside, the save). What is here besides the comparison
is the words of that stop.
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
from .errors import AutoForgeError, RecordDriftError, StateError, VerificationError
from .git_workspace import GitWorkspace
from .redaction import quoted
from .safefs import SafeRoot, UndurableNameError

_Result = TypeVar("_Result")
_Part = TypeVar("_Part")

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

    ``state_root`` is the engine's held directory of ``state_file``, asked again
    for each reading, so a directory put in its place is refused rather than read.
    ``config_file`` is the operator's ("" for the built-in defaults).
    ``sibling`` says whether a working tree's root is one another worker
    creates; ``None`` when there are no other workers.
    """

    workspace: GitWorkspace
    state_root: Callable[[], SafeRoot]
    state_file: Path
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
            changes, state_changed = self.changes(before)
            if not changes:
                return None
            found = RecordDriftError(
                f"records the controller relies on changed while the {phase} agent ran: "
                f"{changes}. The controller writes none of them during a launch and cannot "
                f"tell an agent's change from an operator's. {outcome}."
            )
            found.state_changed = state_changed
            return found

        try:
            result = launch()
        except Exception as exc:
            found = drift(f"The launch itself ended with {type(exc).__name__}: {exc}")
            if found is not None:
                raise found from exc
            raise
        return result, drift("The launch's result was neither read nor applied")

    @property
    def _state_name(self) -> str:
        return f"the run's {self.state_file}"

    def _files(self) -> dict[str, Callable[[], str]]:
        """How each watched file is read, by the name a reason gives it."""
        files = {
            self._state_name: lambda: file_fact(self.state_file.name, dir_fd=self.state_root().fd)
        }
        if self.config_file:
            files[f"the configuration file {self.config_file}"] = lambda: file_fact(
                self.config_file, follow=True
            )
        return files

    def _known_branches(self) -> dict[str, str]:
        """The branches as they are now, less any made since the first reading."""
        branches = self.workspace.branches()
        if self._branches is None:
            self._branches = frozenset(branches)
        return {name: at for name, at in branches.items() if name in self._branches}

    def _registry(self) -> dict[str, tuple[str, str]]:
        return registry_pointers(self.workspace.git_dirs()[-1])

    def read(self) -> Records:
        """The set as it is now; a part that cannot be read is an :class:`AutoForgeError`."""
        return Records(
            files={name: read() for name, read in self._files().items()},
            checked_out=self.workspace.checked_out_branch(),
            branches=self._known_branches(),
            worktrees=self._registry(),
        )

    def changes(self, before: Records) -> tuple[str, bool | None]:
        """What changed since ``before``, for a reason ("" when nothing did), and
        whether the state file did (``None`` when it cannot be read now).

        Each part is read on its own, so one that cannot be read hides no
        change of another. It could be read before the launch, so that is a
        finding too: always named, never one of the changes only counted.
        """
        unread: dict[str, str] = {}

        def again(what: str, read: Callable[[], _Part], was: _Part, shown: str = "") -> _Part:
            """``read()``; for a part that fails, its finding, and ``was`` so it compares equal."""
            try:
                return read()
            except (AutoForgeError, OSError) as exc:
                unread[what] = (
                    f"{what} could be read before the launch{shown} and cannot be now ({exc}), "
                    "so whether its content changed is not known"
                )
                return was

        now = Records(
            files={
                name: again(name, read, before.files[name], f" ({before.files[name]})")
                for name, read in self._files().items()
            },
            checked_out=again(
                "the operator's checked-out branch",
                self.workspace.checked_out_branch,
                before.checked_out,
            ),
            branches=again("the list of local branches", self._known_branches, before.branches),
            worktrees=again("the worktree registry", self._registry, before.worktrees),
        )
        changed = named(record_changes(before, now, sibling=self.sibling))
        state = self._state_name
        return (
            "; ".join(filter(None, [changed, *unread.values()])),
            None if state in unread else now.files[state] != before.files[state],
        )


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


def add_finding(found: RecordDriftError, text: str) -> None:
    """``text`` as one more line of what ``found`` says; "" adds nothing."""
    if text:
        found.args = (f"{found}\n{text}",)


def add_checkout(found: RecordDriftError, checkout: str | Path, moved: Callable[[], str]) -> None:
    """What the check of the operator's checkout finds after a launch that already drifted.

    It never replaces ``found``: the record stop's save is the only one that
    copes with a state file that changed. ``moved`` is that check, and one
    that cannot be made is a line too.
    """
    checkout = Path(checkout).resolve()
    try:
        drift = moved()
    except (AutoForgeError, OSError) as exc:
        add_finding(
            found,
            f"Whether the checkout the controller is run from ({checkout}) moved too is not "
            f"known: {exc}",
        )
        return
    if drift:
        add_finding(
            found, f"The checkout the controller is run from ({checkout}) moved too: {drift}."
        )


def add_unrecorded(found: RecordDriftError, refusal: Exception) -> None:
    """The run log's refusal of the launch that drifted. Its own message is for a
    run that may be resumed as it is, which this one may not."""
    add_finding(
        found,
        f"The run log could not record this launch ({refusal}). Repair the log directory "
        "before you go on: a launch the log refuses is not started.",
    )


@dataclass(frozen=True)
class StopCommands:
    """The commands a record-drift stop names, as the operator would type them."""

    status: str
    unblock: str
    resume: str

    @classmethod
    def of(cls, command: Callable[..., str], resume: str) -> StopCommands:
        """From the engine's command builder and its ``resume``."""
        return cls(command("status"), command("unblock", "--reason", "<what you found>"), resume)


def stop_reason(found: RecordDriftError, commands: StopCommands) -> str:
    """The block reason: what was found, and what to run next once the stop is saved."""
    return (
        f"{found}\nNothing was rolled back, except that saving this stop replaced state.json "
        "with the state the controller held.\n"
        f"  unblock:   {commands.unblock}\n"
        f"  resume:    {commands.resume}\n"
        "Inspect and repair what is named above before you run either: the next command reads "
        "the configuration file as it is now, and takes branches and worktrees as it finds them."
    )


def unsaved_stop_text(found: RecordDriftError, failure: StateError, commands: StopCommands) -> str:
    """The error of a stop whose save failed: what the state file holds now, and what to do.

    An :class:`UndurableNameError` comes after the replace, so the stop is
    there to be read and only its surviving a crash is unproven. Every other
    failure left what was there: the state saved before the launch, unless
    that is what changed. Where the file could not be read, neither is
    claimed, and the operator is told how to find out.
    """
    if found.state_changed is None:
        kept = "whether state.json is still the one the controller saved is not known"
        go_on = (
            "Do not 'resume' before you know: once state.json can be read, compare its sha256 "
            "with the one named below. If they are the same, continue with: "
            f"{commands.resume}\nIf they differ, start a new run"
        )
    elif found.state_changed:
        kept = "state.json is not the one the controller saved, and its own copy is gone"
        go_on = "Do not 'resume' it: start a new run"
    else:
        kept = "the run is still as it was saved before the launch, not BLOCKED"
        go_on = f"Continue it with: {commands.resume}"
    if isinstance(failure, UndurableNameError):
        return (
            f"{failure}. The stop was written, but a crash of this machine could still lose it. "
            "Repair the filesystem and what is named below, then look at what is there with: "
            f"{commands.status}\n"
            "If it shows BLOCKED (record-drift), the stop is there. Continue with:\n"
            f"  unblock:   {commands.unblock}\n"
            f"  resume:    {commands.resume}\n"
            f"If it shows anything else, the stop was lost, and {kept}. {go_on}\n"
            f"The stop: {found}"
        )
    return (
        f"{failure}. The stop was not saved: {kept}. Repair the state directory and what is "
        f"named below first. {go_on}\nThe stop: {found}"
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
