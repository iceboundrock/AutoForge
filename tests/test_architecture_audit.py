"""#574's architecture audit stays true to the suite (docs/architecture-audit.md).

The audit maps each safety invariant, crash window and recovery behaviour to
the tests that hold it, and #576's decomposition of the engine relies on that
map. These tests fail when

- a test the audit names is no longer a test function of its module, so a
  renamed or deleted test takes the map with it instead of leaving it citing
  coverage the suite no longer has. The tests #637 removed with Issue
  Working Memory and the state migrations are the one exception: the audit's
  status note pins them to the last commit that holds them, and the
  exemption holds only while each stays named and stays gone;
- a finding is not numbered in order from F1, or lacks its label (Confirmed
  or Hypothesis) or its severity (High, Medium or Low);
- Appendix A's coupling script no longer runs on the tree, or its output's
  totals stop agreeing with its rows, so #582 could not repeat §8's
  structural baseline with the audit's own definitions.

Whether each named test passes is the suite's own business: they run in it.
The audit's figures are measurements at its pin and are not re-checked here;
any count, zero included, is accepted, since #576 exists to lower them.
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


# The tests the audit names that #637 removed: Issue Working Memory's, and the
# one of the protocol-12 migration, which the protocol-23 baseline ended. The
# audit's status note pins them to 4bcda83, the last commit that holds them.
REMOVED_WITH_THE_PROTOCOL_23_BASELINE = {
    (
        "tests/test_memory_handoff.py",
        "test_a_memory_off_run_renders_and_saves_what_the_release_before_did_but_its_label",
    ),
    (
        "tests/test_memory_handoff.py",
        "test_no_module_that_decides_imports_memory_and_its_importers_are_known",
    ),
    (
        "tests/test_state.py",
        "test_a_protocol_12_file_loads_in_every_phase_and_is_relabelled_without_the_local_fields",
    ),
}


# The tests the audit names for the outer sandbox's seam, which #682 removed.
# The audit's status note pins them to 74ef889d, a commit that holds them.
REMOVED_WITH_THE_OUTER_SANDBOX = {
    ("tests/test_sandbox.py", "test_the_sandbox_modules_know_no_workflow"),
    ("tests/test_sandbox_backend.py", "test_only_the_seam_imports_the_bwrap_backend"),
}
REMOVED = REMOVED_WITH_THE_PROTOCOL_23_BASELINE | REMOVED_WITH_THE_OUTER_SANDBOX


def _defined(module: str, function: str) -> bool:
    return (REPO_ROOT / module).is_file() and function in _test_functions(module)


@pytest.mark.parametrize(
    ("module", "function"),
    [ref for ref in _named_tests() if ref not in REMOVED],
)
def test_every_named_test_exists(module, function):
    assert (REPO_ROOT / module).is_file(), f"{module} does not exist"
    assert function in _test_functions(module), f"{module} has no test {function}"


@pytest.mark.parametrize(
    ("removed", "note", "commit"),
    [
        (
            REMOVED_WITH_THE_PROTOCOL_23_BASELINE,
            "- **Removed since (2026-12-03).** #637 ",
            "4bcda83",
        ),
        (REMOVED_WITH_THE_OUTER_SANDBOX, "- **Removed since (2026-12-30).** #682 ", "74ef889d"),
    ],
    ids=["637", "682"],
)
def test_the_removed_tests_stay_named_and_gone_and_the_audit_says_so(removed, note, commit):
    """The exemption is exact: each exempted test is still named by the audit
    and is no test of the suite, and the status note pins the removal."""
    assert sorted(removed - set(_named_tests())) == []
    assert sorted(ref for ref in removed if _defined(*ref)) == []
    status = _audit().split("\n## ", 1)[0]
    assert note in status
    assert f"`{commit}`" in status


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


_FIGURES = {
    "test files reaching a private member",
    "distinct private members",
    "references",
    "private members patched at least once",
    "autoforge.engine names patched",
}


def _run_coupling_script(root: Path, monkeypatch, capsys) -> str:
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.argv", ["coupling", "--names"])
    exec(compile(_coupling_script(), "appendix-a-coupling", "exec"), {"__name__": "__main__"})
    return capsys.readouterr().out


def _check_accounting(out: str) -> dict[str, int]:
    """The output's shape and its totals agree; any count, zero included, is valid.

    The figures are measurements, and #576 exists to drive them down, so
    only their consistency is held here, never their size.
    """
    figures = {k: int(v) for k, v in re.findall(r"^([a-z][a-z. ]+): (\d+)", out, re.MULTILINE)}
    assert set(figures) == _FIGURES
    by_kind = re.search(r"^references: \d+ \{(?P<kinds>[^}]*)\}$", out, re.MULTILINE)
    assert by_kind, "the references line has no per-kind breakdown"
    kinds = {k: int(v) for k, v in re.findall(r"'(call|patch|read)': (\d+)", by_kind["kinds"])}
    assert sum(kinds.values()) == figures["references"]
    patched = re.search(r"^autoforge\.engine names patched: \d+ \[(?P<names>[^\]]*)\]$", out, re.M)
    assert patched, "the module-patch line does not list its names"
    assert (
        len(re.findall(r"'[^']+'", patched["names"])) == figures["autoforge.engine names patched"]
    )
    rows = [line.split("\t") for line in out.splitlines() if "\t" in line]
    assert all(len(row) == 4 for row in rows)
    assert len(rows) == figures["distinct private members"]
    assert sum(int(n) for row in rows for n in row[1:]) == figures["references"]
    for column, kind in enumerate(("call", "patch", "read"), start=1):
        assert sum(int(row[column]) for row in rows) == kinds.get(kind, 0)
    assert sum(1 for row in rows if int(row[2])) == figures["private members patched at least once"]
    if figures["test files reaching a private member"] == 0:
        assert figures["references"] == 0
    return figures


def test_the_coupling_script_measures_the_tree(monkeypatch, capsys):
    _check_accounting(_run_coupling_script(REPO_ROOT, monkeypatch, capsys))


def test_the_coupling_script_reports_a_decoupled_tree_as_zero(tmp_path, monkeypatch, capsys):
    """A tree whose tests reach no private member and patch no engine name.

    It is the outcome #576 works towards, so the script has to report it,
    and the accounting has to accept it, rather than either failing.
    """
    (tmp_path / "src" / "autoforge").mkdir(parents=True)
    (tmp_path / "src" / "autoforge" / "engine.py").write_text(
        "class ControllerEngine:\n"
        "    _limit = 3\n"
        "\n"
        "    def __init__(self):\n"
        "        self._state = None\n"
        "\n"
        "    def _step(self):\n"
        "        return self._state\n"
        "\n"
        "    def run(self):\n"
        "        return self._step()\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("")
    (tmp_path / "tests" / "test_public.py").write_text(
        "from autoforge.engine import ControllerEngine\n"
        "\n"
        "\n"
        "def test_run():\n"
        "    engine = ControllerEngine()\n"
        "    assert engine.run() is None\n"
    )
    figures = _check_accounting(_run_coupling_script(tmp_path, monkeypatch, capsys))
    assert set(figures.values()) == {0}
