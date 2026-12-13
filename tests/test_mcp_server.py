"""mcp_podman.server: auth, session labels, argv for each tool."""
import pytest
from conftest import MCP_SESSION, MCP_TOKEN
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from claude_podman import SESSION_LABEL_KEY, session_image_repo

LABEL = f"{SESSION_LABEL_KEY}={MCP_SESSION}"
REPO = session_image_repo(MCP_SESSION)

CONTAINER_TOOLS = pytest.mark.parametrize(
    "tool,args,verb",
    [
        ("container_stop", ["c"], "stop"),
        ("container_remove", ["c"], "rm"),
        ("container_logs", ["c"], "logs"),
        ("container_exec", ["c", ["ls"]], "exec"),
    ],
)


@pytest.fixture(name="srv")
def server(mcp_server):
    """The freshly imported MCP server module."""
    return mcp_server


@pytest.fixture(name="owned")
def owned_container(fake_podman):
    """`podman inspect` reports the session label (container is ours)."""
    fake_podman.on(["podman", "inspect"], stdout=MCP_SESSION + "\n")


@pytest.fixture(name="foreign")
def foreign_container(fake_podman):
    """`podman inspect` reports no/other label."""
    fake_podman.on(["podman", "inspect"], stdout="other")


@pytest.fixture(name="client")
def app_client(srv, monkeypatch):
    """A test client for the app main() serves, MCP replaced by a stub."""

    async def ok(_request):
        return PlainTextResponse("ok")

    served = []
    stub = Starlette(routes=[Route("/", ok)])
    monkeypatch.setattr(srv.mcp, "streamable_http_app", lambda host: stub)
    monkeypatch.setattr(
        "uvicorn.run", lambda app, **_kwargs: served.append(app)
    )
    srv.main()
    return TestClient(served[0])


@pytest.mark.parametrize(
    "headers,status",
    [
        ({}, 401),
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": MCP_TOKEN}, 401),
        ({"Authorization": f"Bearer {MCP_TOKEN}"}, 200),
    ],
)
def test_bearer_token(client, headers, status):
    """Only the exact bearer token gets through to the app."""
    r = client.get("/", headers=headers)
    assert r.status_code == status


def test_run_argv_and_label(srv, fake_podman):
    """container_run builds the podman argv and labels the container."""
    fake_podman.on(["podman", "run"], stdout="abc123\n")
    out = srv.container_run(
        "redis:7",
        name="r",
        ports=["6379:6379"],
        env={"A": "b"},
    )
    assert out == "abc123"
    (c,) = fake_podman.podman_calls("run")
    assert c.argv == [
        "podman", "run", "-d", f"--label={LABEL}",
        "--name", "r", "-p", "6379:6379", "-e", "A=b", "redis:7",
    ]


def test_run_volume_rewritten_to_host(srv, fake_podman, tmp_path):
    """Project volume sources are rewritten to host paths."""
    srv.container_run("redis", volumes=["/project/data:/data:ro", "d2:/x"])
    root = (tmp_path / "project").resolve()
    (c,) = fake_podman.podman_calls("run")
    assert c.values("-v") == [f"{root}/data:/data:ro", f"{root}/d2:/x"]


def test_run_volume_outside_project_rejected(srv, fake_podman):
    """Volume sources outside the project are refused."""
    out = srv.container_run("redis", volumes=["/etc:/etc"])
    assert out.startswith("Volume source outside project")
    out = srv.container_run("redis", volumes=["../x:/x"])
    assert out.startswith("Volume source outside project")
    assert not fake_podman.podman_calls("run")


def test_run_image_allowlist(srv, fake_podman):
    """Only allow-listed images and the session's own images run."""
    for img in ["evil", "quay.io/redis", "localhost/redis", "x:5000/redis"]:
        assert srv.container_run(img).startswith("Image not in allowlist")
    assert not fake_podman.podman_calls("run")
    srv.container_run(f"{REPO}:latest")
    assert len(fake_podman.podman_calls("run")) == 1


def test_run_error_returned(srv, fake_podman):
    """A podman error is returned as text."""
    fake_podman.on(["podman", "run"], returncode=125, stderr="boom\n")
    assert srv.container_run("redis") == "Error: boom"


def test_run_user_args_cannot_inject_flags(srv, fake_podman):
    """Finding: no user value can become a podman flag on its own.

    Every user string is passed as the value following a fixed flag
    (--name, -p, -e, -v), so "--privileged" as a name is just that
    flag's value.
    """
    srv.container_run(
        "redis",
        name="--privileged",
        ports=["--privileged"],
        env={"--privileged": "1"},
    )
    (c,) = fake_podman.podman_calls("run")
    assert c.value("--name") == "--privileged"
    assert c.value("-p") == "--privileged"
    assert c.value("-e") == "--privileged=1"
    assert "--privileged" not in c.args[: c.args.index("--name")]
    # Image is the final positional; no extra flags follow it.
    assert c.args[-1] == "redis"
    # Extra -v mounts are only possible through `volumes`, which are
    # confined to the project root.
    assert "-v" not in c.args


def test_run_volume_option_string_not_validated(srv, fake_podman):
    """Finding: only the volume source is validated; options pass."""
    srv.container_run("redis", volumes=["data:/data:rw,suid,dev"])
    (c,) = fake_podman.podman_calls("run")
    assert c.argv[-2].endswith(":/data:rw,suid,dev")


def test_build_argv_and_label(srv, fake_podman, tmp_path):
    """container_build builds in the project and labels the image."""
    root = (tmp_path / "project").resolve()
    (root / "sub").mkdir()
    (root / "sub" / "Containerfile").write_text("FROM debian\n")
    out = srv.container_build("sub", "sub/Containerfile", tag="t")
    assert out == f"Built {REPO}:t"
    (c,) = fake_podman.podman_calls("build")
    assert c.argv == [
        "podman", "build", "-t", f"{REPO}:t",
        f"--label={LABEL}",
        "-f", str(root / "sub" / "Containerfile"), str(root / "sub"),
    ]


def test_build_default_context(srv, fake_podman, tmp_path):
    """The build context defaults to the project root."""
    srv.container_build()
    (c,) = fake_podman.podman_calls("build")
    assert c.argv[-1] == str((tmp_path / "project").resolve())
    assert "-f" not in c.argv


def test_build_rejects_outside_project(srv, fake_podman, tmp_path):
    """Contexts and Containerfiles outside the project are refused."""
    assert "outside project" in srv.container_build("/etc")
    assert "outside project" in srv.container_build("..")
    (tmp_path / "evil").write_text("x")
    out = srv.container_build(".", containerfile="../evil")
    assert out.startswith("Containerfile outside project")
    assert not fake_podman.podman_calls("build")


def test_build_error(srv, fake_podman):
    """A build error is returned as text."""
    fake_podman.on(["podman", "build"], returncode=1, stderr="bad")
    assert srv.container_build() == "Error: bad"


@CONTAINER_TOOLS
@pytest.mark.usefixtures("foreign")
def test_foreign_container_refused(srv, fake_podman, tool, args, verb):
    """Tools refuse containers without the session label."""
    assert getattr(srv, tool)(*args) == "Not a session container: c"
    assert not fake_podman.podman_calls(verb)


@CONTAINER_TOOLS
def test_missing_container_refused(srv, fake_podman, tool, args, verb):
    """Tools refuse containers podman cannot inspect."""
    fake_podman.on(["podman", "inspect"], returncode=125, stderr="no such")
    assert getattr(srv, tool)(*args) == "Not a session container: c"
    assert not fake_podman.podman_calls(verb)


@pytest.mark.usefixtures("owned")
def test_inspect_checks_label_key(srv, fake_podman):
    """The session check inspects the session label key."""
    srv.container_stop("c")
    (c,) = fake_podman.podman_calls("inspect")
    assert c.args[:2] == ["inspect", "c"]
    assert "claude-podman-session" in c.args[-1]


@pytest.mark.usefixtures("owned")
def test_stop(srv, fake_podman):
    """container_stop stops an owned container."""
    fake_podman.on(["podman", "stop"], stdout="c\n")
    assert srv.container_stop("c") == "c"
    assert fake_podman.podman_calls("stop")[0].args == ["stop", "c"]


@pytest.mark.usefixtures("owned")
def test_remove(srv, fake_podman):
    """container_remove removes an owned container, forced on request."""
    srv.container_remove("c")
    srv.container_remove("c", force=True)
    rm = fake_podman.podman_calls("rm")
    assert [c.args for c in rm] == [["rm", "c"], ["rm", "-f", "c"]]


@pytest.mark.usefixtures("owned")
def test_logs(srv, fake_podman):
    """container_logs passes the tail count."""
    fake_podman.on(["podman", "logs"], stdout="line\n")
    assert srv.container_logs("c", tail=5) == "line"
    assert fake_podman.podman_calls("logs")[0].args == [
        "logs", "--tail", "5", "c"
    ]


@pytest.mark.usefixtures("owned")
def test_logs_falls_back_to_stderr(srv, fake_podman):
    """Logs fall back to stderr when stdout is empty."""
    fake_podman.on(["podman", "logs"], stderr="err\n")
    assert srv.container_logs("c") == "err"


@pytest.mark.usefixtures("owned")
def test_exec(srv, fake_podman):
    """container_exec runs the command in an owned container."""
    fake_podman.on(["podman", "exec"], stdout="hi\n")
    assert srv.container_exec("c", ["echo", "hi"]) == "hi"
    assert fake_podman.podman_calls("exec")[0].args == [
        "exec", "c", "echo", "hi"
    ]


@pytest.mark.usefixtures("owned")
def test_exec_failure(srv, fake_podman):
    """An exec failure is returned as text."""
    fake_podman.on(["podman", "exec"], returncode=1, stderr="nope")
    assert srv.container_exec("c", ["false"]) == "Error: nope"


@pytest.mark.usefixtures("owned")
def test_exec_command_not_parsed_as_flags(srv, fake_podman):
    """Finding: `command` is spliced right after the container name.

    Everything after the name is the command for the container, so
    podman parses no flags from it (podman stops option parsing at the
    first positional). It is arbitrary in-container execution by design.
    """
    srv.container_exec("c", ["--privileged", "sh"])
    assert fake_podman.podman_calls("exec")[0].args == [
        "exec", "c", "--privileged", "sh"
    ]


@pytest.mark.usefixtures("owned")
def test_container_name_leading_dash_reaches_podman(srv, fake_podman):
    """Finding: `name` in stop/rm/logs/exec is not validated.

    A name like "--all" is placed positionally after a subcommand, so
    podman may parse it as a flag. The inspect gate is run first with the
    same string and fails for real podman, which limits the impact.
    """
    srv.container_stop("--all")
    assert fake_podman.podman_calls("stop")[0].args == ["stop", "--all"]


def test_list(srv, fake_podman):
    """container_list lists the session's containers as JSON."""
    fake_podman.on(["podman", "ps"], stdout="[]\n")
    assert srv.container_list() == "[]"
    (c,) = fake_podman.podman_calls("ps")
    assert c.args == [
        "ps", "-a", "--filter", f"label={LABEL}",
        "--format", "json",
    ]


def test_list_error(srv, fake_podman):
    """A list error is returned as text."""
    fake_podman.on(["podman", "ps"], returncode=1, stderr="x")
    assert srv.container_list() == "Error: x"
