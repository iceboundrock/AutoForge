"""Per-kind path contracts: which paths a candidate may change (#624, ADR 0016 D4).

An issue's kind comes from one of four labels (:data:`LABELS`), and each kind
carries a deterministic contract on the paths a candidate changes.
:func:`contract_kind` reads the kind from the issue's labels and
:func:`check` answers with every path outside the contract. Both are pure:
they see label names and path names, never file content, git or GitHub. An
issue with none of the labels has no contract.

The contracts, each decided from a path's directories and file name alone,
compared in lower case:

- ``tests-only``: every changed path is a test path (:func:`is_test`), and
  none is a runner path (:func:`is_runner`), a dependency manifest or a
  lockfile. The exclusion is checked first, so a path that is both named
  like a test and named like a plugin (``tests/test_custom_plugin.py``) is
  outside the contract.
- ``refactor``: no changed path is a checker input: a test path, a runner
  path, a dependency manifest or a lockfile (ADR 0016 D6's
  ``checker-altered``, by path).
- ``dependency-upgrade``: at least one changed path is a dependency manifest
  or a lockfile. Paths cannot tell the code that adapts to an upgrade from
  any other code, so nothing else is excluded.
- ``docs-only``: every changed path is documentation (:func:`is_doc`). A
  documentation directory does not make its content documentation:
  ``docs/run.py``, ``docs/conf.py``, ``docs/Makefile`` and
  ``docs/requirements.txt`` are outside the contract.

Both sides of a rename are changed paths, so moving a file out of a test
directory changes a test path and a path outside it.

**What a path cannot establish.** A runner path is a conventional one:
runner configuration files, ``conftest.py``, pytest plugin module names,
``plugins`` and ``hooks`` directories below a test directory, Python's
start-up hooks, the JavaScript runners' configuration and setup files
(a plain ``setup`` or ``teardown`` script only below a test directory), CI
and git-hook directories. A module a runner loads by another route is not
detected: one named in ``pytest_plugins`` by a test module, an entry point,
an environment variable or a plain import. The maintainer accepted this
bound on #624; detecting what a runner actually loads would need the
candidate's content and its environment. Likewise a prompt template or any
other Markdown file that the program reads is documentation only where the
rules below say so, and a generated or vendored file is judged by its path
like any other.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .change_size import is_lockfile

TESTS_ONLY = "tests-only"
REFACTOR = "refactor"
DEPENDENCY_UPGRADE = "dependency-upgrade"
DOCS_ONLY = "docs-only"
KINDS = (TESTS_ONLY, REFACTOR, DEPENDENCY_UPGRADE, DOCS_ONLY)

# The label that gives an issue each kind. The prefix keeps a repository's
# own ``refactor`` or ``documentation`` label from switching a contract on.
LABEL_PREFIX = "autoforge:"
LABELS = {f"{LABEL_PREFIX}{kind}": kind for kind in KINDS}

TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec", "specs", "testing"})
TEST_NAME_RE = re.compile(
    r"\Atest_[^/]*\.py\Z|_test\.(?:py|go|rs)\Z|_spec\.rb\Z"
    r"|\.(?:test|spec)\.(?:[cm]?[jt]sx?)\Z"
)

# Runner configuration, by file name in any directory.
RUNNER_NAMES = frozenset(
    {
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "tox.ini",
        "tox.toml",
        "noxfile.py",
        ".coveragerc",
        "setup.cfg",
        "pyproject.toml",
        "package.json",
        "makefile",
        "sitecustomize.py",
        "usercustomize.py",
        ".rspec",
        ".pre-commit-config.yaml",
        ".gitlab-ci.yml",
        "azure-pipelines.yml",
        "jenkinsfile",
    }
)
# A pytest plugin module's conventional names, Python's ``.pth`` start-up
# files, and the JavaScript runners' configuration and setup files.
RUNNER_NAME_RE = re.compile(
    r"\A(?:plugins?|pytest_[^/]*|[^/]*_plugins?)\.py\Z"
    r"|\.pth\Z"
    r"|\A(?:jest|vitest|playwright|cypress)\.(?:config|setup|workspace)\.[^/]+\Z"
    r"|\Akarma\.conf\.[^/]+\Z|\A\.mocharc(?:\.[^/]+)?\Z"
    r"|\A(?:setuptests|setup-tests|globalsetup|globalteardown)\.[^/]+\Z"
)
# CI definitions and git hooks, as a directory anywhere in the path.
RUNNER_DIRS = frozenset({".github", ".circleci", ".husky", ".githooks"})
# Directories that hold plugins or hooks when they are below a test directory.
PLUGIN_DIRS = frozenset({"plugins", "hooks"})
# A JavaScript runner's setup or teardown file when it is below a test
# directory (``tests/setup.ts``); elsewhere the name says too little.
SETUP_NAME_RE = re.compile(r"\A(?:global[-_]?)?(?:setup|teardown)\.[cm]?[jt]sx?\Z")

MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "pipfile",
        "environment.yml",
        "package.json",
        "go.mod",
        "cargo.toml",
        "gemfile",
        "composer.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
    }
)
MANIFEST_NAME_RE = re.compile(r"\A(?:requirements|constraints)[^/]*\.(?:txt|in)\Z")

DOC_DIRS = frozenset({"docs", "doc", "documentation"})
# Prose formats. ``.mdx`` is left out: it holds executable JSX.
DOC_TEXT_SUFFIXES = (".md", ".markdown", ".rst", ".adoc")
# What a documentation directory may hold besides prose.
DOC_ASSET_SUFFIXES = (
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".pdf",
    ".drawio",
    ".mmd",
    ".puml",
)
# Files that are documentation wherever they are, with a prose suffix,
# ``.txt`` or none.
DOC_STEMS = frozenset(
    {
        "readme",
        "changelog",
        "changes",
        "history",
        "contributing",
        "license",
        "licence",
        "notice",
        "authors",
        "maintainers",
        "security",
        "support",
        "governance",
        "code_of_conduct",
        "agents",
        "claude",
    }
)

MAX_SHOWN_PATHS = 10
MAX_SHOWN_PATH_CHARS = 200


def _split(path: str) -> tuple[list[str], str]:
    parts = path.lower().split("/")
    return parts[:-1], parts[-1]


def is_manifest(path: str) -> bool:
    """A dependency manifest or a lockfile, by name."""
    directories, name = _split(path)
    return (
        name in MANIFEST_NAMES
        or MANIFEST_NAME_RE.match(name) is not None
        or ("requirements" in directories and name.endswith((".txt", ".in")))
        or is_lockfile(path)
    )


def is_runner(path: str) -> bool:
    """A conventional runner configuration, plugin or hook path (see the module's bound)."""
    directories, name = _split(path)
    if name in RUNNER_NAMES or RUNNER_NAME_RE.search(name) or RUNNER_DIRS.intersection(directories):
        return True
    below_tests = False
    for directory in directories:
        if below_tests and directory in PLUGIN_DIRS:
            return True
        below_tests = below_tests or directory in TEST_DIRS
    return below_tests and SETUP_NAME_RE.match(name) is not None


def is_test_shaped(path: str) -> bool:
    """Below a test directory, or named as a test file: whatever else the path also is."""
    directories, name = _split(path)
    return bool(TEST_DIRS.intersection(directories)) or TEST_NAME_RE.search(name) is not None


def is_test(path: str) -> bool:
    """A test file or test double, and no runner path, manifest or lockfile."""
    return is_test_shaped(path) and not is_runner(path) and not is_manifest(path)


def is_doc(path: str) -> bool:
    """A documentation file, and no runner path, manifest or lockfile."""
    if is_runner(path) or is_manifest(path):
        return False
    directories, name = _split(path)
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    suffix = f".{suffix}" if suffix else ""
    if stem in DOC_STEMS and suffix in ("", ".txt", *DOC_TEXT_SUFFIXES):
        return True
    in_doc_dir = bool(DOC_DIRS.intersection(directories))
    if suffix in DOC_TEXT_SUFFIXES:
        return in_doc_dir or not directories
    return in_doc_dir and suffix in DOC_ASSET_SUFFIXES


def contract_kind(labels: Iterable[str]) -> tuple[str, str]:
    """``(kind, "")`` for the one contract label among ``labels``, ``("", "")`` for none.

    Labels are compared as GitHub does, without regard to case. Two
    different contract labels are ``("", why)``: the controller never
    chooses between kinds.
    """
    kinds = sorted({LABELS[label.casefold()] for label in labels if label.casefold() in LABELS})
    if len(kinds) > 1:
        named = ", ".join(f"{LABEL_PREFIX}{kind}" for kind in kinds)
        return "", f"the issue carries {len(kinds)} path-contract labels ({named}); a kind is one"
    return (kinds[0], "") if kinds else ("", "")


@dataclass(frozen=True)
class Violation:
    """One changed path outside its contract, or ("", why) for the change as a whole."""

    path: str
    reason: str


def _excluded(path: str) -> str:
    """Why ``path`` is outside every restrictive contract, or "": the exclusions come first."""
    if is_runner(path):
        return "a runner configuration, plugin or hook path"
    return "a dependency manifest or lockfile" if is_manifest(path) else ""


def _checker_input(path: str) -> str:
    return _excluded(path) or ("a test path" if is_test_shaped(path) else "")


def check(kind: str, paths: Iterable[str]) -> tuple[Violation, ...]:
    """Every path of ``paths`` outside the contract of ``kind``, in sorted order."""
    if kind not in KINDS:
        raise ValueError(f"unknown path-contract kind {kind!r}")
    changed = sorted(set(paths))
    if kind == DEPENDENCY_UPGRADE:
        if any(is_manifest(path) for path in changed):
            return ()
        return (Violation("", "no dependency manifest or lockfile is among the changed paths"),)
    found: list[Violation] = []
    for path in changed:
        if kind == REFACTOR:
            checker_input = _checker_input(path)
            reason = f"{checker_input}, a checker input" if checker_input else ""
        elif kind == TESTS_ONLY:
            reason = "" if is_test(path) else _excluded(path) or "not a test path"
        else:
            reason = "" if is_doc(path) else _excluded(path) or "not a documentation path"
        if reason:
            found.append(Violation(path, reason))
    return tuple(found)


def shown_path(path: str) -> str:
    """``path`` for a message: one line, escaped and bounded. A path is untrusted text."""
    text = "".join(
        c if c.isprintable() and c != "`" else c.encode("unicode_escape").decode("ascii")
        for c in path
    ).replace("`", "\\x60")
    return text if len(text) <= MAX_SHOWN_PATH_CHARS else text[: MAX_SHOWN_PATH_CHARS - 1] + "…"


def describe_violations(kind: str, violations: Iterable[Violation]) -> str:
    """The violations of ``kind`` for a stop reason: the first few paths, then a count."""
    listed = list(violations)
    shown = [
        f"`{shown_path(v.path)}` ({v.reason})" if v.path else v.reason
        for v in listed[:MAX_SHOWN_PATHS]
    ]
    more = len(listed) - len(shown)
    return (
        f"the `{LABEL_PREFIX}{kind}` contract is not met: "
        + "; ".join(shown)
        + (f"; and {more} more path(s)" if more > 0 else "")
    )
