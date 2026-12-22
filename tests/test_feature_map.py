"""The feature map pilot: no drift, bounded briefs, suggestions beside FAST, no authority (#578).

``tests/feature_map.toml`` joins a few workflows to their invariants,
entrypoints, code, tests and documents; ``tests/feature_map.py`` reads it.
These tests pin that the map agrees with the repository (so the full suite
fails while it has drifted), that the drift check sees each kind of drift
it claims to, that a brief stays within its bound, that a suggestion reuses
the FAST selection of ``tests/fast_targets.py`` unchanged and runs nothing,
and that nothing in the controller, its prompts, the Makefile's gates or CI
reads the map (docs/feature-map.md).
"""

from __future__ import annotations

import builtins
import dataclasses
import io
import os
import subprocess
import textwrap
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from autoforge.executor import select_environment
from tests import fast_targets as ft
from tests import feature_map as fm

from .conftest import (
    GIT_IDENT,
    ISOLATED_GIT_ENV,
    ISOLATED_GIT_ENV_ALLOWLIST,
    NO_AUTO_MAINTENANCE,
    isolated_git,
    state_tree,
)
from .test_ci_workflow import _make_rules

ROOT = fm.REPO_ROOT


@pytest.fixture(scope="module")
def fmap() -> fm.FeatureMap:
    return fm.load()


def _with(fmap: fm.FeatureMap, **changes: object) -> fm.FeatureMap:
    """``fmap`` with its first feature changed."""
    first = dataclasses.replace(fmap.features[0], **changes)
    return fm.FeatureMap((first, *fmap.features[1:]), fmap.retired)


# -- the map agrees with the repository --------------------------------------------------


def test_the_map_has_no_drift(fmap):
    """A renamed test, a moved module, a reworded heading or a removed subcommand
    fails here until the map says where the workflow now lives."""
    assert fm.drift(fmap) == []


def test_the_pilot_maps_the_workflows_it_set_out_to(fmap):
    assert fmap.ids == (
        "FM-RESUME",
        "FM-UNBLOCK",
        "FM-CANDIDATE-VALIDATION",
        "FM-REVIEW-CERTIFICATE",
        "FM-INLINE-REVIEW",
    )
    assert fmap.retired == ()


def test_every_brief_is_within_its_bound_and_says_what_the_map_is_not(fmap):
    for feature in fmap.features:
        brief = fm.render(feature)
        assert len(brief) <= fm.CONTEXT_LIMIT
        for item in (*feature.invariants, *feature.tests, *feature.code, *feature.docs):
            assert item in brief
    every = fm.context(fmap, fmap.ids)
    assert len(every) <= fm.CONTEXT_LIMIT * len(fmap.ids) + len(fm.NOT_AUTHORITY) + 8
    assert every.rstrip().endswith(f"_{fm.NOT_AUTHORITY}._")


def test_an_unknown_feature_has_no_brief(fmap):
    with pytest.raises(KeyError):
        fm.context(fmap, ["FM-NOPE"])


# -- each kind of drift is seen ----------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"id": "resume"}, "not an ID"),
        ({"code": ("src/autoforge/nope.py",)}, "names src/autoforge/nope.py, which does not"),
        ({"code": ("../outside.py",)}, "not a relative path inside the repository"),
        ({"code": ("/etc/passwd",)}, "not a relative path inside the repository"),
        ({"tests": ("tests/test_cli.py::test_nope",)}, "is not defined in tests/test_cli.py"),
        ({"tests": ("tests/test_nope.py::test_a",)}, "names tests/test_nope.py, which does not"),
        ({"tests": ("tests/test_cli.py",)}, "is not tests/test_<x>.py::<test>"),
        ({"tests": ("tests/conftest.py::block",)}, "is not tests/test_<x>.py::<test>"),
        ({"tests": ("tests/test_cli.py::test_help_lists_unblock[x]",)}, "parametrized"),
        ({"tests": ("tests/test_cli.py::_engine",)}, "does not collect as a test"),
        ({"tests": ("tests/test_live_pi.py::test_live",)}, "default options deselect"),
        ({"entrypoints": ("cli:nope",)}, "is not a subcommand of autoforge"),
        ({"entrypoints": ("py:autoforge.engine:ControllerEngine.nope",)}, "is not defined in"),
        ({"entrypoints": ("py:autoforge.nope:f",)}, "no autoforge or tests module"),
        ({"entrypoints": ("py:os:getcwd",)}, "no autoforge or tests module"),
        ({"entrypoints": ("py:autoforge..cli:cmd_resume",)}, "not a dotted module name"),
        ({"entrypoints": ("py:autoforge.:cmd_resume",)}, "not a dotted module name"),
        ({"entrypoints": ("py:.autoforge.cli:cmd_resume",)}, "not a dotted module name"),
        ({"entrypoints": ("py:autoforge./etc/x:f",)}, "not a dotted module name"),
        ({"entrypoints": ("py:autoforge.a/b:f",)}, "not a dotted module name"),
        ({"entrypoints": ("py:autoforge.class:f",)}, "not a dotted module name"),
        ({"entrypoints": ("py:autoforge.cli:cmd_resume.args",)}, "is not defined in"),
        ({"entrypoints": ("make:check",)}, "neither cli:"),
        ({"docs": ("docs/nope.md",)}, "names docs/nope.md, which does not exist"),
        ({"docs": ("docs/usage.md#No such heading",)}, "a heading docs/usage.md does not have"),
        (
            {
                "invariants": tuple(f"{n}".ljust(300, "x") for n in range(6)),
                "entrypoints": tuple(f"cli:{n}".ljust(300, "y") for n in range(6)),
            },
            "brief is",
        ),
    ],
)
def test_drift_names_each_kind_of_disagreement(fmap, changes, needle):
    problems = fm.drift(_with(fmap, **changes))
    assert any(needle in p for p in problems), problems


def test_an_id_is_unique_and_a_retired_one_is_never_reused(fmap):
    twice = fm.FeatureMap((fmap.features[0], *fmap.features), ("FM-RESUME", "FM-OLD", "FM-OLD"))
    problems = fm.drift(twice)
    assert "FM-RESUME: the ID of two features" in problems
    assert "FM-RESUME: a retired ID is never reused" in problems
    assert "retired 'FM-OLD': listed twice" in problems
    assert any("retired 'old'" in p for p in fm.drift(fm.FeatureMap(fmap.features, ("old",))))


def test_an_item_listed_twice_is_drift(fmap):
    test = fmap.features[0].tests[0]
    assert f"FM-RESUME tests {test!r}: listed twice" in fm.drift(_with(fmap, tests=(test, test)))


def test_a_code_path_fast_never_tests_for_its_feature_is_drift(fmap):
    """The map reuses ADR 0010's mapping: a code path of a feature is one where
    ``make test-fast`` already runs one of the feature's test modules. A
    feature whose tests FAST would never select for its code disagrees with it."""
    feature = fmap.get("FM-INLINE-REVIEW")
    assert feature is not None
    alone = fm.FeatureMap(
        (dataclasses.replace(feature, tests=("tests/test_cli.py::test_help_lists_unblock",)),), ()
    )
    problems = fm.drift(alone)
    assert any(
        "code 'src/autoforge/inline_review.py': its FAST selection holds none" in p
        for p in problems
    ), problems
    # engine.py is FULL for FAST, which selects everything: never a disagreement.
    assert not any("engine.py" in p for p in problems)


def test_headings_are_read_outside_code_fences_without_their_closing_hashes():
    text = textwrap.dedent(
        """\
        # Title
        ````bash
        # a shell comment, not a heading
        ```
        still in the fence: a shorter fence does not close it
        ```` not a closing fence: it has an info string
        ````
        ## Section ##
        ~~~
        # tilde fence
        ~~~
           ### Indented (#12)
            #### four spaces is code
        #not a heading
        """
    )
    assert fm.headings(text) == {"Title", "Section", "Indented (#12)"}


def test_a_nested_qualified_name_resolves_and_cli_commands_come_from_the_parser(fmap):
    assert (
        fm.drift(_with(fmap, entrypoints=("py:autoforge.engine:ControllerEngine.unblock",))) == []
    )
    commands = fm.cli_commands()
    assert {"run", "resume", "unblock", "status"} <= commands
    hidden = fm.drift(_with(fmap, entrypoints=("cli:resume",)), commands=lambda: frozenset({"run"}))
    assert any("'cli:resume': is not a subcommand" in p for p in hidden)


@pytest.mark.parametrize(
    ("source", "test", "problem"),
    [
        ("def test_a(): ...", "test_a", None),
        ("class TestG:\n    def test_a(self): ...", "TestG::test_a", None),
        ("class TestG:\n    @staticmethod\n    def test_a(): ...", "TestG::test_a", None),
        ("@pytest.mark.skip\ndef test_a(): ...", "test_a", None),
        ("@pytest.fixture\ndef test_a(): ...\ndef test_a(): ...", "test_a", None),
        ("class test_a: ...", "test_a", "is a class and not"),
        ("class TestG:\n    class test_a: ...", "TestG::test_a", "is a class and not"),
        ("def TestG():\n    def test_a(): ...", "TestG::test_a", "is a function and not"),
        ("def f():\n    def test_a(): ...", "test_a", "is not defined"),
        ("class TestG:\n    def test_b(self): ...", "TestG::test_a", "is not defined"),
        ("def test_a(): ...", "TestG::test_a", "is not defined"),
        ("test_a = 3", "test_a", "is not defined"),
        ("async def test_a(): ...", "test_a", "async def"),
        ("@pytest.fixture\ndef test_a(): ...", "test_a", "is a fixture"),
        ("@pytest.fixture(scope='module')\ndef test_a(): ...", "test_a", "is a fixture"),
        ("@fixture\ndef test_a(): ...", "test_a", "is a fixture"),
        ("def test_a(): ...\n@fixture\ndef test_a(): ...", "test_a", "is a fixture"),
        ("class TestG:\n    @fixture\n    def test_a(self): ...", "TestG::test_a", "is a fixture"),
        ("class TestG:\n    @property\n    def test_a(self): ...", "TestG::test_a", "a property"),
        (
            "class TestG:\n    def __init__(self): ...\n    def test_a(self): ...",
            "TestG::test_a",
            "has a constructor",
        ),
        (
            "class TestG:\n    __test__ = False\n    def test_a(self): ...",
            "TestG::test_a",
            "sets __test__ = False",
        ),
        ("__test__: bool = False\ndef test_a(): ...", "test_a", "sets __test__ = False"),
    ],
)
def test_a_mapped_test_is_a_definition_pytest_collects(tmp_path, source, test, problem):
    """Both positions of a node ID are held to what pytest makes of them, not
    to any definition of that name."""
    root = _tree(tmp_path)
    (root / "tests/test_x.py").write_text(source + "\n", encoding="utf-8")
    fmap = fm.parse(FEATURE.replace("::test_a", f"::{test}"))
    found = fm.drift(fmap, root)
    if problem is None:
        assert found == []
    else:
        assert len(found) == 1 and problem in found[0], found


LINKED = {
    "code": ("src/autoforge/x.py", "FM-A code 'src/autoforge/x.py': names "),
    "test": ("tests/test_x.py", "FM-A test 'tests/test_x.py::test_a': names "),
    "entrypoint": ("src/autoforge/x.py", "FM-A entrypoint 'py:autoforge.x:f': names "),
    "doc": ("docs/x.md", "FM-A doc 'docs/x.md#Title': names "),
    "scanned test": ("tests/test_unmapped.py", "no FAST selection: its import scan names "),
    "map": ("tests/feature_map.toml", "tests/feature_map.toml: the path names "),
}
OUTSIDE = "takes outside the repository"


def _linked_tree(tmp_path: Path, kind: str, level: str) -> tuple[Path, Path]:
    """:func:`_tree` with its map and an unmapped test, and where ``kind``'s file really is.

    That file, or the directory holding it, is a link out of the tree, and
    what it reaches is neither Python, TOML nor UTF-8.
    """
    root = _tree(tmp_path)
    _write_map(root, FEATURE)
    (root / "tests/test_unmapped.py").write_text("import autoforge.x\n", encoding="utf-8")
    path = root / LINKED[kind][0]
    linked = path if level == "leaf" else path.parent
    outside = tmp_path / "outside" / linked.name
    outside.parent.mkdir()
    linked.rename(outside)
    linked.symlink_to(outside)
    path.write_bytes(b"def (\xff = [\n")
    assert path.is_file(), "the link resolves: only containment refuses it"
    return root, outside.parent


@pytest.fixture
def opened(monkeypatch) -> list[Path]:
    """The real path of every file Python opens, by whichever call."""
    seen: list[Path] = []
    for module, name in ((builtins, "open"), (io, "open"), (os, "open")):
        real = getattr(module, name)

        def record(file, *args, _real=real, **kwargs):
            if not isinstance(file, int):
                seen.append(Path(os.path.realpath(os.fsdecode(file))))
            return _real(file, *args, **kwargs)

        monkeypatch.setattr(module, name, record)
    return seen


@pytest.mark.parametrize("command", [["check"], ["suggest", "src/autoforge/x.py"]], ids=" ".join)
@pytest.mark.parametrize("level", ["leaf", "intermediate"])
@pytest.mark.parametrize("kind", LINKED)
def test_no_command_reads_a_file_a_link_takes_outside_the_repository(
    tmp_path, capsys, opened, kind, level, command
):
    """Whole commands, the real FAST scan included: whichever file it is and
    whichever part of its path is the link, nothing outside is opened."""
    root, outside = _linked_tree(tmp_path, kind, level)
    opened.clear()
    code = fm.main(command, root=root)
    out, err = capsys.readouterr()
    assert not [p for p in opened if p.is_relative_to(outside.resolve())]
    # A linked ``tests/`` holds the map too, which is refused before the rest.
    map_refused = (root / fm.MAP_PATH).resolve().is_relative_to(outside.resolve())
    if not map_refused:
        assert (root / fm.MAP_PATH).resolve() in opened, "the recorder sees what is read"
    if command == ["check"] or map_refused or kind in ("test", "scanned test"):
        needle = LINKED["map" if map_refused else kind][1]
        if command != ["check"] and not map_refused:
            needle = f"no FAST selection: its import scan names {LINKED[kind][0]}, "
        assert code == 1 and out == ""
        assert [line for line in err.splitlines() if needle in line and OUTSIDE in line], err
    else:
        # A suggestion reads test modules only; the file it need not read is no obstacle.
        assert code == 0 and err == ""


@pytest.mark.parametrize("kind", ["test", "scanned test"])
@pytest.mark.parametrize("level", ["leaf", "intermediate"])
def test_an_unsafe_test_module_leaves_no_fast_selection(tmp_path, opened, kind, level):
    """Refused before any test module is read, and never a selection of the others."""
    fmap = fm.parse(FEATURE)
    root, _outside = _linked_tree(tmp_path, kind, level)
    opened.clear()
    with pytest.raises(fm.UnsafeSuite) as caught:
        fm.suggest(fmap, ["src/autoforge/x.py"], root)
    assert opened == []
    assert len(caught.value.problems) == (1 if level == "leaf" else 2)
    needle, problems = LINKED[kind][1], fm.drift(fmap, root)
    assert set(caught.value.problems) <= set(problems)
    assert [p for p in problems if p.startswith(needle) and OUTSIDE in p]


def test_a_kept_fast_scan_does_not_answer_for_a_module_linked_out_since(tmp_path):
    root = _tree(tmp_path)
    module = root / "tests/test_x.py"
    assert fm.fast_selection(["src/autoforge/x.py"], root).suite == ("test_x",)
    module.rename(tmp_path / "moved.py")  # the same size and modification time
    module.symlink_to(tmp_path / "moved.py")
    with pytest.raises(fm.UnsafeSuite):
        fm.fast_selection(["src/autoforge/x.py"], root)


def test_a_missing_map_is_refused_and_not_a_crash(tmp_path, capsys):
    assert fm.main(["check"], root=_tree(tmp_path)) == 1
    assert "names tests/feature_map.toml, which does not exist" in capsys.readouterr().err


def test_a_link_inside_the_repository_and_a_linked_root_are_no_drift(tmp_path):
    root = _tree(tmp_path)
    (root / "docs/x.md").rename(root / "docs/y.md")
    (root / "docs/x.md").symlink_to("y.md")
    (tmp_path / "link").symlink_to(root)
    assert fm.drift(fm.parse(FEATURE), root) == []
    assert fm.drift(fm.parse(FEATURE), tmp_path / "link") == []


def test_a_link_loop_is_drift_and_not_a_crash(tmp_path):
    root = _tree(tmp_path)
    (root / "docs/x.md").unlink()
    (root / "docs/x.md").symlink_to("x.md")
    (problem,) = fm.drift(fm.parse(FEATURE), root)
    assert problem.startswith("FM-A doc 'docs/x.md#Title': names docs/x.md, which ")


# -- the map file's shape ----------------------------------------------------------------


FEATURE = textwrap.dedent(
    """\
    [[feature]]
    id = "FM-A"
    title = "A"
    intent = "a"
    invariants = ["a"]
    entrypoints = ["py:autoforge.x:f"]
    code = ["src/autoforge/x.py"]
    tests = ["tests/test_x.py::test_a"]
    docs = ["docs/x.md#Title"]
    """
)


def test_a_well_formed_map_parses():
    parsed = fm.parse(FEATURE)
    assert parsed.ids == ("FM-A",)
    assert parsed.features[0].tests == ("tests/test_x.py::test_a",)
    assert parsed.retired == ()


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("not toml = ", "not TOML"),
        ("retired = []\n", "no [[feature]]"),
        ("owner = 'x'\n" + FEATURE, "unknown top-level keys: owner"),
        ("retired = 'FM-A'\n" + FEATURE, "retired must be a list"),
        (FEATURE.replace('title = "A"\n', ""), "missing keys ['title']"),
        (FEATURE + 'priority = "P1"\n', "unknown keys ['priority']"),
        (FEATURE.replace('code = ["src/autoforge/x.py"]', "code = []"), "non-empty list"),
        (FEATURE.replace('title = "A"', 'title = ""'), "non-empty string"),
        (FEATURE.replace('title = "A"', "title = 3"), "non-empty string"),
        (FEATURE.replace('title = "A"', 'title = "a\\nb"'), "one line"),
        (FEATURE.replace('title = "A"', f'title = "{"x" * 81}"'), "at most 80"),
        (
            FEATURE.replace('invariants = ["a"]', f"invariants = {['a'] * 7}"),
            "holds 7 items, at most 6",
        ),
        (FEATURE * (fm.MAX_FEATURES + 1), "at most 16"),
        (FEATURE + "#" * fm.MAX_MAP_BYTES, "over 65536 bytes"),
    ],
)
def test_a_malformed_map_is_refused_naming_the_problem(text, needle):
    with pytest.raises(fm.MapError) as caught:
        fm.parse(text)
    assert needle in str(caught.value)


# -- suggestions sit beside FAST and run nothing -----------------------------------------


def test_a_suggestion_names_the_features_and_tests_a_path_touches(fmap):
    s = fm.suggest(fmap, ["src/autoforge/inline_review.py", "README.md"])
    assert s.touched == {"README.md": (), "src/autoforge/inline_review.py": ("FM-INLINE-REVIEW",)}
    feature = fmap.get("FM-INLINE-REVIEW")
    assert feature is not None and s.tests == feature.tests


def test_a_test_module_or_a_document_touches_the_features_that_name_it(fmap):
    assert fm.touched(fmap, "tests/test_unblock.py") == ("FM-UNBLOCK",)
    assert "FM-INLINE-REVIEW" in fm.touched(fmap, "docs/agent-guides/github-safety.md")
    assert fm.touched(fmap, "src/autoforge/doctor.py") == ()


SUGGESTED = (
    ("src/autoforge/inline_review.py",),
    ("src/autoforge/certificate.py", "src/autoforge/locking.py"),
    ("src/autoforge/engine.py",),
    ("docs/usage.md",),
    ("tests/test_unblock.py",),
)


def test_the_selection_a_suggestion_holds_is_the_fast_selection_unchanged():
    """The cached selection is ``tests/fast_targets.py``'s, path by path: each
    path's choice is its own, so one comparison over every path covers each
    case below."""
    paths = sorted({p for case in SUGGESTED for p in case} | {"README.md", "tests/test_nope.py"})
    assert fm.fast_selection(paths) == ft.select(paths)


@pytest.mark.parametrize("paths", SUGGESTED)
def test_a_suggestion_reuses_the_fast_selection_and_a_full_one_stays_full(fmap, paths):
    """The map adds named tests to read first; what runs for feedback is still
    the FAST selection, and a full one stays full."""
    s = fm.suggest(fmap, paths)
    assert s.fast == fm.fast_selection(paths)
    lines = fm.suggestion_report(s, "given")
    assert lines[-1] == f"feature_map: {fm.NOT_AUTHORITY}"
    if s.fast.full:
        assert "feature_map: FAST (tests/fast_targets.py) selects the full suite" in lines
        assert s.outside_fast == ()
    else:
        assert any(
            line.startswith("feature_map: FAST (tests/fast_targets.py) selects ") for line in lines
        )


def test_mapped_tests_outside_the_fast_selection_are_named(fmap):
    """``tests/test_unblock.py`` selects itself; the unblock feature's tests in
    ``test_cli`` are outside that selection, and the suggestion says so."""
    s = fm.suggest(fmap, ["tests/test_unblock.py"])
    assert not s.fast.full
    assert s.outside_fast and all(t.startswith("tests/test_cli.py::") for t in s.outside_fast)
    assert any("outside the FAST selection" in line for line in fm.suggestion_report(s, "given"))


def test_suggest_with_paths_runs_nothing(monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise AssertionError(f"suggest ran {args}")

    monkeypatch.setattr(subprocess, "run", refuse)
    assert fm.main(["suggest", "src/autoforge/inline_review.py"]) == 0
    out = capsys.readouterr().out
    assert "src/autoforge/inline_review.py: FM-INLINE-REVIEW" in out
    assert fm.NOT_AUTHORITY in out


# -- the command line --------------------------------------------------------------------


def test_check_list_and_context(capsys):
    assert fm.main(["check"]) == 0
    assert "5 feature(s), no drift" in capsys.readouterr().err
    assert fm.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "FM-RESUME\tResume a persisted run"
    assert fm.main(["context", "FM-UNBLOCK"]) == 0
    assert capsys.readouterr().out.startswith("## FM-UNBLOCK: ")
    assert fm.main(["context", "FM-NOPE"]) == 2
    assert "no feature 'FM-NOPE'" in capsys.readouterr().err


def test_context_prints_no_brief_over_its_bound(tmp_path, capsys):
    """Every string and list is within the parser's bounds; the brief is not.
    ``context`` refuses it itself, whether or not anyone ran ``check``."""
    root = _tree(tmp_path)
    long = [f"{n}".ljust(300, "x") for n in range(6)]
    big = FEATURE.replace("FM-A", "FM-BIG").replace('["a"]', str(long))
    big = big.replace('["docs/x.md#Title"]', str(long)).replace('["src/autoforge/x.py"]', str(long))
    _write_map(root, FEATURE + big)
    feature = fm.load(root).get("FM-BIG")
    assert feature is not None and len(fm.render(feature)) > fm.CONTEXT_LIMIT
    for ids in (["FM-BIG"], ["FM-A", "FM-BIG"]):
        assert fm.main(["context", *ids], root=root) == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert f"FM-BIG: its brief is {len(fm.render(feature))} characters, over 4000" in err
    assert fm.main(["context", "FM-A"], root=root) == 0


def test_context_prints_a_feature_named_twice_once(fmap):
    assert fm.context(fmap, ["FM-RESUME"] * 3) == fm.context(fmap, ["FM-RESUME"])


def _git(repo: Path, *args: str) -> None:
    isolated_git("-C", str(repo), *NO_AUTO_MAINTENANCE, *GIT_IDENT, *args)


def _tree(tmp_path: Path) -> Path:
    """A directory the map of :data:`FEATURE` resolves in, without the map."""
    root = tmp_path / "repo"
    for path, text in {
        "src/autoforge/__init__.py": "",
        "src/autoforge/x.py": "def f(): ...\n",
        "tests/__init__.py": "",
        "tests/test_x.py": "def test_a(): ...\n",
        "docs/x.md": "# Title\n",
    }.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root


def _clear_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ``GIT_*`` variable but the ones that keep the operator's configuration out."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name, value in ISOLATED_GIT_ENV.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def operator_repo(tmp_path, monkeypatch) -> Iterator[Path]:
    """A repository the inherited environment names in full; nothing may write to it.

    The stand-in for the shell the suite was started from. Every repository
    test here depends on it (through ``map_repo`` or ``operator_git``), so a
    git any of them runs with the inherited environment, in a fixture, a
    control or a test, lands here or fails, and the check after the test
    says so. The real shell's own ``GIT_*`` variables are gone before the
    first git runs.
    """
    _clear_git_env(monkeypatch)
    repo = tmp_path / "operator"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "the operator's")
    git_dir = repo / ".git"
    for name, value in {
        "GIT_DIR": git_dir,
        "GIT_WORK_TREE": repo,
        "GIT_INDEX_FILE": git_dir / "index",
        "GIT_COMMON_DIR": git_dir,
        "GIT_OBJECT_DIRECTORY": git_dir / "objects",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": git_dir / "objects",
    }.items():
        monkeypatch.setenv(name, str(value))
    before = state_tree(repo)
    yield repo
    assert state_tree(repo) == before, "a git of this test used the inherited environment"


@pytest.fixture
def map_repo(tmp_path, monkeypatch, operator_repo) -> Path:
    """:func:`_tree` committed on ``main``, for the commands that read git.

    Its writes are ``isolated_git``'s. The tool under test runs git with the
    environment it inherits, so for the test :func:`_clear_git_env` cleans that,
    after those writes: they are held to need no clean environment.
    """
    repo = _tree(tmp_path)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _clear_git_env(monkeypatch)
    return repo


def _write_map(repo: Path, text: str) -> None:
    (repo / fm.MAP_PATH).write_text(text, encoding="utf-8")


def _commit_map(repo: Path, text: str) -> None:
    """``text`` as ``main``'s map, with ``work`` checked out from there."""
    _write_map(repo, text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "map")
    _git(repo, "checkout", "-q", "-b", "work")


def test_check_against_a_base_refuses_a_dropped_or_renamed_id(map_repo, capsys):
    """What the suite's own check cannot see without a base: an ID renamed
    since the merge base. Moving the old ID to ``retired`` is the way out."""
    _commit_map(map_repo, FEATURE)
    _write_map(map_repo, FEATURE.replace("FM-A", "FM-B"))
    assert fm.main(["check"], root=map_repo) == 0
    capsys.readouterr()
    assert fm.main(["check", "--base", "main"], root=map_repo) == 1
    assert "FM-A: a feature there, now neither a feature nor retired" in capsys.readouterr().err
    _write_map(map_repo, 'retired = ["FM-A"]\n' + FEATURE.replace("FM-A", "FM-B"))
    assert fm.main(["check", "--base", "main"], root=map_repo) == 0


def test_check_against_a_base_refuses_a_retired_id_brought_back(map_repo, capsys):
    """A retired ID stays retired. Taken off the list it is refused, given to
    a feature again or not, though the first of the two leaves it known to
    the map and drift-free without a base."""
    _commit_map(map_repo, 'retired = ["FM-OLD"]\n' + FEATURE)
    assert fm.main(["check", "--base", "main"], root=map_repo) == 0
    _write_map(map_repo, FEATURE + FEATURE.replace("FM-A", "FM-OLD"))
    assert fm.main(["check"], root=map_repo) == 0
    capsys.readouterr()
    assert fm.main(["check", "--base", "main"], root=map_repo) == 1
    assert "FM-OLD: retired there, now a feature again" in capsys.readouterr().err
    _write_map(map_repo, FEATURE)
    assert fm.main(["check", "--base", "main"], root=map_repo) == 1
    assert "FM-OLD: retired there, now in neither list" in capsys.readouterr().err


def test_check_against_a_base_without_a_map_compares_nothing(map_repo, capsys):
    _git(map_repo, "checkout", "-q", "-b", "work")
    _write_map(map_repo, FEATURE)
    assert fm.main(["check", "--base", "main"], root=map_repo) == 0
    assert "1 feature(s), no drift" in capsys.readouterr().err


def test_a_malformed_map_fails_every_command(tmp_path, capsys):
    root = _tree(tmp_path)
    _write_map(root, "retired = []\n")
    for command in (["check"], ["list"], ["context", "FM-A"]):
        assert fm.main(command, root=root) == 1
        assert "holds no [[feature]]" in capsys.readouterr().err


def test_base_problems_keeps_features_and_retired_ids_apart():
    a, b = fm.parse(FEATURE + FEATURE.replace("FM-A", "FM-B")).features
    base = fm.FeatureMap((a,), ("FM-B",))
    assert fm.base_problems(base, base) == []
    assert fm.base_problems(base, fm.FeatureMap((), ("FM-A", "FM-B"))) == []
    assert [p.partition(":")[0] for p in fm.base_problems(base, fm.FeatureMap((), ()))] == [
        "FM-A",
        "FM-B",
    ]
    (back,) = fm.base_problems(base, fm.FeatureMap((a, b), ()))
    assert back.startswith("FM-B: retired there, now a feature again")


def _redirected_git(overrides: Mapping[str, str], *args: str) -> str:
    """A git redirected by ``overrides`` and by nothing it inherits; its stdout, stripped."""
    env = {**select_environment(ISOLATED_GIT_ENV_ALLOWLIST), **ISOLATED_GIT_ENV, **overrides}
    res = subprocess.run(["git", *args], env=env, capture_output=True, text=True)
    assert res.returncode == 0, f"git {' '.join(args)}: {res.stderr}"
    return res.stdout.strip()


@pytest.fixture
def operator_git(tmp_path, monkeypatch, operator_repo) -> tuple[Path, Path]:
    """A repository the environment redirects every git to, and the file its hooks write.

    The sentinel of an operator's shell: ``GIT_DIR``, ``GIT_WORK_TREE`` and
    ``GIT_INDEX_FILE`` of another checkout, and hooks from the global
    configuration and from ``GIT_CONFIG_*``. ``operator_repo``'s common and
    object directories stay in the environment beside them, so the control
    below, which commits, is given its variables and inherits none.
    """
    decoy, ran, hooks = tmp_path / "decoy", tmp_path / "hook-ran", tmp_path / "hooks"
    decoy.mkdir()
    _git(decoy, "init", "-q", "-b", "main")
    _git(decoy, "commit", "-q", "--allow-empty", "-m", "the operator's")
    hooks.mkdir()
    for name in ("pre-commit", "post-commit", "post-checkout", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\n: > '{ran}'\n", encoding="utf-8")
        (hooks / name).chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(f'[core]\n\thooksPath = "{hooks}"\n', encoding="utf-8")
    overrides = {
        "GIT_DIR": str(decoy / ".git"),
        "GIT_WORK_TREE": str(decoy),
        "GIT_INDEX_FILE": str(decoy / ".git" / "index"),
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(hooks),
    }
    # The sentinel works: a git these variables reach lands in the decoy, `-C`
    # or not, and runs the hooks.
    at = ("-C", str(tmp_path), *NO_AUTO_MAINTENANCE, *GIT_IDENT)
    _redirected_git(overrides, *at, "commit", "--allow-empty", "-mx")
    assert _redirected_git(overrides, *at, "rev-list", "--count", "HEAD") == "2"
    assert ran.exists()
    ran.unlink()
    for name, value in overrides.items():
        monkeypatch.setenv(name, value)
    return decoy, ran


@pytest.fixture
def decoy_before(operator_git) -> dict[str, tuple]:
    """The decoy as it was before ``map_repo`` ran any git."""
    return state_tree(operator_git[0])


def test_the_repository_tests_never_reach_the_operators_git(
    operator_git, decoy_before, map_repo, capsys
):
    """Requested in that order: the sentinel is in the environment while
    ``map_repo`` initializes, stages and commits. ``operator_repo`` holds the
    sentinel's own commit, and everything else here, to the same rule."""
    decoy, ran = operator_git
    _commit_map(map_repo, FEATURE)
    _write_map(map_repo, FEATURE.replace("FM-A", "FM-B"))
    assert fm.main(["check", "--base", "main"], root=map_repo) == 1
    merge_base = isolated_git("-C", str(map_repo), "rev-parse", "main").decode().strip()
    assert f"against the map at {merge_base[:12]}: FM-A: " in capsys.readouterr().err
    assert fm.main(["suggest", "--base", "main"], root=map_repo) == 0
    assert "1 path(s) changed since main" in capsys.readouterr().out
    assert state_tree(decoy) == decoy_before
    assert not ran.exists()


# -- never authority -----------------------------------------------------------------------


def test_nothing_the_controller_or_a_gate_runs_reads_the_map():
    """The map is guidance: no package file (the engine, a prompt template, a
    provider) names it, no CI workflow runs it, and no Makefile recipe does,
    so it can never decide a phase, a gate or a check. Its only effect on a
    gate is the drift test above, which can fail the suite and never pass
    or skip anything else."""
    needles = ("feature_map", "feature-map", "FM-RESUME")
    package = [
        p
        for p in (ROOT / "src" / "autoforge").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]
    workflows = list((ROOT / ".github" / "workflows").glob("*.y*ml"))
    for path in (*package, *workflows, ROOT / "Makefile"):
        text = path.read_text(encoding="utf-8", errors="replace")
        assert not [n for n in needles if n in text], path
    for rule in _make_rules().values():
        assert not any("feature_map" in line for line in rule.recipe)
