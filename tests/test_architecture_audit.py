"""#574's architecture audit stays true to the suite (docs/architecture-audit.md).

The audit maps each safety invariant, crash window and recovery behaviour to
the tests that hold it, and #576's decomposition of the engine relies on that
map. These tests fail when

- a test the audit names is no longer a test function of its module, so a
  renamed or deleted test takes the map with it instead of leaving it citing
  coverage the suite no longer has;
- a finding is not numbered in order from F1, or lacks its label (Confirmed
  or Hypothesis) or its severity (High, Medium or Low);
- Appendix A's coupling script no longer runs on the tree, so #582 could not
  repeat §8's structural baseline with the audit's own definitions.

Whether each named test passes is the suite's own business: they run in it.
The audit's figures are measurements at its pin and are not re-checked here.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from .test_removal_attestation import _test_functions

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDIT = REPO_ROOT / "docs" / "architecture-audit.md"

_TEST_REF = re.compile(r"`(tests/test_[a-z0-9_]+\.py)::(test_[a-z0-9_]+)`")
_FINDING = re.compile(r"^### F(?P<number>[0-9]+)\. \S", re.MULTILINE)
_LABEL = re.compile(r"^- \*\*Label:\*\* (?P<label>.+)$", re.MULTILINE)
_SEVERITY = re.compile(r"\*\*Severity:\*\* (?P<severity>[A-Z][a-z]+)")


@cache
def _audit() -> str:
    return AUDIT.read_text(encoding="utf-8")


def _named_tests() -> list[tuple[str, str]]:
    return sorted(set(_TEST_REF.findall(_audit())))


def _findings() -> list[tuple[int, str]]:
    """Each finding's number and its text, up to the next heading."""
    text = _audit()
    starts = list(_FINDING.finditer(text))
    found = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        body = text[match.start() : end]
        first_line_end = body.find("\n") + 1
        next_heading = re.search(r"^#{1,3} ", body[first_line_end:], re.MULTILINE)
        if next_heading:
            body = body[: first_line_end + next_heading.start()]
        found.append((int(match.group("number")), body))
    return found


def test_the_audit_names_tests():
    assert len(_named_tests()) > 100


@pytest.mark.parametrize(("module", "function"), _named_tests())
def test_every_named_test_exists(module, function):
    assert (REPO_ROOT / module).is_file(), f"{module} does not exist"
    assert function in _test_functions(module), f"{module} has no test {function}"


def test_the_findings_are_numbered_in_order_from_f1():
    numbers = [number for number, _ in _findings()]
    assert numbers, "the audit has no findings"
    assert numbers == list(range(1, len(numbers) + 1))


@pytest.mark.parametrize("number", [number for number, _ in _findings()])
def test_every_finding_is_labelled_and_has_a_severity(number):
    body = dict(_findings())[number]
    label = _LABEL.search(body)
    assert label, f"F{number} has no label"
    assert re.search(r"\b(Confirmed|Hypothesis)\b", label.group("label")), (
        f"F{number}'s label says neither Confirmed nor Hypothesis"
    )
    severity = _SEVERITY.search(body)
    assert severity, f"F{number} has no severity"
    assert severity.group("severity") in {"High", "Medium", "Low"}, f"F{number}"


def _coupling_script() -> str:
    appendix = _audit().split("## Appendix A.", 1)[1]
    blocks = re.findall(r"^```python\n(.*?)^```", appendix, re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1, "Appendix A should hold exactly one python block"
    return blocks[0]


def test_the_coupling_script_measures_the_tree(monkeypatch, capsys):
    monkeypatch.chdir(REPO_ROOT)
    monkeypatch.setattr("sys.argv", ["coupling", "--names"])
    exec(compile(_coupling_script(), "appendix-a-coupling", "exec"), {"__name__": "__main__"})
    out = capsys.readouterr().out
    figures = dict(re.findall(r"^([a-z][a-z. ]+): (\d+)", out, re.MULTILINE))
    assert set(figures) == {
        "test files reaching a private member",
        "distinct private members",
        "references",
        "private members patched at least once",
        "autoforge.engine names patched",
    }
    assert all(int(value) > 0 for value in figures.values())
    rows = [line.split("\t") for line in out.splitlines() if "\t" in line]
    assert len(rows) == int(figures["distinct private members"])
    assert sum(int(n) for row in rows for n in row[1:]) == int(figures["references"])
