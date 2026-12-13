"""Shared fixtures: a fake `podman` and an isolated HOME/cache dir."""
import importlib
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

import pytest

from claude_podman import brain, cli


@dataclass
class Call:
    """One recorded subprocess invocation."""

    argv: list
    env: Optional[dict]
    input: Any
    kwargs: dict
    popen: bool = False

    @property
    def args(self) -> list:
        """argv without the leading program name."""
        return self.argv[1:]


@dataclass
class Reply:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


Scripted = Union[Reply, Callable[[Call], Reply]]


class FakePodman:
    """Replaces subprocess.run/Popen; nothing is ever executed.

    Every call (podman or not) is recorded in `calls`. Replies are
    scripted with `on(prefix, ...)`: the latest matching rule wins; an
    unmatched call returns exit 0 with empty output.
    """

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self._rules: list[tuple[list, Scripted]] = []

    def on(
        self,
        prefix: list,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        """Script a reply for calls whose argv starts with `prefix`.

        e.g. fake.on(["podman", "image", "exists"], returncode=1)
        """
        self._rules.append((prefix, Reply(returncode, stdout, stderr)))

    def on_call(self, prefix: list, fn: Callable[[Call], Reply]) -> None:
        """Like `on`, but compute the reply from the recorded Call."""
        self._rules.append((prefix, fn))

    def podman_calls(self, *prefix: str) -> list:
        """Recorded podman calls whose args start with `prefix`."""
        return [
            c
            for c in self.calls
            if c.argv[:1] == ["podman"]
            and c.args[: len(prefix)] == list(prefix)
        ]

    def _reply(self, call: Call) -> Reply:
        for prefix, rule in reversed(self._rules):
            if call.argv[: len(prefix)] == prefix:
                return rule(call) if callable(rule) else rule
        return Reply()

    def _record(self, argv: Any, kwargs: dict, popen: bool) -> Call:
        kw = dict(kwargs)
        call = Call(
            argv=[str(a) for a in argv],
            env=kw.pop("env", None),
            input=kw.pop("input", None),
            kwargs=kw,
            popen=popen,
        )
        self.calls.append(call)
        return call

    def run(self, argv: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        call = self._record(argv, kwargs, popen=False)
        r = self._reply(call)
        text = kwargs.get("text") or kwargs.get("universal_newlines")
        out: Any = r.stdout if text else r.stdout.encode()
        err: Any = r.stderr if text else r.stderr.encode()
        if not kwargs.get("capture_output"):
            out = err = None
        cp = subprocess.CompletedProcess(call.argv, r.returncode, out, err)
        if kwargs.get("check") and r.returncode:
            raise subprocess.CalledProcessError(
                r.returncode, call.argv, out, err
            )
        return cp

    def popen(self, argv: Any, **kwargs: Any) -> "FakeProc":
        call = self._record(argv, kwargs, popen=True)
        return FakeProc(self._reply(call))


class FakeProc:
    def __init__(self, reply: Reply) -> None:
        self.returncode: Optional[int] = None
        self.pid = 4242
        self._reply = reply
        self.terminated = False

    def poll(self) -> Optional[int]:
        return self.returncode

    def wait(self, timeout: Optional[float] = None) -> int:
        self.returncode = self._reply.returncode
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    kill = terminate


@pytest.fixture(name="fake_podman")
def fake_podman_fixture(monkeypatch: pytest.MonkeyPatch) -> FakePodman:
    """Patch subprocess.run/Popen process-wide with a FakePodman."""
    fake = FakePodman()
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(subprocess, "Popen", fake.popen)
    return fake


@pytest.fixture(name="home")
def home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Temp HOME with XDG_CACHE_HOME under it.

    claude_podman.cli computes its cache paths at import time, so the
    module constants are repointed too.
    """
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("XDG_CACHE_HOME", str(h / ".cache"))
    root = h / ".cache" / "claude-podman"
    monkeypatch.setattr(cli, "_CACHE_ROOT", root)
    monkeypatch.setattr(cli, "_AUTH_DIR", root / "auth")
    monkeypatch.setattr(cli, "_TOKEN_FILE", root / "auth" / "token")
    monkeypatch.setattr(brain, "BRAIN_DIR", h / "scratch" / "brain")
    return h


TOKEN = "secret-oauth-token"


@pytest.fixture
def token(home: Path) -> None:
    """A saved OAuth token, so main() skips the login."""
    token_file = home / ".cache" / "claude-podman" / "auth" / "token"
    token_file.parent.mkdir(parents=True)
    token_file.write_text(TOKEN + "\n")


@pytest.fixture
def cache_dir(home: Path) -> Path:
    """The claude-podman cache root inside the temp HOME."""
    return home / ".cache" / "claude-podman"


MCP_SESSION = "test-session"
MCP_TOKEN = "test-token"


@pytest.fixture
def mcp_server(
    tmp_path: Path, fake_podman: FakePodman, monkeypatch: pytest.MonkeyPatch
):
    """Fresh `mcp_podman.server` module imported with a test env.

    The module reads its env at import time, so it is re-imported per
    test. Project dir is `tmp_path / "project"`; session is MCP_SESSION,
    token MCP_TOKEN. Skips below Python 3.10.
    """
    if sys.version_info < (3, 10):
        pytest.skip("mcp_podman needs Python 3.10+")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("CLAUDE_PODMAN_SESSION", MCP_SESSION)
    monkeypatch.setenv("CLAUDE_PODMAN_TOKEN", MCP_TOKEN)
    monkeypatch.setenv("CLAUDE_PODMAN_PROJECT_DIR", str(project))
    sys.modules.pop("mcp_podman.server", None)
    return importlib.import_module("mcp_podman.server")
