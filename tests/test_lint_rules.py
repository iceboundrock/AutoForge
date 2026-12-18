"""The lint rules of #577: honest suppressions, and the repository's own checks.

``docs/agent-guides/lint-rules.md`` is the reference: each rule with its
reason, its fix and the bypasses it forbids. Ruff and mypy enforce the rules
they have (``pyproject.toml``); CI runs them over the tree. This module holds
what neither can:

- the repository's own rules, ``AF-LINT-1`` to ``AF-LINT-3``, checked on
  every Python file under ``src/`` and ``tests/`` and on the configuration;
- golden cases: planted code that the repository's ruff and mypy
  configuration must reject, and the fixed form it must accept. A rule that
  is deselected, renamed by a ruff upgrade or overridden fails here, with
  the case that should have been caught, instead of passing silently.

Ruff and mypy run only on the planted snippets here, never on the tree.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import tokenize
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = REPO_ROOT / "pyproject.toml"
GUIDE = "docs/agent-guides/lint-rules.md"
SCANNED = ("src", "tests")


# -- the repository's own rules -------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """A repository rule, as its diagnostic shows it: what, why, fix, forbidden, where."""

    id: str
    title: str
    why: str
    fix: str
    forbidden: str

    def diagnostic(self, where: str, detail: str) -> str:
        return (
            f"{where}: {self.id} {self.title}: {detail}\n"
            f"  why: {self.why}\n"
            f"  fix: {self.fix}\n"
            f"  not: {self.forbidden}\n"
            f"  see: {GUIDE}#{self.id.lower()}"
        )


NOQA_REASON = Rule(
    "AF-LINT-1",
    "a suppression of a behaviour rule without its reason",
    "B, BLE and PLW codes flag behaviour (a swallowed exception, a likely bug, a "
    "fork hook); the suppression claims it is intended, which only its reason lets a "
    "reviewer check",
    "change the code so the rule passes (catch the typed error), or write "
    "`# noqa: CODE - <why the rule does not apply here>`",
    "a reason that restates the rule, a blanket `# noqa`, a file-level exemption, an "
    "ignore entry in pyproject.toml",
)
FILE_EXEMPTION = Rule(
    "AF-LINT-2",
    "a file-level exemption",
    "it exempts every line of the file from every later change, and nothing reports it",
    "fix each finding, or suppress it on its own line with its code (and its reason, "
    "for a behaviour rule)",
    "`# ruff: noqa`, `# flake8: noqa`, a `# mypy:` comment, a `# type: ignore` on a "
    "line of its own",
)
CONFIGURATION = Rule(
    "AF-LINT-3",
    "the lint configuration differs from its pin",
    "an ignore list or a dropped code disables a rule for every file at once, out of "
    "sight of the code it lets through",
    "suppress the one finding on its line; to change the rule set, change the pin in "
    "tests/test_lint_rules.py and the guide in the same reviewed PR",
    "`ignore`, `extend-ignore`, `per-file-ignores`, `exclude`, a mypy override, "
    "`warn_unused_ignores = false`",
)

# What `[tool.ruff.lint] select` holds: the base set, then the pack of #577.
SELECTED = ["E", "F", "I", "UP", "B", "BLE001", "PGH003", "PGH004", "PLW1509", "RUF100"]
RUFF_KEYS = frozenset({"target-version", "line-length", "lint"})
RUFF_LINT_KEYS = frozenset({"select"})
MYPY_FORBIDDEN = frozenset({"overrides", "ignore_errors", "disable_error_code", "exclude"})

# A code whose suppression needs a reason: bugbear and blind-except (`B`,
# `BLE`) and pylint's warnings (`PLW`). A style code (`E402`, `E731`) does not.
REASONED = re.compile(r"(?:B|PLW)[A-Z]*[0-9]+")
_NOQA = re.compile(
    r"#\s*noqa(?:\s*:\s*(?P<codes>[A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*))?(?P<rest>.*)$",
    re.IGNORECASE,
)
_REASON = re.compile(r"\s+-\s+\S")
_FILE_EXEMPTION = re.compile(r"#\s*(?:(?:ruff|flake8)\s*:\s*noqa\b|mypy\s*:)", re.IGNORECASE)
_TYPE_IGNORE = re.compile(r"#\s*type\s*:\s*ignore\b")


def comment_violations(source: str, where: str) -> list[str]:
    """AF-LINT-1 and AF-LINT-2 in one module's source, ``where`` naming it.

    Comments are read with :mod:`tokenize`, so a string that spells a
    directive (as this module's own cases do) is not one.
    """
    found: list[str] = []
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        at = f"{where}:{token.start[0]}"
        text = token.string
        if _FILE_EXEMPTION.search(text):
            found.append(FILE_EXEMPTION.diagnostic(at, f"`{text.strip()}`"))
        elif _TYPE_IGNORE.search(text) and token.line.lstrip().startswith("#"):
            found.append(FILE_EXEMPTION.diagnostic(at, f"`{text.strip()}` on a line of its own"))
        noqa = _NOQA.search(text)
        if noqa is None or not noqa.group("codes"):
            continue  # a blanket noqa is ruff's PGH004
        codes = re.split(r"[\s,]+", noqa.group("codes").strip())
        reasoned = [code for code in codes if REASONED.fullmatch(code)]
        if reasoned and not _REASON.match(noqa.group("rest")):
            found.append(NOQA_REASON.diagnostic(at, f"`{noqa.group(0).strip()}` names no reason"))
    return found


def tree_violations(root: Path = REPO_ROOT) -> list[str]:
    found: list[str] = []
    for top in SCANNED:
        for path in sorted((root / top).rglob("*.py")):
            where = path.relative_to(root).as_posix()
            found += comment_violations(path.read_text(encoding="utf-8"), where)
    return found


def configuration_violations(pyproject: dict) -> list[str]:
    """AF-LINT-3 on a parsed ``pyproject.toml``."""
    tool = pyproject.get("tool", {})
    ruff, mypy = tool.get("ruff", {}), tool.get("mypy", {})
    lint = ruff.get("lint", {})
    problems = []
    if extra := sorted(set(ruff) - RUFF_KEYS):
        problems.append(f"[tool.ruff] has {', '.join(extra)}")
    if extra := sorted(set(lint) - RUFF_LINT_KEYS):
        problems.append(f"[tool.ruff.lint] has {', '.join(extra)}")
    if lint.get("select") != SELECTED:
        problems.append(f"[tool.ruff.lint] select is {lint.get('select')!r}, not {SELECTED!r}")
    if mypy.get("warn_unused_ignores") is not True:
        problems.append("[tool.mypy] does not set warn_unused_ignores = true")
    if extra := sorted(set(mypy) & MYPY_FORBIDDEN):
        problems.append(f"[tool.mypy] has {', '.join(extra)}")
    return [CONFIGURATION.diagnostic("pyproject.toml", problem) for problem in problems]


def _report(violations: Iterable[str]) -> str:
    return "\n".join(violations)


def test_the_tree_keeps_the_repository_rules():
    violations = tree_violations()
    assert not violations, _report(violations)


def test_the_configuration_is_the_pinned_one():
    violations = configuration_violations(tomllib.loads(PYPROJECT.read_text(encoding="utf-8")))
    assert not violations, _report(violations)


def test_the_guide_documents_every_rule_and_every_selected_code():
    guide = (REPO_ROOT / GUIDE).read_text(encoding="utf-8")
    # A heading of the code alone, so that its anchor is the code in lower case.
    headings = re.findall(r"^### `([A-Za-z0-9-]+)`$", guide, re.MULTILINE)
    expected = [code for code in SELECTED if code not in ("E", "F", "I", "UP", "B")]
    expected += ["unused-ignore", *(r.id for r in (NOQA_REASON, FILE_EXEMPTION, CONFIGURATION))]
    missing = [code for code in expected if code not in headings]
    assert not missing, f"{GUIDE} has no section for {missing}"


# -- golden cases of the repository's own rules ---------------------------------------

AF_REJECTED = {
    "a blind catch suppressed without a reason": (
        "try:\n    f()\nexcept Exception:  # noqa: BLE001\n    pass\n",
        "AF-LINT-1",
    ),
    "an empty reason": (
        "try:\n    f()\nexcept Exception:  # noqa: BLE001 -\n    pass\n",
        "AF-LINT-1",
    ),
    "a reason not set off by ' - '": (
        "try:\n    f()\nexcept Exception:  # noqa: BLE001 probe\n    pass\n",
        "AF-LINT-1",
    ),
    "a bugbear code in a list": ("x.y  # noqa: E501, B018\n", "AF-LINT-1"),
    "a fork hook without a reason": ("Popen(argv, preexec_fn=f)  # noqa:PLW1509\n", "AF-LINT-1"),
    "an upper-case directive": (
        "try:\n    f()\nexcept Exception:  # NOQA: BLE001\n    pass\n",
        "AF-LINT-1",
    ),
    "ruff's file exemption": ("# ruff: noqa\nx = 1\n", "AF-LINT-2"),
    "ruff's file exemption for one code": ("x = 1\n# ruff: noqa: BLE001\n", "AF-LINT-2"),
    "flake8's file exemption": ("# flake8: noqa\nx = 1\n", "AF-LINT-2"),
    "mypy's inline configuration": ("# mypy: ignore-errors\nx = 1\n", "AF-LINT-2"),
    "a type: ignore on a line of its own": ("# type: ignore\nx = 1\n", "AF-LINT-2"),
}

AF_ACCEPTED = {
    "a blind catch with its reason": (
        "try:\n    f()\nexcept Exception:  # noqa: BLE001 - the probe proves nothing: UNKNOWN\n"
        "    pass\n"
    ),
    "a reason before a coverage pragma": (
        "try:\n    f()\nexcept Exception:  # noqa: BLE001 - never raises  # pragma: no cover\n"
        "    pass\n"
    ),
    "a style code needs no reason": "handler = lambda req: None  # noqa: E731\n",
    "an import after the path is set": "import autoforge  # noqa: E402\n",
    "a type: ignore on its line, with its code": "x = f()  # type: ignore[attr-defined]\n",
    "a directive spelled in a string": 'TEXT = "# ruff: noqa"\nOTHER = "# noqa: BLE001"\n',
    "a mention of mypy in prose": "x = 1  # mypy reads this module too\n",
}


@pytest.mark.parametrize("case", sorted(AF_REJECTED))
def test_a_repository_rule_rejects_its_golden_negative(case):
    source, rule = AF_REJECTED[case]
    violations = comment_violations(source, "planted.py")
    assert [v.split(" ", 2)[1] for v in violations] == [rule], _report(violations)
    assert f"see: {GUIDE}#{rule.lower()}" in violations[0]


@pytest.mark.parametrize("case", sorted(AF_ACCEPTED))
def test_a_repository_rule_accepts_the_fixed_form(case):
    violations = comment_violations(AF_ACCEPTED[case], "planted.py")
    assert not violations, _report(violations)


def test_a_diagnostic_carries_its_id_reason_fix_bypass_and_reference():
    [diagnostic] = comment_violations("x.y  # noqa: B018\n", "src/autoforge/planted.py")
    first, *rest = diagnostic.splitlines()
    assert first.startswith("src/autoforge/planted.py:1: AF-LINT-1 ")
    assert [line.split(":")[0].strip() for line in rest] == ["why", "fix", "not", "see"]


@pytest.mark.parametrize(
    "change",
    [
        {"per-file-ignores": {"tests/*": ["BLE001"]}},
        {"extend-ignore": ["BLE001"]},
        {"ignore": ["RUF100"]},
        {"select": [c for c in SELECTED if c != "RUF100"]},
        {"extend-select": ["S"]},
    ],
)
def test_the_configuration_pin_rejects_a_change_to_the_rule_set(change):
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pyproject["tool"]["ruff"]["lint"].update(change)
    assert configuration_violations(pyproject)


@pytest.mark.parametrize(
    "change",
    [
        {"warn_unused_ignores": False},
        {"overrides": [{"module": "autoforge.engine", "ignore_errors": True}]},
        {"disable_error_code": ["unused-ignore"]},
    ],
)
def test_the_configuration_pin_rejects_a_mypy_bypass(change):
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pyproject["tool"]["mypy"].update(change)
    assert configuration_violations(pyproject)


def test_the_configuration_pin_rejects_a_ruff_exclusion():
    pyproject = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pyproject["tool"]["ruff"]["extend-exclude"] = ["src/autoforge/engine.py"]
    assert configuration_violations(pyproject)


# -- golden cases of ruff and mypy under the repository's configuration ---------------

# The pre-fix form of `replan_txn._identity` (#577): a catch of every
# exception where `parse_pr_url` documents ConfigurationError for every
# malformed input, so a programming error read as "no identity".
_BLIND = """\
{imports}from autoforge.validation import parse_pr_url


def identity(url: str) -> tuple[str, str, str, int] | None:
    try:
        return parse_pr_url(url).identity
    except {caught}:{comment}
        return None
"""


def blind(caught: str, comment: str = "") -> str:
    """That function, catching ``caught``, with ``comment`` after the ``except``."""
    imports = "from autoforge.errors import ConfigurationError\n" if "Config" in caught else ""
    return _BLIND.format(imports=imports, caught=caught, comment=comment)


RUFF_REJECTED = {
    "the blind catch #577 narrowed": (blind("Exception"), {"BLE001"}),
    "a blind catch of BaseException": (
        blind("BaseException"),
        {"BLE001"},
    ),
    "a blind catch in a tuple": (
        blind("(ConfigurationError, Exception)"),
        {"BLE001"},
    ),
    "a suppression of a rule that is not selected": (
        "x = 1  # noqa: S603 - argv list, no shell\n",
        {"RUF100"},
    ),
    "a suppression of a rule that does not fire": (
        "x = [1]  # noqa: E741 - the object a claim is found in\n",
        {"RUF100"},
    ),
    "a suppression naming another code than the one that fires": (
        blind("Exception", "  # noqa: E722 - every failure"),
        {"BLE001", "RUF100"},
    ),
    "a blanket noqa": (blind("Exception", "  # noqa"), {"PGH004"}),
    "a blanket type: ignore": ('x: int = "a"  # type: ignore\n', {"PGH003"}),
    "a fork hook in a launch": (
        "import subprocess\n\nsubprocess.Popen(['true'], preexec_fn=print)\n",
        {"PLW1509"},
    ),
}

RUFF_ACCEPTED = {
    "the narrowed catch": blind("ConfigurationError"),
    "a blind catch with its reason": blind(
        "Exception", "  # noqa: BLE001 - the probe proves nothing"
    ),
    "a blind catch that re-raises": (
        "def run(f, cleanup):\n    try:\n        f()\n    except Exception:\n"
        "        cleanup()\n        raise\n"
    ),
    "a fork hook with its reason": (
        "import subprocess\n\n"
        "subprocess.Popen(['true'], preexec_fn=print)  # noqa: PLW1509 - prepared calls only\n"
    ),
    "a type: ignore with its code": 'x: int = "a"  # type: ignore[assignment]\n',
}


def _ruff(source: str, filename: str = "src/autoforge/planted.py") -> set[str]:
    """The codes ruff reports for ``source`` under the repository's configuration."""
    argv = [sys.executable, "-m", "ruff", "check", "--config", str(PYPROJECT), "--no-cache"]
    argv += ["--output-format", "json", "--stdin-filename", filename, "-"]
    done = subprocess.run(
        argv, input=source, capture_output=True, text=True, cwd=REPO_ROOT, timeout=60
    )
    assert done.returncode in (0, 1), done.stderr
    return {finding["code"] for finding in json.loads(done.stdout)}


@pytest.mark.parametrize("case", sorted(RUFF_REJECTED))
def test_ruff_rejects_the_golden_negative(case):
    source, codes = RUFF_REJECTED[case]
    assert _ruff(source) == codes


@pytest.mark.parametrize("case", sorted(RUFF_ACCEPTED))
def test_ruff_accepts_the_fixed_form(case):
    assert _ruff(RUFF_ACCEPTED[case]) == set()


def test_ruff_holds_a_test_module_to_the_same_rules():
    source, codes = RUFF_REJECTED["the blind catch #577 narrowed"]
    assert _ruff(source, filename="tests/test_planted.py") == codes


def _mypy(source: str, tmp_path: Path) -> list[str]:
    """mypy's error codes for ``source`` under the repository's configuration."""
    module = tmp_path / "planted.py"
    module.write_text(source, encoding="utf-8")
    argv = [sys.executable, "-m", "mypy", "--config-file", str(PYPROJECT)]
    argv += ["--cache-dir", str(tmp_path / "cache"), "--no-error-summary", str(module)]
    done = subprocess.run(argv, capture_output=True, text=True, cwd=tmp_path, timeout=120)
    assert done.returncode in (0, 1), done.stdout + done.stderr
    return re.findall(r"\[([a-z-]+)\]$", done.stdout, re.MULTILINE)


def test_mypy_rejects_a_type_ignore_that_suppresses_nothing(tmp_path):
    assert _mypy("x: int = 1  # type: ignore[assignment]\n", tmp_path) == ["unused-ignore"]


def test_mypy_accepts_a_type_ignore_that_suppresses_its_error(tmp_path):
    assert _mypy('x: int = "a"  # type: ignore[assignment]\n', tmp_path) == []
