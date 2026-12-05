"""The package's module boundaries and dependency directions (#575, R3 of #574's audit).

``AGENTS.md`` and ``docs/agent-guides/architecture.md`` state rules about
which module may know what, and #574's audit found that several of them held
only because nobody had broken them yet (``docs/architecture-audit.md``, F6,
F8, F4). These tests pin them, by reading ``src/autoforge`` with :mod:`ast`
(and, for where a name is bound, :mod:`symtable`) and nothing else: no
module is imported, so a test here never runs the code it reads.

What they hold, each rule with the evidence it rests on in its own table
below and the reason for each exception beside it:

- **dependency directions**: the known importers of ``engine`` and of
  ``cli``; the engine knows no provider's wire protocol or policy module;
  the provider adapters, the executor and sandbox layer and the GitHub
  client know no workflow module; the effect records perform no effect; the
  foundation modules import only each other (:data:`DIRECTIONS`);
- **no hidden cycle**: the module-level import graph is acyclic, and every
  function-local import of a package module is one of
  :data:`LOCAL_IMPORTS`, each with the reason it is not a module-level
  one; an entry that no longer matches an import fails too, so the list
  cannot keep an exception nothing needs (F8);
- **processes start only through the executor**: no ``shell=True``, no
  ``os.system`` and kin anywhere, and ``subprocess`` imported only by the
  executor modules, but for the scheduler, whose every use of the module,
  under any name an ``import`` gives it, names its exception type (F6). A
  call is resolved through every static import of its name in any scope,
  and a name more than one import of one module binds, to the same thing or
  not, is refused outright, as is ``from x import *``: no import in one
  scope can hide what another scope's import makes a call start;
- **CLI flags stay with their owners**: a provider's flags only in
  ``providers.py``, a ``bwrap`` flag only in ``sandbox_bwrap.py``, and the
  engine names no provider (F6);
- **the engine does not grow**: a ratchet on ``ControllerEngine``'s lines and
  methods and on ``engine.py``'s lines, which fails both when they grow and
  when they shrink without the pin following (F4);
- **the offline guard stays effective**: every runtime lookup of the
  controller's git transport and remote, and of the exact read's HTTPS
  transport, under whatever name or module alias an import in any scope
  gives it, reads the very global binding an active autouse fixture of
  ``tests/conftest.py`` patches (decorated ``@pytest.fixture(autouse=True)``,
  patching before its test runs), from a function or lambda nothing that
  runs while the package is imported may reach (followed through calls,
  names passed or stored, decorators, class statements and nested
  definitions, across modules), so after the patch; a name some local scope
  binds too is refused outright, so a code move, an alias or an unrelated
  local import cannot route a test to the network unseen (ADR 0016 §8 A1, in
  coordination with #576's R2 seams).
  An annotation is runtime code unless Python never evaluates it (the module
  has ``from __future__ import annotations``, or it annotates a variable in
  a function body). What the patches put in place is run, not read, by
  ``tests/test_offline_guards.py``, which is the proof that they keep a test
  off the network; this check is a bounded complement.

Each checker takes the package directory, so the second half of this module
plants each kind of violation in a package of its own under ``tmp_path`` and
shows the diagnostic it gets: the file and line, the rule, and what to do
instead. Where a rule has a permitted neighbour (a shared flag, an allowed
import, a docstring), it is planted beside the violation and passes.

Limits, by design: the graph is built from ``import`` statements; the package
has no ``importlib`` or ``__import__`` call, and a test here fails if one
appears, since a dynamic import would be an edge the graph cannot see. No
check here proves anything about other dynamic indirection: ``getattr`` on a
module, ``eval`` or ``exec``, a computed name, an assignment copying a module
or a function to a new name, an object passed across modules at run time, a
method reached at import only through an object whose class no code run at
import names. A
flag check compares whole string literals outside docstrings, so a flag
spelled inside a longer message is not seen. These tests read the source;
they say nothing about what a test double patches at run time beyond the
offline guards named above (#576's R2 owns the rest).
"""

from __future__ import annotations

import ast
import builtins
import re
import symtable
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "src" / "autoforge"
CONFTEST = REPO_ROOT / "tests" / "conftest.py"
PACKAGE = "autoforge"

# ------------------------------------------------------------------ the graph

MODULE = "module"  # a module-level import, run when the importer is imported
TYPING = "typing"  # under ``if TYPE_CHECKING:``, never run
LOCAL = "local"  # inside a function, run when the function is


@dataclass(frozen=True)
class Import:
    """One package module importing another, as a statement in the source says."""

    importer: str  # the module's name below the package, "" for __init__
    imported: str
    path: str  # the importer's file, relative to the repository when it lies in it
    line: int
    kind: str  # MODULE, TYPING or LOCAL

    def where(self) -> str:
        return f"{self.path}:{self.line}"


def _display(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def modules(src: Path) -> dict[str, Path]:
    """Every module of the package at ``src``, by its dotted name below the package."""
    found = {}
    for path in sorted(src.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        parts = path.relative_to(src).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        found[".".join(parts)] = path
    return found


def _parse(path: Path) -> ast.Module:
    """The module's tree, parsed once per content: a file a test rewrites is read anew."""
    return _parse_text(path.read_text(encoding="utf-8"), str(path))


@cache
def _parse_text(text: str, filename: str) -> ast.Module:
    return ast.parse(text, filename=filename)


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _targets(node: ast.Import | ast.ImportFrom, importer: str, is_package: bool, known) -> set[str]:
    """The package modules one import statement binds or runs."""
    out: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name == PACKAGE or alias.name.startswith(PACKAGE + "."):
                out.add(alias.name[len(PACKAGE) + 1 :])
        return {name for name in out if name in known}
    if node.level:
        base = importer.split(".") if importer else []
        if not is_package:
            base = base[:-1]
        if node.level > 1:
            base = base[: len(base) - (node.level - 1)]
        stem = ".".join(base + ([node.module] if node.module else []))
    elif node.module == PACKAGE or (node.module or "").startswith(PACKAGE + "."):
        stem = node.module[len(PACKAGE) + 1 :] if node.module != PACKAGE else ""
    else:
        return out
    if stem in known and stem:
        out.add(stem)
    for alias in node.names:
        sub = f"{stem}.{alias.name}" if stem else alias.name
        if sub in known:
            out.add(sub)
    return out


def imports(src: Path) -> list[Import]:
    """Every import of one package module by another, with its kind and place."""
    known = modules(src)
    found: list[Import] = []
    for name, path in known.items():
        is_package = path.name == "__init__.py"
        for node, kind in _import_statements(_parse(path), MODULE):
            for target in _targets(node, name, is_package, known):
                if target != name:
                    found.append(Import(name, target, _display(path), node.lineno, kind))
    return found


def _import_statements(
    node: ast.AST, kind: str
) -> Iterator[tuple[ast.Import | ast.ImportFrom, str]]:
    """Each import statement below ``node``, with the kind its place makes it."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.Import, ast.ImportFrom)):
            yield child, kind
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield from _import_statements(child, LOCAL)
        elif isinstance(child, ast.If) and kind == MODULE and _is_type_checking(child.test):
            for stmt in child.body:
                yield from _import_statements(ast.Module(body=[stmt], type_ignores=[]), TYPING)
            for stmt in child.orelse:
                yield from _import_statements(ast.Module(body=[stmt], type_ignores=[]), MODULE)
        else:
            yield from _import_statements(child, kind)


# ------------------------------------------------------ dependency directions

# The modules the rules below name as a group.
PROVIDER_LAYER = frozenset(
    {"providers", "pi_rpc", "claude_stream", "claude_sdk", "sdk_policy", "sdk_assets"}
)
PROVIDER_INTERNALS = PROVIDER_LAYER - {"providers"}
EXECUTOR_LAYER = frozenset(
    {
        "executor",
        "executor_duplex",
        "executor_supervised",
        "sandbox",
        "sandbox_bwrap",
        "sandbox_backend",
        "sandbox_lifecycle",
        "sandbox_policy",
        "git_input",
    }
)
# What decides or records a workflow step: the engine and its state, the
# transitions, the effect layer, the replan transaction, the merge gate's
# evidence, the stop sinks, the scheduler and the commands on top.
WORKFLOW = frozenset(
    {
        "engine",
        "state",
        "transitions",
        "effects",
        "effect_ops",
        "claims",
        "replan",
        "replan_txn",
        "loop_guard",
        "stop_classification",
        "auto_recovery",
        "delivered_result",
        "premerge",
        "certificate",
        "epic_rebind",
        "run_binding",
        "scheduler",
        "scheduler_state",
        "scheduler_stop",
        "worker",
        "epic_commands",
        "cli",
        "doctor",
        "doctor_sandbox",
    }
)
FOUNDATION = frozenset({"errors", "redaction", "safefs", "validation"})


@dataclass(frozen=True)
class Direction:
    """One dependency direction over the modules ``importers`` and ``modules``.

    ``mode`` says which: under :data:`NEVER` no module of ``importers``
    imports one of ``modules``; under :data:`ONLY` no module outside
    ``importers`` imports one of ``modules``; under :data:`ONLY_FROM` a module
    of ``importers`` imports nothing outside ``modules``. ``why`` is the
    evidence the rule rests on, ``instead`` what to do in place of the edge.
    """

    name: str
    mode: str
    importers: frozenset[str]
    modules: frozenset[str]
    why: str
    instead: str

    def refuses(self, edge: Import) -> bool:
        if self.mode == NEVER:
            return edge.importer in self.importers and edge.imported in self.modules
        if self.mode == ONLY:
            return edge.imported in self.modules and edge.importer not in self.importers
        assert self.mode == ONLY_FROM, self.mode
        return edge.importer in self.importers and edge.imported not in self.modules


NEVER = "never"
ONLY = "only"
ONLY_FROM = "only from"


DIRECTIONS: tuple[Direction, ...] = (
    Direction(
        name="the known importers of the engine",
        mode=ONLY,
        importers=frozenset(
            {"cli", "doctor", "doctor_sandbox", "epic_commands", "scheduler", "worker"}
        ),
        modules=frozenset({"engine"}),
        why=(
            "the engine calls modules with explicit interfaces and is called only by the "
            "commands that drive it (AGENTS.md, ADR 0016 D3; docs/architecture-audit.md "
            "§2.2 and R3)"
        ),
        instead=(
            "move what the importer needs out of engine.py into a module both may import, "
            "or have the engine pass it in"
        ),
    ),
    Direction(
        name="the CLI imported only by the scheduler's worker",
        mode=ONLY,
        importers=frozenset({"worker"}),
        modules=frozenset({"cli"}),
        why="cli.py is the command line's entry point, not a library (audit §2.2)",
        instead="move the shared code out of cli.py into a module the CLI imports",
    ),
    Direction(
        name="the engine reaches a provider only through providers.py",
        mode=NEVER,
        importers=frozenset({"engine"}),
        modules=PROVIDER_INTERNALS | {"executor_duplex", "sandbox_bwrap"},
        why=(
            "the engine must not contain a CLI's flag logic or a provider's wire protocol; "
            "an adapter is the only place that knows its CLI, and sandbox_backend.py the "
            "only importer of the bwrap backend (docs/agent-guides/architecture.md, "
            "'Controller / engine', 'Provider adapters', 'The backend seam')"
        ),
        instead="add what the engine needs to the AgentProvider interface or the sandbox seam",
    ),
    Direction(
        name="the provider adapters know no workflow",
        mode=NEVER,
        importers=PROVIDER_LAYER,
        modules=WORKFLOW | {"github", "git_transport"},
        why=(
            "an adapter translates an abstract request into a CLI invocation; it knows "
            "nothing of effects, and the GitHub client is the only holder of a GitHub "
            "credential (docs/agent-guides/architecture.md, 'Provider adapters', "
            "'GitHub client', 'Controller effects and git transport')"
        ),
        instead="have the engine decide and pass the adapter the data in the AgentRequest",
    ),
    Direction(
        name="the executor and sandbox layer know no workflow and no provider",
        mode=NEVER,
        importers=EXECUTOR_LAYER,
        modules=WORKFLOW | PROVIDER_LAYER | {"github", "config", "profiles", "prompts"},
        why=(
            "the executor owns process lifecycle independent of workflow semantics, and the "
            "sandbox modules are its layer: no workflow decision, no provider branch "
            "(docs/agent-guides/architecture.md, 'Executor'; src/autoforge/AGENTS.md)"
        ),
        instead="pass the executor a request built by its caller",
    ),
    Direction(
        name="the GitHub client knows no workflow and no provider",
        mode=NEVER,
        importers=frozenset({"github"}),
        modules=WORKFLOW | PROVIDER_LAYER,
        why=(
            "github.py centralizes gh access behind typed return values; deciding on them "
            "is its callers' (docs/agent-guides/architecture.md, 'GitHub client')"
        ),
        instead="return a typed value and let the caller decide",
    ),
    Direction(
        name="the effect records perform no effect",
        mode=NEVER,
        importers=frozenset({"effects"}),
        modules=frozenset(
            {"engine", "effect_ops", "github", "git_transport", "executor", "executor_duplex"}
        ),
        why=(
            "effects.py owns the persisted records and pure reconciliation decisions; the "
            "writes are effect_ops.py's (docs/agent-guides/architecture.md, 'Controller "
            "effects and git transport')"
        ),
        instead="put the operation in effect_ops.py and keep the decision pure",
    ),
    Direction(
        name="the foundation modules import only each other",
        mode=ONLY_FROM,
        importers=FOUNDATION,
        modules=FOUNDATION,
        why=(
            "errors, redaction, validation and safefs are imported by most of the package "
            "(audit §2.2: errors by 68 modules, redaction by 38); an import from one of "
            "them puts its importers into one cycle"
        ),
        instead="move the code that needs the other module out of the foundation module",
    ),
)


def direction_violations(src: Path, directions: tuple[Direction, ...] = DIRECTIONS) -> list[str]:
    found = []
    for edge in imports(src):
        for rule in directions:
            if rule.refuses(edge):
                found.append(
                    f"{edge.where()}: {edge.importer} imports {edge.imported} ({edge.kind} "
                    f"import), which '{rule.name}' forbids: {rule.why}. Instead: "
                    f"{rule.instead}."
                )
    return found


# -------------------------------------------------- function-local imports

# Every function-local import of a package module, by (importer, imported),
# with the reason it is not a module-level import. Most close a cycle that a
# module-level import would make; the two pairs (doctor and doctor_sandbox,
# cli and worker) would make one if both sides were module-level. A new one is
# refused until it is listed here, in review, or the code moves so that it is
# not needed (audit F8).
LOCAL_IMPORTS: Mapping[tuple[str, str], str] = {
    ("config", "providers"): (
        "providers imports config, and a profile is validated against the provider "
        "registry; audit F8's remedy, a validation step after parsing that the caller "
        "owns, would remove this entry"
    ),
    ("errors", "validation"): "validation imports errors for its exceptions",
    ("sandbox_bwrap", "executor"): (
        "the executor imports the sandbox layer, and the bwrap backend runs its probe "
        "through the executor"
    ),
    ("doctor", "engine"): (
        "no cycle: doctor needs one configuration check, config_file_placement_problem, "
        "which lives in engine.py; audit F8's remedy, moving it out of the engine, would "
        "remove this entry"
    ),
    ("doctor", "doctor_sandbox"): (
        "doctor_sandbox builds doctor's CheckResult rows, so one side of the pair stays "
        "local; doctor imports the sandbox rows (and through them the engine) only to show them"
    ),
    ("doctor_sandbox", "doctor"): (
        "the other side of the doctor pair; its module-level import of doctor is typing-only"
    ),
    ("cli", "worker"): (
        "the scheduler's hidden worker entry point (ADR 0008 D9.1), imported only when "
        "that entry point runs; worker imports cli, so one side of the pair stays local"
    ),
    ("worker", "cli"): (
        "the CLI's own rendering of a step's outcome; with cli's import of worker a "
        "module-level import here makes a cycle"
    ),
}


def local_import_violations(
    src: Path, allowed: Mapping[tuple[str, str], str] = LOCAL_IMPORTS
) -> list[str]:
    found = []
    seen: set[tuple[str, str]] = set()
    for edge in imports(src):
        if edge.kind != LOCAL:
            continue
        pair = (edge.importer, edge.imported)
        seen.add(pair)
        if pair not in allowed:
            found.append(
                f"{edge.where()}: {edge.importer} imports {edge.imported} inside a function. "
                "A function-local import hides a dependency, and with it a cycle "
                "(docs/architecture-audit.md F8). Import it at module level; if that makes "
                "a cycle, move the code so that it does not, or list the pair in "
                "LOCAL_IMPORTS of tests/test_module_boundaries.py with the reason."
            )
    for pair in sorted(set(allowed) - seen):
        found.append(
            f"LOCAL_IMPORTS lists {pair[0]} -> {pair[1]}, which no function-local import "
            "makes any more: remove the entry."
        )
    return found


def _cycle(graph: Mapping[str, set[str]]) -> list[str] | None:
    """One cycle of ``graph``, as the path that closes it, or None."""
    state: dict[str, int] = {}
    stack: list[str] = []

    def walk(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(graph.get(node, ())):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt) :] + [nxt]
            if nxt not in state:
                found = walk(nxt)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in sorted(graph):
        if node not in state:
            found = walk(node)
            if found:
                return found
    return None


def cycle_violations(src: Path) -> list[str]:
    graph: dict[str, set[str]] = {}
    lines: dict[tuple[str, str], str] = {}
    for edge in imports(src):
        if edge.kind == MODULE:
            graph.setdefault(edge.importer, set()).add(edge.imported)
            lines.setdefault((edge.importer, edge.imported), edge.where())
    cycle = _cycle(graph)
    if cycle is None:
        return []
    hops = ", ".join(
        f"{a} -> {b} ({lines[(a, b)]})" for a, b in zip(cycle, cycle[1:], strict=False)
    )
    return [
        f"the module-level imports make a cycle: {hops}. Move the shared code into a "
        "module both may import; an import under 'if TYPE_CHECKING:' is enough when only "
        "a type annotation needs it."
    ]


def dynamic_import_violations(src: Path) -> list[str]:
    """A dynamic import is an edge the graph above cannot see."""
    found = []
    for path in modules(src).values():
        for node in ast.walk(_parse(path)):
            name = None
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "__import__":
                    name = "__import__"
                elif isinstance(func, ast.Attribute) and func.attr == "import_module":
                    name = "importlib.import_module"
            if name:
                found.append(
                    f"{_display(path)}:{node.lineno}: {name} imports a module the import "
                    "graph cannot see, so no rule of tests/test_module_boundaries.py "
                    "applies to it. Use an import statement."
                )
    return found


# ------------------------------------------------------- processes and shells

# The modules that may import subprocess: the executor's.
SUBPROCESS_OWNERS = frozenset({"executor", "executor_duplex", "executor_supervised"})
# Another module may import subprocess only to name these attributes, each an
# exception type a process the executor started can raise through it.
SUBPROCESS_EXCEPTIONS: Mapping[str, frozenset[str]] = {
    "scheduler": frozenset({"SubprocessError"}),
}
# Calls that start a process or a shell around the executor; refused everywhere.
PROCESS_CALLS = re.compile(
    r"^(os\.(system|popen|fork|forkpty|exec\w*|spawn\w*|posix_spawn\w*)"
    r"|asyncio\.create_subprocess_\w+|pty\.(spawn|fork))$"
)
PROCESS_MODULES = frozenset({"subprocess", "pty", "multiprocessing"})


def _dotted(node: ast.expr) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _import_bindings(tree: ast.Module) -> dict[str, list[tuple[str, int]]]:
    """Every name any ``import`` statement of a module binds, in any scope, with
    one entry per binding site, in source order: what the site makes the name
    stand for and its line. ``os`` for ``os`` after ``import os`` (or ``import
    os.path``), ``os`` for ``o`` after ``import os as o``, ``os.system`` for
    ``system`` after ``from os import system``, ``.git_transport.GitTransport``
    for ``GitTransport`` after ``from .git_transport import GitTransport``.

    Sites, not targets: ``import os`` at module level and again in a function
    are two entries, though both give ``os`` the same module, so a name more
    than one import binds is seen as such (:func:`_binding_conflicts`)."""
    bindings: dict[str, list[tuple[str, int]]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                target = alias.name if alias.asname else name
                bindings.setdefault(name, []).append((target, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            stem = "." * node.level + (node.module or "")
            for alias in node.names:
                name = alias.asname or alias.name
                target = f"{stem}.{alias.name}" if node.module else f"{stem}{alias.name}"
                bindings.setdefault(name, []).append((target, node.lineno))
    return {
        name: sorted(sites, key=lambda site: (site[1], site[0])) for name, sites in bindings.items()
    }


def _resolutions(func: ast.expr, bindings: Mapping[str, list[tuple[str, int]]]) -> list[str]:
    """Every dotted name a call of ``func`` may reach, one per thing any import
    binds the head of its name to (the name as spelled when no import binds it)."""
    dotted = _dotted(func)
    if not dotted:
        return []
    head, _, rest = dotted.partition(".")
    targets = dict.fromkeys(target for target, _ in bindings.get(head) or [(head, 0)])
    return [".".join(filter(None, (target, rest))) for target in targets]


def _binding_conflicts(
    where: str, name: str, bindings: Mapping[str, list[tuple[str, int]]]
) -> Iterator[str]:
    """A name more than one import of one module binds, in whatever scopes and
    to whatever things, the same one included (#575's bounded process
    criterion): which binding a use reads depends on its scope and on the
    order the code runs in, which a check reading the source does not follow,
    so the name is refused rather than resolved through any one of them."""
    for bound, sites in sorted(bindings.items()):
        if len(sites) > 1:
            listed = ", ".join(f"{target} (line {line})" for target, line in sites)
            yield (
                f"{where}:{sites[0][1]}: {name} binds the name {bound!r} by "
                f"{len(sites)} imports: {listed}. Which one a use of it reads depends on "
                "its scope and on the order the code runs in, so whether a call through it "
                "starts a process is not read from one import. Import it once, in one "
                "place every use reads (a module-level import, or one helper that does "
                "the function-local import), or give each import its own name."
            )


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    """Each node's parent, by the child's id."""
    return {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _subprocess_uses(tree: ast.Module) -> Iterator[tuple[ast.AST, str | None, str]]:
    """Every use of a name the module binds to ``subprocess``, under whatever alias
    ``import`` gave it: the node, the attribute it names (``SubprocessError`` for
    ``sp.SubprocessError``) or None for any other use of the module itself (a
    call, an argument, a rebinding, ``getattr``), and how the source spells it."""
    bound = {
        name
        for name, sites in _import_bindings(tree).items()
        if any(target.split(".")[0] == "subprocess" for target, _ in sites)
    }
    parents = _parents(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in bound:
            parent = parents.get(id(node))
            if isinstance(parent, ast.Attribute) and parent.value is node:
                yield parent, parent.attr, f"subprocess.{parent.attr} (as {node.id}.{parent.attr})"
            else:
                yield node, None, f"the module subprocess itself (as {node.id})"


def process_violations(src: Path) -> list[str]:
    found = []
    executor = (
        "Start a process through autoforge.executor (an ExecutionRequest with an argv list), "
        "which owns its environment, timeout, capture and teardown (AGENTS.md, "
        "'Implementation conventions'; docs/agent-guides/architecture.md, 'Executor')."
    )
    for name, path in modules(src).items():
        where = _display(path)
        tree = _parse(path)
        bindings = _import_bindings(tree)
        found.extend(_binding_conflicts(where, name, bindings))
        imported_process_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in PROCESS_MODULES:
                        imported_process_modules.add((root, node.lineno))
            elif isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                found.append(
                    f"{where}:{node.lineno}: {name} imports * from "
                    f"{'.' * node.level}{node.module or ''}, which binds names no check of "
                    "what a call starts can see. Import the names it uses."
                )
            elif isinstance(node, ast.ImportFrom) and not node.level:
                root = (node.module or "").split(".")[0]
                if root in PROCESS_MODULES and name not in SUBPROCESS_OWNERS:
                    found.append(
                        f"{where}:{node.lineno}: {name} imports names from {root}, "
                        f"which only {sorted(SUBPROCESS_OWNERS)} may. {executor}"
                    )
            elif isinstance(node, ast.Call):
                for keyword in node.keywords:
                    if keyword.arg == "shell" and not (
                        isinstance(keyword.value, ast.Constant) and keyword.value.value is False
                    ):
                        found.append(
                            f"{where}:{node.lineno}: a call passes "
                            f"shell={ast.unparse(keyword.value)}. "
                            "AutoForge never runs a command line through a shell: prompt text "
                            "and paths would be parsed by it (AGENTS.md). Pass an argv list."
                        )
                for dotted in _resolutions(node.func, bindings):
                    if PROCESS_CALLS.match(dotted):
                        spelled = _dotted(node.func)
                        spelled = "" if spelled == dotted else f" (as {spelled}())"
                        found.append(
                            f"{where}:{node.lineno}: {name} calls {dotted}(){spelled}. {executor}"
                        )
        for module, line in sorted(imported_process_modules):
            if module == "subprocess" and (
                name in SUBPROCESS_OWNERS or name in SUBPROCESS_EXCEPTIONS
            ):
                continue
            found.append(f"{where}:{line}: {name} imports {module}. {executor}")
        if name in SUBPROCESS_EXCEPTIONS and name not in SUBPROCESS_OWNERS:
            allowed = SUBPROCESS_EXCEPTIONS[name]
            for node, attr, spelled in sorted(
                _subprocess_uses(tree), key=lambda use: (use[0].lineno, use[0].col_offset)
            ):
                if attr not in allowed:
                    found.append(
                        f"{where}:{node.lineno}: {name} uses {spelled}; it imports "
                        f"subprocess only to name {sorted(allowed)}. {executor}"
                    )
    return found


# ------------------------------------------------------- flags and providers

_FLAG = re.compile(r"-{1,2}[A-Za-z][A-Za-z0-9-]*=?")

# Whose CLI flags a module owns, and the flags it shares with other programs
# the controller runs, which therefore prove nothing about the owner's CLI.
FLAG_OWNERS: Mapping[str, Mapping[str, str]] = {
    "providers": {
        "--version": "every program's version probe (gh, git, bwrap, a provider's binary)",
        "--json": "gh's structured output",
        "-c": "git's per-command configuration and python's program text",
        "-I": "python's isolated mode",
        "-m": "python's module runner",
    },
    "sandbox_bwrap": {
        "--version": "every program's version probe",
        "--help": "every program's usage, which doctor reads",
    },
}


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def string_literals(path: Path) -> Iterator[tuple[str, int]]:
    """Every string literal of a module but its docstrings, f-string parts included."""
    tree = _parse(path)
    skip = _docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.value, node.lineno


def owned_flags(src: Path, owner: str) -> set[str]:
    shared = FLAG_OWNERS[owner]
    return {
        value
        for value, _ in string_literals(src / f"{owner}.py")
        if _FLAG.fullmatch(value) and value not in shared
    }


def flag_violations(src: Path) -> list[str]:
    known = modules(src)
    found = []
    for owner in FLAG_OWNERS:
        flags = owned_flags(src, owner)
        for name, path in known.items():
            if name == owner:
                continue
            for value, line in string_literals(path):
                if value in flags:
                    found.append(
                        f"{_display(path)}:{line}: {name} spells {value!r}, a flag of the CLI "
                        f"{owner}.py owns. Only {owner}.py knows that CLI's flags "
                        "(docs/agent-guides/architecture.md); ask it for the argv or the "
                        "fact you need through its interface."
                    )
    return found


def provider_names(src: Path) -> set[str]:
    """The names providers.py registers its adapters under (its ``name =`` class attributes)."""
    names = set()
    for node in ast.walk(_parse(src / "providers.py")):
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and [
                    getattr(t, "id", None) for t in stmt.targets
                ] == ["name"]:
                    names.add(_string_value(src, "providers", stmt.value))
    names.discard("base")
    return {name for name in names if name}


def _string_value(src: Path, module: str, value: ast.expr) -> str:
    """A string constant, or the module-level constant a name refers to, followed
    through ``from .x import NAME``; "" for anything else."""
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if not isinstance(value, ast.Name):
        return ""
    for node in _parse(src / f"{module}.py").body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [
            value.id
        ]:
            return _string_value(src, module, node.value)
        if (
            isinstance(node, ast.AnnAssign)
            and getattr(node.target, "id", None) == value.id
            and node.value is not None
        ):
            return _string_value(src, module, node.value)
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
            for alias in node.names:
                if (alias.asname or alias.name) == value.id:
                    return _string_value(src, node.module, ast.Name(id=alias.name))
    return ""


def engine_provider_name_violations(src: Path) -> list[str]:
    names = sorted(provider_names(src), key=len, reverse=True)
    if not names:
        return [f"{_display(src / 'providers.py')}: no adapter declares a name"]
    spelled = re.compile(
        r"(?<![\w-])(" + "|".join(re.escape(n) for n in names) + r")(?![\w-])", re.IGNORECASE
    )
    found = []
    path = src / "engine.py"
    for value, line in string_literals(path):
        match = spelled.search(value)
        if match:
            found.append(
                f"{_display(path)}:{line}: the engine spells the provider name "
                f"{match.group(0)!r} in {value[:80]!r}. The engine knows no provider "
                "(docs/agent-guides/architecture.md, 'Controller / engine'); ask the adapter "
                "through the AgentProvider interface, or let it word its own message."
            )
    return found


# ------------------------------------------------------------- engine ratchet

# ``ControllerEngine``'s size on main, pinned. A change that grows it fails:
# a new capability goes into a module with an explicit interface that the
# engine calls (AGENTS.md; ADR 0016 D3 and §8 A3). A change that shrinks it
# lowers the pins to the new figures in the same change, so the room it made
# is not spent again.
ENGINE_CLASS = "ControllerEngine"
ENGINE_RATCHET: Mapping[str, int] = {
    "engine.py lines": 22398,
    "ControllerEngine lines": 20424,
    "ControllerEngine methods": 482,
}


def engine_size(src: Path) -> dict[str, int]:
    path = src / "engine.py"
    text = path.read_text(encoding="utf-8")
    figures = {"engine.py lines": len(text.splitlines())}
    for node in _parse(path).body:
        if isinstance(node, ast.ClassDef) and node.name == ENGINE_CLASS:
            assert node.end_lineno is not None
            figures["ControllerEngine lines"] = node.end_lineno - node.lineno + 1
            figures["ControllerEngine methods"] = sum(
                isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) for stmt in node.body
            )
    return figures


def ratchet_violations(src: Path, pins: Mapping[str, int] = ENGINE_RATCHET) -> list[str]:
    size = engine_size(src)
    found = []
    for figure, pin in pins.items():
        now = size.get(figure)
        if now is None:
            found.append(f"{figure}: not found in {_display(src / 'engine.py')}")
        elif now > pin:
            found.append(
                f"{figure}: {now}, past its pin of {pin}. The engine does not grow: put the "
                "new code in a module with an explicit interface that the engine constructs "
                "and calls (AGENTS.md; ADR 0016 D3, §8 A3). Raising the pin is a decision "
                "for review, with its reason in the change."
            )
        elif now < pin:
            found.append(
                f"{figure}: {now}, below its pin of {pin}. Lower ENGINE_RATCHET in "
                f"tests/test_module_boundaries.py to {now} in this change, so the room is "
                "not spent again."
            )
    return found


# ----------------------------------------------------------- the offline guard

# The production names the autouse guards of tests/conftest.py replace, so
# that no test reaches the network: the controller's git transport and remote
# (``_no_network_git_remote``) and the exact read's HTTPS transport
# (``_no_network_exact_read``), each by the module that defines it. Each guard
# patches one module's global binding of the name, once the module is
# imported; a lookup of any other binding (another module's, a function's own,
# or the same object under an alias), or one made while the module is being
# imported, would not see the patch. That the replacements keep a test off
# the network is tests/test_offline_guards.py's to show, by running them.
GUARDED_NAMES: Mapping[str, str] = {
    "GitTransport": "git_transport",
    "GitRemote": "git_transport",
    "https_get": "github",
}


@dataclass(frozen=True)
class _Module:
    """A name bound to a package module (``""`` for the package itself)."""

    name: str


@dataclass(frozen=True)
class _Member:
    """A name bound to the attribute ``attr`` of the package module ``module``."""

    module: str
    attr: str


@dataclass(frozen=True)
class _Defined:
    """A name bound by something other than an import: a ``def``, a ``class``,
    an assignment."""


_Ref = _Module | _Member | _Defined


@dataclass(frozen=True)
class _Names:
    """What the names of one package module may stand for.

    ``refs`` holds, for each name, everything any binding site of it in the
    module may give it, whatever scope the site is in: the scopes are not told
    apart, so a binding in one function cannot hide another one's. ``scoped``
    names, for each name some function, lambda, class or comprehension of the
    module binds (a parameter, an assignment, an import, a ``global`` rebinding
    included), the first such scope: a lookup of that name may read that
    scope's binding instead of the module's global one.
    """

    refs: Mapping[str, frozenset[_Ref]]
    scoped: Mapping[str, str]


def _stem(node: ast.ImportFrom, importer: str, is_package: bool) -> str | None:
    """The package module an ``from ... import`` statement reads from, or None
    for a module outside the package."""
    if node.level:
        base = importer.split(".") if importer else []
        if not is_package:
            base = base[:-1]
        if node.level > 1:
            base = base[: len(base) - (node.level - 1)]
        return ".".join(base + ([node.module] if node.module else []))
    if node.module == PACKAGE:
        return ""
    if (node.module or "").startswith(PACKAGE + "."):
        return node.module[len(PACKAGE) + 1 :]
    return None


def _scoped_bindings(top: symtable.SymbolTable) -> dict[str, str]:
    """Each name a scope below the module binds, with the first such scope.

    Read from CPython's own symbol tables, not from a list of the statements
    that bind a name, so no binding construct (a parameter, ``for``, ``with``,
    ``except ... as``, ``del``, a ``match`` capture, ``:=``, a nested ``def``
    or ``class``, an import, an assignment under ``global``) can be missed.
    """
    found: dict[str, str] = {}

    def visit(table: symtable.SymbolTable, where: str) -> None:
        for child in table.get_children():
            scope = f"{where}{child.get_name()} (line {child.get_lineno()})"
            for symbol in child.get_symbols():
                if symbol.is_assigned() or symbol.is_imported() or symbol.is_parameter():
                    found.setdefault(symbol.get_name(), scope)
            visit(child, f"{where}{child.get_name()}.")

    visit(top, "")
    return found


def _names(src: Path) -> dict[str, _Names]:
    """For each package module, what each of its names may stand for (:class:`_Names`)."""
    known = modules(src)
    out: dict[str, _Names] = {}
    for name, path in known.items():
        is_package = path.name == "__init__.py"
        refs: dict[str, set[_Ref]] = {}
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name != PACKAGE and not alias.name.startswith(PACKAGE + "."):
                        continue
                    if alias.asname:
                        refs.setdefault(alias.asname, set()).add(
                            _Module(alias.name[len(PACKAGE) + 1 :])
                        )
                    else:
                        refs.setdefault(PACKAGE, set()).add(_Module(""))
            elif isinstance(node, ast.ImportFrom):
                stem = _stem(node, name, is_package)
                if stem is None:
                    continue
                for alias in node.names:
                    sub = f"{stem}.{alias.name}" if stem else alias.name
                    ref = _Module(sub) if sub in known else _Member(stem, alias.name)
                    refs.setdefault(alias.asname or alias.name, set()).add(ref)
        top = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
        for symbol in top.get_symbols():
            if symbol.is_assigned():
                refs.setdefault(symbol.get_name(), set()).add(_Defined())
        out[name] = _Names(
            refs={key: frozenset(value) for key, value in refs.items()},
            scoped=_scoped_bindings(top),
        )
    return out


def _origins(names: Mapping[str, _Names], module: str, attr: str) -> list[str]:
    """The guarded names the global binding ``attr`` of ``module`` may hold,
    followed through every import and re-export that may have bound it."""
    found = set()
    seen = set()
    todo = [(module, attr)]
    while todo:
        module, attr = todo.pop()
        if (module, attr) in seen:
            continue
        seen.add((module, attr))
        if GUARDED_NAMES.get(attr) == module:
            found.add(attr)
            continue
        refs = names[module].refs.get(attr, frozenset()) if module in names else frozenset()
        if attr in GUARDED_NAMES and not any(isinstance(r, (_Module, _Member)) for r in refs):
            # No import of the package binds it here: a lookup of a guarded
            # name this cannot follow, asked about rather than assumed harmless.
            found.add(attr)
        todo.extend((ref.module, ref.attr) for ref in refs if isinstance(ref, _Member))
    return sorted(found)


def _postpones_annotations(tree: ast.Module) -> bool:
    """The module starts with ``from __future__ import annotations`` (PEP 563),
    so every annotation in it is kept as a string and never evaluated."""
    return any(
        isinstance(stmt, ast.ImportFrom)
        and stmt.module == "__future__"
        and any(alias.name == "annotations" for alias in stmt.names)
        for stmt in tree.body
    )


def _unevaluated_annotation_nodes(tree: ast.Module) -> set[int]:
    """The ids of every node inside an annotation Python never evaluates, and of
    nothing else.

    Only two kinds qualify: every annotation of a module that postpones them
    (:func:`_postpones_annotations`), and, in any module, the annotation of a
    variable inside a function body (``x: T = v`` there evaluates ``v`` but not
    ``T``, PEP 526). Any other annotation is runtime code, evaluated when the
    statement that holds it runs: a parameter's or a return annotation when its
    ``def`` does, a module's or a class body's variable annotation when that
    body does. Such a node is looked at like every other, and
    :func:`_import_time` says whether it may run before a test does. (Python 3.14 defers those too,
    PEP 649, but the package supports 3.11, which does not.)
    """
    postponed = _postpones_annotations(tree)
    parents = _parents(tree)
    roots: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign):
            scope = parents[id(node)]
            while not isinstance(scope, (ast.Module, ast.ClassDef, *_FUNCTIONS)):
                scope = parents[id(scope)]
            if postponed or isinstance(scope, _FUNCTIONS):
                roots.append(node.annotation)
        elif postponed and isinstance(node, _FUNCTIONS):
            args = node.args
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
                if arg is not None and arg.annotation is not None:
                    roots.append(arg.annotation)
            if node.returns is not None:
                roots.append(node.returns)
    return {id(inner) for root in roots for inner in ast.walk(root)}


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)

# ------------------------------------------- what runs while modules import

# Decorators that return or register what they decorate without calling it
# (for a class, without calling any of its methods), by the dotted name the
# module's imports give them. Any other decorator, a package one included, is
# taken to call what it decorates while the module is imported.
INERT_DECORATORS = frozenset(
    {
        "abc.abstractmethod",
        "classmethod",
        "contextlib.asynccontextmanager",
        "contextlib.contextmanager",
        "dataclasses.dataclass",
        "enum.unique",
        "functools.cache",
        "functools.cached_property",
        "functools.lru_cache",
        "functools.total_ordering",
        "functools.wraps",
        "property",
        "staticmethod",
        "typing.final",
        "typing.overload",
        "typing.override",
        "typing.runtime_checkable",
    }
)
# ``@<a property>.setter`` and its kin return a property, calling nothing.
_PROPERTY_DECORATORS = frozenset({"setter", "getter", "deleter"})
# Bases whose class statement runs none of the new class's own methods, by
# dotted name; a builtin type (``object``, ``str``, ``Exception``) is one too.
# Any other base, ``enum.Enum`` first (its class statement builds each member
# with the class's own methods), and any ``metaclass=``, are taken to run them.
INERT_BASES = frozenset(
    {"abc.ABC", "typing.Generic", "typing.NamedTuple", "typing.Protocol", "typing.TypedDict"}
)

_Unit = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda


@dataclass(frozen=True)
class _Code:
    """One package module cut into units of code: the module itself, whose run
    is its import, and each function or lambda, whose body runs when it is
    called. A node belongs to the innermost unit whose run evaluates it: a
    decorator, a default value, an evaluated annotation and a class body belong
    to the unit around the ``def`` or the ``class``. A node of an ``if
    TYPE_CHECKING:`` body, or of an ``if __name__ == "__main__":`` body at
    module level, belongs to none: importing the module never runs it.

    A lambda a module or class body assigns to names (``build = lambda: ...``)
    is defined like a ``def`` of each name, and runs only when something calls
    or hands on that name; any other lambda its code makes may be called there
    and then."""

    tree: ast.Module
    owner: Mapping[int, _Unit]  # node id -> its unit
    named: frozenset[int]  # lambdas a module or class body assigns to names, like a ``def``
    owned: Mapping[int, list[ast.AST]]  # unit id -> its nodes
    nested: Mapping[int, list[_Unit]]  # unit id -> the functions and lambdas it defines
    functions: Mapping[str, list[_Unit]]  # the module's global ``def``s, by name
    classes: Mapping[str, list[ast.ClassDef]]  # the module's global classes, by name
    members: Mapping[int, list[_Unit]]  # class id -> the functions and lambdas of its body
    # class id -> what each name its own body binds by ``def``, ``class`` or a
    # named lambda stands for, which the body's code reads before the globals
    body_names: Mapping[int, Mapping[str, list[_Unit | ast.ClassDef]]]
    in_body: Mapping[int, ast.ClassDef]  # node id -> the class whose body runs it
    bindings: Mapping[str, list[tuple[str, int]]]  # :func:`_import_bindings`
    mentions: frozenset[int]  # :func:`_mentions`
    parents: Mapping[int, ast.AST]


def _never_runs_on_import(node: ast.If, tree: ast.Module, bindings) -> bool:
    """The body of ``if TYPE_CHECKING:`` (the name imported from :mod:`typing`
    and assigned nowhere), or of ``if __name__ == "__main__":`` at module level."""
    test = node.test
    if _is_type_checking(test):
        assigned = any(
            isinstance(n, ast.Name) and n.id == "TYPE_CHECKING" and not isinstance(n.ctx, ast.Load)
            for n in ast.walk(tree)
        )
        return not assigned and all(
            target == "typing.TYPE_CHECKING" for target in _resolutions(test, bindings)
        )
    return (
        node in tree.body
        and isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def _mentions(tree: ast.Module) -> frozenset[int]:
    """The ids of the nodes of annotations that look a name up without calling
    anything: ``Engine`` in ``def f(e: Engine)`` or ``x: Engine | None`` reads
    the binding when the annotation is evaluated but runs no code of it. Every
    node of an annotation Python never evaluates counts too
    (:func:`_unevaluated_annotation_nodes`). A call inside an evaluated
    annotation, and what it names, is code like any other, and so is what is
    subscripted (``Holder[int]`` may run ``Holder.__class_getitem__``)."""
    found = set(_unevaluated_annotation_nodes(tree))
    roots: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
        elif isinstance(node, ast.arg) and node.annotation is not None:
            roots.append(node.annotation)
        elif isinstance(node, _FUNCTIONS) and node.returns is not None:
            roots.append(node.returns)
    todo: list[ast.AST] = list(roots)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.Call):
            continue
        found.add(id(node))
        if isinstance(node, ast.Subscript):
            todo.extend((node.slice, node.ctx))
        else:
            todo.extend(ast.iter_child_nodes(node))
    return frozenset(found)


def _code(tree: ast.Module) -> _Code:
    bindings = _import_bindings(tree)
    owner: dict[int, _Unit] = {}
    owned: dict[int, list[ast.AST]] = {}
    nested: dict[int, list[_Unit]] = {}
    functions: dict[str, list[_Unit]] = {}
    classes: dict[str, list[ast.ClassDef]] = {}
    members: dict[int, list[_Unit]] = {}
    named: set[int] = set()
    body_names: dict[int, dict[str, list[_Unit | ast.ClassDef]]] = {}
    in_body: dict[int, ast.ClassDef] = {}

    def define(func: _Unit, unit: _Unit, around: tuple[ast.ClassDef, ...]) -> None:
        nested.setdefault(id(unit), []).append(func)
        for klass in around:
            members[id(klass)].append(func)
        if isinstance(func, _FUNCTIONS):
            if around:
                body_names[id(around[-1])].setdefault(func.name, []).append(func)
            elif unit is tree:
                functions.setdefault(func.name, []).append(func)

    def name_lambda(node: ast.Assign | ast.AnnAssign, unit: _Unit, around: tuple) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if (
            isinstance(node.value, ast.Lambda)
            and unit is tree
            and all(isinstance(target, ast.Name) for target in targets)
        ):
            named.add(id(node.value))
            for target in targets:
                assert isinstance(target, ast.Name)
                if around:
                    body_names[id(around[-1])].setdefault(target.id, []).append(node.value)
                else:
                    functions.setdefault(target.id, []).append(node.value)

    def walk(node: ast.AST, unit: _Unit, around: tuple[ast.ClassDef, ...]) -> None:
        owner[id(node)] = unit
        owned.setdefault(id(unit), []).append(node)
        if around:
            in_body[id(node)] = around[-1]
        if isinstance(node, _FUNCTIONS):
            define(node, unit, around)
            for part in (*node.decorator_list, node.args, node.returns):
                if part is not None:
                    walk(part, unit, around)
            for stmt in node.body:
                walk(stmt, node, ())
        elif isinstance(node, ast.Lambda):
            define(node, unit, around)
            walk(node.args, unit, around)
            walk(node.body, node, ())
        elif isinstance(node, ast.ClassDef):
            members[id(node)] = []
            body_names[id(node)] = {}
            if around:
                body_names[id(around[-1])].setdefault(node.name, []).append(node)
            elif unit is tree:
                classes.setdefault(node.name, []).append(node)
            for part in (*node.decorator_list, *node.bases, *node.keywords):
                walk(part, unit, around)
            for stmt in node.body:
                walk(stmt, unit, (*around, node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            name_lambda(node, unit, around)
            for child in ast.iter_child_nodes(node):
                walk(child, unit, around)
        elif isinstance(node, ast.If) and _never_runs_on_import(node, tree, bindings):
            walk(node.test, unit, around)
            for stmt in node.orelse:
                walk(stmt, unit, around)
        else:
            for child in ast.iter_child_nodes(node):
                walk(child, unit, around)

    owner[id(tree)] = tree
    for stmt in tree.body:
        walk(stmt, tree, ())
    return _Code(
        tree,
        owner,
        frozenset(named),
        owned,
        nested,
        functions,
        classes,
        members,
        body_names,
        in_body,
        bindings,
        _mentions(tree),
        _parents(tree),
    )


# What a dotted name a module's code spells may stand for, in the package: a
# function or lambda unit, a class, or a package module.
_Thing = tuple[str, str, ast.AST | None]  # (kind, module, node)


def _global_things(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, name: str, seen: set
) -> list[_Thing]:
    """What the global name ``name`` of ``module`` may stand for: its ``def``s
    and classes of that name, and what any import of it, in any scope, binds
    it to, followed through re-exports."""
    if (module, name) in seen or module not in codes:
        return []
    seen.add((module, name))
    code = codes[module]
    out: list[_Thing] = [("function", module, f) for f in code.functions.get(name, [])]
    out += [("class", module, c) for c in code.classes.get(name, [])]
    for ref in names[module].refs.get(name, frozenset()):
        if isinstance(ref, _Module):
            out.append(("module", ref.name, None))
        elif isinstance(ref, _Member):
            out += _global_things(codes, names, ref.module, ref.attr, seen)
    return out


def _things(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, dotted: str
) -> list[_Thing]:
    """The package functions and classes ``dotted``, spelled in ``module``, may
    stand for. An attribute of a class stands for the class (any of its methods
    may be what it reads); one of a function, for the function."""
    head, *rest = dotted.split(".")
    things = _global_things(codes, names, module, head, set())
    for part in rest:
        following: list[_Thing] = []
        for kind, where, node in things:
            if kind != "module":
                following.append((kind, where, node))
                continue
            sub = f"{where}.{part}" if where else part
            if sub in codes:
                following.append(("module", sub, None))
            else:
                following += _global_things(codes, names, where, part, set())
        things = following
    return [thing for thing in things if thing[0] != "module"]


def _class_members(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, cls: ast.ClassDef
) -> list[tuple[str, _Unit]]:
    """Every function and lambda of the class's body and of its package bases'."""
    found: list[tuple[str, _Unit]] = []
    seen: set[int] = set()
    todo = [(module, cls)]
    while todo:
        where, klass = todo.pop()
        if id(klass) in seen:
            continue
        seen.add(id(klass))
        found += [(where, unit) for unit in codes[where].members[id(klass)]]
        for base in klass.bases:
            expr = base.value if isinstance(base, ast.Subscript) else base
            dotted = _dotted(expr)
            for kind, there, node in _things(codes, names, where, dotted) if dotted else []:
                if kind == "class" and isinstance(node, ast.ClassDef):
                    todo.append((there, node))
    return found


def _runs_own_methods(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, cls: ast.ClassDef
) -> bool:
    """Whether the class statement may run methods of the class itself: it has a
    ``metaclass=``, or a base that is not an :data:`INERT_BASES` one, a builtin
    type or a package class that does not itself."""
    seen: set[int] = set()
    todo = [(module, cls)]
    while todo:
        where, klass = todo.pop()
        if id(klass) in seen:
            continue
        seen.add(id(klass))
        if any(keyword.arg == "metaclass" for keyword in klass.keywords):
            return True
        for base in klass.bases:
            expr = base.value if isinstance(base, ast.Subscript) else base
            dotted = _dotted(expr)
            if not dotted:
                return True
            things = _things(codes, names, where, dotted)
            for kind, there, node in things:
                if kind != "class" or not isinstance(node, ast.ClassDef):
                    return True
                todo.append((there, node))
            if not things and not all(
                target in INERT_BASES or isinstance(getattr(builtins, target, None), type)
                for target in _resolutions(expr, codes[where].bindings)
            ):
                return True
    return False


def _calls_what_it_decorates(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, decorator: ast.expr
) -> bool:
    """Whether the decorator may call what it decorates: anything but an
    :data:`INERT_DECORATORS` one or a property's ``setter`` and kin."""
    func = decorator.func if isinstance(decorator, ast.Call) else decorator
    dotted = _dotted(func)
    if not dotted or _things(codes, names, module, dotted):
        return True
    if isinstance(func, ast.Attribute) and func.attr in _PROPERTY_DECORATORS:
        return False
    return not all(
        target in INERT_DECORATORS for target in _resolutions(func, codes[module].bindings)
    )


def _describe(unit: _Unit) -> str:
    if isinstance(unit, ast.Lambda):
        return f"the lambda of line {unit.lineno}"
    if isinstance(unit, ast.Module):
        return "the module"
    return f"{unit.name}() (line {unit.lineno})"


@dataclass(frozen=True)
class _Reach:
    """How a unit came to run while the package is imported: the unit whose
    code reaches it, the line it does so on and how."""

    module: str
    unit: _Unit
    line: int
    how: str


def _reaches(
    codes: Mapping[str, _Code], names: Mapping[str, _Names], module: str, unit: _Unit
) -> Iterator[tuple[str, _Unit, int, str]]:
    """Every unit that running ``unit`` may run: (module, unit, line, how).

    Conservative by construction, since the check does not follow values: a
    function or class a unit names anywhere outside a bare annotation (calling
    it, passing it, storing it) may be called; naming a class may run any of
    its methods and its package bases'; a function runs the functions and
    lambdas it defines; a lambda a module's own code makes may be called,
    unless it is assigned to names, which then stand for it as for a ``def``; a
    decorator outside :data:`INERT_DECORATORS` may call what it decorates; and
    a class statement whose bases or metaclass may run the class's own methods
    (:func:`_runs_own_methods`) is taken to run them all."""
    code = codes[module]
    if not isinstance(unit, ast.Module):
        for inner in code.nested.get(id(unit), []):
            yield module, inner, inner.lineno, f"defines {_describe(inner)}"
    for node in code.owned.get(id(unit), []):
        if id(node) in code.mentions:
            continue
        if isinstance(node, ast.Lambda) and isinstance(unit, ast.Module):
            if id(node) not in code.named:
                yield module, node, node.lineno, "makes a lambda it may call"
        elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            parent = code.parents.get(id(node))
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue  # the whole dotted name is looked at once
            dotted = _dotted(node)
            things = _things(codes, names, module, dotted) if dotted else []
            klass = code.in_body.get(id(node))
            if klass is not None and dotted:
                # A class body reads its own names before the module's.
                for bound in code.body_names[id(klass)].get(dotted.split(".")[0], []):
                    kind = "class" if isinstance(bound, ast.ClassDef) else "function"
                    things.append((kind, module, bound))
            for kind, there, thing in things:
                if kind == "class" and isinstance(thing, ast.ClassDef):
                    for owner_module, member in _class_members(codes, names, there, thing):
                        how = f"names {dotted}, a class whose methods include"
                        yield owner_module, member, node.lineno, f"{how} {_describe(member)}"
                elif isinstance(thing, (*_FUNCTIONS, ast.Lambda)):
                    yield there, thing, node.lineno, f"names {dotted}"
        elif isinstance(node, _FUNCTIONS) and any(
            _calls_what_it_decorates(codes, names, module, d) for d in node.decorator_list
        ):
            yield module, node, node.lineno, f"decorates {_describe(node)}"
        elif isinstance(node, ast.ClassDef):
            decorated = any(
                _calls_what_it_decorates(codes, names, module, d) for d in node.decorator_list
            )
            if decorated or _runs_own_methods(codes, names, module, node):
                for member in code.members[id(node)]:
                    how = f"defines the class {node.name}, whose statement may run"
                    yield module, member, node.lineno, f"{how} {_describe(member)}"


def _import_time(
    src: Path, names: Mapping[str, _Names]
) -> tuple[dict[str, _Code], dict[tuple[str, int], _Reach | None]]:
    """Each module's units (:class:`_Code`) and every unit that may run while
    the package's modules are imported, before a test's autouse fixtures patch
    anything: each module itself, and, followed through :func:`_reaches`,
    whatever it may run, with how it is reached (None for a module)."""
    codes = {name: _code(_parse(path)) for name, path in modules(src).items()}
    reached: dict[tuple[str, int], _Reach | None] = {}
    todo: list[tuple[str, _Unit]] = []
    for name, code in codes.items():
        reached[(name, id(code.tree))] = None
        todo.append((name, code.tree))
    while todo:
        module, unit = todo.pop()
        for there, target, line, how in _reaches(codes, names, module, unit):
            key = (there, id(target))
            if key not in reached:
                reached[key] = _Reach(module, unit, line, how)
                todo.append((there, target))
    return codes, reached


def _path_to(
    src: Path, reached: Mapping[tuple[str, int], _Reach | None], module: str, unit: _Unit
) -> str:
    """How importing the package reaches ``unit``, hop by hop from a module's import."""
    paths = modules(src)
    hops = []
    key = (module, id(unit))
    while (step := reached[key]) is not None:
        hops.append(f"{_display(paths[step.module])}:{step.line} {step.how}")
        key = (step.module, id(step.unit))
    return "; ".join(reversed(hops))


def _is_autouse_fixture(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """``@pytest.fixture(autouse=True)`` (or ``@fixture(autouse=True)``) decorates it."""
    for decorator in func.decorator_list:
        if (
            isinstance(decorator, ast.Call)
            and _dotted(decorator.func) in ("pytest.fixture", "fixture")
            and any(
                kw.arg == "autouse"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value is True
                for kw in decorator.keywords
            )
        ):
            return True
    return False


def _guarded_modules(conftest: Path) -> dict[str, set[str]]:
    """For each guarded name, the modules whose binding of it conftest's active
    autouse fixtures patch.

    A patch counts only when it is ``monkeypatch.setattr(<module alias>,
    "<name>", ...)`` on the fixture's own ``monkeypatch`` parameter, as a
    statement of the fixture's body that runs before the test does: not in a
    nested block or function, not after a ``yield``, and in a module-level
    function of conftest decorated ``@pytest.fixture(autouse=True)`` that no
    later definition of the same name replaces.
    """
    tree = _parse(conftest)
    module_aliases = {}
    fixtures: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            module_aliases.update(_package_module_aliases(stmt))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fixtures[stmt.name] = stmt
    patched: dict[str, set[str]] = {}
    for func in fixtures.values():
        params = {arg.arg for arg in (*func.args.posonlyargs, *func.args.args)}
        if not _is_autouse_fixture(func) or "monkeypatch" not in params:
            continue
        aliases = dict(module_aliases)
        for stmt in func.body:
            if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(stmt)):
                break
            if isinstance(stmt, ast.Import):
                aliases.update(_package_module_aliases(stmt))
                continue
            call = stmt.value if isinstance(stmt, ast.Expr) else None
            if (
                isinstance(call, ast.Call)
                and _dotted(call.func) == "monkeypatch.setattr"
                and len(call.args) >= 2
                and isinstance(call.args[0], ast.Name)
                and call.args[0].id in aliases
                and isinstance(call.args[1], ast.Constant)
                and call.args[1].value in GUARDED_NAMES
            ):
                patched.setdefault(call.args[1].value, set()).add(aliases[call.args[0].id])
    return patched


def _package_module_aliases(node: ast.Import) -> dict[str, str]:
    """``engine_module`` for ``engine`` after ``import autoforge.engine as engine_module``."""
    return {
        alias.asname: alias.name[len(PACKAGE) + 1 :]
        for alias in node.names
        if alias.asname and alias.name.startswith(PACKAGE + ".")
    }


@dataclass(frozen=True)
class _Lookup:
    """One runtime lookup of a guarded name: the node, the guarded name, the
    module whose global binding it reads and that binding's name. ``by_scope``
    is a bare name, which Python resolves through the scopes around it."""

    node: ast.expr
    origin: str
    module: str
    binding: str
    by_scope: bool


def _lookups(tree: ast.Module, name: str, names: Mapping[str, _Names]) -> Iterator[_Lookup]:
    """Every runtime lookup of a guarded name in the module ``name``.

    ``X`` reads the module's binding ``X``, whatever object any import of the
    module, in any scope, may give it; ``m.X`` reads the global binding ``X``
    of every package module any import may make ``m`` stand for. A use inside
    an annotation Python never evaluates (:func:`_unevaluated_annotation_nodes`)
    is not a lookup; one it evaluates is, run when the statement holding it runs.
    """
    own = names.get(name, _Names({}, {}))
    skip = _unevaluated_annotation_nodes(tree)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            for origin in _origins(names, name, node.id):
                yield _Lookup(node, origin, name, node.id, True)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            head, *rest = _dotted(node.value).split(".")
            targets = sorted(
                {
                    ".".join(filter(None, (ref.name, *rest)))
                    for ref in own.refs.get(head, frozenset())
                    if isinstance(ref, _Module)
                }
            )
            for module in targets:
                if module not in names:
                    continue
                for origin in _origins(names, module, node.attr):
                    yield _Lookup(node, origin, module, node.attr, False)


def offline_guard_violations(src: Path, conftest: Path = CONFTEST) -> list[str]:
    """Every runtime lookup of a guarded name reads a binding a guard patches,
    when the guard has patched it.

    ``GitTransport(...)`` in module M reads M's binding ``GitTransport``,
    ``Transport(...)`` after ``from .git_transport import GitTransport as
    Transport`` reads M's binding ``Transport``, and ``gt.GitTransport(...)``
    reads the binding ``GitTransport`` of the module ``gt`` stands for. The
    lookup is guarded when an active autouse fixture of conftest patches that
    very global binding, the lookup runs only once a test runs, and, for a bare
    name, no function, lambda, class or comprehension of M binds the name too:
    that binding would be one no guard patches, and the check does not work
    out which scope a lookup sits in, so it refuses the ambiguity outright.

    When a lookup runs is read from the code that may run while the package's
    modules are imported, before any fixture (:func:`_import_time`): a module's
    own statements, and every function or lambda they may reach, through calls,
    names passed or stored, decorators, class statements and nested
    definitions, in any package module. A lookup in any of them is refused; a
    lookup in a function nothing reached so is taken to run in a test, after
    the guards patch. An annotation is runtime code like any other unless
    Python never evaluates it (the module has ``from __future__ import
    annotations``, or it annotates a variable inside a function body): ``def
    f(x: Transport()): ...`` at module level builds a transport while the
    module is imported and is refused.
    """
    patched = _guarded_modules(conftest)
    names = _names(src)
    codes, reached = _import_time(src, names)
    found = []
    for name, path in modules(src).items():
        code = codes[name]
        lookups = sorted(
            _lookups(code.tree, name, names),
            key=lambda found: (found.node.lineno, found.node.col_offset, found.origin),
        )
        for lookup in lookups:
            unit = code.owner.get(id(lookup.node))
            if unit is None:
                continue  # under ``if TYPE_CHECKING:``: never run
            at_import = (name, id(unit)) in reached
            origin, module, binding = lookup.origin, lookup.module, lookup.binding
            scoped = names[module].scoped.get(binding) if lookup.by_scope else None
            if not at_import and scoped is None and module in patched.get(binding, set()):
                continue
            spelled = origin if binding == origin else f"{origin} (as {binding})"
            where = f"{_display(path)}:{lookup.node.lineno}: {name} looks up {spelled}"
            if isinstance(unit, ast.Module):
                found.append(
                    f"{where} as bound in {module} while {name} is being imported, before any "
                    "autouse offline guard of tests/conftest.py replaces it, so whatever keeps "
                    "the object found then could reach the network in a test. Look it up "
                    "inside the function that uses it (ADR 0016 §8 A1, #576's R2 seams)."
                )
            elif at_import:
                found.append(
                    f"{where} as bound in {module} inside {_describe(unit)}, which may run "
                    "while the package is being imported, before any autouse offline guard "
                    "of tests/conftest.py replaces it: "
                    f"{_path_to(src, reached, name, unit)}. Do not call it, pass it or "
                    "decorate it with a decorator that may call it from code that runs at "
                    "import (a module's statements, a class body, a default value, a "
                    "decorator), nor from anything such code reaches; call it from the "
                    "function that needs it (ADR 0016 §8 A1, #576's R2 seams)."
                )
            elif scoped is not None:
                found.append(
                    f"{where}, a name {module} also binds in {scoped}: that binding is one no "
                    "autouse offline guard of tests/conftest.py replaces, and a lookup may read "
                    "it instead of the global one, so a test could reach the network. Give the "
                    "local binding another name, or bind the guarded one only at module level "
                    "(ADR 0016 §8 A1, #576's R2 seams)."
                )
            else:
                found.append(
                    f"{where} as bound in {module}, where no active autouse offline guard of "
                    f"tests/conftest.py replaces it (they patch {origin} in "
                    f"{sorted(patched.get(origin, set())) or 'nothing'}), so a test reaching "
                    "this line could reach the network. Build it where the guard patches it, "
                    "under its own name, or extend the guard to this binding (ADR 0016 §8 A1, "
                    "#576's R2 seams)."
                )
    return found


# ------------------------------------------------------------------ the tree

CHECKERS = {
    "dependency directions": direction_violations,
    "function-local imports": local_import_violations,
    "no module-level cycle": cycle_violations,
    "no dynamic import": dynamic_import_violations,
    "processes only through the executor": process_violations,
    "flags only in their owners": flag_violations,
    "no provider name in the engine": engine_provider_name_violations,
    "the engine ratchet": ratchet_violations,
    "the offline guard": offline_guard_violations,
}


@pytest.mark.parametrize("checker", sorted(CHECKERS))
def test_the_package_keeps_its_boundaries(checker: str) -> None:
    violations = CHECKERS[checker](SRC)
    assert not violations, "\n".join(violations)


def test_the_graph_sees_the_package() -> None:
    """The checks read something: the graph has the edges the audit measured."""
    edges = imports(SRC)
    pairs = {(e.importer, e.imported) for e in edges}
    assert ("cli", "engine") in pairs
    assert ("transitions", "state") in {(e.importer, e.imported) for e in edges if e.kind == TYPING}
    assert ("config", "providers") in {(e.importer, e.imported) for e in edges if e.kind == LOCAL}
    assert len({e.importer for e in edges}) > 60
    for rule in DIRECTIONS:
        assert rule.importers <= set(modules(SRC)), rule.name
        assert rule.modules <= set(modules(SRC)), rule.name


def test_the_owners_have_flags_to_own() -> None:
    assert {"--permission-mode", "--output-format", "--mode"} <= owned_flags(SRC, "providers")
    assert {"--ro-bind", "--unshare-net", "--die-with-parent"} <= owned_flags(SRC, "sandbox_bwrap")
    assert {"claude", "opencode", "pi", "claude-sdk", "opencode-sdk"} <= provider_names(SRC)


def test_the_ratchet_reads_the_engine() -> None:
    assert set(engine_size(SRC)) == set(ENGINE_RATCHET)


def test_the_offline_guards_patch_what_they_guard() -> None:
    patched = _guarded_modules(CONFTEST)
    assert patched == {"GitTransport": {"engine"}, "GitRemote": {"engine"}, "https_get": {"github"}}


# ---------------------------------------------------- planted violations


def _plant(root: Path, files: Mapping[str, str]) -> Path:
    src = root / PACKAGE
    src.mkdir()
    (src / "__init__.py").write_text("")
    for name, text in files.items():
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return src


def test_a_workflow_import_in_the_executor_is_refused_with_its_rule(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "engine.py": "",
            "state.py": "",
            "errors.py": "",
            "executor.py": "from .errors import X\n\n\nfrom .state import AutoForgeState\n",
        },
    )
    (violation,) = direction_violations(src)
    assert violation.startswith(f"{src.as_posix()}/executor.py:4: executor imports state")
    assert "'the executor and sandbox layer know no workflow and no provider' forbids" in violation
    assert "docs/agent-guides/architecture.md" in violation
    assert "Instead: pass the executor a request built by its caller." in violation


def test_a_new_importer_of_the_engine_is_refused_even_for_typing(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "engine.py": "",
            "cli.py": "from .engine import ControllerEngine\n",
            "roadmap.py": (
                "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
                "    from .engine import ControllerEngine\n"
            ),
        },
    )
    (violation,) = direction_violations(src)
    assert "roadmap.py:3: roadmap imports engine (typing import)" in violation
    assert "'the known importers of the engine' forbids" in violation


def test_an_adapter_reaching_the_github_client_is_refused_and_config_is_not(
    tmp_path: Path,
) -> None:
    src = _plant(
        tmp_path,
        {
            "config.py": "",
            "github.py": "",
            "providers.py": "from . import config\n\n\ndef f():\n    from .github import G\n",
        },
    )
    (violation,) = direction_violations(src)
    assert "providers.py:5: providers imports github (local import)" in violation
    assert "'the provider adapters know no workflow' forbids" in violation


def test_the_engine_reaching_a_wire_protocol_is_refused(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {"engine.py": "from .providers import AgentProvider\nfrom . import pi_rpc\n"}
        | {name: "" for name in ("providers.py", "pi_rpc.py")},
    )
    (violation,) = direction_violations(src)
    assert "engine.py:2: engine imports pi_rpc" in violation
    assert "the engine reaches a provider only through providers.py" in violation


def test_a_foundation_module_importing_upward_is_refused(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "errors.py": "",
            "redaction.py": "from .errors import E\n",
            "validation.py": "from .config import C\n",
            "config.py": "",
        },
    )
    (violation,) = direction_violations(src)
    assert "validation.py:1: validation imports config" in violation
    assert "the foundation modules import only each other" in violation


def test_an_unlisted_local_import_is_refused_and_a_listed_one_passes(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "a.py": "def f():\n    from .b import x\n",
            "b.py": "def g():\n    from . import a\n",
        },
    )
    (violation,) = local_import_violations(src, {("a", "b"): "a reason"})
    assert violation.startswith(f"{src.as_posix()}/b.py:2: b imports a inside a function.")
    assert "list the pair in LOCAL_IMPORTS" in violation


def test_a_local_import_entry_nothing_needs_is_refused(tmp_path: Path) -> None:
    src = _plant(tmp_path, {"a.py": "from .b import x\n", "b.py": ""})
    (violation,) = local_import_violations(src, {("a", "b"): "a reason"})
    assert violation == (
        "LOCAL_IMPORTS lists a -> b, which no function-local import makes any more: "
        "remove the entry."
    )


def test_a_module_level_cycle_is_refused_and_a_typing_one_is_not(tmp_path: Path) -> None:
    typing_only = _plant(
        tmp_path,
        {
            "a.py": "from .b import x\n",
            "b.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .a import y\n",
        },
    )
    assert cycle_violations(typing_only) == []
    (typing_only / "b.py").write_text("import autoforge.a\n")
    (violation,) = cycle_violations(typing_only)
    assert "a -> b (" in violation and "b -> a (" in violation
    assert "an import under 'if TYPE_CHECKING:' is enough" in violation


def test_a_dynamic_import_is_refused(tmp_path: Path) -> None:
    src = _plant(tmp_path, {"a.py": "import importlib\nm = importlib.import_module('x')\n"})
    (violation,) = dynamic_import_violations(src)
    assert "a.py:2: importlib.import_module imports a module the import graph cannot see" in (
        violation
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("import subprocess\nsubprocess.run(['x'], shell=True)\n", "a call passes shell=True"),
        ("def f(s):\n    g(['x'], shell=s)\n", "a call passes shell=s"),
        ("import os\nos.system('ls')\n", "calls os.system()"),
        ("import os\nos.execvp('ls', ['ls'])\n", "calls os.execvp()"),
        ("import os\nos.popen('ls')\n", "calls os.popen()"),
        ("import os as o\no.system('ls')\n", "calls os.system()"),
        ("from os import system as s\ns('ls')\n", "calls os.system()"),
        (
            "import asyncio\nasyncio.create_subprocess_shell('ls')\n",
            "calls asyncio.create_subprocess_shell()",
        ),
        ("import subprocess\n", "imports subprocess"),
        ("from subprocess import run\n", "imports names from subprocess"),
        ("import multiprocessing\n", "imports multiprocessing"),
    ],
)
def test_a_process_started_around_the_executor_is_refused(
    tmp_path: Path, text: str, expected: str
) -> None:
    src = _plant(tmp_path, {"engine.py": text})
    violations = process_violations(src)
    assert violations and any(expected in v for v in violations), violations
    assert all("autoforge.executor" in v or "Pass an argv list" in v for v in violations)


def test_the_executor_may_import_subprocess_and_the_scheduler_only_name_its_error(
    tmp_path: Path,
) -> None:
    src = _plant(
        tmp_path,
        {
            "executor.py": "import subprocess\nsubprocess.Popen(['x'], shell=False)\n",
            "scheduler.py": (
                "import subprocess\ntry:\n    pass\nexcept subprocess.SubprocessError:\n    pass\n"
            ),
        },
    )
    assert process_violations(src) == []
    (src / "scheduler.py").write_text("import subprocess\nsubprocess.run(['x'])\n")
    (violation,) = process_violations(src)
    assert "scheduler.py:2: scheduler uses subprocess.run" in violation


def test_the_scheduler_names_its_error_under_an_alias(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "scheduler.py": (
                "import subprocess as sp\ntry:\n    pass\n"
                "except (OSError, sp.SubprocessError):\n    pass\n"
            ),
        },
    )
    assert process_violations(src) == []
    (src / "scheduler.py").write_text(
        "import subprocess\nimport subprocess as sp\nsp.run(['x'])\n"
        "except_ = subprocess.SubprocessError\n"
    )
    (violation,) = process_violations(src)
    assert "scheduler.py:3: scheduler uses subprocess.run (as sp.run)" in violation


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("import subprocess as sp\nsp.run(['x'])\n", "uses subprocess.run (as sp.run)"),
        (
            "import subprocess as sp\nsp.Popen(['x']).wait()\n",
            "uses subprocess.Popen (as sp.Popen)",
        ),
        (
            "import subprocess as sp\ngetattr(sp, 'run')(['x'])\n",
            "uses the module subprocess itself (as sp)",
        ),
        (
            "import subprocess\nlaunch = subprocess\nlaunch.run(['x'])\n",
            "uses the module subprocess itself (as subprocess)",
        ),
        (
            "import subprocess as sp\ndef f(m=sp):\n    m.check_call(['x'])\n",
            "uses the module subprocess itself (as sp)",
        ),
    ],
)
def test_the_scheduler_launching_a_process_through_any_binding_is_refused(
    tmp_path: Path, text: str, expected: str
) -> None:
    src = _plant(
        tmp_path,
        {
            "scheduler.py": (
                text + "try:\n    pass\nexcept subprocess.SubprocessError:\n    pass\n"
                if text.startswith("import subprocess\n")
                else text + "try:\n    pass\nexcept sp.SubprocessError:\n    pass\n"
            )
        },
    )
    (violation,) = process_violations(src)
    assert "scheduler.py:2: scheduler " + expected in violation, violation
    assert "it imports subprocess only to name ['SubprocessError']" in violation
    assert "autoforge.executor" in violation


@pytest.mark.parametrize(
    ("imports", "call", "unrelated", "bound", "spelled"),
    [
        (
            "import os as runner\n",
            "def f():\n    runner.system('ls')\n",
            "def g():\n    from pathlib import Path as runner\n    return runner('.')\n",
            "runner",
            "calls os.system() (as runner.system())",
        ),
        (
            "from os import system as run\n",
            "def f():\n    run('ls')\n",
            "def g():\n    from shutil import which as run\n    return run('x')\n",
            "run",
            "calls os.system() (as run())",
        ),
        (
            "import pathlib as runner\n",
            "def f():\n    runner.system('ls')\n",
            "def g():\n    import os as runner\n    return runner.getcwd()\n",
            "runner",
            "calls os.system() (as runner.system())",
        ),
    ],
    ids=["module alias", "name alias", "process binding local"],
)
@pytest.mark.parametrize("unrelated_first", [False, True], ids=["after", "before"])
def test_an_import_in_another_scope_does_not_hide_a_process_call(
    tmp_path: Path,
    imports: str,
    call: str,
    unrelated: str,
    bound: str,
    spelled: str,
    unrelated_first: bool,
) -> None:
    """R3-F1: a name two imports bind to different things keeps both, whatever
    scope each is in and whichever comes first: the call is resolved through
    every binding, and the name itself is refused, since the source does not
    say which binding a use reads (R4-F2: as any name more than one import
    binds is)."""
    first, second = (unrelated, call) if unrelated_first else (call, unrelated)
    src = _plant(tmp_path, {"engine.py": imports + first + second})
    violations = process_violations(src)
    call_line = 1 + (first.count("\n") if unrelated_first else 0) + 2
    assert any(f"engine.py:{call_line}: engine {spelled}" in v for v in violations), violations
    assert any(
        f"engine binds the name {bound!r} by 2 imports" in v and "Import it once" in v
        for v in violations
    ), violations


@pytest.mark.parametrize(
    ("text", "bound", "sites"),
    [
        (
            "import os\ndef f():\n    import os\n    return os.getcwd()\n",
            "os",
            "os (line 1), os (line 3)",
        ),
        (
            "def f():\n    import os\n    return os.getcwd()\n"
            "def g():\n    import os\n    return os.getpid()\n",
            "os",
            "os (line 2), os (line 5)",
        ),
        (
            "from pathlib import Path as runner\n"
            "def g():\n    from pathlib import Path as runner\n    return runner('x')\n",
            "runner",
            "pathlib.Path (line 1), pathlib.Path (line 3)",
        ),
        (
            "import urllib.error\nimport urllib.request\n",
            "urllib",
            "urllib (line 1), urllib (line 2)",
        ),
        ("import os, os.path\n", "os", "os (line 1), os (line 1)"),
        (
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .doctor import Row\n"
            "def f():\n    from .doctor import Row\n    return Row()\n",
            "Row",
            ".doctor.Row (line 3), .doctor.Row (line 5)",
        ),
    ],
    ids=["module and function", "two functions", "alias", "submodules", "one statement", "typing"],
)
def test_a_name_bound_by_two_imports_of_the_same_thing_is_refused(
    tmp_path: Path, text: str, bound: str, sites: str
) -> None:
    """R4-F2: #575's bounded criterion refuses a name more than one import of a
    module binds, whatever scope each import is in, so the check counts the
    import statements that bind it, not the distinct things they bind it to:
    two imports that agree are refused like two that differ."""
    src = _plant(tmp_path, {"engine.py": text})
    (violation,) = process_violations(src)
    assert f"engine binds the name {bound!r} by 2 imports: {sites}." in violation, violation


def test_one_import_read_from_every_scope_is_one_binding(tmp_path: Path) -> None:
    """The permitted neighbour of R4-F2: one import per name, read by the module
    and by any function, nested or not, and one function-local import other
    functions reach through the helper that makes it."""
    src = _plant(
        tmp_path,
        {
            "engine.py": (
                "import os\nimport urllib.request\nfrom pathlib import Path as runner\n"
                "def f():\n    return os.getcwd(), runner('.'), urllib.request.Request\n"
                "def g():\n    def h():\n        return runner('x')\n    return h()\n"
                "def _shlex():\n    import shlex\n    return shlex\n"
                "def i():\n    return _shlex().split('a b')\n"
                "def j():\n    return _shlex().quote('a')\n"
            ),
        },
    )
    assert process_violations(src) == []


def test_the_scheduler_alias_claimed_by_another_import_is_refused(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "scheduler.py": (
                "import subprocess as sp\n"
                "def f():\n    from shlex import split as sp\n    return sp('x')\n"
                "try:\n    pass\nexcept sp.SubprocessError:\n    pass\n"
            ),
        },
    )
    violations = process_violations(src)
    assert any("scheduler binds the name 'sp' by 2 imports" in v for v in violations)
    assert any(
        "scheduler.py:4: scheduler uses the module subprocess itself (as sp)" in v
        for v in violations
    ), violations


def test_a_star_import_is_refused(tmp_path: Path) -> None:
    src = _plant(tmp_path, {"engine.py": "from os import *\nsystem('ls')\n"})
    (violation,) = process_violations(src)
    assert "engine.py:1: engine imports * from os" in violation


def test_a_provider_flag_outside_the_adapter_is_refused_and_a_shared_one_is_not(
    tmp_path: Path,
) -> None:
    src = _plant(
        tmp_path,
        {
            "providers.py": 'ARGV = ["--permission-mode", "x", "--version"]\n',
            "sandbox_bwrap.py": 'ARGV = ["--ro-bind", "--help"]\n',
            "engine.py": (
                '"""Mentions --permission-mode in prose only."""\n'
                'probe = ["claude", "--version"]\n'
                'argv = ["--permission-mode", "bypass"]\n'
            ),
            "doctor.py": 'usage = ["bwrap", "--help"]\nbind = f"{x}" + "--ro-bind"\n',
        },
    )
    violations = flag_violations(src)
    assert len(violations) == 2, violations
    assert "engine.py:3: engine spells '--permission-mode', a flag of the CLI providers.py" in (
        violations[0] + violations[1]
    )
    assert "doctor.py:2: doctor spells '--ro-bind', a flag of the CLI sandbox_bwrap.py" in (
        violations[0] + violations[1]
    )


def test_a_provider_name_in_the_engine_is_refused_outside_docstrings(tmp_path: Path) -> None:
    src = _plant(
        tmp_path,
        {
            "providers.py": (
                'CLAUDE_SDK = "claude-sdk"\n'
                'class P:\n    name = "pi"\n'
                "class S:\n    name = CLAUDE_SDK\n"
            ),
            "engine.py": (
                '"""Mentions Pi and claude-sdk in prose."""\n'
                'pipe = "pipeline"\n'
                'def f():\n    """And pi here."""\n    return f"retry {x} under Claude-SDK"\n'
            ),
        },
    )
    assert provider_names(src) == {"pi", "claude-sdk"}
    (violation,) = engine_provider_name_violations(src)
    assert "engine.py:5: the engine spells the provider name 'Claude-SDK'" in violation
    assert "ask the adapter through the AgentProvider interface" in violation


def test_the_ratchet_refuses_a_bigger_engine_and_asks_to_lower_it_for_a_smaller_one(
    tmp_path: Path,
) -> None:
    src = _plant(
        tmp_path,
        {
            "engine.py": (
                "class ControllerEngine:\n    def a(self):\n        pass\n\n"
                "    def b(self):\n        pass\n"
            )
        },
    )
    pins = {"engine.py lines": 6, "ControllerEngine lines": 6, "ControllerEngine methods": 2}
    assert ratchet_violations(src, pins) == []
    grown = ratchet_violations(src, pins | {"ControllerEngine methods": 1})
    assert grown == [
        "ControllerEngine methods: 2, past its pin of 1. The engine does not grow: put the "
        "new code in a module with an explicit interface that the engine constructs and "
        "calls (AGENTS.md; ADR 0016 D3, §8 A3). Raising the pin is a decision for review, "
        "with its reason in the change."
    ]
    (shrunk,) = ratchet_violations(src, pins | {"engine.py lines": 9})
    assert shrunk.startswith("engine.py lines: 6, below its pin of 9. Lower ENGINE_RATCHET")


_GUARD = (
    "import pytest\n"
    "@pytest.fixture(autouse=True)\n"
    "def _guard(monkeypatch):\n"
    "    import autoforge.engine as engine_module\n"
    "    import autoforge.github as github_module\n"
    '    monkeypatch.setattr(engine_module, "GitTransport", object)\n'
    '    monkeypatch.setattr(engine_module, "GitRemote", object)\n'
    '    monkeypatch.setattr(github_module, "https_get", object)\n'
)

_GUARDED_PACKAGE = {
    "git_transport.py": "class GitRemote: ...\nclass GitTransport: ...\n",
    "github.py": "def https_get(r): ...\nclass C:\n    def __init__(s, h=None):\n"
    "        s.h = h or https_get\n",
    "engine.py": (
        "from .git_transport import GitRemote, GitTransport\n"
        "def f(r):\n    return GitTransport(remote=r or GitRemote.https('x'))\n"
    ),
    "effect_ops.py": (
        "from __future__ import annotations\n"
        "from .git_transport import GitTransport\n"
        "def f(t: GitTransport) -> GitTransport:\n    return t\n"
    ),
}


def _where(violations: list[str]) -> list[str]:
    return [v.split(": ")[0].rsplit("/", 1)[1] for v in violations]


def test_a_transport_built_where_the_offline_guard_does_not_patch_is_refused(
    tmp_path: Path,
) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE)
    assert offline_guard_violations(src, conftest) == []
    (src / "premerge.py").write_text(
        "from . import git_transport, github\n"
        "from .git_transport import GitTransport\n"
        "from .github import https_get\n"
        "def f():\n    GitTransport()\n    git_transport.GitTransport()\n"
        "    github.C(h=github.https_get)\n"
        "    return github.C(h=https_get)\n"
    )
    violations = offline_guard_violations(src, conftest)
    assert _where(violations) == ["premerge.py:5", "premerge.py:6", "premerge.py:8"], violations
    assert (
        "premerge looks up GitTransport as bound in premerge, where no active autouse"
        in violations[0]
    )
    assert "(they patch GitTransport in ['engine'])" in violations[0]
    assert "premerge looks up GitTransport as bound in git_transport" in violations[1]
    assert "premerge looks up https_get as bound in premerge" in violations[2]


def test_a_transport_reached_through_an_import_alias_is_refused(tmp_path: Path) -> None:
    """An alias is a binding of its own, which no guard patches; a module alias
    reaches the binding of the module it stands for, patched or not."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE)
    (src / "premerge.py").write_text(
        "from __future__ import annotations\n"  # 1
        "from .git_transport import GitTransport as Transport\n"  # 2
        "from . import git_transport as gt, engine as eng\n"  # 3
        "import autoforge.github as gh\n"  # 4
        "import autoforge.git_transport\n"  # 5
        "from .github import https_get as get\n"  # 6
        "from .engine import GitRemote as Remote\n"  # 7
        "def f(t: Transport) -> Transport:\n"  # 8: annotations, postponed
        "    Transport()\n"  # 9
        "    gt.GitTransport()\n"  # 10
        "    gh.C(h=get)\n"  # 11
        "    autoforge.git_transport.GitRemote.https('x')\n"  # 12
        "    Remote.https('x')\n"  # 13: engine's binding, copied at import
        "    build = Transport\n"  # 14: an assignment is a lookup too
        "    eng.GitTransport(remote=eng.GitRemote.https('x'))\n"  # 15: patched
        "    return gh.C(h=gh.https_get), build\n"  # 16: patched
    )
    violations = offline_guard_violations(src, conftest)
    assert _where(violations) == [
        "premerge.py:9",
        "premerge.py:10",
        "premerge.py:11",
        "premerge.py:12",
        "premerge.py:13",
        "premerge.py:14",
    ], violations
    assert "premerge looks up GitTransport (as Transport) as bound in premerge" in violations[0]
    assert "premerge looks up GitTransport as bound in git_transport" in violations[1]
    assert "premerge looks up https_get (as get) as bound in premerge" in violations[2]
    assert "premerge looks up GitRemote as bound in git_transport" in violations[3]
    assert "premerge looks up GitRemote (as Remote) as bound in premerge" in violations[4]
    assert "premerge looks up GitTransport (as Transport) as bound in premerge" in violations[5]


_ALIASED = "from .git_transport import GitTransport as Transport\n"


@pytest.mark.parametrize(
    "text",
    [
        "def f(x: Transport()): ...\n",
        "def f() -> Transport(): ...\n",
        "async def f(*args: Transport(), **kw: Transport()): ...\n",
        "def f(*, x: Transport() = None): ...\n",
        "x: Transport() = None\n",
        "class C:\n    y: Transport()\n",
        "class C:\n    def m(self, x: Transport()): ...\n",
    ],
)
def test_an_annotation_evaluated_at_import_is_a_lookup(tmp_path: Path, text: str) -> None:
    """R3-F2: without ``from __future__ import annotations`` a parameter's, a
    return's, a module's or a class body's annotation runs when its statement
    does, here while the module is imported, before any guard."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE)
    (src / "premerge.py").write_text(_ALIASED + text)
    violations = offline_guard_violations(src, conftest)
    assert violations, text
    assert all(
        "premerge looks up GitTransport (as Transport) as bound in premerge while premerge "
        "is being imported" in v
        for v in violations
    ), violations


def test_an_annotation_evaluated_when_a_function_runs_needs_the_patched_binding(
    tmp_path: Path,
) -> None:
    """A ``def`` or ``class`` inside a function evaluates its annotations when
    the function runs: after the guards, so the binding read must be a patched one."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    nested = (
        "def outer():\n"
        "    def inner(x: {0}()) -> {0}(): ...\n"
        "    class C:\n        y: {0}()\n"
        "    return inner, C\n"
    )
    src = _plant(
        tmp_path,
        _GUARDED_PACKAGE
        | {"engine.py": _GUARDED_PACKAGE["engine.py"] + nested.format("GitTransport")},
    )
    assert offline_guard_violations(src, conftest) == []
    (src / "premerge.py").write_text(_ALIASED + nested.format("Transport"))
    violations = offline_guard_violations(src, conftest)
    assert _where(violations) == ["premerge.py:3", "premerge.py:3", "premerge.py:5"], violations
    assert all("where no active autouse offline guard" in v for v in violations), violations


@pytest.mark.parametrize(
    "text",
    [
        "from __future__ import annotations\n"
        + _ALIASED
        + "def f(x: Transport()) -> Transport(): ...\n"
        + "x: Transport() = None\n"
        + "class C:\n    y: Transport()\n",
        _ALIASED + "def f(self):\n    x: Transport() = 1\n    self.y: Transport() = 2\n",
    ],
    ids=["postponed by the module", "a function's variable"],
)
def test_an_annotation_python_never_evaluates_is_not_a_lookup(tmp_path: Path, text: str) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE)
    (src / "premerge.py").write_text(text)
    assert offline_guard_violations(src, conftest) == []


@pytest.mark.parametrize("unrelated_first", [False, True], ids=["after", "before"])
def test_an_unrelated_local_import_does_not_hide_an_aliased_lookup(
    tmp_path: Path, unrelated_first: bool
) -> None:
    """R2-F1: a name bound in two scopes is two bindings. Whichever comes first
    in the file, a function's own import of the alias does not make the
    module-level alias, which no guard patches, disappear from the check."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE | {"other.py": "class Transport: ...\n"})
    unguarded = "def f():\n    return Transport()\n"
    unrelated = "def g():\n    from .other import Transport\n    return Transport()\n"
    first, second = (unrelated, unguarded) if unrelated_first else (unguarded, unrelated)
    (src / "premerge.py").write_text(
        "from .git_transport import GitTransport as Transport\n" + first + second
    )
    violations = offline_guard_violations(src, conftest)
    lines = (
        ["premerge.py:4", "premerge.py:6"]
        if unrelated_first
        else ["premerge.py:3", "premerge.py:6"]
    )
    assert _where(violations) == lines, violations  # f's lookup and g's
    assert all(
        "premerge looks up GitTransport (as Transport), a name premerge also binds in g (line" in v
        for v in violations
    ), violations


_SHADOWING = {
    "a local import": "    from .git_transport import GitTransport\n",
    "a local import of another class": "    from .other import Transport as GitTransport\n",
    "a parameter": "    def h(GitTransport=None):\n        return GitTransport\n",
    "an assignment": "    GitTransport = None\n",
    "a global rebinding": "    global GitTransport\n    GitTransport = None\n",
    "a for target": "    for GitTransport in ():\n        pass\n",
    "a with target": "    with open('x') as GitTransport:\n        pass\n",
    "an except name": (
        "    try:\n        pass\n    except Exception as GitTransport:\n        pass\n"
    ),
    "a walrus": "    if (GitTransport := None):\n        pass\n",
    "a comprehension": "    return [GitTransport for GitTransport in ()]\n",
    "a match capture": "    match 1:\n        case GitTransport:\n            pass\n",
    "a nested class": "    class GitTransport:\n        pass\n",
    "a class body": None,
}


@pytest.mark.parametrize("construct", sorted(_SHADOWING))
def test_a_patched_name_bound_again_in_a_local_scope_is_refused(
    tmp_path: Path, construct: str
) -> None:
    """A lookup in a function that binds the guarded name itself reads that
    binding, which no guard patches. The check takes the bindings from
    CPython's symbol tables, so every construct that binds a name counts, and
    it refuses the name everywhere in the module rather than guess which scope
    a lookup sits in: the patched lookup of ``f`` is refused with the rest."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    engine = _GUARDED_PACKAGE["engine.py"]
    body = _SHADOWING[construct]
    if body is None:
        engine += "class K:\n    GitTransport = None\n"
    else:
        engine += "def g():\n" + body
    src = _plant(tmp_path, _GUARDED_PACKAGE | {"engine.py": engine, "other.py": "class T: ...\n"})
    violations = offline_guard_violations(src, conftest)
    assert "engine.py:3" in _where(violations), violations
    (first,) = [v for v in violations if "engine.py:3:" in v and "GitTransport," in v]
    assert "engine looks up GitTransport, a name engine also binds in " in first
    assert "Give the local binding another name" in first


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("TRANSPORT = GitTransport\n", id="a module-level assignment"),
        pytest.param("def h(t=GitTransport):\n    return t\n", id="a default value"),
        pytest.param("class K:\n    transport = GitTransport\n", id="a class body"),
        pytest.param("@GitTransport\ndef h():\n    pass\n", id="a decorator"),
        pytest.param("CALLS = [GitTransport]\n", id="a container"),
    ],
)
def test_a_lookup_made_while_the_module_is_imported_is_refused(tmp_path: Path, text: str) -> None:
    """A guard patches once the module is imported: what an import-time lookup
    keeps is the real transport, however patched the binding is later."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    src = _plant(tmp_path, _GUARDED_PACKAGE | {"engine.py": _GUARDED_PACKAGE["engine.py"] + text})
    violations = offline_guard_violations(src, conftest)
    assert len(violations) == 1, violations
    assert _where(violations)[0].startswith("engine.py:"), violations
    assert (
        "engine looks up GitTransport as bound in engine while engine is being imported"
        in (violations[0])
    )


# R4-F1: a function body runs after the guards patch only when nothing that
# runs while the package is imported may call it. Each text is appended to the
# module it is keyed by; the location is the guarded lookup's.
_RUN_AT_IMPORT = {
    "a lambda called at once": ({"engine.py": "(lambda: GitTransport())()\n"}, "engine.py:4"),
    "a module-level call": ({"engine.py": "f(None)\n"}, "engine.py:3"),
    "an assignment of a call": ({"engine.py": "TRANSPORT = f(None)\n"}, "engine.py:3"),
    "a class body": ({"engine.py": "class K:\n    t = f(None)\n"}, "engine.py:3"),
    "a default value": ({"engine.py": "def h(t=f(None)):\n    return t\n"}, "engine.py:3"),
    "a decorator that calls": (
        {"engine.py": "def deco(g):\n    return g()\n@deco\ndef h():\n    return GitTransport()\n"},
        "engine.py:8",
    ),
    "a named lambda called": (
        {"engine.py": "build = lambda: GitTransport()\nbuild()\n"},
        "engine.py:4",
    ),
    "a function stored": ({"engine.py": "HANDLERS = {'f': f}\n"}, "engine.py:3"),
    "a function passed": ({"engine.py": "RESULTS = list(map(f, [None]))\n"}, "engine.py:3"),
    "a call from another module": (
        {"other.py": "from .engine import f\nf(None)\n"},
        "engine.py:3",
    ),
    "a call through a module alias": (
        {"other.py": "from . import engine as e\nTRANSPORT = e.f(None)\n"},
        "engine.py:3",
    ),
    "an instance made": (
        {
            "engine.py": "class Holder:\n    def __init__(self):\n        self.t = GitTransport()\n"
            "HOLDER = Holder()\n"
        },
        "engine.py:6",
    ),
    "an enum's members": (
        {
            "engine.py": "import enum\nclass Kind(enum.Enum):\n    A = 1\n"
            "    def __init__(self, value):\n        self.t = GitTransport()\n"
        },
        "engine.py:8",
    ),
    "a nested function called": (
        {
            "engine.py": "def outer():\n    def inner():\n        return GitTransport()\n"
            "    return inner()\nouter()\n"
        },
        "engine.py:6",
    ),
    "a base's subclass hook": (
        {
            "engine.py": "class Base:\n    def __init_subclass__(cls):\n"
            "        cls.t = GitTransport()\nclass Sub(Base):\n    pass\n"
        },
        "engine.py:6",
    ),
    "a client built at import": ({"github.py": "CLIENT = C()\n"}, "github.py:4"),
    "a class body calling its own function": (
        {"engine.py": "class K:\n    def m():\n        return GitTransport()\n    x = m()\n"},
        "engine.py:6",
    ),
    "a class body calling its own lambda": (
        {"engine.py": "class K:\n    m = lambda: GitTransport()\n    x = m()\n"},
        "engine.py:5",
    ),
    "a descriptor's __set_name__": (
        {
            "engine.py": "class D:\n    def __set_name__(self, owner, name):\n"
            "        self.t = GitTransport()\nclass K:\n    d = D()\n"
        },
        "engine.py:6",
    ),
    "a class subscripted in an annotation": (
        {
            "engine.py": "class G:\n    def __class_getitem__(cls, item):\n"
            "        return GitTransport()\ndef use(g: G[int]) -> None:\n    pass\n"
        },
        "engine.py:6",
    ),
    "a TYPE_CHECKING the module assigns": (
        {"engine.py": "TYPE_CHECKING = True\nif TYPE_CHECKING:\n    f(None)\n"},
        "engine.py:3",
    ),
}


def _append(tmp_path: Path, texts: Mapping[str, str]) -> Path:
    files = dict(_GUARDED_PACKAGE)
    for name, text in texts.items():
        files[name] = files.get(name, "") + text
    return _plant(tmp_path, files)


@pytest.mark.parametrize(("texts", "where"), _RUN_AT_IMPORT.values(), ids=list(_RUN_AT_IMPORT))
def test_a_lookup_in_a_function_the_import_may_run_is_refused(
    tmp_path: Path, texts: Mapping[str, str], where: str
) -> None:
    """R4-F1: what runs while the package is imported is the modules' own code
    and every function or lambda it may reach, through a call, a name passed or
    stored, a decorator, a class statement or a nested definition, in any
    package module; a guarded lookup in any of them runs before the fixtures
    patch, and is refused with the way the import reaches it."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    violations = offline_guard_violations(_append(tmp_path, texts), conftest)
    refused = [
        v
        for v in violations
        if v.split(": ")[0].endswith(f"/{where}")
        and "which may run while the package is being imported" in v
    ]
    assert refused, violations


def test_the_refusal_names_how_the_import_reaches_the_lookup(tmp_path: Path) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    texts = {
        "engine.py": "def make():\n    return f(None)\n",
        "other.py": "from .engine import make\nTRANSPORT = make()\n",
    }
    violations = offline_guard_violations(_append(tmp_path, texts), conftest)
    assert _where(violations) == ["engine.py:3", "engine.py:3"], violations
    first = violations[0]
    assert "engine looks up GitTransport as bound in engine inside f() (line 2)" in first
    assert (
        "autoforge/other.py:2 names make; " in first and "autoforge/engine.py:5 names f." in first
    ), first
    assert "call it from the function that needs it" in first


_RUN_IN_A_TEST = {
    "called from a function": "def g():\n    return f(None)\n",
    "an inert decorator": (
        "import functools\n@functools.cache\ndef h():\n    return GitTransport()\n"
    ),
    "a property of a class never made": (
        "class K:\n    @property\n    def t(self):\n        return GitTransport()\n"
    ),
    "a dataclass never made": (
        "from dataclasses import dataclass\n@dataclass\nclass D:\n    x: int = 0\n"
        "    def t(self):\n        return GitTransport()\n"
    ),
    "an exception class": "class E(Exception):\n    def t(self):\n        return GitTransport()\n",
    "a named lambda": "build = lambda: GitTransport()\n",
    "a class in an annotation": (
        "class Holder:\n    def __init__(self):\n        self.t = GitTransport()\n"
        "def use(h: Holder) -> Holder | None:\n    return h\n"
        "def make() -> Holder:\n    return Holder()\n"
    ),
    "under TYPE_CHECKING": (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    TRANSPORT = f(None)\n"
    ),
    "under __main__": "if __name__ == '__main__':\n    f(None)\n",
}


@pytest.mark.parametrize("text", _RUN_IN_A_TEST.values(), ids=list(_RUN_IN_A_TEST))
def test_a_lookup_only_a_test_may_run_passes(tmp_path: Path, text: str) -> None:
    """The permitted neighbours of R4-F1: a function the import defines, names
    only in an annotation, decorates inertly or reaches only from another
    function runs when a test calls it, after the guards patch."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    assert offline_guard_violations(_append(tmp_path, {"engine.py": text}), conftest) == []


def test_patched_lookups_beside_unrelated_local_bindings_pass(tmp_path: Path) -> None:
    """The refusals above are of the guarded names only: a function's own
    names, a local import of something else and a lookup through the patched
    module, inside a function, are all left alone."""
    conftest = tmp_path / "conftest.py"
    conftest.write_text(_GUARD)
    engine = _GUARDED_PACKAGE["engine.py"] + (
        "from . import engine as eng\n"
        "def g(transport=None):\n"
        "    from .other import T as Transport\n"
        "    remote = GitRemote.https('x')\n"
        "    return transport or Transport() or eng.GitTransport(remote=remote)\n"
        "build = lambda: GitTransport()\n"
    )
    src = _plant(tmp_path, _GUARDED_PACKAGE | {"engine.py": engine, "other.py": "class T: ...\n"})
    assert offline_guard_violations(src, conftest) == []


@pytest.mark.parametrize(
    "conftest_text",
    [
        pytest.param(_GUARD.replace("@pytest.fixture(autouse=True)\n", ""), id="no decorator"),
        pytest.param(
            _GUARD.replace("@pytest.fixture(autouse=True)", "@pytest.fixture"), id="not autouse"
        ),
        pytest.param(_GUARD.replace("autouse=True", "autouse=False"), id="autouse off"),
        pytest.param(_GUARD.replace("(monkeypatch)", "(request)"), id="no monkeypatch parameter"),
        pytest.param(
            _GUARD.replace("    monkeypatch.setattr", "    if False:\n        monkeypatch.setattr"),
            id="in a nested block",
        ),
        pytest.param(
            _GUARD.replace(
                '    monkeypatch.setattr(engine_module, "GitTransport"',
                '    def later():\n        monkeypatch.setattr(engine_module, "GitTransport"',
            )
            .replace(
                '    monkeypatch.setattr(engine_module, "GitRemote"',
                '        monkeypatch.setattr(engine_module, "GitRemote"',
            )
            .replace(
                '    monkeypatch.setattr(github_module, "https_get"',
                '        monkeypatch.setattr(github_module, "https_get"',
            ),
            id="in a nested function",
        ),
        pytest.param(
            _GUARD.replace(
                '    monkeypatch.setattr(engine_module, "GitTransport"',
                '    yield\n    monkeypatch.setattr(engine_module, "GitTransport"',
            ),
            id="after the yield",
        ),
        pytest.param(_GUARD + "def _guard(monkeypatch):\n    pass\n", id="replaced by name"),
    ],
)
def test_a_patch_outside_an_active_autouse_fixture_guards_nothing(
    tmp_path: Path, conftest_text: str
) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(conftest_text)
    assert _guarded_modules(conftest) == {}
    src = _plant(tmp_path, _GUARDED_PACKAGE)
    violations = offline_guard_violations(src, conftest)
    assert _where(violations) == ["engine.py:3", "engine.py:3", "github.py:4"], violations
    assert "(they patch GitTransport in nothing)" in violations[0]


def test_an_autouse_fixture_patches_before_its_yield_under_either_spelling(
    tmp_path: Path,
) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(
        "from pytest import fixture\n"
        "import autoforge.engine as engine_module\n"
        "@fixture(autouse=True)\n"
        "def _guard(monkeypatch):\n"
        "    import autoforge.github as github_module\n"
        '    monkeypatch.setattr(engine_module, "GitTransport", object)\n'
        '    monkeypatch.setattr(engine_module, "GitRemote", object)\n'
        '    monkeypatch.setattr(github_module, "https_get", object)\n'
        "    yield\n"
    )
    assert _guarded_modules(conftest) == {
        "GitTransport": {"engine"},
        "GitRemote": {"engine"},
        "https_get": {"github"},
    }
    assert offline_guard_violations(_plant(tmp_path, _GUARDED_PACKAGE), conftest) == []
