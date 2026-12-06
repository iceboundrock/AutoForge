"""What conftest's offline guards do while a test runs (#575; audit F2).

The proof that the installed guards keep a test off the network is here, in
behaviour: an engine without an origin records its fetch instead of making
it and cannot push, a client without ``https=`` cannot make the exact read,
and a local origin and an injected transport work as before. Each tripwire
is also shown to tell the guard from its absence, so a fixture that still
patches the name but no longer guards fails here.

``tests/test_module_boundaries.py`` holds the bounded complement, on the
source: that production code reads a guarded name only where the fixtures
patch it. The table of guards is shared (``tests/module_boundaries.py``).
"""

from __future__ import annotations

import importlib
import os
import socket
import sys
import sysconfig
from pathlib import Path

import pytest

import autoforge.engine as engine_module
import autoforge.github as github_module
from autoforge.errors import ExecutionError, GitHubError, GitTransportError
from autoforge.executor import ExecutionResult, execute
from autoforge.github import GitHubClient, HttpsReply
from tests import module_boundaries as mb
from tests.conftest import PR, SHA_A, FakeGitHub, implement, isolated_git, make_engine

NETWORK_REMOTE = "https://github.com/owner/repo.git"
PUSH_REFUSED = "a test pushed to the network git remote"
READ_REFUSED = "a test reached the network exact read"


def _patched(guard: mb.Guard) -> object:
    return getattr(importlib.import_module(f"{mb.PACKAGE}.{guard.patched}"), guard.name)


# What each patched module held when this module was imported: collection
# runs before any fixture, so these are the real transports.
REAL = {guard.name: _patched(guard) for guard in mb.GUARDS}


# -- the guards are installed --------------------------------------------------------


def test_every_guarded_name_is_replaced_while_a_test_runs():
    """A fixture that sets a name to what it already was guards nothing
    (PR #647 R2-F2), and one that lost ``autouse`` sets nothing (R1-F1)."""
    for guard in mb.GUARDS:
        assert _patched(guard) is not REAL[guard.name], guard
    assert issubclass(engine_module.GitTransport, REAL["GitTransport"])
    assert issubclass(engine_module.GitRemote, REAL["GitRemote"])


# -- git: an engine without an origin ------------------------------------------------


class Recorder:
    """The engine's executor: local commands run, one naming the network remote
    is refused before it starts and recorded."""

    def __init__(self) -> None:
        self.refused: list[list[str]] = []

    def __call__(self, request) -> ExecutionResult:
        if any("github.com" in str(argument) for argument in request.command):
            self.refused.append(list(request.command))
            raise ExecutionError("refused by the test: a git command for the network remote")
        return execute(request)


def _engine(tmp_state_dir, tmp_path: Path, **options):
    """An engine whose every process goes through a :class:`Recorder`, with a
    ``gh`` that exists, as the real transport asks before any network git."""
    eng = make_engine(tmp_state_dir, **options)
    eng._runner = eng.recorder = Recorder()
    if not options.get("origin"):
        gh = tmp_path / "gh-stand-in"
        gh.write_text("#!/bin/sh\nexit 1\n")
        gh.chmod(0o755)
        eng.config.github.command = str(gh)
    return eng


def git_tripwire(eng, offline_fetches) -> tuple[bool, bool]:
    """Whether the engine's transport recorded a fetch instead of making it, and
    whether its push failed the test with the guard's own failure.

    Both are the guard's own acts, so neither can be true because nothing
    happened: an unguarded transport records no fetch, and it refuses this
    push with its own typed error, not the guard's.
    """
    transport = eng._git_transport()
    offline_fetches.clear()
    try:
        transport.fetch([SHA_A])
    except GitTransportError:
        pass
    recorded = offline_fetches == [[SHA_A]]
    try:
        transport.push(sha=SHA_A, branch="autoforge/2", expected_old=None, default_branch="main")
    except AssertionError as exc:
        refused = PUSH_REFUSED in str(exc)
    except GitTransportError:
        refused = False
    else:
        refused = False
    return recorded, refused


def test_an_engine_without_an_origin_records_its_fetch_and_cannot_push(
    tmp_state_dir, tmp_path, offline_fetches
):
    eng = _engine(tmp_state_dir, tmp_path)
    assert eng._git_transport().remote.url == NETWORK_REMOTE
    assert git_tripwire(eng, offline_fetches) == (True, True)
    assert eng.recorder.refused == []


@pytest.mark.parametrize(
    "unguarded", [("GitTransport",), ("GitRemote",), ("GitRemote", "GitTransport")]
)
def test_the_git_tripwire_trips_when_either_patch_is_not_the_guard(
    tmp_state_dir, tmp_path, offline_fetches, monkeypatch, unguarded
):
    """With the real name back in the engine's namespace (what a fixture that
    patches nothing, or patches a name to itself, leaves there), the same
    probe reports no guard, and the real transport gets as far as starting
    git against GitHub, which the recorder refuses. So the result of the
    test above is the guard's doing."""
    for name in unguarded:
        monkeypatch.setattr(engine_module, name, REAL[name])
    eng = _engine(tmp_state_dir, tmp_path)
    assert git_tripwire(eng, offline_fetches) == (False, False)
    assert eng.recorder.refused, "the real transport never reached its network git"
    for command in eng.recorder.refused:
        assert command[0] == "git" and "fetch" in command and NETWORK_REMOTE in command


def test_a_run_that_would_push_to_github_is_stopped_by_the_guard(
    tmp_state_dir, tmp_path, offline_fetches
):
    """Through the public entry point. The run starts on a local origin, as a
    run that publishes must (without one it stops before any push: its base
    is a stand-in commit). The engine then loses that origin while the agent
    works, so the controller's publication would go to GitHub: the guard
    fails the test at the push, and no git was started for it."""

    def implement_and_lose_the_origin(request) -> str:
        reply = implement(request)
        eng._git_remote = None
        return reply

    eng = _engine(
        tmp_state_dir,
        tmp_path,
        script=implement_and_lose_the_origin,
        github=FakeGitHub(),
        origin=True,
    )
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    with pytest.raises(AssertionError, match=PUSH_REFUSED):
        eng.step()
    assert eng.origin.head("autoforge/2") is None
    assert eng.recorder.refused == []


def test_an_engine_with_a_local_origin_fetches_and_pushes_for_real(
    tmp_state_dir, tmp_path, offline_fetches
):
    """Local-origin behaviour is kept: the same transport, over ``file://``."""
    eng = _engine(tmp_state_dir, tmp_path, script=implement, github=FakeGitHub(), origin=True)
    assert eng._git_transport().remote.url == eng.origin.url
    assert eng.step().next_phase == "ANALYZE_EXECUTE"
    offline_fetches.clear()
    assert eng.step().next_phase == "REVIEW"
    (request,) = eng.provider.calls
    head = isolated_git("-C", request.cwd, "rev-parse", "HEAD").decode().strip()
    assert eng.origin.head("autoforge/2") == head
    assert offline_fetches == [] and eng.recorder.refused == []


# -- HTTPS: the exact read -----------------------------------------------------------


def _token(request) -> ExecutionResult:
    """The client's ``gh``: it only ever prints a (made-up) token."""
    assert request.command[1:3] == ["auth", "token"]
    return ExecutionResult(
        command=list(request.command),
        cwd=request.cwd,
        exit_code=0,
        stdout="not-a-token\n",
        stderr="",
        started_at="",
        finished_at="",
    )


def exact_read_tripwire(**client_options) -> str:
    """How an exact read of a client built here ends: ``guard`` when the autouse
    stand-in failed the test, ``client`` when the client classified an answer
    or a transport failure, ``answered`` when it returned a PR."""
    client = GitHubClient(runner=_token, transient_retries=0, **client_options)
    try:
        client.get_pr_exact(PR)
    except pytest.fail.Exception as exc:
        return "guard" if READ_REFUSED in str(exc) else "another failure"
    except GitHubError:
        return "client"
    return "answered"


@pytest.fixture
def no_connections(monkeypatch) -> list:
    """Every attempt to open a connection, refused before it is made."""
    attempts: list = []

    def refuse(*args, **kwargs):
        attempts.append(args)
        raise OSError("refused by the test: no connection is made")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return attempts


def test_a_client_without_an_injected_transport_cannot_make_the_exact_read(no_connections):
    assert exact_read_tripwire() == "guard"
    assert no_connections == []


def test_an_injected_transport_is_used_as_before(no_connections):
    """What a test hands the client is the client's transport; the guard is
    only the default's stand-in."""
    requests = []

    def https(request) -> HttpsReply:
        requests.append(request.url)
        return HttpsReply(status=503, headers={}, body=b"")

    assert exact_read_tripwire(https=https) == "client"
    assert requests == ["https://api.github.com/repos/owner/repo/pulls/42"]
    assert no_connections == []


def test_the_exact_read_tripwire_trips_when_the_patch_is_not_the_guard(monkeypatch, no_connections):
    """A stand-in that answers instead of failing the test is no guard, and the
    probe says so."""
    monkeypatch.setattr(
        github_module, "https_get", lambda request: HttpsReply(status=503, headers={}, body=b"")
    )
    assert exact_read_tripwire() == "client"


# -- nothing looks a guarded name up before the fixtures -----------------------------


def test_importing_the_package_runs_no_pinned_lookup():
    """The static check pins *where* a guarded name is read; this is *when*.
    Importing every module, in an interpreter with no fixture, runs none of
    the pinned functions, so none captured a real transport before a test
    could replace it. Only an SDK helper may be unimportable here (its SDK is
    not a dependency of the suite)."""
    probe = mb.import_time_lookups(mb.Package())
    assert probe.hits == []
    assert set(probe.failed) <= mb.SDK_HELPERS, probe.failed
    assert probe.refused == []


_ENGINE = """
from .git_transport import GitTransport


class ControllerEngine:
    def _git_transport(self):
        return GitTransport()
"""

_GITHUB = """
def https_get(request): ...


class GitHubClient:
    def __init__(self, https=None):
        self._https = https or https_get
"""


@pytest.mark.parametrize(
    ("cli", "ran"),
    [
        (
            "from .github import GitHubClient\n\n\ndef _client():\n    return GitHubClient()\n\n\n"
            "CLIENT = _client()\n",
            ["autoforge.github.GitHubClient.__init__"],
        ),
        (
            "from .engine import ControllerEngine\n\n"
            "TRANSPORT = (lambda engine: engine._git_transport())(ControllerEngine())\n",
            ["autoforge.engine.ControllerEngine._git_transport"],
        ),
        (
            "from .engine import ControllerEngine\nfrom .github import GitHubClient\n\n\n"
            "def main():\n    return ControllerEngine()._git_transport(), GitHubClient()\n",
            [],
        ),
    ],
)
def test_the_import_tripwire_sees_a_pinned_lookup_run_at_import_however_it_is_reached(
    tmp_path, cli, ran
):
    """PR #647 R4-F1: a module-level call that reaches a lookup through a local
    function, a lambda or another module runs before any fixture. The same
    calls inside a function nobody calls at import are not reported."""
    root = tmp_path / mb.PACKAGE
    root.mkdir()
    sources = {
        "__init__.py": "",
        "git_transport.py": "class GitTransport: ...\n",
        "engine.py": _ENGINE,
        "github.py": _GITHUB,
        "cli.py": cli,
        "broken.py": "import a_module_that_does_not_exist\n",
    }
    for name, text in sources.items():
        (root / name).write_text(text)
    probe = mb.import_time_lookups(mb.Package(root))
    assert probe.hits == ran
    assert list(probe.failed) == ["broken"] and "ModuleNotFoundError" in probe.failed["broken"]
    assert probe.refused == []


# A transport whose construction attempts each kind of external effect, on
# safe stand-ins a test owns: a connection to its loopback listener, a child
# interpreter that would create a file, a write of a file of its own.
_EFFECTFUL_TRANSPORT = """
import socket
import subprocess
import sys


class GitTransport:
    def __init__(self):
        for attempt in (self._connect, self._spawn, self._write):
            try:
                attempt()
            except PermissionError:
                pass

    def _connect(self):
        socket.create_connection(("127.0.0.1", {port}), timeout=5).close()

    def _spawn(self):
        subprocess.run([sys.executable, "-c", "open({spawned!r}, 'w').close()"], check=False)

    def _write(self):
        with open({written!r}, "w") as handle:
            handle.write("written")
"""


def test_the_import_probe_reports_a_lookup_and_refuses_what_it_would_reach(tmp_path):
    """PR #648 R1-F2: the probe imports the package with no fixture in force,
    so a pinned lookup that runs during an import gets the real transport.
    The lookup is reported, and the connection, the process and the write the
    transport then attempts are refused before they start."""
    outside = tmp_path / "outside"
    outside.mkdir()
    spawned, written = outside / "spawned", outside / "written"
    root = tmp_path / mb.PACKAGE
    root.mkdir()
    with socket.create_server(("127.0.0.1", 0)) as listener:
        transport = _EFFECTFUL_TRANSPORT.format(
            port=listener.getsockname()[1], spawned=str(spawned), written=str(written)
        )
        sources = {
            "__init__.py": "",
            "git_transport.py": transport,
            "engine.py": _ENGINE,
            "github.py": _GITHUB,
            "cli.py": "from .engine import ControllerEngine\n\n"
            "TRANSPORT = ControllerEngine()._git_transport()\n",
        }
        for name, text in sources.items():
            (root / name).write_text(text)
        probe = mb.import_time_lookups(mb.Package(root))
        listener.setblocking(False)
        with pytest.raises(BlockingIOError):
            listener.accept()
    assert probe.hits == ["autoforge.engine.ControllerEngine._git_transport"]
    assert probe.failed == {}
    assert [event for event, _ in probe.refused] == [
        "socket.getaddrinfo",
        "subprocess.Popen",
        "open",
    ]
    assert str(written) in probe.refused[2][1]
    assert sorted(outside.iterdir()) == []


@pytest.mark.parametrize(
    "effect",
    [
        "import os\n\nos.system('true')\n",
        "import os\n\nos.mkdir({outside!r} + '/made')\n",
        "import socket\n\nsocket.socket()\n",
        "import shutil\n\nshutil.rmtree({outside!r})\n",
        "import os\n\nos.environ['AUTOFORGE_PROBE'] = '1'\n",
    ],
)
def test_the_import_probe_refuses_an_external_effect_of_any_module(tmp_path, effect):
    """What a module does at import, lookup or not, is refused and reported,
    and the import that attempted it fails."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_text("kept")
    root = tmp_path / mb.PACKAGE
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "effect.py").write_text(effect.format(outside=str(outside)))
    probe = mb.import_time_lookups(mb.Package(root))
    assert probe.hits == []
    assert len(probe.refused) == 1, probe.refused
    assert list(probe.failed) == ["effect"]
    assert "ProbeRefusal: the import probe refuses " + probe.refused[0][0] in probe.failed["effect"]
    assert [path.name for path in outside.iterdir()] == ["kept"]


# -- nothing runs before the import probe's hooks --------------------------------------

# A harmless startup hook: it leaves a file of its own name in the test's
# directory and imports the package before the probe could watch it.
_STARTUP_HOOK = """
import sys

open({marker!r}, "w").close()
sys.path.insert(0, {parent!r})
import {package}
"""


def _plant_startup_hooks(tmp_path, monkeypatch):
    """Every startup channel a Python interpreter reads, each holding the hook:
    ``sitecustomize`` and ``usercustomize`` and a ``PYTHONWARNINGS`` category
    module on ``PYTHONPATH``, a ``.pth`` file in the user site that
    ``PYTHONUSERBASE`` names and in a directory on the test process's own
    path, and ``PYTHONSTARTUP``. Returns the package's root and the directory
    the hooks mark."""
    marks = tmp_path / "marks"
    marks.mkdir()
    root = tmp_path / mb.PACKAGE
    root.mkdir()
    (root / "__init__.py").write_text("")
    (root / "cli.py").write_text("")

    def hook(name):
        return _STARTUP_HOOK.format(
            marker=str(marks / name), parent=str(tmp_path), package=mb.PACKAGE
        )

    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("sitecustomize", "usercustomize", "startup"):
        (hooks / f"{name}.py").write_text(hook(name))
    (hooks / "hookwarn.py").write_text(hook("hookwarn") + "\n\nclass HookWarning(Warning): ...\n")
    userbase = tmp_path / "userbase"
    scheme = sysconfig.get_preferred_scheme("user")
    usersite = Path(sysconfig.get_path("purelib", scheme, vars={"userbase": str(userbase)}))
    usersite.mkdir(parents=True)
    (usersite / "userpth.py").write_text(hook("userpth"))
    (usersite / "hook.pth").write_text("import userpth\n")
    onpath = tmp_path / "onpath"
    onpath.mkdir()
    (onpath / "pathpth.py").write_text(hook("pathpth"))
    (onpath / "hook.pth").write_text("import pathpth\n")
    monkeypatch.setattr(sys, "path", [str(onpath), *sys.path])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(hooks), str(onpath)]))
    monkeypatch.setenv("PYTHONUSERBASE", str(userbase))
    monkeypatch.setenv("PYTHONWARNINGS", "ignore::hookwarn.HookWarning")
    monkeypatch.setenv("PYTHONSTARTUP", str(hooks / "startup.py"))
    return root, marks


def test_no_startup_code_runs_before_the_import_probe(tmp_path, monkeypatch):
    """PR #648 R2-F1: the probe's hooks exist only once its first line runs,
    so the interpreter starts isolated and without ``site``: a startup hook
    in any channel neither leaves its file nor imports the package, and the
    package is still imported, from the test process's resolved path."""
    root, marks = _plant_startup_hooks(tmp_path, monkeypatch)
    probe = mb.import_time_lookups(mb.Package(root))
    assert sorted(marks.iterdir()) == []
    assert probe.startup == []
    assert probe.failed == {}
    assert probe.refused == []


def test_the_import_probe_reports_startup_code_that_ran_before_it(tmp_path, monkeypatch):
    """The probe's own check of how it started, shown on an interpreter
    started without ``IMPORT_PROBE_FLAGS``: the hooks do run there (their
    files are left), and the probe names each one and the package they
    imported, which ``import_time_lookups`` fails on. (A virtual environment
    turns the user site off, so ``usercustomize`` and the user site's ``.pth``
    run only on some hosts; ``-I`` keeps them off everywhere.)"""
    root, marks = _plant_startup_hooks(tmp_path, monkeypatch)
    argv = [sys.executable, "-c", mb._IMPORT_PROBE, mb.import_probe_arguments(mb.Package(root))]
    probe = mb.run_import_probe(argv)
    assert {"sitecustomize", "hookwarn"} <= {p.name for p in marks.iterdir()}
    found = {line.split()[0] for line in probe.startup}
    assert {"sys.flags.isolated", "sys.flags.no_site", "site", mb.PACKAGE} <= found
    assert {"sitecustomize", "hookwarn"} <= found
