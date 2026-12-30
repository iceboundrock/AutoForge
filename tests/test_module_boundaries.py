"""Module boundaries and dependency directions of ``src/autoforge`` (#575).

Each rule of ``tests/module_boundaries.py`` is held twice: on the package as
it is, which must be clean, and on a small package planted under
``tmp_path``, where a prohibited edge must fail with a diagnostic that says
what to do and a permitted neighbour must pass. A planted tree is only ever
parsed, never imported or run. The guide's "What the tests hold"
(``docs/agent-guides/architecture.md``) is the prose of these rules and of
their limits; ``tests/test_offline_guards.py`` holds what the offline
guards do at run time.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import pytest

from autoforge.config import KNOWN_PROVIDERS
from tests import module_boundaries as mb

# ``ControllerEngine``'s size on main when #575 landed (audit F4, R3). New
# capabilities are modules the engine calls (ADR 0016 D3), so neither number
# may grow. One that shrinks is lowered here in the same change, so the room
# is not spent again. #643 lowered both: K12's plan, receipt, outcome and
# operator text moved to ``pr_description``. #624 lowered both: K2's body and
# closing block are composed in ``effects`` and ``change_brief``, and the
# replan's claim check, a pure function, left the class. #576 lowered the
# methods: the lifecycle journal is a constructor argument. #682 lowered both:
# no pin can be weaker than the configuration, so its refusal left the class.
ENGINE_CLASS_LINES = 20355
ENGINE_METHODS = 472
# How far the class may shrink before the pin must follow it.
ENGINE_LINES_SLACK = 100


@pytest.fixture(scope="module")
def package() -> mb.Package:
    return mb.Package()


def plant(tmp_path: Path, sources: dict[str, str]) -> mb.Package:
    """A package under ``tmp_path`` holding ``sources``, by file path below its root."""
    root = tmp_path / mb.PACKAGE
    for name, text in sources.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return mb.Package(root)


def one(violations: list[str]) -> str:
    assert len(violations) == 1, violations
    return violations[0]


# -- the tables name what exists -----------------------------------------------------


def test_every_module_a_table_names_exists(package):
    """A rule about a module that was renamed or removed would hold nothing."""
    named: set[str] = set(mb.EXECUTOR_MODULES | mb.SDK_HELPERS | mb.PROVIDER_LAYER)
    named |= {mb.FLAG_OWNER, "engine", "cli"}
    for boundary in mb.BOUNDARIES:
        named |= boundary.modules | (boundary.may_import or set()) | boundary.may_not_import
    for target, (importers, _why) in mb.IMPORTERS.items():
        named |= {target, *importers}
    for importer, target in mb.DEFERRED_IMPORTS:
        named |= {importer, target}
    for entry in mb.REVIEWED_IMPORTS.values():
        named |= entry.only or set()
    named |= set(mb.PERMITTED_BINDINGS)
    for guard in mb.GUARDS:
        named |= {guard.owner, guard.patched}
    assert named <= set(package.modules), sorted(named - set(package.modules))


def test_every_rule_says_where_it_is_written():
    for boundary in mb.BOUNDARIES:
        assert boundary.evidence and boundary.instead, boundary.name
        assert (boundary.may_import is None) != (not boundary.may_not_import), boundary.name
    assert all(why for _importers, why in mb.IMPORTERS.values())
    assert all(mb.DEFERRED_IMPORTS.values())
    assert all(entry.note for entry in mb.REVIEWED_IMPORTS.values() if entry.only is not None)


# -- one import binding per name -----------------------------------------------------


def test_the_package_binds_each_imported_name_once(package):
    assert mb.repeated_binding_violations(package) == []


def test_a_name_imported_twice_fails_even_when_both_imports_are_the_same(tmp_path):
    """#575: a name bound by more than one import is refused whatever scope each
    binding is in, an identical import in a function included (PR #647 R4-F2)."""
    planted = plant(
        tmp_path,
        {
            "state.py": """
            import os


            def read():
                import os

                return os.getcwd()
            """
        },
    )
    problem = one(mb.repeated_binding_violations(planted))
    assert problem.startswith("state.py:2: 'os' is bound by more than one import")
    assert "again at line 6" in problem and "import it once" in problem


@pytest.mark.parametrize("first", ["os", "pathlib"])
def test_a_name_two_functions_import_differently_fails_in_either_order(tmp_path, first):
    """Two scopes, two targets, one name (PR #647 R2-F1, R3-F1)."""
    imports = {"os": "import os as runner", "pathlib": "from pathlib import Path as runner"}
    second = "pathlib" if first == "os" else "os"
    planted = plant(
        tmp_path,
        {
            "state.py": f"""
            def one():
                {imports[first]}

                return runner


            def two():
                {imports[second]}

                return runner
            """
        },
    )
    assert "'runner' is bound by more than one import" in one(
        mb.repeated_binding_violations(planted)
    )


def test_two_submodule_imports_bind_their_package_twice_and_a_star_import_binds_unknowns(
    tmp_path,
):
    planted = plant(
        tmp_path,
        {
            "github.py": "import urllib.error\nimport urllib.request\n",
            "state.py": "from os.path import *\n",
        },
    )
    first, second = mb.repeated_binding_violations(planted)
    assert first.startswith("github.py:1: 'urllib' is bound by more than one import")
    assert second.startswith("state.py:1: 'from os.path import *' binds names no check can list")


def test_names_imported_once_each_pass_wherever_the_import_stands(tmp_path):
    planted = plant(
        tmp_path,
        {
            "state.py": """
            import os
            import urllib.request
            from typing import TYPE_CHECKING
            from urllib.error import URLError

            if TYPE_CHECKING:
                from .config import Config


            def read():
                import json

                return json, os, urllib, URLError
            """
        },
    )
    assert mb.repeated_binding_violations(planted) == []


# -- processes start in the executor -------------------------------------------------


def test_no_process_starts_outside_the_executor(package):
    assert mb.process_launch_violations(package) == []


def test_the_os_launch_list_covers_this_interpreters_os():
    """A Python that grows a process function fails here until it is listed."""
    launchers = {name for name in dir(os) if mb.OS_LAUNCH_PATTERN.match(name)}
    assert launchers <= mb.OS_LAUNCH, sorted(launchers - mb.OS_LAUNCH)
    assert {"system", "fork", "execv", "posix_spawn"} <= launchers


def test_subprocess_is_the_executor_modules_alone(tmp_path):
    planted = plant(
        tmp_path,
        {
            "executor.py": "import subprocess\n\nsubprocess.Popen(['true'])\n",
            "executor_duplex.py": "import subprocess as sp\n",
            "engine.py": "import subprocess\n",
        },
    )
    problem = one(mb.process_launch_violations(planted))
    assert problem.startswith("engine.py:1: 'subprocess' is not for this module")
    assert "executor.py, executor_duplex.py, executor_supervised.py" in problem
    assert "build an ExecutionRequest and call executor.execute" in problem


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess as sp\n\nsp.run(['x'])\n",
        "from subprocess import Popen\n",
        "from subprocess import run as go\n\n\ndef f(x: go(['x'])): ...\n",
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import subprocess\n",
        "def f():\n    import subprocess\n\n    return subprocess.run(['x'])\n",
    ],
)
def test_the_scheduler_may_bind_nothing_of_subprocess_but_its_exception(tmp_path, source):
    """The exception is one binding, not the module: an alias of the module, another
    member, a typing-only or a function-local import all fail (PR #647 R1-F2)."""
    planted = plant(tmp_path, {"scheduler.py": source})
    problems = mb.process_launch_violations(planted)
    assert problems and all("is not for this module" in problem for problem in problems)


@pytest.mark.parametrize("alias", ["SubprocessError", "SubprocessError as SpawnError"])
def test_the_schedulers_exception_binding_passes_under_any_name_and_only_there(tmp_path, alias):
    source = f"from subprocess import {alias}\n"
    assert mb.process_launch_violations(plant(tmp_path / "a", {"scheduler.py": source})) == []
    elsewhere = plant(tmp_path / "b", {"worker.py": source})
    assert "'subprocess.SubprocessError' is not for this module" in "\n".join(
        mb.process_launch_violations(elsewhere)
    )


@pytest.mark.parametrize(
    "source",
    [
        "import os\n\nos.system('true')\n",
        "import os as runner\n\n\ndef f():\n    return runner.system\n",
        "from os import system\n",
        "from os import execv as go\n",
        "import os\n\n\ndef f(x: os.fork()): ...\n",
        "import os\n\nstart = os.posix_spawn\n",
    ],
)
def test_an_os_process_function_fails_under_any_alias_called_or_not(tmp_path, source):
    planted = plant(tmp_path, {"state.py": source, "executor.py": source})
    problems = mb.process_launch_violations(planted)
    assert {problem.split(":")[0] for problem in problems} == {"state.py", "executor.py"}
    assert all("starts a process" in problem for problem in problems)


@pytest.mark.parametrize("first", ["os", "pathlib"])
def test_an_unrelated_import_of_the_same_name_hides_no_process_call(tmp_path, first):
    """PR #647 R3-F1: with two bindings of ``runner`` the check takes both, in
    either order, and the repeated binding fails on its own."""
    imports = {"os": "import os as runner", "pathlib": "from pathlib import Path as runner"}
    second = "pathlib" if first == "os" else "os"
    planted = plant(
        tmp_path,
        {
            "state.py": f"""
            {imports[first]}


            def launch():
                return runner.system("true")


            def other():
                {imports[second]}

                return runner
            """
        },
    )
    assert "'os.system' starts a process" in one(mb.process_launch_violations(planted))
    assert mb.repeated_binding_violations(planted)


@pytest.mark.parametrize(
    ("source", "reached"),
    [
        ("import shutil\n\nshutil.os.system('true')\n", "os"),
        ("import tempfile\n\nstart = tempfile._os.fork\n", "os"),
        ("from shutil import os as o\n", "os"),
        ("import os.path as paths\n\npaths.os.getcwd()\n", "os"),
        ("import threading\n\nthreading.subprocess.run(['x'])\n", "subprocess"),
    ],
)
def test_a_restricted_module_reached_through_another_modules_namespace_fails(
    tmp_path, source, reached
):
    """``shutil.os`` is ``os``, but no import statement says so: the checks could
    not follow what is taken from it, so the path itself is refused."""
    problem = one(mb.process_launch_violations(plant(tmp_path, {"state.py": source})))
    assert f"reaches the module {reached!r} through" in problem
    assert f"Import {reached!r} itself" in problem


def test_ordinary_os_use_passes(tmp_path):
    planted = plant(
        tmp_path,
        {
            "state.py": """
            import os
            import os.path as paths
            import platform
            from os import environ, fsync


            def where():
                return os.path.join(os.getcwd(), paths.sep), environ, fsync, platform.system()
            """
        },
    )
    assert mb.process_launch_violations(planted) == []
    assert mb.repeated_binding_violations(planted) == []


@pytest.mark.parametrize(
    ("source", "named"),
    [
        (
            "from concurrent.futures import ProcessPoolExecutor\n\n"
            "ProcessPoolExecutor().submit(print, 1)\n",
            "concurrent.futures.ProcessPoolExecutor",
        ),
        ("import concurrent.futures as cf\n\ncf.ProcessPoolExecutor()\n", "concurrent.futures"),
        ("from concurrent.futures import ThreadPoolExecutor\n", "concurrent.futures"),
        ("import multiprocessing\n\nmultiprocessing.Process(target=print).start()\n", "multiproc"),
        ("from multiprocessing.pool import Pool as P\n", "multiprocessing.pool"),
        ("import pty\n", "pty"),
    ],
)
def test_a_standard_library_module_that_starts_workers_is_nobodys_to_import(
    tmp_path, source, named
):
    """PR #647 R5-F1: a process pool starts worker processes on ``submit``. The
    import is the violation, in the executor too, so no call shape matters."""
    planted = plant(tmp_path, {"state.py": source, "executor.py": source})
    problems = mb.process_launch_violations(planted)
    assert {problem.split(":")[0] for problem in problems} == {"state.py", "executor.py"}
    assert all("may import it: no module" in problem for problem in problems)
    assert any(named in problem for problem in problems)


def test_the_cgi_server_fails_where_the_http_client_passes(tmp_path):
    planted = plant(
        tmp_path,
        {
            "github.py": "import http.client\n\nhttp.client.HTTPSConnection('example.invalid')\n",
            "state.py": "from http.server import CGIHTTPRequestHandler\n",
        },
    )
    problems = mb.process_launch_violations(planted)
    assert problems and all(
        problem.startswith("state.py:1: 'http.server' starts a process") for problem in problems
    )


def test_threads_pass_where_a_process_pool_fails(tmp_path):
    source = "import threading\n\nthreading.Thread(target=print).start()\n"
    assert mb.process_launch_violations(plant(tmp_path, {"state.py": source})) == []


def test_a_module_nobody_reviewed_is_refused_until_it_is_listed(tmp_path):
    """The list of imports is closed, so a launch interface nobody thought of
    (here ``webbrowser``, which starts a browser) needs no rule of its own."""
    planted = plant(tmp_path, {"state.py": "import webbrowser\n\nwebbrowser.open('x')\n"})
    problems = mb.process_launch_violations(planted)
    assert problems[0].startswith("state.py:1: 'webbrowser' is not a reviewed import")
    assert "REVIEWED_IMPORTS (tests/module_boundaries.py)" in problems[0]
    reviewed = {**mb.REVIEWED_IMPORTS, "webbrowser": mb.Reviewed(launch=frozenset({"open"}))}
    assert "'webbrowser.open' starts a process" in one(
        mb.process_launch_violations(planted, reviewed=reviewed)
    )


@pytest.mark.parametrize(
    "source",
    [
        "from .executor import subprocess as sp\n\nsp.run(['x'])\n",
        "from . import executor\n\nexecutor.subprocess.Popen(['x'])\n",
        "from .executor import launcher\n",
        "from .scheduler import SubprocessError\n",
    ],
)
def test_a_process_module_re_exported_by_another_module_is_followed(tmp_path, source):
    planted = plant(
        tmp_path,
        {
            "executor.py": "import subprocess\nfrom subprocess import Popen as launcher\n",
            "scheduler.py": "from subprocess import SubprocessError\n",
            "engine.py": source,
        },
    )
    problems = mb.process_launch_violations(planted)
    assert problems and all(
        problem.startswith("engine.py:") and "is not for this module" in problem
        for problem in problems
    )


def test_the_executors_own_interface_passes(tmp_path):
    planted = plant(
        tmp_path,
        {
            "executor.py": "import subprocess\n\n\ndef execute(request): ...\n",
            "engine.py": "from . import executor\nfrom .executor import execute\n\n"
            "executor.execute(1)\n",
        },
    )
    assert mb.process_launch_violations(planted) == []


def test_asyncio_ctypes_and_the_sdk_are_pinned_to_their_users(tmp_path):
    planted = plant(
        tmp_path,
        {
            "sdk_helpers/claude_helper.py": """
            import asyncio

            import claude_agent_sdk


            async def main(loop):
                await asyncio.sleep(0)
                await asyncio.create_subprocess_exec("true")
                await loop.subprocess_exec(None, "true")
                return claude_agent_sdk
            """,
            "engine.py": "import asyncio\nimport ctypes\nimport claude_agent_sdk\n",
            "locking.py": "import ctypes\nimport ctypes.util as finder\n",
        },
    )
    problems = mb.process_launch_violations(planted)
    assert [problem.split(": ")[1].split(" ")[0] for problem in problems] == [
        "'asyncio'",
        "'ctypes'",
        "'claude_agent_sdk'",
        "'ctypes.util'",
        "'.subprocess_exec'",
        "'asyncio.create_subprocess_exec'",
    ]


@pytest.mark.parametrize(
    ("call", "refused"),
    [("run(argv, shell=True)", True), ("run(argv, shell=flag)", True), ("run(argv)", False)]
    + [("run(argv, shell=False)", False)],
)
def test_shell_true_fails_everywhere_the_executor_included(tmp_path, call, refused):
    planted = plant(tmp_path, {"executor.py": f"def run(argv, **kw): ...\n\n\n{call}\n"})
    problems = mb.process_launch_violations(planted)
    assert bool(problems) is refused
    if refused:
        assert "AGENTS.md: no shell=True" in one(problems)


# -- dependency directions -----------------------------------------------------------


def test_imports_follow_the_dependency_directions(package):
    assert mb.dependency_violations(package) == []


def test_the_module_level_import_graph_has_no_cycle(package):
    """Audit §2.2: importing the package runs no import cycle."""
    assert mb.import_cycles(package) == []


def test_every_function_local_package_import_is_listed_with_its_reason(package):
    """Audit F8: the edges the module-level graph does not show are exactly these."""
    assert mb.deferred_import_violations(package) == []


def test_the_engines_importers_are_the_six_commands(package):
    importers = {
        module.name
        for module in package
        for target, _ in package.edges(module)
        if target == "engine"
    }
    assert importers == mb.IMPORTERS["engine"][0]


def test_a_new_importer_of_the_engine_or_the_cli_fails(tmp_path):
    planted = plant(
        tmp_path,
        {
            "engine.py": "",
            "cli.py": "from .engine import ControllerEngine\n",
            "worker.py": "def run():\n    from .cli import print_step_outcome\n",
            "premerge.py": "from .engine import ControllerEngine\n",
            "doctor.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
            "    from . import cli\n",
        },
    )
    first, second = mb.dependency_violations(planted)
    assert first.startswith("doctor.py:4: imports autoforge.cli, which only worker may import")
    assert second.startswith(
        "premerge.py:1: imports autoforge.engine, which only cli, doctor_sandbox, "
        "epic_commands, scheduler, worker may import (docs/architecture-audit.md §2.2 and R3"
    )
    assert "Take what you need as an argument" in second


@pytest.mark.parametrize(
    ("module", "imported", "rule", "permitted"),
    [
        ("executor", "state", "the executor knows no workflow", "sandbox"),
        ("executor_duplex", "transitions", "the executor knows no workflow", "executor"),
        ("providers", "github", "the provider layer knows no workflow state", "config"),
        ("pi_rpc", "state", "the provider layer knows no workflow state", "redaction"),
        ("github", "effects", "the GitHub client sits below the effect layer", "locking"),
        ("effects", "git_transport", "effect records and decisions do no I/O", "claims"),
        ("effect_ops", "executor", "an effect operation uses the client", "github"),
        ("git_transport", "state", "the git transport has no workflow semantics", "executor"),
        ("redaction", "config", "the foundation imports nothing above it", "errors"),
    ],
)
def test_an_import_against_a_boundary_fails_and_its_neighbour_passes(
    tmp_path, module, imported, rule, permitted
):
    """Each direction, with the evidence it rests on in the diagnostic. The
    prohibited import fails at module level, in a function and typing-only."""
    boundary = next(b for b in mb.BOUNDARIES if b.name.startswith(rule))
    for index, source in enumerate(
        [
            f"from .{imported} import thing\n",
            f"def f():\n    from . import {imported}\n",
            "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
            f"    import autoforge.{imported}\n",
        ]
    ):
        planted = plant(tmp_path / str(index), {f"{module}.py": source, f"{imported}.py": ""})
        problem = one(mb.dependency_violations(planted))
        assert f"imports autoforge.{imported}, against the rule that {boundary.name}" in problem
        assert boundary.evidence in problem and problem.endswith(boundary.instead)
    passing = plant(
        tmp_path / "ok",
        {f"{module}.py": f"from .{permitted} import thing\n", f"{permitted}.py": ""},
    )
    assert mb.dependency_violations(passing) == []


@pytest.mark.parametrize(
    "place",
    [
        "{stmt}\n",
        "def f():\n    {stmt}\n",
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    {stmt}\n",
    ],
)
def test_an_unaliased_dotted_import_is_an_edge_to_the_module_it_loads(tmp_path, place):
    """R3-F1: ``import autoforge.engine`` binds ``autoforge`` but runs the
    engine, so it is an edge to the engine, not to the package root (which
    the planted ``__init__.py`` makes a module of its own, as it is in src)."""
    planted = plant(
        tmp_path,
        {
            "__init__.py": "",
            "state.py": place.format(stmt="import autoforge.engine"),
            "effects.py": place.format(stmt="import autoforge.sdk_helpers.claude_helper"),
            "cli.py": place.format(stmt="import autoforge.engine"),
            "engine.py": "",
            "sdk_helpers/__init__.py": "",
            "sdk_helpers/claude_helper.py": "",
        },
    )
    edges = {module.name: [t for t, _ in planted.edges(module)] for module in planted}
    assert edges["state"] == edges["cli"] == ["engine"]
    assert edges["effects"] == ["sdk_helpers.claude_helper"]
    problems = mb.dependency_violations(planted)
    assert len(problems) == 1, problems
    assert problems[0].startswith("state.py:")
    assert "imports autoforge.engine, which only cli, doctor" in problems[0]


def test_an_unaliased_dotted_import_across_a_boundary_fails_and_a_permitted_one_passes(tmp_path):
    boundary = next(b for b in mb.BOUNDARIES if "effects" in b.modules)
    planted = plant(
        tmp_path,
        {
            "__init__.py": "",
            "effects.py": "import autoforge.effect_ops\n",
            "effect_ops.py": "",
            "claims.py": "",
        },
    )
    problem = one(mb.dependency_violations(planted))
    assert f"imports autoforge.effect_ops, against the rule that {boundary.name}" in problem
    passing = plant(
        tmp_path / "ok",
        {"__init__.py": "", "effects.py": "import autoforge.claims\n", "claims.py": ""},
    )
    assert mb.dependency_violations(passing) == []


def test_an_unaliased_dotted_import_closes_a_cycle_and_is_a_deferred_edge(tmp_path):
    planted = plant(
        tmp_path,
        {
            "__init__.py": "",
            "a.py": "import autoforge.b\n",
            "b.py": "import autoforge.a\n",
            "c.py": "import autoforge.a\n",
            "premerge.py": "def export():\n    import autoforge.materialize\n",
            "materialize.py": "",
        },
    )
    assert mb.import_cycles(planted) == [["a", "b"]]
    problem = one(mb.deferred_import_violations(planted, {}))
    assert problem.startswith("premerge.py:2: imports autoforge.materialize inside a function")
    listed = {("premerge", "materialize"): "export is materialize's"}
    assert mb.deferred_import_violations(planted, listed) == []


def test_the_parent_package_a_from_import_loads_is_no_edge_of_its_own(tmp_path):
    """``from . import executor`` runs the package's ``__init__`` as every
    import of a module of it does; the edge is the executor's. A name the
    package itself defines is an edge to the package."""
    planted = plant(
        tmp_path,
        {
            "__init__.py": "__version__ = '0'\n",
            "a.py": "from . import executor\n",
            "b.py": "from . import __version__\n",
            "c.py": "from .sdk_helpers import claude_helper\n",
            "executor.py": "",
            "sdk_helpers/__init__.py": "",
            "sdk_helpers/claude_helper.py": "",
        },
    )
    edges = {module.name: [t for t, _ in planted.edges(module)] for module in planted}
    assert edges["a"] == ["executor"]
    assert edges["b"] == [""]
    assert edges["c"] == ["sdk_helpers.claude_helper"]


def test_a_function_local_import_is_listed_or_fails_and_a_stale_entry_fails_too(tmp_path):
    planted = plant(
        tmp_path,
        {
            "config.py": "def check():\n    from .providers import provider_for\n",
            "providers.py": "from .config import Config\n",
            "premerge.py": "def export():\n    from .materialize import export\n",
            "materialize.py": "",
            # No hidden edge: the module imports ``claims`` at module level too.
            "effects.py": "from .claims import scan\n\n\ndef plan():\n"
            "    from .claims import render\n",
            "claims.py": "",
        },
    )
    listed = {("config", "providers"): "providers imports config", ("doctor", "engine"): "gone"}
    stale, unlisted = mb.deferred_import_violations(planted, listed)
    assert unlisted.startswith("premerge.py:2: imports autoforge.materialize inside a function")
    assert "list it in DEFERRED_IMPORTS (tests/module_boundaries.py) with the reason" in unlisted
    assert stale.startswith("DEFERRED_IMPORTS lists doctor -> engine, which no function-local")
    assert mb.import_cycles(planted) == []


def test_a_module_level_cycle_is_found_and_a_typing_only_one_is_not(tmp_path):
    planted = plant(
        tmp_path,
        {
            "a.py": "from .b import x\n",
            "b.py": "from . import c\n",
            "c.py": "import autoforge.a\n",
            "d.py": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from .e import E\n",
            "e.py": "from .d import D\n",
        },
    )
    assert mb.import_cycles(planted) == [["a", "b", "c"]]


def test_only_typing_type_checking_makes_a_branch_typing_only(tmp_path):
    """A test named ``TYPE_CHECKING`` that is not ``typing.TYPE_CHECKING`` may
    run, so the imports under it stay in the cycle graph (PR #648 R4-F1)."""
    runtime = {
        # An attribute of a class the module defines.
        "flags": "class Flags:\n    TYPE_CHECKING = True\n\n\nif Flags.TYPE_CHECKING:\n"
        "    from .flags_peer import x\n",
        # A name the module assigns, and one imported from typing and then reassigned.
        "assigned": "TYPE_CHECKING = True\n\nif TYPE_CHECKING:\n    from .assigned_peer import x\n",
        "reassigned": "from typing import TYPE_CHECKING\n\nTYPE_CHECKING = True\n\n"
        "if TYPE_CHECKING:\n    from .reassigned_peer import x\n",
        # A name bound to something else of typing, and an attribute of another module.
        "other": "from typing import Any as TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
        "    from .other_peer import x\n",
        "elsewhere": "import os\n\nif os.TYPE_CHECKING:\n    from .elsewhere_peer import x\n",
        # The else branch of a genuine one runs.
        "orelse": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    pass\nelse:\n"
        "    from .orelse_peer import x\n",
    }
    typing_only = {
        "plain": "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n"
        "    from .plain_peer import x\n",
        "aliased": "from typing import TYPE_CHECKING as CHECKING\n\nif CHECKING:\n"
        "    from .aliased_peer import x\n",
        "module": "import typing\n\nif typing.TYPE_CHECKING:\n    from .module_peer import x\n",
        "module_alias": "import typing as t\n\nif t.TYPE_CHECKING:\n"
        "    from .module_alias_peer import x\n",
    }
    files = {"__init__.py": ""}
    for name, text in {**runtime, **typing_only}.items():
        files[f"{name}.py"] = text
        files[f"{name}_peer.py"] = f"from .{name} import y\n"
    planted = plant(tmp_path, files)
    assert mb.import_cycles(planted) == sorted([name, f"{name}_peer"] for name in runtime)
    for name in typing_only:
        (binding,) = [b for b in planted.modules[name].bindings if b.loaded.endswith("_peer")]
        assert binding.typing_only, name


# -- provider vocabulary -------------------------------------------------------------


def test_provider_flags_and_names_stay_out_of_the_engine_and_the_other_modules(package):
    assert mb.provider_vocabulary_violations(package) == []


def test_every_registered_provider_is_a_word_the_check_knows():
    for name in KNOWN_PROVIDERS:
        if name != "scripted":  # the tests' stand-in, which names no CLI
            assert mb.provider_named(name) is not None, name
    for text in ("api_url", "pipeline", "PIPE", "spin", "copilot", "happily"):
        assert mb.provider_named(text) is None, text
    for text in ("pi", "pi_turn", "PiProvider", "ClaudeCodeProvider", "the OpenCode CLI", "Pi's"):
        assert mb.provider_named(text) is not None, text


_PROVIDERS = """
def argv():
    return ["claude", "--permission-mode", "plan", "--version", "--json"]
"""


def test_a_provider_flag_outside_the_adapters_fails_and_a_shared_one_passes(tmp_path):
    planted = plant(
        tmp_path,
        {
            "providers.py": _PROVIDERS,
            "claude_stream.py": 'FLAG = "--permission-mode"\n',
            "doctor.py": 'ARGV = ["--version", "--json"]\n',
            "worker.py": 'ARGV = ["x", "--permission-mode"]\n',
            "premerge.py": '"""Mentions --permission-mode in a docstring."""\n'
            'TEXT = "pass --permission-mode plan"\n',
        },
    )
    problem = one(mb.provider_vocabulary_violations(planted))
    assert problem.startswith(
        "worker.py:1: '--permission-mode' is a provider CLI flag (providers.py:3 spells it)"
    )
    assert "ask the adapter instead of spelling its flag" in problem


def test_the_engine_spells_only_autoforges_own_flags_and_its_pinned_git_options(tmp_path):
    planted = plant(
        tmp_path,
        {
            "providers.py": _PROVIDERS,
            "cli.py": 'parser.add_argument("--reason")\n',
            "engine.py": """
            HINT = ["autoforge", "unblock", "--reason"]
            GIT = ["git", "rev-parse", "--show-toplevel"]
            FIRST = ["--permission-mode"]
            SECOND = ["--dangerously-skip-permissions"]
            """,
        },
    )
    first, second = mb.provider_vocabulary_violations(planted)
    assert first.startswith("engine.py:4: '--permission-mode' is a provider CLI flag")
    assert second.startswith(
        "engine.py:5: '--dangerously-skip-permissions' is no flag of AutoForge's own CLI and "
        "no pinned git option"
    )
    assert "must not contain Claude Code or OpenCode CLI-specific flag logic" in second


def test_the_engine_names_no_provider_outside_a_docstring(tmp_path):
    planted = plant(
        tmp_path,
        {
            "engine.py": '''
            """The engine routes to Claude Code, OpenCode or Pi through an adapter."""


            def launch(profile, api_url, pipeline):
                """Nothing here is claude's."""
                if profile.provider == "claude":
                    return pi_turn(profile)
                return OpenCodeProvider
            ''',
        },
    )
    problems = mb.provider_vocabulary_violations(planted)
    assert [problem.split(": ")[0] for problem in problems] == [
        "engine.py:7",
        "engine.py:8",
        "engine.py:9",
    ]
    assert "names the provider 'claude'" in problems[0] and "'pi'" in problems[1]
    assert "route through the profile's adapter" in problems[2]


# -- the engine's size ---------------------------------------------------------------


def test_the_engine_class_does_not_grow(package):
    """Audit F4 and R3, ADR 0016 D3: a ratchet on ``ControllerEngine``."""
    lines, methods = mb.engine_size(package)
    grew = (
        "ControllerEngine grew. New capabilities are modules with explicit interfaces that the "
        "engine calls (ADR 0016 D3, AGENTS.md): move the addition into one instead of raising "
        "the pin in tests/test_module_boundaries.py."
    )
    shrank = (
        "ControllerEngine shrank: lower the pin in tests/test_module_boundaries.py to the new "
        "value in this change, so the room is not spent again."
    )
    assert methods <= ENGINE_METHODS, f"{methods} methods, pinned at {ENGINE_METHODS}. {grew}"
    assert lines <= ENGINE_CLASS_LINES, f"{lines} lines, pinned at {ENGINE_CLASS_LINES}. {grew}"
    assert methods == ENGINE_METHODS, f"{methods} methods, pinned at {ENGINE_METHODS}. {shrank}"
    assert lines > ENGINE_CLASS_LINES - ENGINE_LINES_SLACK, (
        f"{lines} lines, pinned at {ENGINE_CLASS_LINES}. {shrank}"
    )


def test_the_engines_size_is_its_class_lines_and_its_own_methods(tmp_path):
    planted = plant(
        tmp_path,
        {
            "engine.py": """
            def helper(): ...


            class ControllerEngine:
                limit = 3

                def step(self):
                    def inner(): ...

                    return inner

                async def run(self): ...
            """,
        },
    )
    assert mb.engine_size(planted) == (9, 2)


# -- the offline guards: where a guarded name may be read ----------------------------


def test_guarded_transports_are_read_only_where_the_fixtures_patch_them(package):
    """The bounded complement of tests/test_offline_guards.py (#575)."""
    assert mb.offline_guard_violations(package) == []


def test_the_guards_are_the_names_the_autouse_fixtures_replace():
    """The table's fixtures exist in conftest; what they do is test_offline_guards.py's."""
    from tests import conftest

    for guard in mb.GUARDS:
        assert callable(getattr(conftest, guard.fixture)), guard


_GIT_TRANSPORT = """
from __future__ import annotations


class GitRemote:
    @classmethod
    def https(cls, repository: str) -> GitRemote:
        return cls()


class GitTransport:
    def __init__(self, remote: GitRemote) -> None:
        self._remote = remote

    @property
    def remote(self) -> GitRemote:
        return self._remote

    def with_remote(self, remote: GitRemote) -> GitTransport:
        return type(self)(remote)
"""

_ENGINE = """
from __future__ import annotations

from .git_transport import GitRemote, GitTransport


class ControllerEngine:
    def __init__(self):
        self.git_remote: GitRemote | None = None

    def _git_transport(self) -> GitTransport:
        remote = self.git_remote or GitRemote.https("owner/repo")
        return GitTransport(remote=remote, check=lambda: isinstance(remote, GitRemote))
"""

_GITHUB = """
from __future__ import annotations


def https_get(request): ...


class GitHubClient:
    def __init__(self, https=None):
        self._https = https or https_get


__all__ = ["GitHubClient", "https_get"]
"""

_PREMERGE = """
from __future__ import annotations

from .git_transport import GitTransport


def fetch_pr_head(transport: GitTransport, pr_number: int) -> None:
    transport.fetch([f"refs/pull/{pr_number}/head"])
"""


def guarded(tmp_path: Path, **changed: str) -> mb.Package:
    """The shape of the real package's guarded lookups, with some files replaced or added."""
    sources = {
        "git_transport.py": _GIT_TRANSPORT,
        "engine.py": _ENGINE,
        "github.py": _GITHUB,
        "premerge.py": _PREMERGE,
    }
    sources.update({f"{name}.py": text for name, text in changed.items()})
    return plant(tmp_path, sources)


def test_the_real_shape_of_the_guarded_lookups_passes(tmp_path):
    """A pinned lookup, annotations in modules that postpone them (the owner's
    included), the owner's classes building through ``cls`` and ``type(self)``,
    a lambda inside the pinned body."""
    assert mb.offline_guard_violations(guarded(tmp_path)) == []


@pytest.mark.parametrize(
    ("addition", "name", "line"),
    [
        (
            "\n\ndef unguarded(remote, **kw):\n    return GitTransport(remote=remote, **kw)\n",
            "GitTransport",
            24,
        ),
        ("\n\nDEFAULT = GitRemote.https\n", "GitRemote", 23),
        ("\n\nclass Fresh(GitTransport): ...\n", "GitTransport", 23),
    ],
)
def test_a_read_in_the_defining_module_fails_too(tmp_path, addition, name, line):
    """PR #648 R1-F1: the fixture replaces ``engine.GitTransport``, not the
    global of ``git_transport``. A function there that builds the class by
    name hands a caller the real transport in a test, and so does a method
    that names its own class where ``type(self)`` would keep the stand-in."""
    planted = guarded(tmp_path, git_transport=_GIT_TRANSPORT + addition)
    problem = one(mb.offline_guard_violations(planted))
    assert problem.startswith(
        f"git_transport.py:{line}: reads {name} (as {name!r}) outside engine.py's "
        "ControllerEngine._git_transport"
    )
    assert "build through cls or type(self)" in problem


def test_a_method_naming_its_own_class_fails_where_type_self_passes(tmp_path):
    owner = _GIT_TRANSPORT.replace("return type(self)(remote)", "return GitTransport(remote)")
    assert owner != _GIT_TRANSPORT
    problem = one(mb.offline_guard_violations(guarded(tmp_path, git_transport=owner)))
    assert problem.startswith("git_transport.py:20: reads GitTransport (as 'GitTransport')")


def test_the_defining_modules_annotations_are_reads_unless_postponed(tmp_path):
    owner = _GIT_TRANSPORT.replace("from __future__ import annotations\n", "")
    problems = mb.offline_guard_violations(guarded(tmp_path, git_transport=owner))
    assert [problem.split(" outside")[0] for problem in problems] == [
        "git_transport.py:11: reads GitRemote (as 'GitRemote')",
        "git_transport.py:15: reads GitRemote (as 'GitRemote')",
        "git_transport.py:18: reads GitRemote (as 'GitRemote')",
        "git_transport.py:18: reads GitTransport (as 'GitTransport')",
        "git_transport.py:6: reads GitRemote (as 'GitRemote')",
    ]


def test_a_transport_built_under_an_alias_in_another_module_fails(tmp_path):
    """PR #647 R1-F1: the engine's patch cannot reach ``premerge``'s own binding."""
    planted = guarded(
        tmp_path,
        premerge="from .git_transport import GitTransport as Transport\n\n\n"
        "def fetch():\n    return Transport()\n",
    )
    problem = one(mb.offline_guard_violations(planted))
    assert problem.startswith(
        "premerge.py:5: reads GitTransport (as 'Transport') outside engine.py's "
        "ControllerEngine._git_transport"
    )
    assert "conftest's _no_network_git_remote replaces autoforge.engine.GitTransport" in problem
    assert "would reach the network from a test" in problem
    assert "Take the transport as an argument" in problem


def test_the_guarded_name_is_a_read_in_any_module_whatever_bound_it_there(tmp_path):
    """A star import binds the name with no statement that names it."""
    planted = guarded(
        tmp_path, premerge="from .git_transport import *\n\n\ndef f():\n    return GitTransport()\n"
    )
    assert "premerge.py:5: reads GitTransport (as 'GitTransport') outside" in one(
        mb.offline_guard_violations(planted)
    )
    assert mb.repeated_binding_violations(planted)


def test_another_scopes_import_of_the_alias_hides_nothing(tmp_path):
    """PR #647 R2-F1: every binding of the name counts, whatever scope it is in."""
    planted = guarded(
        tmp_path,
        premerge="from .git_transport import GitTransport as Transport\n\n\n"
        "def fetch():\n    return Transport()\n\n\n"
        "def other():\n    from .materialize import Transport\n\n    return Transport\n",
        materialize="class Transport: ...\n",
    )
    problems = mb.offline_guard_violations(planted)
    assert [problem.split(": ")[0] for problem in problems] == ["premerge.py:11", "premerge.py:5"]
    assert mb.repeated_binding_violations(planted)


@pytest.mark.parametrize(
    ("future", "clean"), [("from __future__ import annotations\n\n", True), ("", False)]
)
def test_an_annotation_is_a_read_unless_the_module_postpones_annotations(tmp_path, future, clean):
    """PR #647 R3-F2: without the future import an annotation runs where the
    function is defined, at import, and builds the real transport."""
    planted = guarded(
        tmp_path,
        premerge=f"{future}from .git_transport import GitTransport as Transport\n\n\n"
        "def fetch(x: Transport(), *rest: Transport) -> Transport:\n"
        "    y: Transport = x\n    return y\n",
    )
    problems = mb.offline_guard_violations(planted)
    assert (problems == []) is clean
    if not clean:
        assert [problem.split(": ")[0] for problem in problems] == [
            "premerge.py:4",
            "premerge.py:5",
        ]
        assert all("(as 'Transport')" in problem for problem in problems)


@pytest.mark.parametrize(
    "addition",
    [
        "(lambda: GitTransport())()\n",
        "def make():\n    return GitTransport()\n\n\nmake()\n",
        "DEFAULT = GitRemote\n",
        "class Holder:\n    transport = GitTransport\n",
        "def later(build=GitTransport): ...\n",
        "def other(self):\n    return GitRemote.https('owner/repo')\n",
    ],
)
def test_a_read_in_the_patched_module_outside_the_pinned_function_fails(tmp_path, addition):
    """PR #647 R4-F1: a lambda called on the spot and a module-level call of a
    local function run at import, before any fixture. The check does not work
    out when a body runs: any read outside the pinned function fails."""
    planted = guarded(tmp_path, engine=_ENGINE + "\n\n" + addition)
    problem = one(mb.offline_guard_violations(planted))
    assert "outside engine.py's ControllerEngine._git_transport" in problem


@pytest.mark.parametrize(
    "signature",
    [
        "def _git_transport(self, build=GitTransport) -> GitTransport:",
        "@registered(GitTransport)\n    def _git_transport(self) -> GitTransport:",
    ],
)
def test_the_pinned_functions_defaults_and_decorators_run_at_import_and_fail(tmp_path, signature):
    engine = _ENGINE.replace("def _git_transport(self) -> GitTransport:", signature)
    assert engine != _ENGINE
    problem = one(mb.offline_guard_violations(guarded(tmp_path, engine=engine)))
    assert "reads GitTransport (as 'GitTransport') outside" in problem


def test_the_pinned_functions_own_annotation_fails_where_annotations_are_not_postponed(tmp_path):
    engine = _ENGINE.replace("from __future__ import annotations\n", "")
    problems = mb.offline_guard_violations(guarded(tmp_path, engine=engine))
    assert [problem.split(": ")[0] for problem in problems] == ["engine.py:10", "engine.py:8"]


@pytest.mark.parametrize(
    ("premerge", "spelled"),
    [
        (
            "from .engine import GitTransport\n\n\ndef f():\n    return GitTransport()\n",
            "GitTransport",
        ),
        (
            "from . import git_transport\n\n\ndef f():\n    return git_transport.GitRemote\n",
            ".GitRemote",
        ),
        ("import autoforge.git_transport as gt\n\nMAKE = gt.GitTransport\n", ".GitTransport"),
        ("from .effect_ops import Transport\n\nTransport()\n", "Transport"),
    ],
)
def test_a_re_export_or_a_module_attribute_is_a_read_too(tmp_path, premerge, spelled):
    planted = guarded(
        tmp_path,
        premerge=premerge,
        effect_ops="from __future__ import annotations\n\n"
        "from .git_transport import GitTransport as Transport\n\n\n"
        "def push(transport: Transport): ...\n",
    )
    problem = one(mb.offline_guard_violations(planted))
    assert problem.startswith("premerge.py:") and f"(as {spelled!r})" in problem


@pytest.mark.parametrize(
    ("old", "new", "said"),
    [
        (
            "        remote = self.git_remote",
            "        from .git_transport import GitTransport\n\n        remote = self.git_remote",
            "binds GitTransport a second time",
        ),
        (
            "        remote = self.git_remote",
            "        GitTransport = self._real\n        remote = self.git_remote",
            "binds GitTransport a second time",
        ),
        (
            "    def _git_transport(self) -> GitTransport:",
            "    def _git_transport(self, GitRemote=None) -> GitTransport:",
            "binds GitRemote a second time",
        ),
        (
            "from .git_transport import GitRemote, GitTransport",
            "from .git_transport import GitRemote\nfrom .git_transport import GitTransport as GT",
            "must bind GitTransport once, by a module-level 'from .git_transport import",
        ),
        (
            "from .git_transport import GitRemote, GitTransport",
            "from . import git_transport\nfrom .git_transport import GitRemote, GitTransport",
            "reads GitTransport (as '.GitTransport')",
        ),
    ],
)
def test_the_patched_module_binds_the_name_once_and_reads_it_as_its_global(
    tmp_path, old, new, said
):
    """The fixture sets one module global. A second binding in the module (a
    local import in the pinned function, a local variable, a parameter, an
    alias) or a read through the owner module would find the real class."""
    engine = _ENGINE.replace(old, new)
    if "git_transport.GitTransport" not in new and "from . import git_transport" in new:
        engine = engine.replace("return GitTransport(", "return git_transport.GitTransport(")
    assert engine != _ENGINE
    problems = mb.offline_guard_violations(guarded(tmp_path, engine=engine))
    assert any(said in problem for problem in problems), problems


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        (
            {
                "effect_ops": "from .github import https_get\n\n\ndef read(request):\n"
                "    return https_get(request)\n"
            },
            "effect_ops.py:5: reads https_get (as 'https_get') outside github.py's "
            "GitHubClient.__init__",
        ),
        (
            {"github": _GITHUB.replace("https=None", "https=https_get")},
            "github.py:9: reads https_get (as 'https_get') outside",
        ),
        (
            {"github": _GITHUB + "\n\ndef read(request):\n    return https_get(request)\n"},
            "github.py:17: reads https_get (as 'https_get') outside",
        ),
        (
            {"github": _GITHUB.replace("https or https_get", "https")},
            "GUARDS pins github.GitHubClient.__init__ as a lookup of https_get, and it no "
            "longer reads it",
        ),
    ],
)
def test_the_exact_reads_transport_is_read_only_in_the_clients_constructor(tmp_path, changed, said):
    problems = mb.offline_guard_violations(guarded(tmp_path, **changed))
    assert said in one(problems)


def test_a_pinned_function_that_moved_away_fails_until_the_table_follows(tmp_path):
    engine = _ENGINE.replace("def _git_transport(self)", "def _transport(self)")
    problems = mb.offline_guard_violations(guarded(tmp_path, engine=engine))
    assert any("GUARDS pins engine.ControllerEngine._git_transport" in p for p in problems)
    assert any("outside engine.py's ControllerEngine._git_transport" in p for p in problems)
