"""The autouse offline guards of ``tests/conftest.py``, run (#575 R2-F2).

``tests/test_module_boundaries.py`` reads the source and shows that every
runtime lookup of the controller's git transport and remote, and of the exact
read's HTTPS transport, reads a binding an active autouse fixture patches.
That says where the patches land, not what they put there: a fixture that
"patched" a name with the object it already held would pass it. These tests
run what the guards installed, as every test gets it, and show its effect:

- an engine whose test gave it no origin fetches nothing over the network
  (the fetch is recorded in ``offline_fetches`` instead) and refuses to push;
- a ``GitHubClient`` built without ``https=`` fails the test rather than read
  ``api.github.com``;
- an engine given a local origin still fetches from it and pushes to it, so
  the guards keep only the network out.

Nothing here reaches GitHub when a guard stops working: every git process the
engine's transport starts goes through a runner that records it and refuses
to start one aimed at a network URL, and every connection a socket of this
process opens is refused and recorded. A broken guard fails these tests on
what was attempted.
"""

from __future__ import annotations

import socket
from collections.abc import Callable

import pytest

from autoforge.executor import ExecutionRequest, ExecutionResult, execute
from autoforge.git_transport import PushOutcome
from autoforge.github import GitHubClient, HttpsReply, HttpsRequest
from tests.conftest import commit_in, make_engine

NETWORK_GIT_URL = "https://github.com/owner/repo.git"


class Attempts:
    """The network operations a test attempted, each refused before it started."""

    def __init__(self) -> None:
        self.git: list[list[str]] = []
        self.connections: list[object] = []
        self.started: list[list[str]] = []

    def runner(self, request: ExecutionRequest) -> ExecutionResult:
        """The engine's process runner: a git process aimed at a network URL is
        recorded and refused; any other runs as it would."""
        if any("https://" in arg or "protocol.https.allow" in arg for arg in request.command):
            self.git.append(list(request.command))
            raise AssertionError(f"a git process would reach the network: {request.command}")
        self.started.append(list(request.command))
        return execute(request)


@pytest.fixture
def attempts(monkeypatch) -> Attempts:
    """Refuse and record every connection this process's sockets open, but a local one."""
    found = Attempts()
    real_connect: Callable = socket.socket.connect

    def connect(self, address):
        if self.family == socket.AF_UNIX:
            return real_connect(self, address)
        found.connections.append(address)
        raise ConnectionRefusedError(f"a test connected to {address!r}")

    def create_connection(address, *args, **kwargs):
        found.connections.append(address)
        raise ConnectionRefusedError(f"a test connected to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    return found


def test_an_engine_without_an_origin_fetches_nothing_over_the_network(
    tmp_state_dir, offline_fetches, attempts
):
    eng = make_engine(tmp_state_dir)
    eng._runner = attempts.runner
    transport = eng._git_transport()
    # The remote is the network one the engine builds without an origin: the
    # guard leaves the URL alone and changes what a fetch of it does.
    assert transport.remote.url == NETWORK_GIT_URL
    offline_fetches.clear()

    transport.fetch(["a" * 40, "refs/pull/7/head"])

    assert offline_fetches == [["a" * 40, "refs/pull/7/head"]]
    assert not any("fetch" in command for command in attempts.started)
    assert attempts.git == [] and attempts.connections == []


def test_an_engine_without_an_origin_refuses_to_push(tmp_state_dir, attempts):
    eng = make_engine(tmp_state_dir)
    eng._runner = attempts.runner
    head = commit_in(eng.workdir, "A commit the push would send (#575)")
    transport = eng._git_transport()

    with pytest.raises(AssertionError, match="a test pushed to the network git remote"):
        transport.push(sha=head, branch="autoforge/575-x", expected_old=None, default_branch="main")

    assert not any("push" in command for command in attempts.started)
    assert attempts.git == [] and attempts.connections == []


def test_an_engine_with_a_local_origin_fetches_from_and_pushes_to_it(
    tmp_state_dir, offline_fetches, attempts
):
    eng = make_engine(tmp_state_dir, origin=True)
    eng._runner = attempts.runner
    head = commit_in(eng.workdir, "A commit the push sends (#575)")
    transport = eng._git_transport()
    assert transport.remote.url == eng.origin.url
    offline_fetches.clear()

    pushed = transport.push(
        sha=head, branch="autoforge/575-x", expected_old=None, default_branch="main"
    )
    transport.fetch(["refs/heads/autoforge/575-x"])

    assert pushed.outcome is PushOutcome.PUSHED
    assert eng.origin.head("autoforge/575-x") == head
    assert offline_fetches == []
    # Both reached the origin through git, and nothing else was tried.
    assert any("push" in command for command in attempts.started)
    assert any("fetch" in command for command in attempts.started)
    assert attempts.git == [] and attempts.connections == []


def _token_runner(request: ExecutionRequest) -> ExecutionResult:
    assert request.command == ["gh", "auth", "token", "--hostname", "github.com"]
    return ExecutionResult(
        command=list(request.command),
        cwd=request.cwd,
        exit_code=0,
        stdout="offline-guard-probe\n",
        stderr="",
        started_at="",
        finished_at="",
    )


def test_a_client_built_without_its_https_transport_reads_nothing(attempts):
    client = GitHubClient(runner=_token_runner, retry_delay_seconds=0)

    with pytest.raises(
        pytest.fail.Exception,
        match="a test reached the network exact read of https://api.github.com/rate_limit",
    ):
        client.probe_exact_read()

    assert attempts.connections == []


def test_a_client_given_its_https_transport_uses_it(attempts):
    gets: list[HttpsRequest] = []

    def https(request: HttpsRequest) -> HttpsReply:
        gets.append(request)
        body = b'{"resources": {"core": {"limit": 1, "remaining": 1, "reset": 0}}}'
        return HttpsReply(200, {"content-type": "application/json"}, body)

    GitHubClient(runner=_token_runner, https=https, retry_delay_seconds=0).probe_exact_read()

    assert [request.url for request in gets] == ["https://api.github.com/rate_limit"]
    assert attempts.connections == []
