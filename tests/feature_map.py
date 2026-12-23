"""The feature map pilot: workflows joined to their invariants, code, tests and docs (#578).

No test: the tool behind ``tests/feature_map.toml``, a small repository-native
map of a few user-visible workflows (``resume``, ``unblock``, candidate
validation, the review certificate, inline review). Each feature joins a
stable ID to the operator's intent, the invariants the workflow keeps, and
its entrypoints, code, tests and documents::

    uv run python -m tests.feature_map check                 # drift, exit 1 on any
    uv run python -m tests.feature_map check --base main     # also: no ID dropped or reused
    uv run python -m tests.feature_map context FM-RESUME     # a bounded brief for an agent
    uv run python -m tests.feature_map suggest src/autoforge/inline_review.py
    uv run python -m tests.feature_map suggest --base main   # for what changed since main

**Guidance, never authority** (docs/feature-map.md). Nothing in the
controller, its prompts, ``make check`` or CI reads the map or this tool,
and ``tests/test_feature_map.py`` fails when one does. A brief rendered from
it is repository text like any other, which a reader weighs, never policy.
A suggestion names the tests to read and run first, beside the FAST
selection of ``tests/fast_targets.py`` for the same paths, which it reuses
rather than replaces; it runs nothing, and neither of them is evidence or
narrows what ``make check``, CI or the controller's ``validation.commands``
run (ADR 0010 D1, D3).

**Drift.** :func:`drift` lists every way the map disagrees with the
repository: an ID out of shape, repeated or retired; a code, document, test
or entrypoint file that does not exist or leaves the repository, by its
spelling or through a symbolic link; a test module, mapped or not, that
does so, which leaves no FAST selection to compare; a document heading that
is not there; a test that is not a function, or a method of a test class, that pytest
would collect as far as its module's text says (:func:`_test_definition_problem`);
a ``py:`` entrypoint that is not defined where it says or a ``cli:`` one
that is not a subcommand; a feature whose brief is over
:data:`CONTEXT_LIMIT`; a code path whose FAST selection holds none of its
feature's test modules, where the two maps disagree.
``tests/test_feature_map.py`` runs it, so the full suite fails while the
map has drifted. What a check without a base cannot see is an ID that was
renamed, dropped or brought back: ``check --base`` compares with the map at
the merge base, whose every feature must still be a feature or ``retired``,
and whose every ``retired`` ID must still be ``retired``.

Everything is read statically: modules are parsed, never imported, except
:mod:`autoforge.cli`, whose parser names the subcommands. Every file read in
the worktree, the map itself and each test module of the FAST import scan
included, is one :func:`_located` found inside the repository first. No graph
database, index or model is involved, and nothing is written.
"""

from __future__ import annotations

import argparse
import ast
import keyword
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path, PurePosixPath

from tests import fast_targets as ft

REPO_ROOT = ft.REPO_ROOT
MAP_PATH = PurePosixPath("tests/feature_map.toml")

ID_PATTERN = re.compile(r"FM-[A-Z0-9]+(?:-[A-Z0-9]+)*")

# The bounds that keep the map and every brief small enough to hand an agent
# whole: the file, the number of features, each list and each string. A brief
# is one feature rendered by :func:`render`.
MAX_MAP_BYTES = 64 * 1024
MAX_FEATURES = 16
MAX_ITEMS = {"invariants": 6, "entrypoints": 6, "code": 8, "tests": 10, "docs": 6}
MAX_CHARS = {"id": 48, "title": 80, "intent": 300, "item": 300}
CONTEXT_LIMIT = 4000

NOT_AUTHORITY = (
    "the feature map is guidance, not authority or evidence: it narrows nothing; "
    "`make check`, CI and the controller's validation decide (docs/feature-map.md)"
)


class MapError(Exception):
    """The map file is missing, outside the repository, not TOML, out of shape or over a bound."""


class BriefTooLong(Exception):
    """A feature's brief is over :data:`CONTEXT_LIMIT`, though each of its parts is in bounds."""


class UnsafeSuite(Exception):
    """Test modules the FAST import scan may not read: there is no FAST selection.

    ``problems`` has one line per file. A selection made without them would
    look complete and miss what they import, so none is made.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True)
class Feature:
    id: str
    title: str
    intent: str
    invariants: tuple[str, ...]
    entrypoints: tuple[str, ...]
    code: tuple[str, ...]
    tests: tuple[str, ...]
    docs: tuple[str, ...]


FEATURE_KEYS = tuple(f.name for f in fields(Feature))
LIST_KEYS = tuple(MAX_ITEMS)


@dataclass(frozen=True)
class FeatureMap:
    features: tuple[Feature, ...]
    retired: tuple[str, ...]

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(f.id for f in self.features)

    def get(self, feature_id: str) -> Feature | None:
        return next((f for f in self.features if f.id == feature_id), None)


# -- reading the map ---------------------------------------------------------------------


def _string(value: object, what: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MapError(f"{what} must be a non-empty string")
    if len(value) > limit or "\n" in value:
        raise MapError(f"{what} must be one line of at most {limit} characters")
    return value


def _strings(value: object, what: str, limit: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise MapError(f"{what} must be a non-empty list")
    if len(value) > limit:
        raise MapError(f"{what} holds {len(value)} items, at most {limit}")
    return tuple(_string(v, f"{what}[{i}]", MAX_CHARS["item"]) for i, v in enumerate(value))


def parse(text: str) -> FeatureMap:
    """The map ``text`` holds, or :class:`MapError` naming the first problem of shape."""
    if len(text.encode("utf-8")) > MAX_MAP_BYTES:
        raise MapError(f"the map is over {MAX_MAP_BYTES} bytes")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise MapError(f"the map is not TOML: {exc}") from exc
    unknown = sorted(set(data) - {"feature", "retired"})
    if unknown:
        raise MapError(f"unknown top-level keys: {', '.join(unknown)}")
    retired = data.get("retired", [])
    if not isinstance(retired, list) or not all(isinstance(r, str) for r in retired):
        raise MapError("retired must be a list of IDs")
    raw = data.get("feature")
    if not isinstance(raw, list) or not raw:
        raise MapError("the map holds no [[feature]]")
    if len(raw) > MAX_FEATURES:
        raise MapError(f"the map holds {len(raw)} features, at most {MAX_FEATURES}")
    features = []
    for n, entry in enumerate(raw, start=1):
        what = f"feature {n}"
        if not isinstance(entry, dict):
            raise MapError(f"{what} must be a table")
        keys = set(entry)
        if keys != set(FEATURE_KEYS):
            missing, extra = sorted(set(FEATURE_KEYS) - keys), sorted(keys - set(FEATURE_KEYS))
            raise MapError(f"{what}: missing keys {missing}, unknown keys {extra}")
        what = f"feature {n} ({entry['id']!r})"
        features.append(
            Feature(
                id=_string(entry["id"], f"{what} id", MAX_CHARS["id"]),
                title=_string(entry["title"], f"{what} title", MAX_CHARS["title"]),
                intent=_string(entry["intent"], f"{what} intent", MAX_CHARS["intent"]),
                **{k: _strings(entry[k], f"{what} {k}", MAX_ITEMS[k]) for k in LIST_KEYS},
            )
        )
    return FeatureMap(tuple(features), tuple(retired))


def load(root: Path = REPO_ROOT) -> FeatureMap:
    """The map at ``root``'s ``tests/feature_map.toml``."""
    file, problem = _located(root, str(MAP_PATH))
    if file is None:
        raise MapError(f"the path {problem}")
    data = file.read_bytes()
    if len(data) > MAX_MAP_BYTES:
        raise MapError(f"{MAP_PATH} is over {MAX_MAP_BYTES} bytes")
    return parse(data.decode("utf-8"))


# -- what the map names, resolved against the repository ---------------------------------


def _located(root: Path, path: str) -> tuple[Path | None, str]:
    """The file ``path`` names inside ``root``, or ``None`` and what is wrong with it.

    Every file this module reads goes through here first: the map, what it
    names, and the test modules of :func:`fast_selection`'s scan. ``path``
    must be a plain relative path, and the file it reaches once every
    symbolic link on the way is followed must still be inside ``root``: a
    link in the repository to another place in it is fine.
    """
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts or "\\" in path or p.as_posix() != path:
        return None, "is not a relative path inside the repository"
    file = root / p
    try:
        inside = file.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):  # a link loop, or a NUL in the name
        return None, f"names {path}, which cannot be resolved"
    if not inside:
        return None, f"names {path}, which a symbolic link takes outside the repository"
    if not file.is_file():
        return None, f"names {path}, which does not exist"
    return file, ""


def headings(text: str) -> set[str]:
    """The text of every ATX heading of a Markdown document, outside code fences."""
    found: set[str] = set()
    fence: str | None = None
    for line in text.splitlines():
        stripped = line.lstrip()
        marker = re.match(r"(`{3,}|~{3,})", stripped)
        if marker and len(line) - len(stripped) <= 3:
            if fence is None:
                fence = marker.group(1)
                continue
            closes = marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence)
            if closes and not stripped[len(marker.group(1)) :].strip():
                fence = None
                continue
        if fence is not None:
            continue
        m = re.match(r" {0,3}#{1,6}[ \t]+(.*)$", line)
        if m:
            found.add(re.sub(r"[ \t]+#+[ \t]*$", "", m.group(1)).strip())
    return found


Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _definition(body: Sequence[ast.stmt], name: str) -> Definition | None:
    """The ``def`` or ``class`` statement of ``body`` that binds ``name``: the last one."""
    found = [n for n in body if isinstance(n, Definition) and n.name == name]
    return found[-1] if found else None


def _defined(tree: ast.Module, qualname: str) -> bool:
    """Whether ``qualname`` (``f``, ``Class``, ``Class.method``) is defined in ``tree``."""
    body: Sequence[ast.stmt] = tree.body
    for part in qualname.split("."):
        node = _definition(body, part)
        if node is None:
            return False
        body = node.body if isinstance(node, ast.ClassDef) else ()
    return True


# Decorators that make a ``test*`` function something pytest does not collect,
# by the last part of their name (``pytest.fixture(...)``, ``fixture``).
NOT_A_TEST = {"fixture": "a fixture", "property": "a property", "cached_property": "a property"}


def _decorator_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr
    return target.id if isinstance(target, ast.Name) else ""


def _opts_out(body: Sequence[ast.stmt]) -> bool:
    """Whether ``body`` (a module's or a class's) sets ``__test__ = False``."""
    for node in body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "__test__" for t in targets):
            if isinstance(value, ast.Constant) and not value.value:
                return True
    return False


def _test_definition_problem(tree: ast.Module, parts: Sequence[str], path: str) -> str | None:
    """Why ``parts`` (``test_x``, or ``TestX`` and ``test_x``) is no test of ``path`` pytest runs.

    Read from the module's text alone: the test is a plain ``def``, in the
    module's body or in a ``class`` there with no constructor, that no
    decorator of :data:`NOT_A_TEST` and no ``__test__ = False`` takes out. An
    ``async def`` is refused, since the suite has no plugin to run one.
    What only importing the module shows is out of reach: a base class's
    constructor, a decorator under another name, a later assignment, a
    module-level skip, a marker, a ``conftest.py`` hook.
    """
    *classes, name = parts
    body: Sequence[ast.stmt] = tree.body
    if _opts_out(body):
        return "is in a module that sets __test__ = False"
    for class_name in classes:
        cls = _definition(body, class_name)
        if cls is None:
            return f"is not defined in {path}"
        if not isinstance(cls, ast.ClassDef):
            return f"names {class_name}, which is a function and not a test class"
        body = cls.body
        if _opts_out(body):
            return f"is in {class_name}, which sets __test__ = False"
        if _definition(body, "__init__") or _definition(body, "__new__"):
            return f"is in {class_name}, which has a constructor: pytest collects none of it"
    test = _definition(body, name)
    if test is None:
        return f"is not defined in {path}"
    if isinstance(test, ast.ClassDef):
        return "is a class and not a test function"
    if isinstance(test, ast.AsyncFunctionDef):
        return "is an async def, which the suite has no plugin to run"
    for decorator in test.decorator_list:
        if what := NOT_A_TEST.get(_decorator_name(decorator)):
            return f"is {what} and not a test"
    return None


def _module_file(root: Path, module: str) -> tuple[Path | None, str]:
    """The file of an ``autoforge`` or ``tests`` module, or ``None`` and what is wrong."""
    parts = module.split(".")
    unknown = f"names {module}, which is no autoforge or tests module"
    if not all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
        return None, f"names {module!r}, which is not a dotted module name"
    if parts[0] not in ("autoforge", "tests"):
        return None, unknown
    base = "/".join(("src", *parts) if parts[0] == "autoforge" else parts)
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if (root / candidate).is_file():
            return _located(root, candidate)
    return None, unknown


def cli_commands() -> frozenset[str]:
    """The subcommands of ``autoforge``'s parser."""
    from autoforge.cli import build_parser

    for action in build_parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return frozenset(action.choices)
    return frozenset()


class _Trees:
    """Each Python file parsed once while its size and modification time stay the same."""

    _parsed: dict[Path, tuple[tuple[int, int], ast.Module]] = {}

    def __call__(self, path: Path) -> ast.Module:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        cached = self._parsed.get(path)
        if cached is None or cached[0] != stamp:
            cached = (stamp, ast.parse(path.read_bytes(), filename=str(path)))
            self._parsed[path] = cached
        return cached[1]


_IMPORTERS: dict[tuple[object, ...], dict[str, frozenset[str]]] = {}


def _suite_files(root: Path) -> tuple[Path, ...]:
    """``ft.suite_files(root)``, or :class:`UnsafeSuite` when one is not inside ``root``."""
    files, problems = [], []
    for listed in ft.suite_files(root):
        file, problem = _located(root, listed.relative_to(root).as_posix())
        if file is None:
            problems.append(f"no FAST selection: its import scan {problem}")
        else:
            files.append(file)
    if problems:
        raise UnsafeSuite(problems)
    return tuple(files)


def fast_selection(paths: Iterable[str], root: Path = REPO_ROOT) -> ft.Selection:
    """``ft.select(paths, root=root)``, with its import scan kept while no test module changes.

    The scan parses every test module and is most of a selection's cost; the
    drift check and a suggestion each make one. The selection itself is
    ``tests/fast_targets.py``'s rule, unchanged (``tests/test_feature_map.py``
    compares the two). The scan is handed the files :func:`_suite_files` found
    inside the repository and lists none itself; one that is not raises
    :class:`UnsafeSuite` before any is read.
    """
    files = _suite_files(root)
    suite = tuple(sorted(f.stem for f in files))
    stamp = tuple((f.name, st.st_mtime_ns, st.st_size) for f in files for st in [f.stat()])
    key = (str(root), stamp)
    if key not in _IMPORTERS:
        _IMPORTERS.clear()
        _IMPORTERS[key] = ft.importers_in(files)
    imported_by = _IMPORTERS[key]
    choices = tuple(
        ft.choose(path, suite=suite, imported_by=imported_by) for path in sorted(set(paths))
    )
    return ft.Selection(choices, suite)


def _test_problem(node_id: str, root: Path, trees: _Trees) -> str | None:
    path, _, name = node_id.partition("::")
    p = PurePosixPath(path)
    if not name or p.parent != PurePosixPath("tests") or not re.fullmatch(r"test_\w+\.py", p.name):
        return "is not tests/test_<x>.py::<test> or tests/test_<x>.py::<Class>::<test>"
    if p.stem in ft.LIVE_ONLY:
        return "is in a module whose every test the default options deselect"
    file, problem = _located(root, path)
    if file is None:
        return problem
    parts = name.split("::")
    if len(parts) > 2 or not all(re.fullmatch(r"\w+", s) for s in parts):
        return "names no plain test: a parametrized ID is not stable"
    if not parts[-1].startswith("test") or (len(parts) == 2 and not parts[0].startswith("Test")):
        return "names something pytest does not collect as a test"
    return _test_definition_problem(trees(file), parts, path)


def _entrypoint_problem(
    entry: str, root: Path, trees: _Trees, commands: Callable[[], frozenset[str]]
) -> str | None:
    kind, _, rest = entry.partition(":")
    if kind == "cli":
        if rest not in commands():
            return f"is not a subcommand of autoforge ({', '.join(sorted(commands()))})"
        return None
    if kind == "py":
        module, _, qualname = rest.partition(":")
        if not module or not qualname:
            return "is not py:<module>:<qualified name>"
        file, problem = _module_file(root, module)
        if file is None:
            return problem
        if not _defined(trees(file), qualname):
            return f"is not defined in {file.relative_to(root).as_posix()}"
        return None
    return "is neither cli:<subcommand> nor py:<module>:<qualified name>"


def _doc_problem(entry: str, root: Path, docs: dict[Path, set[str]]) -> str | None:
    path, sep, heading = entry.partition("#")
    file, problem = _located(root, path)
    if file is None:
        return problem
    if sep:
        if file not in docs:
            docs[file] = headings(file.read_text(encoding="utf-8"))
        if heading not in docs[file]:
            return f"names a heading {path} does not have"
    return None


def drift(
    fmap: FeatureMap,
    root: Path = REPO_ROOT,
    *,
    commands: Callable[[], frozenset[str]] = cli_commands,
) -> list[str]:
    """Every way ``fmap`` disagrees with the repository at ``root``; empty when none."""
    problems: list[str] = []
    trees = _Trees()
    docs: dict[Path, set[str]] = {}
    seen: set[str] = set()
    for rid in fmap.retired:
        if not ID_PATTERN.fullmatch(rid):
            problems.append(f"retired {rid!r}: not an ID (FM-<WORDS>)")
        if rid in seen:
            problems.append(f"retired {rid!r}: listed twice")
        seen.add(rid)
    retired = set(fmap.retired)
    seen = set()
    for f in fmap.features:
        say = problems.append
        if not ID_PATTERN.fullmatch(f.id):
            say(f"{f.id}: not an ID (FM-<WORDS>)")
        if f.id in seen:
            say(f"{f.id}: the ID of two features")
        if f.id in retired:
            say(f"{f.id}: a retired ID is never reused")
        seen.add(f.id)
        for key in LIST_KEYS:
            values = getattr(f, key)
            for dup in sorted({v for v in values if values.count(v) > 1}):
                say(f"{f.id} {key} {dup!r}: listed twice")
        for path in f.code:
            file, problem = _located(root, path)
            if file is None:
                say(f"{f.id} code {path!r}: {problem}")
        for node_id in f.tests:
            if problem := _test_problem(node_id, root, trees):
                say(f"{f.id} test {node_id!r}: {problem}")
        for entry in f.entrypoints:
            if problem := _entrypoint_problem(entry, root, trees, commands):
                say(f"{f.id} entrypoint {entry!r}: {problem}")
        for entry in f.docs:
            if problem := _doc_problem(entry, root, docs):
                say(f"{f.id} doc {entry!r}: {problem}")
        try:
            brief(f)
        except BriefTooLong as exc:
            say(str(exc))
    problems += _fast_disagreements(fmap, root)
    return problems


def _fast_disagreements(fmap: FeatureMap, root: Path) -> list[str]:
    """Code paths whose FAST selection holds none of their feature's test modules.

    The map reuses ADR 0010's mapping rather than keeping a second one: a
    feature's code path is expected to be one where a change already makes
    ``make test-fast`` run at least one of the feature's test modules. When
    it does not, one of the two maps is wrong about where a regression in
    that workflow shows first. Without a FAST selection to compare
    (:class:`UnsafeSuite`), what prevents it is the disagreement.
    """
    paths = {p for f in fmap.features for p in f.code if _located(root, p)[0]}
    if not paths:
        return []
    try:
        choices = {c.path: c for c in fast_selection(paths, root).choices}
    except UnsafeSuite as exc:
        return list(exc.problems)
    problems = []
    for f in fmap.features:
        modules = {PurePosixPath(t.partition("::")[0]).stem for t in f.tests}
        for path in f.code:
            choice = choices.get(path)
            if choice is not None and not choice.full and not choice.modules & modules:
                problems.append(
                    f"{f.id} code {path!r}: its FAST selection holds none of the feature's "
                    "test modules; add one to its entry in tests/fast_targets.py, or drop the path"
                )
    return problems


def base_problems(base: FeatureMap, current: FeatureMap) -> list[str]:
    """What ``current`` did to an ID ``base`` knew that an ID's stability forbids.

    A feature stays a feature or is retired; a retired ID stays retired. The
    two are separate rules: an ID taken off ``retired`` and given to a feature
    is still known to the map, and names something else than it did.
    """
    active, retired = set(current.ids), set(current.retired)
    problems = [
        f"{i}: a feature there, now neither a feature nor retired"
        for i in sorted(set(base.ids) - active - retired)
    ]
    for i in sorted(set(base.retired) - retired):
        now = "a feature again: a retired ID is never reused" if i in active else "in neither list"
        problems.append(f"{i}: retired there, now {now}")
    return problems


def base_map(base: str, root: Path = REPO_ROOT) -> tuple[str, FeatureMap | None]:
    """The merge base of ``HEAD`` with ``base``, and the map there (``None``: no map yet)."""
    merge_base = ft._git(root, "merge-base", base, "HEAD").strip()
    res = subprocess.run(
        ["git", "-C", str(root), "show", f"{merge_base}:{MAP_PATH}"],
        capture_output=True,
    )
    if res.returncode != 0:
        listed = ft._git(root, "ls-tree", "--name-only", merge_base, "--", str(MAP_PATH))
        if not listed.strip():
            return merge_base, None
        raise SystemExit(f"feature_map: git show {merge_base}:{MAP_PATH} failed")
    return merge_base, parse(res.stdout.decode("utf-8"))


# -- bounded context and test-selection suggestions --------------------------------------


def render(feature: Feature) -> str:
    """One feature as a short Markdown brief, for an agent's or a reviewer's context."""
    lines = [f"## {feature.id}: {feature.title}", "", f"Intent: {feature.intent}", ""]
    lines.append("Invariants:")
    lines += [f"- {i}" for i in feature.invariants]
    lines += ["", "Entrypoints: " + ", ".join(f"`{e}`" for e in feature.entrypoints)]
    lines += ["Code: " + ", ".join(f"`{c}`" for c in feature.code), "", "Tests:"]
    lines += [f"- `{t}`" for t in feature.tests]
    lines += ["", "Docs:"]
    lines += [f"- {d}" for d in feature.docs]
    return "\n".join(lines) + "\n"


def brief(feature: Feature) -> str:
    """:func:`render`'s text, or :class:`BriefTooLong` when it is over :data:`CONTEXT_LIMIT`."""
    text = render(feature)
    if len(text) > CONTEXT_LIMIT:
        raise BriefTooLong(
            f"{feature.id}: its brief is {len(text)} characters, over {CONTEXT_LIMIT}"
        )
    return text


def context(fmap: FeatureMap, ids: Sequence[str]) -> str:
    """The briefs of ``ids``, each once and in that order, closed by what the map is not.

    Bounded here and not only by :func:`drift`, which nobody need have run:
    one brief over its limit raises :class:`BriefTooLong` and none is returned.
    """
    briefs = []
    for feature_id in dict.fromkeys(ids):
        feature = fmap.get(feature_id)
        if feature is None:
            raise KeyError(feature_id)
        briefs.append(brief(feature))
    return "\n".join(briefs) + f"\n_{NOT_AUTHORITY}._\n"


def touched(fmap: FeatureMap, path: str) -> tuple[str, ...]:
    """The IDs of the features that name ``path`` as code, a document or a test module."""
    hits = []
    for f in fmap.features:
        named = {*f.code, *(d.partition("#")[0] for d in f.docs)}
        named |= {t.partition("::")[0] for t in f.tests}
        if path in named:
            hits.append(f.id)
    return tuple(hits)


@dataclass(frozen=True)
class Suggestion:
    """What a set of changed paths touches in the map, beside their FAST selection."""

    touched: Mapping[str, tuple[str, ...]]
    tests: tuple[str, ...]
    fast: ft.Selection

    @property
    def outside_fast(self) -> tuple[str, ...]:
        """Mapped tests in modules the FAST selection leaves out (none when it is full)."""
        if self.fast.full:
            return ()
        modules = set(self.fast.modules)
        return tuple(
            t for t in self.tests if PurePosixPath(t.partition("::")[0]).stem not in modules
        )


def suggest(fmap: FeatureMap, paths: Iterable[str], root: Path = REPO_ROOT) -> Suggestion:
    """The features ``paths`` touch, their tests and the FAST selection of the same paths.

    No selection, no suggestion: :class:`UnsafeSuite` is the caller's to report.
    """
    ordered = sorted(set(paths))
    hits = {p: touched(fmap, p) for p in ordered}
    ids = {i for found in hits.values() for i in found}
    tests: list[str] = []
    for f in fmap.features:
        if f.id in ids:
            tests += [t for t in f.tests if t not in tests]
    return Suggestion(hits, tuple(tests), fast_selection(ordered, root))


def suggestion_report(s: Suggestion, origin: str) -> list[str]:
    """The lines saying what a suggestion found, and what it is not."""
    lines = [f"feature_map: {len(s.touched)} path(s) {origin}"]
    lines += [f"  {p}: {' '.join(ids) or 'no feature'}" for p, ids in s.touched.items()]
    if s.tests:
        lines.append(f"feature_map: {len(s.tests)} mapped test(s) of the features touched:")
        lines += [f"  {t}" for t in s.tests]
    else:
        lines.append("feature_map: no mapped test: the paths touch no feature")
    if s.fast.full:
        lines.append("feature_map: FAST (tests/fast_targets.py) selects the full suite")
    else:
        lines.append(
            f"feature_map: FAST (tests/fast_targets.py) selects {len(s.fast.modules)} of "
            f"{len(s.fast.suite)} test modules: {' '.join(s.fast.modules) or '(none)'}"
        )
    if s.outside_fast:
        lines.append(
            f"feature_map: {len(s.outside_fast)} mapped test(s) are outside the FAST "
            "selection; run them by node ID beside it"
        )
    lines.append(f"feature_map: {NOT_AUTHORITY}")
    return lines


# -- the command line --------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, *, root: Path = REPO_ROOT) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.feature_map",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="list the map's drift; exit 1 on any")
    check.add_argument("--base", help="also refuse an ID dropped or reused since the merge base")
    ctx = sub.add_parser("context", help="print the bounded brief of each feature named")
    ctx.add_argument("ids", nargs="+", metavar="ID")
    sg = sub.add_parser("suggest", help="the features and tests changed paths touch")
    sg.add_argument("paths", nargs="*", help="paths relative to the repository root")
    sg.add_argument("--base", default="main", help="without paths: what changed since BASE")
    sub.add_parser("list", help="the IDs and titles of the map's features")
    ns = parser.parse_args(argv)
    try:
        fmap = load(root)
    except MapError as exc:
        print(f"feature_map: {MAP_PATH}: {exc}", file=sys.stderr)
        return 1
    if ns.command == "list":
        for f in fmap.features:
            print(f"{f.id}\t{f.title}")
        return 0
    if ns.command == "context":
        try:
            sys.stdout.write(context(fmap, ns.ids))
        except KeyError as exc:
            print(f"feature_map: no feature {exc.args[0]!r}", file=sys.stderr)
            return 2
        except BriefTooLong as exc:
            print(f"feature_map: {exc}; nothing printed", file=sys.stderr)
            return 1
        return 0
    if ns.command == "suggest":
        if ns.paths:
            paths = [ft._normalized(p, root) for p in ns.paths]
            origin = "given"
        else:
            merge_base, paths = ft.changed_paths(ns.base, root)
            origin = f"changed since {ns.base} (merge base {merge_base[:12]})"
        try:
            suggestion = suggest(fmap, paths, root)
        except UnsafeSuite as exc:
            for problem in exc.problems:
                print(f"feature_map: {problem}", file=sys.stderr)
            print("feature_map: nothing suggested", file=sys.stderr)
            return 1
        for line in suggestion_report(suggestion, origin):
            print(line)
        return 0
    problems = drift(fmap, root)
    if ns.base:
        merge_base, old = base_map(ns.base, root)
        if old is not None:
            problems += [
                f"against the map at {merge_base[:12]}: {p}" for p in base_problems(old, fmap)
            ]
    for problem in problems:
        print(f"feature_map: {problem}", file=sys.stderr)
    print(
        f"feature_map: {len(fmap.features)} feature(s), "
        f"{'no drift' if not problems else f'{len(problems)} problem(s)'}",
        file=sys.stderr,
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
