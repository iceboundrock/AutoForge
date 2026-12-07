"""The module boundaries of ``src/autoforge``, checked on its import statements (#575).

No test: the checks ``tests/test_module_boundaries.py`` runs on the package
and on planted packages, and the tables ``tests/test_offline_guards.py``
shares. ``docs/agent-guides/architecture.md`` ("What the tests hold") says
what each rule is for, what it lets through and what it cannot see.

Every check reads the source with ``ast`` and imports none of it. Each
decides on **import bindings**, never on how a name is used afterwards:

- An import statement binds a name to a target that is known without
  running anything (``import x``, ``import x as y``, ``from x import y``,
  ``from x import y as z``), in whatever scope it stands. A name another
  module of the package bound by import is followed to what it names
  (:func:`Package.resolve`), so a re-export hides nothing.
- A module may bind a name by import **once**
  (:func:`repeated_binding_violations`). Every other check may then read
  "the import binding of this name in this module" as one thing, with no
  model of scopes; where a module breaks the rule anyway, they take every
  binding of the name.
- What may be imported is a closed table. A module nobody listed is refused
  until someone reads it (:data:`REVIEWED_IMPORTS`), instead of the check
  trying to list every way to misuse it.

What no check here sees is in the guide: a name reached without an import
statement (``importlib``, ``__import__``, ``getattr`` on a module,
``eval``/``exec``, a computed name) and an object one module assigned and
another received.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

PACKAGE = "autoforge"
SRC = Path(__file__).resolve().parent.parent / "src" / PACKAGE
HERE = "tests/module_boundaries.py"


# -- reading a package ---------------------------------------------------------------


@dataclass(frozen=True)
class Binding:
    """One name one import statement binds."""

    name: str  # the name bound in the module; "*" for a star import
    target: str  # what it names, as an absolute dotted path
    loaded: str  # the module the statement imports (``a.b`` for ``import a.b``, which binds ``a``)
    line: int
    deferred: bool  # in a function body: it runs when the function is called
    typing_only: bool  # under ``if TYPE_CHECKING:``: it never runs


@dataclass(frozen=True)
class Module:
    name: str  # "engine", "sdk_helpers.claude_helper"; a package is named by its directory
    file: str  # its path below the package, for a diagnostic
    tree: ast.Module
    bindings: tuple[Binding, ...]
    postponed: bool  # ``from __future__ import annotations``: no annotation is evaluated

    def at(self, line: int) -> str:
        return f"{self.file}:{line}"

    @cached_property
    def _by_name(self) -> dict[str, list[Binding]]:
        by_name: dict[str, list[Binding]] = {}
        for binding in self.bindings:
            by_name.setdefault(binding.name, []).append(binding)
        return by_name

    def bound(self, name: str) -> list[Binding]:
        """Every import binding of ``name`` in the module."""
        return self._by_name.get(name, [])

    @cached_property
    def identifiers(self) -> frozenset[str]:
        """Every plain name and attribute name the module's code spells."""
        return frozenset(
            node.id if isinstance(node, ast.Name) else node.attr
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Name | ast.Attribute)
        )

    @cached_property
    def strings(self) -> tuple[tuple[int, str], ...]:
        """The module's string literals with their lines, docstrings left out."""
        docstrings = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                first = node.body[0] if node.body else None
                if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                    docstrings.add(id(first.value))
        return tuple(
            (node.lineno, node.value)
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        )


def _bindings(tree: ast.Module, package: str) -> tuple[Binding, ...]:
    """Every import binding of ``tree``, a module of the package ``package``.

    A binding is typing-only when it stands in the body of an ``if`` whose
    whole test is ``typing.TYPE_CHECKING``, read through a name the module
    binds to it (``from typing import TYPE_CHECKING``, under any alias) or
    as an attribute of a name it binds to ``typing`` (``import typing as
    t``; ``t.TYPE_CHECKING``). The name counts only when one import binds
    it and nothing else in the module does (:func:`_rebinding_lines`).
    Any other test, ``Flags.TYPE_CHECKING`` or a ``TYPE_CHECKING`` the
    module assigns included, is a branch that may run, and its imports
    stay in the runtime graph (PR #648 R4-F1).
    """
    every = _walk_bindings(tree, package, lambda test: False)

    def only(target: str) -> frozenset[str]:
        names = {b.name for b in every if b.target == target}
        return frozenset(
            name
            for name in names
            if [b.target for b in every if b.name == name] == [target]
            and not _rebinding_lines(tree, name, top_level_defs=True)
        )

    constants, modules = only("typing.TYPE_CHECKING"), only("typing")

    def is_type_checking(test: ast.expr) -> bool:
        if isinstance(test, ast.Name):
            return test.id in constants
        return (
            isinstance(test, ast.Attribute)
            and test.attr == "TYPE_CHECKING"
            and isinstance(test.value, ast.Name)
            and test.value.id in modules
        )

    return _walk_bindings(tree, package, is_type_checking)


def _walk_bindings(
    tree: ast.Module, package: str, is_type_checking: Callable[[ast.expr], bool]
) -> tuple[Binding, ...]:
    found: list[Binding] = []
    todo: list[tuple[ast.AST, bool, bool]] = [(tree, False, False)]
    while todo:
        node, deferred, typing_only = todo.pop()
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                found.append(
                    Binding(
                        name=alias.asname or top,
                        target=alias.name if alias.asname else top,
                        loaded=alias.name,
                        line=node.lineno,
                        deferred=deferred,
                        typing_only=typing_only,
                    )
                )
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            base = parts[: len(parts) - (node.level - 1)] if node.level else []
            source = ".".join([*base, *([node.module] if node.module else [])])
            for alias in node.names:
                found.append(
                    Binding(
                        name=alias.asname or alias.name,
                        target=f"{source}.{alias.name}",
                        loaded=source,
                        line=node.lineno,
                        deferred=deferred,
                        typing_only=typing_only,
                    )
                )
        elif isinstance(node, ast.If) and is_type_checking(node.test):
            todo += [(child, deferred, True) for child in node.body]
            todo += [(child, deferred, typing_only) for child in node.orelse]
        else:
            inner = deferred or isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
            )
            todo += [(child, inner, typing_only) for child in ast.iter_child_nodes(node)]
    return tuple(sorted(found, key=lambda b: (b.line, b.name)))


class Package:
    """The modules of one source tree, read once."""

    def __init__(self, root: Path = SRC) -> None:
        self.root = Path(root)
        modules: dict[str, Module] = {}
        for path in sorted(self.root.rglob("*.py")):
            relative = path.relative_to(self.root)
            parts = list(relative.with_suffix("").parts)
            is_package = parts[-1] == "__init__"
            if is_package:
                parts.pop()
            name = ".".join(parts)
            package = ".".join([PACKAGE, *(parts if is_package else parts[:-1])])
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            bindings = _bindings(tree, package)
            modules[name] = Module(
                name=name,
                file=relative.as_posix(),
                tree=tree,
                bindings=bindings,
                postponed=any(b.target == "__future__.annotations" for b in bindings),
            )
        self.modules: Mapping[str, Module] = modules
        self._resolved: dict[str, frozenset[str]] = {}

    def __iter__(self) -> Iterator[Module]:
        return iter(self.modules.values())

    def module_of(self, dotted: str) -> tuple[str, list[str]] | None:
        """The module of the package ``dotted`` is in, and what of the path is left."""
        parts = dotted.split(".")
        if parts[0] != PACKAGE:
            return None
        for cut in range(len(parts), 0, -1):
            name = ".".join(parts[1:cut])
            if name in self.modules:
                return name, parts[cut:]
        return None

    def resolve(self, dotted: str) -> frozenset[str]:
        """What ``dotted`` names once every import binding on the way is followed.

        ``autoforge.executor.subprocess.run`` is ``subprocess.run``, because
        ``executor`` binds ``subprocess`` by import. A name a module defines
        or assigns is where the walk ends: the path is returned as it stands.
        A name bound more than once yields every target.
        """
        if dotted in self._resolved:
            return self._resolved[dotted]
        done: set[str] = set()
        seen: set[str] = set()
        todo = [dotted]
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            inside = self.module_of(path)
            bindings = self.modules[inside[0]].bound(inside[1][0]) if inside and inside[1] else []
            if not bindings:
                done.add(path)
            for binding in bindings:
                assert inside is not None
                todo.append(".".join([binding.target, *inside[1][1:]]))
        self._resolved[dotted] = frozenset(done)
        return self._resolved[dotted]

    def edges(self, module: Module) -> list[tuple[str, Binding]]:
        """The modules of the package ``module`` imports, one entry per binding and module.

        A binding counts both the module its statement loads and the module
        of what it binds, which differ in both directions: ``import
        autoforge.engine`` binds ``autoforge`` but loads, and runs, the
        engine; ``from autoforge import engine`` loads the package and binds
        the engine. A package that is only the parent of the other one is
        left out: importing any module runs its parent packages first, so
        the edge is the module's, as it is for ``from .engine import x``.
        """
        found = []
        for binding in module.bindings:
            reached = {
                inside[0]
                for dotted in (binding.loaded, binding.target)
                if (inside := self.module_of(dotted)) is not None
            }
            reached = {
                name
                for name in reached
                if not any(other != name and _below(other, name) for other in reached)
            }
            found += [(name, binding) for name in sorted(reached - {module.name})]
        return found


def _below(module: str, package: str) -> bool:
    """Whether ``module`` is a module of ``package``, at any depth ("" is the root)."""
    return not package or module.startswith(package + ".")


def _chain(node: ast.Attribute) -> tuple[str, list[str]] | None:
    """``a.b.c`` as ``("a", ["b", "c"])``; None when it does not start at a plain name."""
    attributes: list[str] = []
    current: ast.expr = node
    while isinstance(current, ast.Attribute):
        attributes.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    return current.id, attributes[::-1]


def _names(names: Iterable[str]) -> str:
    return ", ".join(sorted(names))


def _outside(dotted: str) -> bool:
    """Whether ``dotted`` names something that is not the package's."""
    return dotted.split(".")[0] != PACKAGE


# -- one import binding per name -----------------------------------------------------


def repeated_binding_violations(package: Package) -> list[str]:
    """A name bound by more than one import in a module, whatever the scopes (#575).

    The other checks follow an imported name to its target. With two
    bindings of one name they could not say which a use means without
    modelling scopes, so the second binding is refused here, an identical
    one included, and so is a star import, whose names no check can list.
    """
    found = []
    for module in package:
        for name in sorted({binding.name for binding in module.bindings}):
            bindings = module.bound(name)
            first = bindings[0]
            if name == "*":
                for binding in bindings:
                    found.append(
                        f"{module.at(binding.line)}: 'from {binding.loaded} import *' binds "
                        "names no check can list. Import each name."
                    )
            elif len(bindings) > 1:
                lines = ", ".join(str(b.line) for b in bindings[1:])
                found.append(
                    f"{module.at(first.line)}: {name!r} is bound by more than one import in "
                    f"this module (again at line {lines}). The boundary checks follow one "
                    "import binding per name; import it once, at module level or in the one "
                    "function that needs it."
                )
    return found


# -- processes start in the executor -------------------------------------------------

EXECUTOR_MODULES = frozenset({"executor", "executor_duplex", "executor_supervised"})
SDK_HELPERS = frozenset({"sdk_helpers.claude_helper"})
NOBODY: frozenset[str] = frozenset()
THROUGH_THE_EXECUTOR = (
    "Every process starts in the executor (AGENTS.md, 'Architectural boundaries'): "
    "build an ExecutionRequest and call executor.execute."
)


@dataclass(frozen=True)
class Reviewed:
    """A module from outside the package that production code may import.

    ``launch`` is its documented ways to start a process, as paths below it,
    which stay forbidden to every module. ``only`` names the modules that
    may import it at all (None: any), and ``note`` says why.
    """

    launch: frozenset[str] = frozenset()
    only: frozenset[str] | None = None
    note: str = ""


# ``os``'s process management functions (the standard library's "Process
# Management" list). ``tests/test_module_boundaries.py`` holds the running
# interpreter's ``os`` against it.
OS_LAUNCH = frozenset(
    "system popen fork forkpty startfile posix_spawn posix_spawnp "
    "execl execle execlp execlpe execv execve execvp execvpe "
    "spawnl spawnle spawnlp spawnlpe spawnv spawnve spawnvp spawnvpe".split()
)
OS_LAUNCH_PATTERN = re.compile(r"(exec|spawn|posix_spawn|fork|popen|system|startfile)")

# Read for #575 and found to hold no documented way to start a process.
_NO_LAUNCH = (
    "__future__ argparse bisect collections contextlib dataclasses datetime decimal enum "
    "errno fcntl fnmatch functools hashlib html io json math mmap pathlib platform "
    "posixpath pwd re secrets select selectors shlex shutil signal sqlite3 ssl stat struct "
    "sys tempfile termios threading time tomllib types typing unicodedata urllib uuid yaml "
    "zlib"
).split()

# The closed list of what production code imports from outside the package,
# by top-level module. A module that is not here is refused until it is read
# and listed, so no launch interface has to be anticipated.
REVIEWED_IMPORTS: Mapping[str, Reviewed] = {
    **{name: Reviewed() for name in _NO_LAUNCH},
    "os": Reviewed(launch=OS_LAUNCH),
    "http": Reviewed(launch=frozenset({"server"})),  # its CGI handler runs scripts
    "subprocess": Reviewed(
        only=EXECUTOR_MODULES,
        note="it starts processes, which is the executor modules' work alone",
    ),
    "ctypes": Reviewed(
        launch=frozenset({"util"}),  # find_library runs ldconfig and a compiler
        only=frozenset({"executor", "locking", "sandbox_bwrap"}),
        note=(
            "a foreign-function interface can call anything in libc, which no check "
            "follows, so its three users are pinned and read by hand"
        ),
    ),
    "asyncio": Reviewed(
        launch=frozenset({"create_subprocess_exec", "create_subprocess_shell", "subprocess"}),
        only=SDK_HELPERS,
        note="only the SDK helper program, which runs outside the controller, has an event loop",
    ),
    "claude_agent_sdk": Reviewed(
        only=SDK_HELPERS,
        note="the SDK starts Claude Code itself, and only the helper program imports an SDK",
    ),
    "multiprocessing": Reviewed(only=NOBODY, note="it starts worker processes"),
    "concurrent": Reviewed(
        launch=frozenset({"futures.ProcessPoolExecutor", "futures.process"}),
        only=NOBODY,
        note="its process pool starts worker processes",
    ),
    "pty": Reviewed(only=NOBODY, note="it forks"),
}

# The one binding of a process module outside the executor, by module: what
# ``from subprocess import SubprocessError`` binds, under any name, and
# nothing else of ``subprocess``.
PERMITTED_BINDINGS: Mapping[str, Mapping[str, str]] = {
    "scheduler": {
        "subprocess.SubprocessError": (
            "the exception its injected spawn seam may raise; a class, which starts nothing"
        ),
    },
}

# An event loop's own ways to start a process: methods of an object, which no
# import binding leads to, so the attribute is refused on anything.
LAUNCH_METHODS = frozenset({"subprocess_exec", "subprocess_shell"})


def _launch_interface(entry: Reviewed, top: str, dotted: str) -> str | None:
    for member in entry.launch:
        interface = f"{top}.{member}"
        if dotted == interface or dotted.startswith(interface + "."):
            return interface
    return None


def _outside_violation(
    module: Module,
    line: int,
    dotted: str,
    reviewed: Mapping[str, Reviewed],
) -> str | None:
    """Why ``module`` may not hold ``dotted``, a path outside the package; None if it may."""
    top = dotted.split(".")[0]
    entry = reviewed.get(top)
    if entry is None:
        return (
            f"{module.at(line)}: {dotted!r} is not a reviewed import. REVIEWED_IMPORTS "
            f"({HERE}) lists what production code imports from outside the package; read "
            f"whether {top!r} can start a process and list it there with its launch "
            f"interfaces. {THROUGH_THE_EXECUTOR}"
        )
    if entry.only is not None and module.name not in entry.only:
        owners = _names(f"{name}.py" for name in entry.only) or "no module"
        return (
            f"{module.at(line)}: {dotted!r} is not for this module: {entry.note} "
            f"(may import it: {owners}). {THROUGH_THE_EXECUTOR}"
        )
    interface = _launch_interface(entry, top, dotted)
    if interface is not None:
        return f"{module.at(line)}: {interface!r} starts a process. {THROUGH_THE_EXECUTOR}"
    restricted = {
        name for name, other in reviewed.items() if other.launch or other.only is not None
    }
    parts = dotted.split(".")
    for index, part in enumerate(parts[1:], start=1):
        reached = part.lstrip("_")
        if reached in restricted:
            return (
                f"{module.at(line)}: {'.'.join(parts[: index + 1])!r} reaches the module "
                f"{reached!r} through {top!r}'s namespace, where no check can follow it. "
                f"Import {reached!r} itself, which the rules for it then cover."
            )
    return None


def process_launch_violations(
    package: Package,
    reviewed: Mapping[str, Reviewed] = REVIEWED_IMPORTS,
    permitted: Mapping[str, Mapping[str, str]] = PERMITTED_BINDINGS,
) -> list[str]:
    """A process started outside the executor through a name bound by a static import (#575).

    Decided where the name is bound and where an attribute is taken from it,
    never by what is then called: importing a module that starts processes,
    or a launch interface of a reviewed one, is the violation, under any
    alias, in any scope, in an annotation, used or not. ``shell=True`` is
    refused everywhere, the executor included.
    """
    found: list[str | None] = []
    for module in package:
        allowed = permitted.get(module.name, {})
        for binding in module.bindings:
            named = package.resolve(binding.target)
            if named <= set(allowed):
                continue  # the one binding the module is permitted, whatever it calls it
            for dotted in sorted(named | package.resolve(binding.loaded)):
                if _outside(dotted):
                    found.append(_outside_violation(module, binding.line, dotted, reviewed))
        for node in ast.walk(module.tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                if not (isinstance(node.value, ast.Constant) and node.value.value is False):
                    found.append(
                        f"{module.at(node.value.lineno)}: 'shell=' hands a command line to a "
                        "shell (AGENTS.md: no shell=True). Pass an argv list."
                    )
            if not isinstance(node, ast.Attribute):
                continue
            if node.attr in LAUNCH_METHODS:
                found.append(
                    f"{module.at(node.lineno)}: '.{node.attr}' is an event loop's way to "
                    f"start a process. {THROUGH_THE_EXECUTOR}"
                )
            chain = _chain(node)
            if chain is None:
                continue
            for binding in module.bound(chain[0]):
                for dotted in sorted(package.resolve(".".join([binding.target, *chain[1]]))):
                    if _outside(dotted):
                        found.append(_outside_violation(module, node.lineno, dotted, reviewed))
    return sorted({problem for problem in found if problem is not None})


# -- dependency directions -----------------------------------------------------------


@dataclass(frozen=True)
class Boundary:
    """What some modules may import of the package, and where that is written."""

    name: str
    evidence: str
    modules: frozenset[str]
    may_import: frozenset[str] | None = None  # a closed list: nothing else of the package
    may_not_import: frozenset[str] = frozenset()  # or the modules that are out of bounds
    instead: str = ""


PROVIDER_LAYER = frozenset(
    {"providers", "pi_rpc", "claude_stream", "claude_sdk", "sdk_policy", "sdk_assets"} | SDK_HELPERS
)

BOUNDARIES: tuple[Boundary, ...] = (
    Boundary(
        name="the executor knows no workflow",
        evidence=(
            "AGENTS.md, 'Architectural boundaries': the executor owns subprocess lifecycle, "
            "'independent of workflow semantics'"
        ),
        modules=EXECUTOR_MODULES,
        may_import=frozenset({"errors", "executor", "sandbox", "sandbox_backend"}),
        instead="Pass what the launch needs in its ExecutionRequest.",
    ),
    Boundary(
        name="the provider layer knows no workflow state, effect or GitHub",
        evidence=(
            "docs/agent-guides/architecture.md, 'Controller effects and git transport': "
            "'Provider adapters and the executor know nothing about effects'; 'GitHub client': "
            "the client is the only holder of a GitHub credential"
        ),
        modules=PROVIDER_LAYER,
        may_not_import=frozenset({"engine", "cli", "github", "state", "effects", "effect_ops"}),
        instead="An adapter turns a request into a launch; the engine hands it what it needs.",
    ),
    Boundary(
        name="the GitHub client sits below the effect layer",
        evidence=(
            "docs/agent-guides/architecture.md: 'The effect layer sits between the engine "
            "and the GitHub client'"
        ),
        modules=frozenset({"github"}),
        may_not_import=frozenset({"engine", "cli", "state", "effects", "effect_ops", "providers"}),
        instead="Return a typed value and let the caller decide.",
    ),
    Boundary(
        name="effect records and decisions do no I/O",
        evidence="docs/agent-guides/architecture.md: effects.py, 'No I/O'",
        modules=frozenset({"effects"}),
        may_not_import=frozenset(
            {"engine", "cli", "github", "git_transport", "effect_ops"} | EXECUTOR_MODULES
        ),
        instead="An operation that reads or writes belongs in effect_ops.py.",
    ),
    Boundary(
        name="an effect operation uses the client and the transport",
        evidence=(
            "docs/agent-guides/architecture.md: 'Each operation uses the typed client "
            "methods or the git transport; nothing else'"
        ),
        modules=frozenset({"effect_ops"}),
        may_not_import=frozenset({"engine", "cli", "providers"} | EXECUTOR_MODULES),
        instead="Add a typed method to the client or the transport.",
    ),
    Boundary(
        name="the git transport has no workflow semantics",
        evidence=(
            "docs/agent-guides/architecture.md: git_transport.py, 'Every process goes "
            "through the executor; the module has no workflow semantics'"
        ),
        modules=frozenset({"git_transport"}),
        may_import=frozenset({"errors", "executor", "redaction"}),
        instead="Decide in the caller and pass the transport plain values.",
    ),
    Boundary(
        name="the foundation imports nothing above it",
        evidence=(
            "docs/architecture-audit.md §2.2: errors, redaction and validation are the "
            "modules most depended on, so an import upward closes a cycle through most "
            "of the package"
        ),
        modules=frozenset({"errors", "redaction", "validation"}),
        may_import=frozenset({"errors", "redaction", "validation"}),
        instead="Move the shared piece down, or pass the value in.",
    ),
)

# Who may import a module that sits at the top, and where that is written.
IMPORTERS: Mapping[str, tuple[frozenset[str], str]] = {
    "engine": (
        frozenset({"cli", "doctor", "doctor_sandbox", "epic_commands", "scheduler", "worker"}),
        "docs/architecture-audit.md §2.2 and R3: the six known importers of the engine; a "
        "module the engine calls must not need the engine (ADR 0016: new capabilities are "
        "modules with explicit interfaces)",
    ),
    "cli": (
        frozenset({"worker"}),
        "docs/architecture-audit.md §2.2: only the scheduler's worker reuses the CLI's "
        "rendering of a step; nothing below the commands may depend on them",
    ),
}

# Every import of the package that runs only when a function is called, where
# the module has no module-level import of the same module: the edges the
# module-level graph does not show (audit F8). Each has its reason; one that is
# not here fails, and so does an entry no import uses any more.
DEFERRED_IMPORTS: Mapping[tuple[str, str], str] = {
    ("cli", "worker"): "worker renders a step with the CLI, and the CLI starts the worker",
    ("worker", "cli"): "the other half: print_step_outcome is the CLI's",
    ("config", "providers"): "a profile is validated by its adapter, and providers imports config",
    ("doctor", "doctor_sandbox"): "doctor's sandbox rows are built from doctor's own row type",
    ("doctor_sandbox", "doctor"): "the other half: CheckResult is doctor's",
    ("doctor", "engine"): (
        "config_file_placement_problem lives in the engine (audit F8); it closes no cycle, "
        "and moving it is #576's"
    ),
    ("errors", "validation"): "one error formats a PR URL, and validation imports errors",
    ("sandbox_bwrap", "executor"): "bwrap's probes run through the executor, which imports it",
}


def dependency_violations(
    package: Package,
    boundaries: Sequence[Boundary] = BOUNDARIES,
    importers: Mapping[str, tuple[frozenset[str], str]] = IMPORTERS,
) -> list[str]:
    """An import of the package across a boundary in the wrong direction (#575).

    Every import statement counts, in a function and under ``TYPE_CHECKING``
    too: a rule about what a module may know covers its types.
    """
    found: list[str] = []
    for module in package:
        for target, binding in package.edges(module):
            where = f"{module.at(binding.line)}: imports {PACKAGE}.{target}"
            allowed = importers.get(target)
            if allowed is not None and module.name not in allowed[0]:
                found.append(
                    f"{where}, which only {_names(allowed[0])} may import ({allowed[1]}). "
                    "Take what you need as an argument, or move it to a module both can import."
                )
            for boundary in boundaries:
                if module.name not in boundary.modules:
                    continue
                closed = boundary.may_import is not None and target not in boundary.may_import
                if closed or target in boundary.may_not_import:
                    found.append(
                        f"{where}, against the rule that {boundary.name} ({boundary.evidence}). "
                        f"{boundary.instead}"
                    )
    return sorted(set(found))


def deferred_import_violations(
    package: Package, deferred: Mapping[tuple[str, str], str] = DEFERRED_IMPORTS
) -> list[str]:
    """A function-local import of the package that is not listed, or a listed one that is gone."""
    found: list[str] = []
    seen: set[tuple[str, str]] = set()
    for module in package:
        edges = package.edges(module)
        at_module_level = {t for t, b in edges if not b.deferred and not b.typing_only}
        for target, binding in edges:
            if not binding.deferred or binding.typing_only or target in at_module_level:
                continue
            seen.add((module.name, target))
            if (module.name, target) not in deferred:
                found.append(
                    f"{module.at(binding.line)}: imports {PACKAGE}.{target} inside a function, "
                    "which keeps the edge out of the module-level graph (audit F8). Import it "
                    f"at module level, or list it in DEFERRED_IMPORTS ({HERE}) with the reason "
                    "it cannot be."
                )
    for importer, target in sorted(set(deferred) - seen):
        found.append(
            f"DEFERRED_IMPORTS lists {importer} -> {target}, which no function-local import "
            f"makes any more. Remove the entry ({HERE})."
        )
    return sorted(set(found))


def import_cycles(package: Package) -> list[list[str]]:
    """The cycles of the imports that run when the package is imported.

    Function-local and ``TYPE_CHECKING`` imports are left out: neither runs
    then. Each cycle is one strongly connected component, sorted.
    """
    graph = {
        module.name: sorted(
            {t for t, b in package.edges(module) if not b.deferred and not b.typing_only}
        )
        for module in package
    }
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []
    for root in sorted(graph):
        if root in index:
            continue
        work = [(root, iter(graph[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        while work:
            node, successors = work[-1]
            advanced = False
            for successor in successors:
                if successor not in index:
                    index[successor] = low[successor] = len(index)
                    stack.append(successor)
                    work.append((successor, iter(graph[successor])))
                    advanced = True
                    break
                if successor in stack:
                    low[node] = min(low[node], index[successor])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in graph[node]:
                    cycles.append(sorted(component))
    return sorted(cycles)


# -- provider vocabulary -------------------------------------------------------------

LONG_FLAG = re.compile(r"--[a-z][a-z0-9-]*")
FLAG_OWNER = "providers"
# Flags an agent CLI shares with other programs the controller runs, so their
# spelling says nothing about a provider.
SHARED_FLAGS: Mapping[str, str] = {
    "--json": "gh's and AutoForge's own",
    "--version": "every program doctor and the sandbox probe ask for a version",
}
# The git options engine.py spells itself, in the two git calls it builds.
ENGINE_GIT_FLAGS = frozenset({"--show-toplevel", "--git-common-dir", "--detach"})
# A provider as a word of an identifier or a string. A registered provider
# whose name holds none of them fails the test until its word is added.
PROVIDER_WORDS = ("claude", "opencode", "pi")


def provider_named(text: str) -> str | None:
    """The provider word ``text`` holds, an identifier or a string; None without one.

    A word of four letters or more counts anywhere in the text, in any case.
    A shorter one (``pi``) counts only as a whole word of it, where a word
    ends at a case change, an underscore or anything that is not a letter,
    so that ``api`` and ``pipeline`` name nobody.
    """
    lowered = text.lower()
    words = {word.lower() for word in re.findall(r"[A-Za-z][a-z]*", text)}
    for provider in PROVIDER_WORDS:
        if provider in (lowered if len(provider) >= 4 else words):
            return provider
    return None


def _flags(module: Module) -> dict[str, int]:
    """Each string literal of the module that is one long option, with its first line."""
    found: dict[str, int] = {}
    for line, text in sorted(module.strings):
        if LONG_FLAG.fullmatch(text):
            found.setdefault(text, line)
    return found


def provider_vocabulary_violations(package: Package) -> list[str]:
    """A provider's CLI flag outside ``providers.py``, or a provider named in ``engine.py``.

    A flag is a string literal that is exactly one long option. The flags
    ``providers.py`` spells are the providers' flags; any other module that
    spells one fails, the shared ones aside. ``engine.py`` is held to a
    closed list on top: a flag there is AutoForge's own (``cli.py`` spells
    it) or one of its pinned git options, so a provider flag fails there
    even before an adapter uses it.
    """
    found: list[str] = []
    modules = package.modules
    provider_flags = _flags(modules[FLAG_OWNER]) if FLAG_OWNER in modules else {}
    for module in package:
        if module.name in PROVIDER_LAYER:
            continue
        for flag, line in _flags(module).items():
            if flag in provider_flags and flag not in SHARED_FLAGS:
                found.append(
                    f"{module.at(line)}: {flag!r} is a provider CLI flag ({FLAG_OWNER}.py:"
                    f"{provider_flags[flag]} spells it). AGENTS.md: provider adapters translate "
                    "a request into a CLI invocation; ask the adapter instead of spelling its "
                    f"flag. A flag another program shares goes in SHARED_FLAGS ({HERE})."
                )
    engine = modules.get("engine")
    if engine is not None:
        own = set(_flags(modules["cli"])) if "cli" in modules else set()
        for flag, line in _flags(engine).items():
            if flag not in own | ENGINE_GIT_FLAGS | set(provider_flags):
                found.append(
                    f"{engine.at(line)}: {flag!r} is no flag of AutoForge's own CLI and no "
                    "pinned git option. AGENTS.md: the engine 'must not contain Claude Code or "
                    "OpenCode CLI-specific flag logic'; the program's owner module spells its "
                    f"flags (ENGINE_GIT_FLAGS in {HERE} pins the engine's git options)."
                )
        named: list[tuple[int, str]] = list(engine.strings)
        for node in ast.walk(engine.tree):
            if isinstance(node, ast.Name):
                named.append((node.lineno, node.id))
            elif isinstance(node, ast.Attribute):
                named.append((node.lineno, node.attr))
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                named.append((node.lineno, node.name))
            elif isinstance(node, ast.arg):
                named.append((node.lineno, node.arg))
        for line, text in sorted(set(named)):
            word = provider_named(text)
            if word is not None:
                found.append(
                    f"{engine.at(line)}: names the provider {word!r}. The "
                    "engine names no provider (docs/agent-guides/architecture.md, 'Prompt "
                    "system'); route through the profile's adapter (AgentProvider)."
                )
    return sorted(set(found))


# -- the engine's size ---------------------------------------------------------------


def engine_size(package: Package) -> tuple[int, int]:
    """``ControllerEngine``'s lines and methods."""
    for node in package.modules["engine"].tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ControllerEngine":
            methods = [
                member
                for member in node.body
                if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
            ]
            assert node.end_lineno is not None
            return node.end_lineno - node.lineno + 1, len(methods)
    raise AssertionError("engine.py defines no ControllerEngine")


# -- the offline guards --------------------------------------------------------------


@dataclass(frozen=True)
class Guard:
    """A name conftest's autouse fixtures replace so that no test reaches the network.

    The fixture sets ``<patched>.<name>``. Only code that reads that module
    global while a test runs gets the stand-in, so ``lookups`` pins the
    functions of ``patched`` that may read it, by qualified name.
    """

    name: str
    owner: str  # the module that defines it
    patched: str  # the module whose attribute the fixture replaces
    lookups: frozenset[str]
    fixture: str

    @property
    def path(self) -> str:
        return f"{PACKAGE}.{self.owner}.{self.name}"


GUARDS: tuple[Guard, ...] = (
    Guard(
        name="GitRemote",
        owner="git_transport",
        patched="engine",
        lookups=frozenset({"ControllerEngine._git_transport"}),
        fixture="_no_network_git_remote",
    ),
    Guard(
        name="GitTransport",
        owner="git_transport",
        patched="engine",
        lookups=frozenset({"ControllerEngine._git_transport"}),
        fixture="_no_network_git_remote",
    ),
    Guard(
        name="https_get",
        owner="github",
        patched="github",
        lookups=frozenset({"GitHubClient.__init__"}),
        fixture="_no_network_exact_read",
    ),
)


@dataclass(frozen=True)
class _Lookup:
    node: ast.Name | ast.Attribute
    function: str | None  # the pinned function whose body holds it, if one does


def _lookups(module: Module, names: set[str], guard: Guard) -> list[_Lookup]:
    """Each place ``module`` reads the guarded name, and the pinned body it is in.

    A read is a load of one of ``names`` or an attribute called
    ``guard.name`` on anything. A function's decorators, defaults and
    signature annotations run where it is defined, so they belong to what
    encloses it, not to its body. An annotation is no read where the module
    postpones them, and an ordinary one where it does not.
    """
    pinned = guard.lookups if module.name == guard.patched else frozenset()
    found: list[_Lookup] = []
    todo: list[tuple[ast.AST, tuple[str, ...], str | None]] = [(module.tree, (), None)]
    while todo:
        node, scope, function = todo.pop()
        if isinstance(node, ast.Name):
            if node.id in names and isinstance(node.ctx, ast.Load):
                found.append(_Lookup(node, function))
            continue
        if isinstance(node, ast.Attribute) and node.attr == guard.name:
            found.append(_Lookup(node, function))
        annotation: ast.AST | None = None
        body: set[int] = set()
        inner_scope, inner_function = scope, function
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            annotation = node.returns
            body = {id(statement) for statement in node.body}
            inner_scope = (*scope, node.name)
            qualified = ".".join(inner_scope)
            inner_function = function or (qualified if qualified in pinned else None)
        elif isinstance(node, ast.ClassDef):
            body = {id(statement) for statement in node.body}
            inner_scope = (*scope, node.name)
        elif isinstance(node, ast.AnnAssign | ast.arg):
            annotation = node.annotation
        for child in ast.iter_child_nodes(node):
            if child is annotation and module.postponed:
                continue
            if id(child) in body:
                todo.append((child, inner_scope, inner_function))
            else:
                todo.append((child, scope, function))
    return found


def _rebindings(module: Module, name: str) -> list[int]:
    """The lines where ``module`` binds ``name`` other than by an import or a module-level def."""
    return _rebinding_lines(module.tree, name, top_level_defs=False)


def _rebinding_lines(tree: ast.Module, name: str, *, top_level_defs: bool) -> list[int]:
    """The lines where ``tree`` binds ``name`` other than by an import.

    A module-level def or class of the name counts only with ``top_level_defs``.
    """
    lines: list[int] = []
    top_level = set() if top_level_defs else {id(node) for node in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            lines.append(node.lineno)
        elif isinstance(node, ast.arg) and node.arg == name:
            lines.append(node.lineno)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if node.name == name and id(node) not in top_level:
                lines.append(node.lineno)
        elif isinstance(node, ast.Global | ast.Nonlocal) and name in node.names:
            lines.append(node.lineno)
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
            if node.name == name:
                lines.append(node.lineno)
        elif isinstance(node, ast.MatchMapping) and node.rest == name:
            lines.append(node.lineno)
    return sorted(lines)


def offline_guard_violations(package: Package, guards: Sequence[Guard] = GUARDS) -> list[str]:
    """A read of a guarded transport that the autouse fixtures do not replace (#575).

    The bounded complement of ``tests/test_offline_guards.py``, which is the
    proof that the installed guards refuse the network. For each guard:

    - the patched module binds the name once, at module level, under its
      own name (the import from its owner, or the definition), and nowhere
      else, so the global the fixture sets is the one every read finds;
    - a read of the name is inside the body of a pinned function of the
      patched module, as a plain global load; a read anywhere else (another
      module, the defining module included, under an alias or through a
      re-export, module level, a class body, a default, a decorator, another
      function or a lambda, an attribute of a module) fails. The defining
      module's global is not the one the fixture replaces, so a class that
      builds another instance of itself does so through ``cls`` or
      ``type(self)``, which keep a stand-in's subclass (PR #648 R1-F1);
    - an annotation is such a read unless the module postpones annotations.

    *Where* a read stands is decided here. *When* a pinned function runs is
    not: ``import_time_lookups`` runs the import and reports one that ran
    before any fixture could have.
    """
    found: list[str] = []
    for guard in guards:
        replaced = f"conftest's {guard.fixture} replaces {PACKAGE}.{guard.patched}.{guard.name}"
        used: set[str] = set()
        for module in package:
            imported = [b for b in module.bindings if guard.path in package.resolve(b.target)]
            # Its own name counts in every module, whatever bound it there.
            names = {guard.name, *(b.name for b in imported)}
            if module.name == guard.patched:
                found += _patched_binding_violations(module, guard, imported, replaced)
            if not names & module.identifiers:
                continue  # the module spells none of its names
            for lookup in _lookups(module, names, guard):
                node = lookup.node
                spelled = node.id if isinstance(node, ast.Name) else f".{node.attr}"
                if isinstance(node, ast.Name) and node.id == guard.name and lookup.function:
                    used.add(lookup.function)
                    continue
                pinned = _names(guard.lookups)
                own = ""
                if module.name == guard.owner and guard.owner != guard.patched:
                    own = (
                        f" {guard.owner}.py defines {guard.name} and the fixture does not patch "
                        "it there: inside the class, build through cls or type(self), which "
                        "keep the stand-in's subclass."
                    )
                found.append(
                    f"{module.at(node.lineno)}: reads {guard.name} (as {spelled!r}) outside "
                    f"{guard.patched}.py's {pinned}. {replaced}, and only a read of that "
                    "global inside those functions gets the stand-in: this one would reach the "
                    f"network from a test.{own} Take the transport as an argument from the "
                    f"engine (or the client), or pin a new lookup function in GUARDS ({HERE}) "
                    "with a tripwire in tests/test_offline_guards.py."
                )
        for function in sorted(guard.lookups - used):
            found.append(
                f"GUARDS pins {guard.patched}.{function} as a lookup of {guard.name}, and it "
                f"no longer reads it. Update GUARDS ({HERE}) to where the read is now, and "
                "tests/test_offline_guards.py with it."
            )
    return sorted(set(found))


def _patched_binding_violations(
    module: Module, guard: Guard, imported: Sequence[Binding], replaced: str
) -> list[str]:
    found = []
    why = f"{replaced}; a read that finds another binding gets the real one"
    defined = [
        node
        for node in module.tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        and node.name == guard.name
    ]
    if guard.owner == guard.patched:
        ours: list[Binding] = []
        if len(defined) != 1:
            found.append(f"{module.at(1)}: must define {guard.name} once, at module level ({why}).")
    else:
        ours = [
            b
            for b in imported
            if b.name == guard.name and b.target == guard.path and not b.deferred
        ]
        ours = [b for b in ours if not b.typing_only][:1]
        if not ours or defined:
            found.append(
                f"{module.at(1)}: must bind {guard.name} once, by a module-level "
                f"'from .{guard.owner} import {guard.name}' ({why})."
            )
    others = [b for b in {*imported, *module.bound(guard.name)} if b not in ours]
    for line in sorted({b.line for b in others} | set(_rebindings(module, guard.name))):
        found.append(f"{module.at(line)}: binds {guard.name} a second time ({why}).")
    return found


# What the import probe refuses (PR #648 R1-F2). The child runs with no
# fixture in force, so a pinned lookup that ran during an import would get the
# real transport: the probe must report the lookup, and nothing the lookup or
# any other import-time code goes on to do may leave the interpreter. An audit
# hook (PEP 578) installed before the first module of the package is imported
# raises on each of these events, so the operation never starts: every socket
# operation and the standard library's network clients; a process started,
# replaced, forked or signalled; a native call through ctypes; and a write to
# the file system (an ``open`` for writing, a rename, a removal, a new
# directory, link or lock, a change of mode, owner or times). The events are
# CPython's audit table, which names the operation, not the path a caller took
# to it, so an alias or a wrapper reaches the same event. Each refusal is
# reported by event and arguments.
PROBE_REFUSED_EVENTS: tuple[str, ...] = (
    "socket.",
    "http.client.",
    "urllib.Request",
    "ftplib.",
    "smtplib.",
    "poplib.",
    "imaplib.",
    "nntplib.",
    "telnetlib.",
    "webbrowser.open",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.fork",
    "os.forkpty",
    "os.startfile",
    "os.kill",
    "os.killpg",
    "signal.pthread_kill",
    "pty.spawn",
    "ctypes.call_function",
    "ctypes.dlsym",
    "os.remove",
    "os.rename",
    "os.mkdir",
    "os.rmdir",
    "os.mkfifo",
    "os.mknod",
    "os.symlink",
    "os.link",
    "os.truncate",
    "os.chmod",
    "os.chown",
    "os.chflags",
    "os.lchflags",
    "os.lchmod",
    "os.utime",
    "os.setxattr",
    "os.removexattr",
    "os.putenv",
    "os.unsetenv",
    "shutil.",
    "tempfile.",
    "fcntl.flock",
    "fcntl.lockf",
    "fcntl.fcntl",
    "sqlite3.connect",
    "msvcrt.locking",
    "winreg.",
)

# How the probe's interpreter starts (PR #648 R2-F1). The audit hook exists
# only once the probe's first lines run, so nothing may run before them: ``-I``
# (isolated: no ``PYTHON*`` variable, so no ``PYTHONPATH``, ``PYTHONWARNINGS``
# or ``PYTHONSTARTUP``, no user site, no script or working directory on the
# path) and ``-S`` (no ``site``, so no ``sitecustomize``, no ``usercustomize``
# and no ``.pth`` file, whose ``import`` lines are code) leave the interpreter's
# own standard library as the only code that runs and the only path there is.
# The directories the package's dependencies come from are the test process's
# resolved ``sys.path``, handed over as data and put on the child's path after
# the hook is installed: a ``.pth`` file there is never read, and a module
# imported from there runs under the hook. ``-B`` writes no bytecode.
IMPORT_PROBE_FLAGS: tuple[str, ...] = ("-I", "-S", "-B")

# The startup channels the probe names when it finds them in force: a module
# of one of these names, or of the package, already imported when the probe's
# first line runs was loaded by startup code, before the hook.
PROBE_STARTUP_MODULES: tuple[str, ...] = ("site", "sitecustomize", "usercustomize")

# What ``import_time_lookups`` runs in a child interpreter: every module of
# the package is imported with a profile hook that records a call into one of
# the named functions, under the audit hook that refuses every external
# effect above. Nothing of a test is imported, so no fixture is in force,
# which is the point: the lookup is still reported, and what it would have
# reached cannot run. Before anything else the probe checks how it started:
# the interpreter must be isolated with no ``site``, and every module already
# imported must be built in, frozen or a file of the interpreter's own
# installation (``sys.base_prefix``) outside a ``site-packages`` or
# ``dist-packages`` directory, that is of its standard library, none named
# in ``PROBE_STARTUP_MODULES`` and none of the package. Whatever breaks that is
# reported as ``startup``, and ``import_time_lookups`` fails on it, so a
# startup channel that ran code before the hook does not go unseen whichever
# channel it was.
_IMPORT_PROBE = """\
import os, sys
loaded_at_start = dict(sys.modules)
own_install = tuple(
    os.path.join(os.path.abspath(prefix), "") for prefix in (sys.base_prefix, sys.base_exec_prefix)
)
def installed(where):
    where = os.path.abspath(where)
    parts = where.split(os.sep)
    return where.startswith(own_install) and not {"site-packages", "dist-packages"} & set(parts)
import json
root, package, modules, watched, refused_events, startup_names, extra_path = json.loads(
    sys.argv[1]
)
_WRITE = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
refused = []
class ProbeRefusal(PermissionError):
    pass
def audit(event, args):
    if event == "open":
        mode, flags = args[1], args[2]
        writes = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
            isinstance(flags, int) and flags & _WRITE
        )
        if not writes:
            return
    elif not any(event == e or (e[-1] == "." and event.startswith(e)) for e in refused_events):
        return
    refused.append([event, repr(args)[:200]])
    raise ProbeRefusal("the import probe refuses " + event)
sys.addaudithook(audit)
sys.dont_write_bytecode = True
startup = []
for flag in ("isolated", "ignore_environment", "no_user_site", "no_site", "safe_path"):
    if not getattr(sys.flags, flag):
        startup.append("sys.flags." + flag + " is not set")
for name, module in sorted(loaded_at_start.items()):
    spec = getattr(module, "__spec__", None)
    origin = getattr(spec, "origin", None)
    where = getattr(module, "__file__", None) or (
        origin if origin not in (None, "built-in", "frozen") else None
    )
    if name in startup_names or name == package or name.startswith(package + "."):
        startup.append(name + " was imported before the probe")
    elif where and not installed(where):
        startup.append(name + " was imported before the probe from " + where)
import importlib, threading
sys.path.insert(0, root)
sys.path.extend(entry for entry in extra_path if entry not in sys.path)
watched = {tuple(pair) for pair in watched}
hits, failed = [], {}
def hook(frame, event, arg):
    if event == "call":
        key = (frame.f_globals.get("__name__"), frame.f_code.co_qualname)
        if key in watched:
            hits.append(list(key))
sys.setprofile(hook)
threading.setprofile(hook)
for name in modules:
    try:
        importlib.import_module(package + "." + name if name else package)
    except BaseException as exc:
        failed[name] = type(exc).__name__ + ": " + str(exc)
sys.setprofile(None)
threading.setprofile(None)
report = {"hits": hits, "failed": failed, "refused": refused, "startup": startup}
sys.stdout.write(json.dumps(report) + "\\n")
sys.stdout.flush()
"""


@dataclass(frozen=True)
class ImportProbe:
    """What importing the package did in a child interpreter with no fixture."""

    hits: list[str]  # the pinned lookup functions that ran, as ``module.function``
    failed: dict[str, str]  # by module, why it could not be imported there
    refused: list[tuple[str, str]]  # each external effect the probe refused: event, arguments
    startup: list[str]  # what ran before the probe's hooks existed (empty when isolated)


def import_probe_arguments(package: Package, guards: Sequence[Guard] = GUARDS) -> str:
    """The probe's one argument: what it imports, watches, refuses and adds to its path.

    The added path is the test process's ``sys.path`` as resolved (absolute
    entries only, so never the working directory), where the package's
    dependencies are found without running a ``.pth`` file or ``site``.
    """
    watched = sorted(
        {(f"{PACKAGE}.{guard.patched}", function) for guard in guards for function in guard.lookups}
    )
    return json.dumps(
        [
            str(package.root.parent),
            PACKAGE,
            sorted(package.modules),
            watched,
            list(PROBE_REFUSED_EVENTS),
            list(PROBE_STARTUP_MODULES),
            [entry for entry in sys.path if entry and Path(entry).is_absolute()],
        ]
    )


def run_import_probe(argv: Sequence[str]) -> ImportProbe:
    """Run the probe as ``argv`` says and read its report, whatever it holds."""
    result = subprocess.run(list(argv), capture_output=True, text=True, timeout=300, check=False)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout.splitlines()[-1])
    return ImportProbe(
        hits=sorted({".".join(hit) for hit in report["hits"]}),
        failed=report["failed"],
        refused=[(event, args) for event, args in report["refused"]],
        startup=report["startup"],
    )


def import_time_lookups(package: Package, guards: Sequence[Guard] = GUARDS) -> ImportProbe:
    """The pinned lookup functions that ran while the package was imported.

    Returns them as ``module.function``, by module why a module could not be
    imported here, and each external effect the probe refused
    (``PROBE_REFUSED_EVENTS``): a pinned lookup is reported and what it would
    have reached does not run. The interpreter starts isolated
    (``IMPORT_PROBE_FLAGS``), so no startup code runs before the hooks, and
    the probe fails here if it finds any that did. It observes one import on
    this interpreter and platform: a branch the import did not take is not
    seen.
    """
    argv = [sys.executable, *IMPORT_PROBE_FLAGS, "-c", _IMPORT_PROBE]
    probe = run_import_probe([*argv, import_probe_arguments(package, guards)])
    assert probe.startup == [], f"code ran before the import probe's hooks: {probe.startup}"
    return probe
