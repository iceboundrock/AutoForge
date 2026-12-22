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

import dataclasses
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests import fast_targets as ft
from tests import feature_map as fm

from .conftest import GIT_IDENT, NO_AUTO_MAINTENANCE, git_out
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
        ({"code": ("src/autoforge/nope.py",)}, "code 'src/autoforge/nope.py': does not exist"),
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


def _git(repo: Path, *args: str) -> str:
    return git_out("-C", str(repo), *NO_AUTO_MAINTENANCE, *GIT_IDENT, *args)


def _repo(tmp_path: Path) -> Path:
    """A repository the map of :data:`FEATURE` resolves in, without the map."""
    repo = tmp_path / "repo"
    for path, text in {
        "src/autoforge/__init__.py": "",
        "src/autoforge/x.py": "def f(): ...\n",
        "tests/__init__.py": "",
        "tests/test_x.py": "def test_a(): ...\n",
        "docs/x.md": "# Title\n",
    }.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _write_map(repo: Path, text: str) -> None:
    (repo / fm.MAP_PATH).write_text(text, encoding="utf-8")


def test_check_against_a_base_refuses_a_dropped_or_renamed_id(tmp_path, capsys):
    """What the suite's own check cannot see without a base: an ID renamed
    since the merge base. Moving the old ID to ``retired`` is the way out."""
    repo = _repo(tmp_path)
    _write_map(repo, FEATURE)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "map")
    _git(repo, "checkout", "-q", "-b", "work")
    _write_map(repo, FEATURE.replace("FM-A", "FM-B"))
    assert fm.main(["check"], root=repo) == 0
    capsys.readouterr()
    assert fm.main(["check", "--base", "main"], root=repo) == 1
    assert "FM-A: in the map at" in capsys.readouterr().err
    _write_map(repo, 'retired = ["FM-A"]\n' + FEATURE.replace("FM-A", "FM-B"))
    assert fm.main(["check", "--base", "main"], root=repo) == 0


def test_check_against_a_base_without_a_map_compares_nothing(tmp_path, capsys):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "work")
    _write_map(repo, FEATURE)
    assert fm.main(["check", "--base", "main"], root=repo) == 0
    assert "1 feature(s), no drift" in capsys.readouterr().err


def test_a_malformed_map_fails_every_command(tmp_path, capsys):
    repo = _repo(tmp_path)
    _write_map(repo, "retired = []\n")
    for command in (["check"], ["list"], ["context", "FM-A"]):
        assert fm.main(command, root=repo) == 1
        assert "holds no [[feature]]" in capsys.readouterr().err


def test_dropped_ids_counts_features_and_retired_ids_alike():
    base = fm.FeatureMap(fm.parse(FEATURE).features, ("FM-OLD",))
    assert fm.dropped_ids(base, fm.FeatureMap((), ("FM-A", "FM-OLD"))) == []
    assert fm.dropped_ids(base, fm.FeatureMap((), ())) == ["FM-A", "FM-OLD"]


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
