"""The package's module boundaries and dependency directions (#575, R3 of #574's audit).

``AGENTS.md`` and ``docs/agent-guides/architecture.md`` state rules about
which module may know what, and #574's audit found that several of them held
only because nobody had broken them yet (``docs/architecture-audit.md``, F6,
F8, F4). These tests pin them, by reading ``src/autoforge`` with :mod:`ast`
and nothing else: no module is imported, so a test here never runs the code
it reads.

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
  executor modules (F6);
- **CLI flags stay with their owners**: a provider's flags only in
  ``providers.py``, a ``bwrap`` flag only in ``sandbox_bwrap.py``, and the
  engine names no provider (F6);
- **the engine does not grow**: a ratchet on ``ControllerEngine``'s lines and
  methods and on ``engine.py``'s lines, which fails both when they grow and
  when they shrink without the pin following (F4);
- **the offline guard stays effective**: every call of the controller's git
  transport and remote, and of the exact read's HTTPS transport, looks the
  name up where the autouse guards of ``tests/conftest.py`` patch it, so a
  code move cannot route a test to the network unseen (ADR 0016 §8 A1, in
  coordination with #576's R2 seams).

Each checker takes the package directory, so the second half of this module
plants each kind of violation in a package of its own under ``tmp_path`` and
shows the diagnostic it gets: the file and line, the rule, and what to do
instead. Where a rule has a permitted neighbour (a shared flag, an allowed
import, a docstring), it is planted beside the violation and passes.

Limits, by design: the graph is built from ``import`` statements; the package
has no ``importlib`` or ``__import__`` call, and a test here fails if one
appears, since a dynamic import would be an edge the graph cannot see. A
flag check compares whole string literals outside docstrings, so a flag
spelled inside a longer message is not seen. These tests read the source;
they say nothing about what a test double patches at run time beyond the
offline guards named above (#576's R2 owns the rest).
"""

from __future__ import annotations

import ast
import re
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


def _import_aliases(tree: ast.Module) -> dict[str, str]:
    """What each name a module binds by importing it stands for: ``o`` for ``os``
    after ``import os as o``, ``system`` for ``os.system`` after ``from os import
    system``."""
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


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
        aliases = _import_aliases(tree)
        imported_process_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in PROCESS_MODULES:
                        imported_process_modules.add((root, node.lineno))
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
                dotted = _dotted(node.func)
                head, _, rest = dotted.partition(".")
                dotted = ".".join(filter(None, (aliases.get(head, head), rest)))
                if PROCESS_CALLS.match(dotted):
                    found.append(f"{where}:{node.lineno}: {name} calls {dotted}(). {executor}")
        for module, line in sorted(imported_process_modules):
            if module == "subprocess" and name in SUBPROCESS_OWNERS:
                continue
            if module == "subprocess" and name in SUBPROCESS_EXCEPTIONS:
                allowed = SUBPROCESS_EXCEPTIONS[name]
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Attribute)
                        and isinstance(node.value, ast.Name)
                        and node.value.id == "subprocess"
                        and node.attr not in allowed
                    ):
                        found.append(
                            f"{where}:{node.lineno}: {name} uses subprocess.{node.attr}; it "
                            f"imports subprocess only to name {sorted(allowed)}. {executor}"
                        )
                continue
            found.append(f"{where}:{line}: {name} imports {module}. {executor}")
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
# (``_no_network_exact_read``). Each guard patches the name in the module
# that looks it up; a lookup anywhere else would not see the patch.
GUARDED_NAMES: Mapping[str, str] = {
    "GitTransport": "git_transport",
    "GitRemote": "git_transport",
    "https_get": "github",
}


def _guarded_modules(conftest: Path) -> dict[str, set[str]]:
    """For each guarded name, the modules whose binding of it conftest patches."""
    tree = _parse(conftest)
    patched: dict[str, set[str]] = {}
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        aliases = {}
        for node in ast.walk(func):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith(PACKAGE + ".") and alias.asname:
                        aliases[alias.asname] = alias.name[len(PACKAGE) + 1 :]
        for node in ast.walk(func):
            if (
                isinstance(node, ast.Call)
                and _dotted(node.func).endswith("monkeypatch.setattr")
                and len(node.args) >= 2
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id in aliases
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in GUARDED_NAMES
            ):
                patched.setdefault(node.args[1].value, set()).add(aliases[node.args[0].id])
    return patched


def offline_guard_violations(src: Path, conftest: Path = CONFTEST) -> list[str]:
    """Every call of a guarded name looks it up where a guard patches it.

    ``GitTransport(...)`` in module M looks the name up in M, and
    ``git_transport.GitTransport(...)`` in the owning module: the call is
    guarded when conftest patches that module's binding. A guarded name used
    only in an annotation starts nothing and is not asked about.
    """
    patched = _guarded_modules(conftest)
    found = []
    for name, path in modules(src).items():
        tree = _parse(path)
        called = _calls_in(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in GUARDED_NAMES:
                used, looked_up_in = node.id, name
            elif (
                isinstance(node, ast.Attribute)
                and node.attr in GUARDED_NAMES
                and isinstance(node.value, ast.Name)
                and node.value.id == GUARDED_NAMES[node.attr]
            ):
                used, looked_up_in = node.attr, GUARDED_NAMES[node.attr]
            else:
                continue
            if id(node) not in called or looked_up_in in patched.get(used, set()):
                continue
            found.append(
                f"{_display(path)}:{node.lineno}: {name} calls {used} as bound in "
                f"{looked_up_in}, where no autouse offline guard of tests/conftest.py "
                f"replaces it (they patch it in {sorted(patched.get(used, set())) or 'nothing'}), "
                "so a test reaching this line could reach the network. Build it where the "
                "guard patches it, or extend the guard to this binding (ADR 0016 §8 A1, "
                "#576's R2 seams)."
            )
    return found


def _calls_in(tree: ast.Module) -> frozenset[int]:
    """The ids of every expression a module calls or passes as an argument."""
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            out.add(id(node.func))
            if isinstance(node.func, ast.Attribute):
                out.add(id(node.func.value))
            out.update(id(arg) for arg in node.args)
            out.update(id(kw.value) for kw in node.keywords)
        elif isinstance(node, ast.BoolOp):
            out.update(id(value) for value in node.values)
    return frozenset(out)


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


def test_a_transport_built_where_the_offline_guard_does_not_patch_is_refused(
    tmp_path: Path,
) -> None:
    conftest = tmp_path / "conftest.py"
    conftest.write_text(
        "def _guard(monkeypatch):\n"
        "    import autoforge.engine as engine_module\n"
        "    import autoforge.github as github_module\n"
        '    monkeypatch.setattr(engine_module, "GitTransport", object)\n'
        '    monkeypatch.setattr(engine_module, "GitRemote", object)\n'
        '    monkeypatch.setattr(github_module, "https_get", object)\n'
    )
    src = _plant(
        tmp_path,
        {
            "git_transport.py": "class GitRemote: ...\nclass GitTransport: ...\n",
            "github.py": "def https_get(r): ...\nclass C:\n    def __init__(s, h=None):\n"
            "        s.h = h or https_get\n",
            "engine.py": (
                "from .git_transport import GitRemote, GitTransport\n"
                "def f(r):\n    return GitTransport(remote=r or GitRemote.https('x'))\n"
            ),
            "effect_ops.py": (
                "from .git_transport import GitTransport\n"
                "def f(t: GitTransport) -> GitTransport:\n    return t\n"
            ),
        },
    )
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
    assert [v.split(": ")[0].rsplit("/", 1)[1] for v in violations] == [
        "premerge.py:5",
        "premerge.py:6",
        "premerge.py:8",
    ], violations
    assert "premerge calls GitTransport as bound in premerge, where no autouse" in violations[0]
    assert "(they patch it in ['engine'])" in violations[0]
    assert "premerge calls GitTransport as bound in git_transport" in violations[1]
    assert "premerge calls https_get as bound in premerge" in violations[2]
