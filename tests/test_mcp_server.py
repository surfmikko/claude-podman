"""mcp_podman.server: auth, session labels, argv for each tool."""
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from conftest import MCP_SESSION, MCP_TOKEN

LABEL = f"--label=claude-podman-session={MCP_SESSION}"


@pytest.fixture
def srv(mcp_server):
    return mcp_server


@pytest.fixture
def owned(fake_podman):
    """`podman inspect` reports the session label (container is ours)."""
    fake_podman.on(["podman", "inspect"], stdout=MCP_SESSION + "\n")


@pytest.fixture
def foreign(fake_podman):
    """`podman inspect` reports no/other label."""
    fake_podman.on(["podman", "inspect"], stdout="other")


def _client(srv):
    async def ok(request):
        return PlainTextResponse("ok")

    app = srv._require_token(Starlette(routes=[Route("/", ok)]))
    return TestClient(app)


@pytest.mark.parametrize(
    "headers,status",
    [
        ({}, 401),
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": MCP_TOKEN}, 401),
        ({"Authorization": f"Bearer {MCP_TOKEN}"}, 200),
    ],
)
def test_bearer_token(srv, headers, status):
    r = _client(srv).get("/", headers=headers)
    assert r.status_code == status


def test_run_argv_and_label(srv, fake_podman):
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
        "podman", "run", "-d", f"--label={srv._SESSION_LABEL}",
        "--name", "r", "-p", "6379:6379", "-e", "A=b", "redis:7",
    ]


def test_run_volume_rewritten_to_host(srv, fake_podman, tmp_path):
    srv.container_run("redis", volumes=["/project/data:/data:ro", "d2:/x"])
    root = (tmp_path / "project").resolve()
    (c,) = fake_podman.podman_calls("run")
    vols = [c.argv[i + 1] for i, a in enumerate(c.argv) if a == "-v"]
    assert vols == [f"{root}/data:/data:ro", f"{root}/d2:/x"]


def test_run_volume_outside_project_rejected(srv, fake_podman):
    out = srv.container_run("redis", volumes=["/etc:/etc"])
    assert out.startswith("Volume source outside project")
    out = srv.container_run("redis", volumes=["../x:/x"])
    assert out.startswith("Volume source outside project")
    assert not fake_podman.podman_calls("run")


def test_run_image_allowlist(srv, fake_podman):
    for img in ["evil", "quay.io/redis", "localhost/redis", "x:5000/redis"]:
        assert srv.container_run(img).startswith("Image not in allowlist")
    assert not fake_podman.podman_calls("run")
    srv.container_run(f"{srv._SESSION_REPO}:latest")
    assert len(fake_podman.podman_calls("run")) == 1


def test_run_error_returned(srv, fake_podman):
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
    argv = c.argv
    assert argv[argv.index("--name") + 1] == "--privileged"
    assert argv[argv.index("-p") + 1] == "--privileged"
    assert argv[argv.index("-e") + 1] == "--privileged=1"
    assert "--privileged" not in argv[: argv.index("--name")]
    # Image is the final positional; no extra flags follow it.
    assert argv[-1] == "redis"
    # Extra -v mounts are only possible through `volumes`, which are
    # confined to the project root.
    assert "-v" not in argv


def test_run_volume_option_string_not_validated(srv, fake_podman):
    """Finding: only the volume source is validated; options pass."""
    srv.container_run("redis", volumes=["data:/data:rw,suid,dev"])
    (c,) = fake_podman.podman_calls("run")
    assert c.argv[-2].endswith(":/data:rw,suid,dev")


def test_build_argv_and_label(srv, fake_podman, tmp_path):
    root = (tmp_path / "project").resolve()
    (root / "sub").mkdir()
    (root / "sub" / "Containerfile").write_text("FROM debian\n")
    out = srv.container_build("sub", "sub/Containerfile", tag="t")
    assert out == f"Built {srv._SESSION_REPO}:t"
    (c,) = fake_podman.podman_calls("build")
    assert c.argv == [
        "podman", "build", "-t", f"{srv._SESSION_REPO}:t",
        f"--label={srv._SESSION_LABEL}",
        "-f", str(root / "sub" / "Containerfile"), str(root / "sub"),
    ]


def test_build_default_context(srv, fake_podman, tmp_path):
    srv.container_build()
    (c,) = fake_podman.podman_calls("build")
    assert c.argv[-1] == str((tmp_path / "project").resolve())
    assert "-f" not in c.argv


def test_build_rejects_outside_project(srv, fake_podman, tmp_path):
    assert "outside project" in srv.container_build("/etc")
    assert "outside project" in srv.container_build("..")
    (tmp_path / "evil").write_text("x")
    out = srv.container_build(".", containerfile="../evil")
    assert out.startswith("Containerfile outside project")
    assert not fake_podman.podman_calls("build")


def test_build_error(srv, fake_podman):
    fake_podman.on(["podman", "build"], returncode=1, stderr="bad")
    assert srv.container_build() == "Error: bad"


@pytest.mark.parametrize(
    "call,verb",
    [
        (lambda s: s.container_stop("c"), "stop"),
        (lambda s: s.container_remove("c"), "rm"),
        (lambda s: s.container_logs("c"), "logs"),
        (lambda s: s.container_exec("c", ["ls"]), "exec"),
    ],
)
def test_foreign_container_refused(srv, fake_podman, foreign, call, verb):
    assert call(srv) == "Not a session container: c"
    assert not fake_podman.podman_calls(verb)


@pytest.mark.parametrize(
    "call,verb",
    [
        (lambda s: s.container_stop("c"), "stop"),
        (lambda s: s.container_remove("c"), "rm"),
        (lambda s: s.container_logs("c"), "logs"),
        (lambda s: s.container_exec("c", ["ls"]), "exec"),
    ],
)
def test_missing_container_refused(srv, fake_podman, call, verb):
    fake_podman.on(["podman", "inspect"], returncode=125, stderr="no such")
    assert call(srv) == "Not a session container: c"
    assert not fake_podman.podman_calls(verb)


def test_inspect_checks_label_key(srv, fake_podman, owned):
    srv.container_stop("c")
    (c,) = fake_podman.podman_calls("inspect")
    assert c.args[:2] == ["inspect", "c"]
    assert "claude-podman-session" in c.args[-1]


def test_stop(srv, fake_podman, owned):
    fake_podman.on(["podman", "stop"], stdout="c\n")
    assert srv.container_stop("c") == "c"
    assert fake_podman.podman_calls("stop")[0].args == ["stop", "c"]


def test_remove(srv, fake_podman, owned):
    srv.container_remove("c")
    srv.container_remove("c", force=True)
    rm = fake_podman.podman_calls("rm")
    assert [c.args for c in rm] == [["rm", "c"], ["rm", "-f", "c"]]


def test_logs(srv, fake_podman, owned):
    fake_podman.on(["podman", "logs"], stdout="line\n")
    assert srv.container_logs("c", tail=5) == "line"
    assert fake_podman.podman_calls("logs")[0].args == [
        "logs", "--tail", "5", "c"
    ]


def test_logs_falls_back_to_stderr(srv, fake_podman, owned):
    fake_podman.on(["podman", "logs"], stderr="err\n")
    assert srv.container_logs("c") == "err"


def test_exec(srv, fake_podman, owned):
    fake_podman.on(["podman", "exec"], stdout="hi\n")
    assert srv.container_exec("c", ["echo", "hi"]) == "hi"
    assert fake_podman.podman_calls("exec")[0].args == [
        "exec", "c", "echo", "hi"
    ]


def test_exec_failure(srv, fake_podman, owned):
    fake_podman.on(["podman", "exec"], returncode=1, stderr="nope")
    assert srv.container_exec("c", ["false"]) == "Error: nope"


def test_exec_command_not_parsed_as_flags(srv, fake_podman, owned):
    """Finding: `command` is spliced right after the container name.

    Everything after the name is the command for the container, so
    podman parses no flags from it (podman stops option parsing at the
    first positional). It is arbitrary in-container execution by design.
    """
    srv.container_exec("c", ["--privileged", "sh"])
    assert fake_podman.podman_calls("exec")[0].args == [
        "exec", "c", "--privileged", "sh"
    ]


def test_container_name_leading_dash_reaches_podman(
    srv, fake_podman, owned
):
    """Finding: `name` in stop/rm/logs/exec is not validated.

    A name like "--all" is placed positionally after a subcommand, so
    podman may parse it as a flag. The inspect gate is run first with the
    same string and fails for real podman, which limits the impact.
    """
    srv.container_stop("--all")
    assert fake_podman.podman_calls("stop")[0].args == ["stop", "--all"]


def test_list(srv, fake_podman):
    fake_podman.on(["podman", "ps"], stdout="[]\n")
    assert srv.container_list() == "[]"
    (c,) = fake_podman.podman_calls("ps")
    assert c.args == [
        "ps", "-a", "--filter", f"label={srv._SESSION_LABEL}",
        "--format", "json",
    ]


def test_list_error(srv, fake_podman):
    fake_podman.on(["podman", "ps"], returncode=1, stderr="x")
    assert srv.container_list() == "Error: x"
