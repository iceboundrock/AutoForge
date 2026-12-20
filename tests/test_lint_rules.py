"""The lint rules of #577: honest suppressions, and the repository's own checks.

``docs/agent-guides/lint-rules.md`` is the reference: each rule with its
reason, its fix and the bypasses it forbids. Ruff and mypy enforce the rules
they have (``pyproject.toml``); CI runs them over the tree. This module holds
what neither can:

- the repository's own rules, ``AF-LINT-1`` to ``AF-LINT-4``, checked on
  every Python file under ``src/`` and ``tests/`` and on the configuration;
- golden cases: planted code that the repository's ruff and mypy
  configuration must reject, and the fixed form it must accept. A rule that
  is deselected, renamed by a ruff upgrade or overridden fails here, with
  the case that should have been caught, instead of passing silently;
- what the locked ruff and mypy let through and a repository rule rejects
  (a range or file exemption, a suppression of a suppression check under
  any spelling, a blanket `type: ignore` with its check suppressed, a
  directive the tool does not read: a second `noqa` or `type: ignore`), shown
  on both sides, so that the rule's reason stays visible.

Ruff and mypy run only on the planted snippets here, never on the tree;
``ruff rule --all`` and mypy's error-code table give the codes the locked
tools define, against which AF-LINT-4 reads the tree's suppressions.
"""

from __future__ import annotations

import functools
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
    "a file-level or range exemption",
    "it exempts every line it covers, to the end of the file or of the block when no "
    "end is written, from every later change, and nothing reports it",
    "fix each finding, or suppress it on its own line with its code (and its reason, "
    "for a behaviour rule)",
    "`# ruff: noqa`, `# ruff: disable[...]`, `# flake8: noqa`, `# isort: skip_file`, "
    "`# isort: off`, a `# mypy:` comment, a `# type: ignore` on a line of its own",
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
SELF_SUPPRESSION = Rule(
    "AF-LINT-4",
    "a suppression out of reach of the suppression checks",
    "RUF100, PGH003, PGH004 and mypy's unused-ignore are what make a suppression name "
    "its code and suppress something; a directive that names one of them, names no "
    "code, spells a code another way than the locked ruff lists it (ruff reads the "
    "old M001 as RUF100), or is one the tool does not read (a second noqa, a type: "
    "ignore that does not open the comment) silences the report that the suppression "
    "is blanket or inert",
    "name each code as `ruff rule --all` or mypy prints it, in one `# noqa: A, B` and "
    "one leading `# type: ignore[a, b]`, delete the codes that suppress nothing, and "
    "then the check's own code",
    "`# noqa: S603, RUF100`, `# noqa: S603, M001`, `# type: ignore  # noqa: PGH003`, "
    "`# type: ignore[assignment, unused-ignore]`, a blanket `# noqa` or `# type: ignore`, "
    "`# noqa: F821  # noqa: S603`, `# noqa: E501  # type: ignore[assignment]`",
)

# What `[tool.ruff.lint] select` holds: the base set, then the pack of #577.
SELECTED = ["E", "F", "I", "UP", "B", "BLE001", "PGH003", "PGH004", "PLW1509", "RUF100"]
RUFF_KEYS = frozenset({"target-version", "line-length", "lint"})
RUFF_LINT_KEYS = frozenset({"select"})
MYPY_FORBIDDEN = frozenset({"overrides", "ignore_errors", "disable_error_code", "exclude"})

# A code whose suppression needs a reason: bugbear and blind-except (`B`,
# `BLE`) and pylint's warnings (`PLW`). A style code (`E402`, `E731`) does not.
REASONED = re.compile(r"(?:B|PLW)[A-Z]*[0-9]+")
# Every `noqa` of a comment is read, not only the first: ruff reads only the
# first (and RUF100 checks only it), so a second one is refused, and each is
# held to the checks below all the same. A `type: ignore` likewise: mypy reads
# one, and only where it opens the comment.
_NOQA = re.compile(
    r"#\s*noqa(?:\s*:\s*(?P<codes>[A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*))?(?P<rest>.*)$",
    re.IGNORECASE,
)
_NOQA_START = re.compile(r"#\s*noqa", re.IGNORECASE)
_REASON = re.compile(r"\s+-\s+\S")
# Every `ruff:` and `flake8:` directive (ruff's `noqa` for the file, and its
# `disable[...]` / `enable[...]` range, which runs to the end of the file or
# block when no `enable` follows), mypy's inline configuration, and the isort
# actions ruff honours for a whole file or a range. `# isort: skip` (one
# import) and `# isort: split` stay legal.
_FILE_EXEMPTION = re.compile(
    r"#\s*(?:(?:ruff|flake8|mypy)\s*:|isort\s*:\s*(?:skip[_-]file|off)\b)", re.IGNORECASE
)
_TYPE_IGNORE = re.compile(r"#\s*type\s*:\s*ignore\b(?:\s*\[(?P<codes>[^\]]*)\])?")
# The ruff checks that hold a suppression to account: RUF100 (a `noqa` that
# suppresses nothing), PGH004 (a `noqa` that names no code), PGH003 (a
# `type: ignore` that names none). A `noqa` may name none of them, under any
# spelling: a code is compared only once it is one the locked ruff lists as a
# rule's own (`ruff_codes`), so an old or alternate spelling ruff redirects
# (M001 for RUF100) is refused before the comparison is made.
RUFF_SUPPRESSION_CHECKS = frozenset({"RUF100", "PGH003", "PGH004"})
# mypy's check: unused-ignore. mypy matches a code as written, and an ignore of a
# code also ignores its sub-codes (`mypy_codes_covering`).
MYPY_SUPPRESSION_CHECK = "unused-ignore"


@functools.cache
def ruff_codes() -> frozenset[str]:
    """Every rule code the locked ruff lists, each as its own rule's code.

    A renamed rule's old code (M001, which ruff reads as RUF100) is not one:
    ruff redirects it, and only the canonical spelling is listed.
    """
    argv = [sys.executable, "-m", "ruff", "rule", "--all", "--output-format", "json"]
    done = subprocess.run(
        argv, capture_output=True, text=True, cwd=REPO_ROOT, timeout=60, check=True
    )
    return frozenset(rule["code"] for rule in json.loads(done.stdout))


@functools.cache
def mypy_codes_covering(code: str) -> frozenset[str]:
    """The codes whose `type: ignore[...]` also ignores ``code``: it and its parents."""
    from mypy.errorcodes import error_codes

    covering, current = set(), error_codes.get(code)
    while current is not None:
        covering.add(current.code.lower())
        current = current.sub_code_of
    return frozenset(covering or {code.lower()})


def comment_violations(source: str, where: str) -> list[str]:
    """AF-LINT-1, AF-LINT-2 and AF-LINT-4 in one module's source, ``where`` naming it.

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
        own_line = token.line.lstrip().startswith("#")
        if _FILE_EXEMPTION.search(text):
            found.append(FILE_EXEMPTION.diagnostic(at, f"`{text.strip()}`"))
        ignores = list(_TYPE_IGNORE.finditer(text))
        for ignore in ignores:
            if own_line:
                detail = f"`{text.strip()}` on a line of its own"
                found.append(FILE_EXEMPTION.diagnostic(at, detail))
            found += _type_ignore_violations(at, ignore, blanket_reported=own_line)
        if inert := [m.group(0).strip() for m in ignores if m is not ignores[0] or m.start()]:
            detail = (
                f"`{text.strip()}` holds {', '.join(inert)} where mypy reads none: mypy "
                "reads one `type: ignore`, and only where it opens the comment, so "
                "unused-ignore never checks this one; write one `# type: ignore[a, b]` "
                "first in the comment, then the `# noqa`"
            )
            found.append(SELF_SUPPRESSION.diagnostic(at, detail))
        starts = list(_NOQA_START.finditer(text))
        for start in starts:
            noqa = _NOQA.match(text, start.start())
            assert noqa is not None  # `codes` and `rest` both match the empty string
            found += _noqa_violations(at, noqa)
        if len(starts) > 1:
            detail = (
                f"`{text.strip()}` holds {len(starts)} `noqa` directives: ruff reads only "
                "the first, so a later one suppresses nothing and RUF100 never reports it; "
                "name every code in one `# noqa: A, B`"
            )
            found.append(SELF_SUPPRESSION.diagnostic(at, detail))
    return found


def _type_ignore_violations(at: str, ignore: re.Match[str], blanket_reported: bool) -> list[str]:
    """AF-LINT-4 on one `type: ignore`: it names a code, and none covers unused-ignore."""
    directive = ignore.group(0).strip()
    codes = [c.strip() for c in (ignore.group("codes") or "").split(",") if c.strip()]
    if not codes:
        if blanket_reported:  # AF-LINT-2 already reports it
            return []
        return [SELF_SUPPRESSION.diagnostic(at, f"`{directive}` names no error code")]
    covering = mypy_codes_covering(MYPY_SUPPRESSION_CHECK)
    named = [code for code in codes if code.lower() in covering]
    if not named:
        return []
    return [SELF_SUPPRESSION.diagnostic(at, f"`{directive}` suppresses {', '.join(named)}")]


def _noqa_violations(at: str, noqa: re.Match[str]) -> list[str]:
    """AF-LINT-4 and AF-LINT-1 on one `noqa`.

    Its codes must be the locked ruff's own spelling, so that the comparison
    with the suppression checks' codes, and AF-LINT-1's, sees what ruff reads.
    """
    if not noqa.group("codes"):
        directive = noqa.string[noqa.start() : noqa.start("rest")].strip()
        return [SELF_SUPPRESSION.diagnostic(at, f"`{directive}` names no rule code")]
    codes = re.split(r"[\s,]+", noqa.group("codes").strip())
    directive = f"# noqa: {', '.join(codes)}"
    found: list[str] = []
    if re.match(r"[^\s#]", noqa.group("rest")):
        # `E501;F821`: ruff warns that it cannot read the codes, applies none,
        # and passes the line, so the directive suppresses nothing unreported.
        detail = f"`{noqa.group(0).strip()}` is not a code list ruff can read"
        return [SELF_SUPPRESSION.diagnostic(at, detail)]
    if unknown := [code for code in codes if code not in ruff_codes()]:
        detail = (
            f"`{directive}` names {', '.join(unknown)}, which the locked ruff does not list "
            "as a rule's code (`ruff rule --all`): ruff reads a renamed rule's old code as "
            "the new one (M001 as RUF100), so only the listed spelling is checked"
        )
        found.append(SELF_SUPPRESSION.diagnostic(at, detail))
    if named := [code for code in codes if code in RUFF_SUPPRESSION_CHECKS]:
        detail = f"`{directive}` suppresses {', '.join(named)}"
        found.append(SELF_SUPPRESSION.diagnostic(at, detail))
    reasoned = [code for code in codes if REASONED.fullmatch(code)]
    if reasoned and not _REASON.match(noqa.group("rest")):
        found.append(NOQA_REASON.diagnostic(at, f"`{directive}` names no reason"))
    return found


def tree_violations(root: Path = REPO_ROOT) -> list[str]:
    found: list[str] = []
    for top in SCANNED:
        for path in sorted((root / top).rglob("*.py")):
            where = path.relative_to(root).as_posix()
            found += comment_violations(path.read_text(encoding="utf-8"), where)
    return found


_TOML_HEADER = re.compile(r"\s*\[\[?\s*([^\[\]]+?)\s*\]\]?\s*(?:#.*)?$")


def configuration_line(text: str, table: str, key: str | None = None) -> int:
    """The line of ``pyproject.toml`` (``text``) a configuration diagnostic points to.

    The line that writes ``key`` in ``table``, as ``key = ...`` or as a
    ``[table.key]`` / ``[[table.key]]`` header; else the header of ``table``;
    else line 1, when the table is not written at all.
    """
    current, header = None, None
    for number, line in enumerate(text.splitlines(), start=1):
        if found := _TOML_HEADER.match(line):
            current = found.group(1)
            if key is not None and current == f"{table}.{key}":
                return number
            if current == table and header is None:
                header = number
        elif key is not None and current == table:
            if re.match(rf"\s*[\"']?{re.escape(key)}[\"']?\s*[=.]", line):
                return number
    return header or 1


def configuration_violations(pyproject: dict, text: str | None = None) -> list[str]:
    """AF-LINT-3 on a parsed ``pyproject.toml``, located in ``text``, its source.

    ``text`` defaults to the repository's ``pyproject.toml``: a test that
    changes the parsed table is pointed at the table it changed there.
    """
    if text is None:
        text = PYPROJECT.read_text(encoding="utf-8")
    tool = pyproject.get("tool", {})
    ruff, mypy = tool.get("ruff", {}), tool.get("mypy", {})
    lint = ruff.get("lint", {})
    problems: list[tuple[str, str | None, str]] = []
    if extra := sorted(set(ruff) - RUFF_KEYS):
        problems.append(("tool.ruff", extra[0], f"[tool.ruff] has {', '.join(extra)}"))
    if extra := sorted(set(lint) - RUFF_LINT_KEYS):
        problems.append(("tool.ruff.lint", extra[0], f"[tool.ruff.lint] has {', '.join(extra)}"))
    if lint.get("select") != SELECTED:
        detail = f"[tool.ruff.lint] select is {lint.get('select')!r}, not {SELECTED!r}"
        problems.append(("tool.ruff.lint", "select", detail))
    if mypy.get("warn_unused_ignores") is not True:
        detail = "[tool.mypy] does not set warn_unused_ignores = true"
        problems.append(("tool.mypy", "warn_unused_ignores", detail))
    if extra := sorted(set(mypy) & MYPY_FORBIDDEN):
        problems.append(("tool.mypy", extra[0], f"[tool.mypy] has {', '.join(extra)}"))
    return [
        CONFIGURATION.diagnostic(f"pyproject.toml:{configuration_line(text, table, key)}", detail)
        for table, key, detail in problems
    ]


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
    rules = (NOQA_REASON, FILE_EXEMPTION, CONFIGURATION, SELF_SUPPRESSION)
    expected += ["unused-ignore", *(rule.id for rule in rules)]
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
    "ruff's range exemption left open": ("# ruff: disable[BLE001]\nx = 1\n", "AF-LINT-2"),
    "ruff's range exemption closed": (
        "# ruff:disable[E501]\nx = 1\n# ruff: enable[E501]\n",
        "AF-LINT-2",
    ),
    "ruff's range exemption in a block": (
        "def g():\n    # ruff: disable[BLE001]\n    pass\n",
        "AF-LINT-2",
    ),
    "isort's file exemption": ("# isort: skip_file\nimport os\n", "AF-LINT-2"),
    "isort's range exemption": ("# isort: off\nimport os\n", "AF-LINT-2"),
    "a noqa of RUF100": ("x = 1  # noqa: RUF100\n", "AF-LINT-4"),
    "RUF100 beside the code it keeps quiet": ("x = 1  # noqa: S603, RUF100\n", "AF-LINT-4"),
    "a type: ignore of unused-ignore": ("x = 1  # type: ignore[unused-ignore]\n", "AF-LINT-4"),
    "unused-ignore beside the code it keeps quiet": (
        "x: int = 1  # type: ignore[assignment, unused-ignore]\n",
        "AF-LINT-4",
    ),
    "M001, RUF100's old code": ("x = 1  # noqa: S603, M001\n", "AF-LINT-4"),
    "a code in lower case": ("x = 1  # noqa: s603, ruf100\n", "AF-LINT-4"),
    "a code no ruff rule has": ("x = 1  # noqa: XYZ123\n", "AF-LINT-4"),
    "RUF100 in a second noqa": ("x = 1  # noqa: S603  # noqa: RUF100\n", "AF-LINT-4"),
    "a second noqa": ("x = y  # noqa: F821  # noqa: S603\n", "AF-LINT-4"),
    "a second type: ignore": (
        'x: int = "a"  # type: ignore[assignment]  # type: ignore[misc]\n',
        "AF-LINT-4",
    ),
    "a type: ignore after a noqa": (
        "x = 1  # noqa: E501  # type: ignore[assignment]\n",
        "AF-LINT-4",
    ),
    "a type: ignore after prose": ("x = 1  # see f  # type: ignore[assignment]\n", "AF-LINT-4"),
    "a noqa of PGH003": ('x: int = "a"  # type: ignore  # noqa: PGH003\n', "AF-LINT-4"),
    "a noqa of PGH004": ("x = 1  # noqa: PGH004\n", "AF-LINT-4"),
    "a blanket noqa": ("x = y  # noqa\n", "AF-LINT-4"),
    "a noqa whose codes ruff cannot read": ("x = y  # noqa: E501;F821\n", "AF-LINT-4"),
    "a blanket type: ignore": ('x: int = "a"  # type: ignore\n', "AF-LINT-4"),
    "a type: ignore with an empty code list": ('x: int = "a"  # type: ignore[]\n', "AF-LINT-4"),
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
    "a mention of ruff in prose": "x = 1  # ruff disables nothing here\n",
    "isort's split": "import os\n\n# isort: split\nimport sys\n",
    "isort's skip of one import": "import os  # isort: skip\n",
    "a noqa of two codes, neither the check's own": "x = y  # noqa: E501, F821\n",
    "a type: ignore of two codes, neither the check's own": (
        "x = f()  # type: ignore[attr-defined, arg-type]\n"
    ),
    "a type: ignore with its code beside a noqa with its code": (
        "x: int = f()  # type: ignore[assignment]  # noqa: E501\n"
    ),
    "a code set off by a space": "x = y  # noqa: E501 F821\n",
    "the codes of two noqa in one": "x = y  # noqa: F821, E501\n",
    "a type: ignore and a noqa before a pragma": (
        "x: int = f()  # type: ignore[assignment]  # noqa: E501  # pragma: no cover\n"
    ),
}


@pytest.mark.parametrize("case", sorted(AF_REJECTED))
def test_a_repository_rule_rejects_its_golden_negative(case):
    source, rule = AF_REJECTED[case]
    violations = comment_violations(source, "planted.py")
    assert {v.split(" ", 2)[1] for v in violations} == {rule}, _report(violations)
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


def test_a_suppression_of_ruf100_and_a_behaviour_code_fails_both_rules():
    violations = comment_violations("x.y  # noqa: B018, RUF100\n", "planted.py")
    assert sorted(v.split(" ", 2)[1] for v in violations) == ["AF-LINT-1", "AF-LINT-4"]


_PLANTED_PYPROJECT = """\
[project]
name = "planted"

[tool.ruff]
line-length = 100

[tool.ruff.lint]
select = ["E"]

[tool.ruff.lint.per-file-ignores]
"tests/*" = ["BLE001"]

[tool.mypy]
strict = false

[[tool.mypy.overrides]]
module = "autoforge.engine"
ignore_errors = true
"""


def test_a_configuration_diagnostic_points_to_the_line_it_is_about():
    violations = configuration_violations(tomllib.loads(_PLANTED_PYPROJECT), _PLANTED_PYPROJECT)
    firsts = [v.splitlines()[0] for v in violations]
    assert [first.split(": AF-LINT-3 ")[0] for first in firsts] == [
        "pyproject.toml:10",  # [tool.ruff.lint.per-file-ignores]
        "pyproject.toml:8",  # select = ["E"]
        "pyproject.toml:13",  # [tool.mypy]: warn_unused_ignores is not written
        "pyproject.toml:16",  # [[tool.mypy.overrides]]
    ], _report(violations)


def test_a_configuration_diagnostic_of_an_absent_table_points_to_the_first_line():
    [diagnostic] = configuration_violations(
        {"tool": {"ruff": {"lint": {"select": SELECTED}}}}, "[project]\nname = 'p'\n"
    )
    assert diagnostic.startswith("pyproject.toml:1: AF-LINT-3 ")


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


# What the locked ruff and mypy let through, and the repository rule that
# rejects it (R1 of PR #657). Each is shown on both sides: the tool reports
# nothing, the rule rejects it. When an upgrade makes the tool catch one, the
# case fails and the rule's reason is to be re-read.
TOOL_BLIND: dict[str, tuple[tuple[str, ...], str, str]] = {
    "a blind catch under ruff's range exemption left open": (
        ("ruff",),
        "# ruff: disable[BLE001]\n" + blind("Exception"),
        "AF-LINT-2",
    ),
    "a blind catch inside ruff's closed range exemption": (
        ("ruff",),
        blind("Exception").replace("    try:", "    # ruff: disable[BLE001]\n    try:")
        + "    # ruff: enable[BLE001]\n",
        "AF-LINT-2",
    ),
    "unsorted imports under isort's file exemption": (
        ("ruff",),
        "# isort: skip_file\nimport sys\nimport os\n\nprint(sys, os)\n",
        "AF-LINT-2",
    ),
    "an inert noqa kept quiet by RUF100": (
        ("ruff",),
        "x = 1  # noqa: S603, RUF100\n",
        "AF-LINT-4",
    ),
    "an unused type: ignore kept quiet by unused-ignore": (
        ("mypy",),
        "x: int = 1  # type: ignore[assignment, unused-ignore]\n",
        "AF-LINT-4",
    ),
    "an inert noqa kept quiet by M001, which ruff reads as RUF100": (
        ("ruff",),
        "x = 1  # noqa: S603, M001\n",
        "AF-LINT-4",
    ),
    "an inert noqa kept quiet by RUF100 set off by a space": (
        ("ruff",),
        "x = 1  # noqa:S603 RUF100\n",
        "AF-LINT-4",
    ),
    "a blanket type: ignore kept quiet by a noqa of PGH003": (
        ("ruff", "mypy"),
        'x: int = "a"  # type: ignore  # noqa: PGH003\n',
        "AF-LINT-4",
    ),
    # Ruff reads only a comment's first `noqa`, and RUF100 checks only it.
    "an inert code in a second noqa": (
        ("ruff",),
        "x = y  # noqa: F821  # noqa: S603\n",
        "AF-LINT-4",
    ),
    # mypy reads one `type: ignore`, and only where it opens the comment.
    "an inert code in a second type: ignore": (
        ("ruff", "mypy"),
        'x: int = "a"  # type: ignore[assignment]  # type: ignore[misc]\n',
        "AF-LINT-4",
    ),
    "an inert type: ignore after a noqa": (
        ("mypy",),
        "x = 1  # noqa: E501  # type: ignore[assignment]\n",
        "AF-LINT-4",
    ),
}


@pytest.mark.parametrize("case", sorted(TOOL_BLIND))
def test_a_repository_rule_rejects_what_the_tool_lets_through(case, tmp_path):
    tools, source, rule = TOOL_BLIND[case]
    for tool in tools:
        reported = _ruff(source) if tool == "ruff" else _mypy(source, tmp_path)
        assert not reported, f"{tool} now reports {reported}: re-read {rule}'s reason"
    violations = comment_violations(source, "planted.py")
    assert {v.split(" ", 2)[1] for v in violations} == {rule}, _report(violations)


@pytest.mark.parametrize(
    ("source", "exposed"),
    [
        ("x = 1  # noqa: S603\n", {"RUF100"}),
        ('x: int = "a"  # type: ignore\n', {"PGH003"}),
        # The second noqa's codes in the first: RUF100 now reads S603.
        ("x = y  # noqa: F821, S603\n", {"RUF100"}),
    ],
)
def test_without_the_suppression_of_its_check_the_tool_reports_it(source, exposed):
    # The other side of the M001, PGH003 and second-noqa cases above: the code
    # they name, or the directive ruff does not read, is what keeps it quiet.
    assert _ruff(source) == exposed


@pytest.mark.parametrize(
    "source",
    [
        # The second type: ignore's code in the first: unused-ignore reads misc.
        'x: int = "a"  # type: ignore[assignment, misc]\n',
        # The type: ignore opening the comment: unused-ignore reads it.
        "x = 1  # type: ignore[assignment]  # noqa: E501\n",
    ],
)
def test_mypy_reports_the_unused_code_once_it_reads_the_directive(source, tmp_path):
    # The other side of the type: ignore cases above.
    assert _mypy(source, tmp_path) == ["unused-ignore"]


def test_the_canonical_code_list_is_the_locked_ruffs():
    codes = ruff_codes()
    assert set(SELECTED) - {"E", "F", "I", "UP", "B"} <= codes
    assert RUFF_SUPPRESSION_CHECKS <= codes
    assert "M001" not in codes  # ruff redirects it to RUF100


def test_an_ignore_of_a_parent_mypy_code_covers_its_sub_code():
    # `method-assign` is a sub-code of `assignment`: an ignore of the parent
    # ignores it too, so the parent is what such a check has to compare.
    assert mypy_codes_covering("method-assign") == {"method-assign", "assignment"}
    assert mypy_codes_covering(MYPY_SUPPRESSION_CHECK) == {MYPY_SUPPRESSION_CHECK}


def test_ruff_reports_a_suppression_of_ruf100_written_as_a_range():
    # A range that disables RUF100 cannot hide an inert noqa; AF-LINT-2
    # rejects the range all the same.
    assert _ruff("# ruff: disable[RUF100]\nx = 1  # noqa: S603\n") == {"RUF100"}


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
