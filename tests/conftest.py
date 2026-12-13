"""Shared fixtures: a fake `podman` and an isolated HOME/cache dir."""
import importlib
import subprocess
import sys
from dataclasses import dataclass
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

    def values(self, flag: str) -> list:
        """The argument following each occurrence of `flag`."""
        return [
            self.args[i + 1] for i, a in enumerate(self.args) if a == flag
        ]

    def value(self, flag: str) -> str:
        """The argument following the first occurrence of `flag`."""
        return self.args[self.args.index(flag) + 1]


@dataclass
class Reply:
    """A scripted result for one fake subprocess call."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""

    def completed(
        self, argv: list, kwargs: dict
    ) -> subprocess.CompletedProcess:
        """The CompletedProcess subprocess.run would return for `kwargs`."""
        text = kwargs.get("text") or kwargs.get("universal_newlines")
        out: Any = self.stdout if text else self.stdout.encode()
        err: Any = self.stderr if text else self.stderr.encode()
        if not kwargs.get("capture_output"):
            out = err = None
        if kwargs.get("check") and self.returncode:
            raise subprocess.CalledProcessError(
                self.returncode, argv, out, err
            )
        return subprocess.CompletedProcess(argv, self.returncode, out, err)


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

    def podman_call(self, *prefix: str) -> Call:
        """The one recorded podman call whose args start with `prefix`."""
        (call,) = self.podman_calls(*prefix)
        return call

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
        """Stand-in for subprocess.run: record, then reply as scripted."""
        call = self._record(argv, kwargs, popen=False)
        return self._reply(call).completed(call.argv, kwargs)

    def popen(self, argv: Any, **kwargs: Any) -> "FakeProc":
        """Stand-in for subprocess.Popen: record, then reply as scripted."""
        call = self._record(argv, kwargs, popen=True)
        return FakeProc(self._reply(call))


class FakeProc:
    """The Popen stand-in returned by `FakePodman.popen`."""

    def __init__(self, reply: Reply) -> None:
        self.returncode: Optional[int] = None
        self.pid = 4242
        self._reply = reply

    def poll(self) -> Optional[int]:
        """The exit code, or None while the process has not been waited."""
        return self.returncode

    def wait(self, *_args: Any, **_kwargs: Any) -> int:
        """Finish at once with the scripted exit code, timeouts ignored."""
        self.returncode = self._reply.returncode
        return self.returncode

    def terminate(self) -> None:
        """Exit as if killed by SIGTERM."""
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
    repointed = [
        (cli, "_CACHE_ROOT", root),
        (cli, "_AUTH_DIR", root / "auth"),
        (cli, "_TOKEN_FILE", root / "auth" / "token"),
        (brain, "BRAIN_DIR", h / "scratch" / "brain"),
    ]
    for module, name, value in repointed:
        monkeypatch.setattr(module, name, value)
    return h


TOKEN = "secret-oauth-token"


@pytest.fixture(name="cache_dir")
def cache_root(home: Path) -> Path:
    """The claude-podman cache root inside the temp HOME."""
    return home / ".cache" / "claude-podman"


@pytest.fixture(name="token_file")
def token_path(cache_dir: Path) -> Path:
    """Where the OAuth token is stored (the file may not exist yet)."""
    return cache_dir / "auth" / "token"


@pytest.fixture
def token(token_file: Path) -> None:
    """A saved OAuth token, so main() skips the login."""
    token_file.parent.mkdir(parents=True)
    token_file.write_text(TOKEN + "\n")


@dataclass
class CliRunner:
    """Calls the real cli.main() from a project directory."""

    monkeypatch: pytest.MonkeyPatch
    project: Path

    def __post_init__(self) -> None:
        self.project = self.project.resolve()

    def __call__(self, *argv: str) -> None:
        """Run main() as `claude-podman *argv` with the project as cwd."""
        self.monkeypatch.chdir(self.project)
        self.monkeypatch.setattr("sys.argv", ["claude-podman", *argv])
        cli.main()


@pytest.fixture(name="main_")
def main_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> CliRunner:
    """Run the real main() from a fresh project directory."""
    project = tmp_path / "proj"
    project.mkdir()
    return CliRunner(monkeypatch, project)


MCP_SESSION = "test-session"
MCP_TOKEN = "test-token"


@pytest.fixture
def mcp_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
