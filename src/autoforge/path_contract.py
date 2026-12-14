"""Per-kind path contracts: which paths a candidate of an issue's kind may change (#624).

ADR 0016 D4: an issue's kind, from its labels, carries a deterministic
contract on the paths a candidate may change, checked at the producer gate
before any validation or review. A candidate outside its contract is a stop
(``path-contract``, ADR 0011), not a finding: it is the cheapest check there
is, so it runs first. The contract needs no plan and is narrower than plan
drift.

The kinds, each opted into by one exact label on the issue
(:data:`LABELS`), so no existing label changes what a run does:

- ``autoforge:tests-only``: test files and test doubles only, never a
  runner configuration, plugin or hook file that changes how checks are
  discovered or run (:func:`is_checker_config`), conventional runner
  plugin and hook paths included (:func:`is_runner_plugin`);
- ``autoforge:refactor``: no checker input changed, added or removed, so
  no test file and no checker configuration (ADR 0015 D7.5's
  ``checker-altered`` would follow from one);
- ``autoforge:dependency-upgrade``: manifests, lockfiles and the code that
  adapts to them: at least one manifest or lockfile, and no test file or
  checker configuration other than a manifest;
- ``autoforge:docs-only``: documentation only (:func:`is_docs`): a
  documentation file by its suffix or name, or an image or diagram under a
  documentation directory, and never a file of another suffix there (a
  ``docs/conf.py`` runs when the documentation is built), a checker input
  or a dependency manifest.

An issue with several kind labels is held to every one of them. Both ends
of a move are changed paths. Paths are classified by fixed, language-neutral
rules on the path alone (its directories and file name), never by what the
candidate's files say, so the candidate cannot reclassify itself.

**What paths alone cannot establish** (R1-F1 of PR #655). The rules name
the conventional places a runner takes its configuration, plugins and hooks
from: the configuration files, ``conftest.py``, a module named as a pytest
plugin (``pytest_*.py``, or ``plugin(s).py`` / ``*_plugin(s).py`` under a
test directory), a ``plugins`` or ``hooks`` directory under a test
directory, Python's start-up hooks (``sitecustomize.py``,
``usercustomize.py``, ``*.pth``) and the conventional setup files of the
JavaScript runners. Such a path is excluded whatever else its name says:
one also named as a test (``tests/test_custom_plugin.py``) is a plugin
path, never a test file, for tests-only (R3-F2 of PR #655). A runner
can also load a module by a name no rule sees: one named by ``-p`` or
``addopts`` in a configuration file (which the contract excludes), by
``pytest_plugins`` in a ``conftest.py`` (also excluded) or in a test
module, by an installed distribution's entry point, or by an environment
variable; and a test file can import any module. So a change to an
existing module that something already loads that way passes the
tests-only contract. Telling it apart needs what the files say and what
the checks load, which this contract does not read; it is a limit, not a
guarantee. Likewise a documentation file a check reads (a doctest glob
over ``*.md``, say) is documentation by its path. Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from fnmatch import fnmatchcase
from posixpath import basename, splitext

from .change_size import LOCKFILE_NAMES
from .prompts import escape_inline
from .result_parser import markdown_code_span


class ContractKind(Enum):
    TESTS_ONLY = "tests-only"
    REFACTOR = "refactor"
    DEPENDENCY_UPGRADE = "dependency-upgrade"
    DOCS_ONLY = "docs-only"


# The label that puts an issue under each contract, matched exactly.
LABEL_PREFIX = "autoforge:"
LABELS: dict[str, ContractKind] = {f"{LABEL_PREFIX}{kind.value}": kind for kind in ContractKind}


def contract_kinds(labels: Iterable[str]) -> tuple[ContractKind, ...]:
    """The contracts ``labels`` name, in :class:`ContractKind` order, each once."""
    named = {LABELS[label] for label in labels if label in LABELS}
    return tuple(kind for kind in ContractKind if kind in named)


# Directories whose files are tests or test doubles.
TEST_DIRECTORIES = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "testdata", "test_data", "testing"}
)
# Test file names outside such a directory.
TEST_FILE_PATTERNS = (
    "test_*.py",
    "*_test.py",
    "*_test.go",
    "*.test.*",
    "*.spec.*",
    "*_spec.rb",
    "*Test.java",
    "*Tests.java",
    "*Test.kt",
    "*Tests.kt",
    "*Tests.swift",
    "*Test.php",
)
# Runner configuration, plugins and hooks: files that change how checks are
# discovered or run. A file of this name is one wherever it lies.
CHECKER_CONFIG_NAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        "tox.ini",
        "noxfile.py",
        "setup.cfg",
        "setup.py",
        "pyproject.toml",
        ".coveragerc",
        "Makefile",
        "GNUmakefile",
        "justfile",
        "package.json",
        ".mocharc.json",
        ".mocharc.yml",
        ".mocharc.yaml",
        ".mocharc.js",
        ".pre-commit-config.yaml",
        "phpunit.xml",
        "phpunit.xml.dist",
        ".rspec",
        "go.mod",
        "Cargo.toml",
        "build.gradle",
        "build.gradle.kts",
        "pom.xml",
    }
)
CHECKER_CONFIG_PATTERNS = (
    "jest.config.*",
    "vitest.config.*",
    "vitest.workspace.*",
    "karma.conf.*",
    "playwright.config.*",
    "cypress.config.*",
    "babel.config.*",
    "tsconfig*.json",
)
# Directories whose files run or wire checks: CI and git hooks.
CHECKER_DIRECTORIES = (".github/", ".githooks/", ".husky/", ".circleci/", ".gitlab-ci")
# Runner plugins and hooks, by their conventional names (R1-F1 of PR #655):
# wherever they lie, Python's start-up hooks, a module named as a pytest
# plugin and the JavaScript runners' setup files.
RUNNER_PLUGIN_NAMES = frozenset({"sitecustomize.py", "usercustomize.py"})
RUNNER_PLUGIN_PATTERNS = (
    "pytest_*.py",
    "*.pth",
    "setupTests.*",
    "setup-tests.*",
    "jest.setup.*",
    "vitest.setup.*",
    "globalSetup.*",
    "global-setup.*",
    "globalTeardown.*",
    "global-teardown.*",
)
# Under a test directory only, where the names are a plugin's by convention
# and not production code's: a plugin module, and a plugins or hooks directory.
TEST_PLUGIN_PATTERNS = ("plugin.py", "plugins.py", "*_plugin.py", "*_plugins.py")
TEST_PLUGIN_DIRECTORIES = frozenset({"plugins", "pytest_plugins", "hooks"})
# Dependency manifests, by file name or pattern.
MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "Pipfile",
        "package.json",
        "go.mod",
        "Cargo.toml",
        "Gemfile",
        "composer.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "mix.exs",
        "pubspec.yaml",
        "Package.swift",
        "Podfile",
    }
)
MANIFEST_PATTERNS = ("requirements*.txt", "requirements*.in", "constraints*.txt", "*.csproj")
# Documentation: a documentation file anywhere, by its suffix or name, and
# under a top-level documentation directory also the images and diagrams it
# shows. No other file there is documentation (R1-F2 of PR #655): a script, a
# Sphinx ``conf.py`` or a stylesheet is code or configuration, whatever its
# directory.
DOCS_DIRECTORIES = frozenset({"docs", "doc", "documentation"})
DOCS_SUFFIXES = frozenset({".md", ".markdown", ".rst", ".adoc", ".asciidoc"})
DOCS_NAMES = frozenset({"LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "CONTRIBUTORS"})
DOCS_ASSET_SUFFIXES = frozenset(
    {".txt", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".drawio", ".dot"}
)


def _named(path: str, names: frozenset[str], patterns: Sequence[str]) -> bool:
    name = basename(path)
    return name in names or any(fnmatchcase(name, p) for p in patterns)


def _test_directories(path: str) -> list[str]:
    """The directories of ``path`` at and below its first test directory, or []."""
    directories = path.split("/")[:-1]
    first = next((i for i, d in enumerate(directories) if d in TEST_DIRECTORIES), None)
    return [] if first is None else directories[first:]


def is_runner_plugin(path: str) -> bool:
    """A runner plugin or hook by its conventional path (R1-F1 of PR #655).

    Wherever it lies: Python's start-up hooks, a module named as a pytest
    plugin (``pytest_*.py``) and the JavaScript runners' setup files. Under a
    test directory also a plugin module (``plugin(s).py``, ``*_plugin(s).py``)
    and every file of a ``plugins``, ``pytest_plugins`` or ``hooks``
    directory. A module loaded by a name no rule sees is not one (the module
    docstring says what paths cannot establish).

    No rule here has an exception for a test-like name (R3-F2 of PR #655):
    a path a plugin or hook rule names stays one when it is also named as a
    test (``tests/test_custom_plugin.py``, ``tests/hooks/test_x.py``), and
    :func:`_outside` checks this exclusion before the test rule, so where
    the two overlap the exclusion wins. A test module named for the plugin
    it tests is excluded with it: that is the price of a bound on paths.
    """
    if _named(path, RUNNER_PLUGIN_NAMES, RUNNER_PLUGIN_PATTERNS):
        return True
    below = _test_directories(path)
    if not below:
        return False
    if any(d in TEST_PLUGIN_DIRECTORIES for d in below[1:]):
        return True
    return _named(path, frozenset(), TEST_PLUGIN_PATTERNS)


def is_checker_config(path: str) -> bool:
    """A runner configuration, plugin or hook file: it changes how checks are found or run."""
    return (
        _named(path, CHECKER_CONFIG_NAMES, CHECKER_CONFIG_PATTERNS)
        or path.startswith(CHECKER_DIRECTORIES)
        or is_runner_plugin(path)
    )


def is_test_file(path: str) -> bool:
    """A test file or test double: under a test directory, or named as a test."""
    return bool(_test_directories(path)) or _named(path, frozenset(), TEST_FILE_PATTERNS)


def is_manifest(path: str) -> bool:
    return _named(path, MANIFEST_NAMES, MANIFEST_PATTERNS)


def is_lockfile(path: str) -> bool:
    return basename(path) in LOCKFILE_NAMES


def is_docs(path: str) -> bool:
    """Documentation (R1-F2 of PR #655): its suffix or name says so, and it is no checker input.

    A documentation suffix or name anywhere; under a top-level documentation
    directory also an image, a diagram or a plain-text file. Never a checker
    configuration, plugin or hook, a dependency manifest or a lockfile, whatever
    its suffix (a ``docs/requirements.txt`` is a manifest), and never another
    file in a documentation directory: a ``docs/run.py`` is code.
    """
    if is_checker_config(path) or is_manifest(path) or is_lockfile(path):
        return False
    stem, suffix = splitext(basename(path))
    if suffix.lower() in DOCS_SUFFIXES or (stem in DOCS_NAMES and suffix.lower() in ("", ".txt")):
        return True
    in_docs = "/" in path and path.split("/", 1)[0] in DOCS_DIRECTORIES
    return in_docs and suffix.lower() in DOCS_ASSET_SUFFIXES


@dataclass(frozen=True)
class Violation:
    """A path, or a missing change, outside one kind's contract."""

    kind: ContractKind
    path: str
    why: str

    def text(self) -> str:
        where = f"{markdown_code_span(escape_inline(self.path))}: " if self.path else ""
        return f"{LABEL_PREFIX}{self.kind.value}: {where}{self.why}"


def _outside(kind: ContractKind, path: str) -> str:
    """Why ``path`` is outside ``kind``'s contract, or ""."""
    test, config = is_test_file(path), is_checker_config(path)
    if kind is ContractKind.TESTS_ONLY:
        if config:
            return "a runner configuration, plugin or hook file, which tests-only excludes"
        return "" if test else "not a test file or test double"
    if kind is ContractKind.REFACTOR:
        if test:
            return "a test file: a refactor changes no checker input"
        return "a checker configuration: a refactor changes no checker input" if config else ""
    if kind is ContractKind.DEPENDENCY_UPGRADE:
        if test:
            return "a test file: a dependency upgrade changes no checker input"
        if config and not is_manifest(path):
            return "a checker configuration that is not a dependency manifest"
        return ""
    return "" if is_docs(path) else "not documentation"


def check_contracts(kinds: Sequence[ContractKind], paths: Sequence[str]) -> list[Violation]:
    """Every violation of ``kinds``' contracts by a change of ``paths``, in kind and path order."""
    found: list[Violation] = []
    for kind in kinds:
        found += [Violation(kind, p, why) for p in paths if (why := _outside(kind, p))]
        if kind is ContractKind.DEPENDENCY_UPGRADE and not any(
            is_manifest(p) or is_lockfile(p) for p in paths
        ):
            found.append(Violation(kind, "", "no dependency manifest or lockfile changed"))
    return found


# How many violations a stop or a brief names before it summarises the rest.
MAX_SHOWN_VIOLATIONS = 20


def violations_text(violations: Sequence[Violation]) -> str:
    """The violations as one line each, bounded by :data:`MAX_SHOWN_VIOLATIONS`."""
    lines = [f"- {v.text()}" for v in violations[:MAX_SHOWN_VIOLATIONS]]
    if len(violations) > MAX_SHOWN_VIOLATIONS:
        lines.append(f"- and {len(violations) - MAX_SHOWN_VIOLATIONS} more")
    return "\n".join(lines)


def kinds_text(kinds: Sequence[ContractKind]) -> str:
    return ", ".join(f"`{LABEL_PREFIX}{k.value}`" for k in kinds)
