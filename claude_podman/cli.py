import argparse
import io
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import types
import uuid
from pathlib import Path
from typing import Optional

from claude_podman import SESSION_LABEL_KEY, SESSION_IMAGE_PREFIX, brain
from claude_podman.__version__ import __version__

IMAGE_BASE = "claude-podman"
DEFAULT_TYPE = "base"
_CACHE_ROOT = Path(
    os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache"))
) / "claude-podman"
_PKG_DIR = Path(__file__).parent
_AGENTS_DIR = _PKG_DIR / "agents"
_COMMANDS_DIR = _PKG_DIR / "commands"
_IMAGES_DIR = _PKG_DIR / "images"
_SANDBOX_RULES = _PKG_DIR / "sandbox-rules.md"
_BRAIN_SKILL = _PKG_DIR / "brain-skill.md"
_BRAIN_CURATOR = _PKG_DIR / "brain-curator.md"
_STATUSLINE = _PKG_DIR / "statusline.sh"
_AUTH_DIR = _CACHE_ROOT / "auth"
_TOKEN_FILE = _AUTH_DIR / "token"
# The container's `claude` user; owner of the files copied in.
_CONTAINER_UID = 1000
_CONTAINER_HOME = "/home/claude"

def _wait_for_podman_ready(timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            r = subprocess.run(
                ["podman", "info"], capture_output=True, timeout=10
            )
        except subprocess.TimeoutExpired:
            r = types.SimpleNamespace(returncode=1)
        if r.returncode == 0:
            return True
        time.sleep(1)
    return False


# Podman's own default (2 GB) OOM-kills sessions: one Claude is ~400 MB
# and tests add more, all sharing the VM.
_DEFAULT_MACHINE_MB = 8192
_WARN_BELOW_MB = 4096


def _parse_memory(value: str) -> int:
    """MiB from `8192`, `8192m` or `8g`."""
    m = re.fullmatch(r"(\d+)([mg]?)", value.strip().lower())
    if not m or int(m[1]) <= 0:
        raise argparse.ArgumentTypeError(
            f"invalid memory size {value!r} (use e.g. 8192, 8192m, 8g)"
        )
    return int(m[1]) * (1024 if m[2] == "g" else 1)


def _machine_memory_mb(name: str) -> Optional[int]:
    r = subprocess.run(
        ["podman", "machine", "inspect", name],
        capture_output=True, text=True,
    )
    try:
        return int(json.loads(r.stdout)[0]["Resources"]["Memory"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def _warn_low_memory(name: str, wanted_mb: Optional[int]) -> None:
    have = _machine_memory_mb(name)
    need = wanted_mb or _WARN_BELOW_MB
    if have is None or have >= need:
        return
    print(
        f"warning: Podman machine '{name}' has {have} MB; sessions "
        f"share it and get OOM-killed (exit 137) when it runs out. "
        f"To resize (stops running containers):\n"
        f"  podman machine stop && podman machine set --memory "
        f"{max(need, _DEFAULT_MACHINE_MB)} && podman machine start",
        file=sys.stderr,
        flush=True,
    )


# Firmware updater and disk automounter: useless in a headless VM that
# only runs containers (about 95 MB resident).
_MACHINE_UNITS = ["fwupd.service", "udisks2.service"]


def _trim_machine() -> None:
    r = subprocess.run(
        ["podman", "machine", "ssh", "sudo", "systemctl", "mask", "--now",
         *_MACHINE_UNITS],
        capture_output=True, text=True,
    )
    if r.returncode:
        # Only saves memory, so never fatal.
        print(
            "warning: could not disable unused machine services: "
            f"{(r.stderr or r.stdout).strip()}",
            file=sys.stderr,
        )


def _ensure_podman(memory_mb: Optional[int] = None) -> None:
    try:
        r = subprocess.run(
            ["podman", "info"], capture_output=True, timeout=10
        )
    except FileNotFoundError:
        sys.exit("error: podman not found — install Podman 4.1+")
    except subprocess.TimeoutExpired:
        r = types.SimpleNamespace(returncode=1)
    ok = r.returncode == 0

    r = subprocess.run(
        ["podman", "machine", "list", "--format", "json"],
        capture_output=True, text=True,
    )
    machines = (
        json.loads(r.stdout)
        if r.returncode == 0 and r.stdout.strip()
        else []
    )

    if not machines:
        if ok:  # Linux: no machine, containers run on the host
            return
        mb = memory_mb or _DEFAULT_MACHINE_MB
        print(f"Initializing Podman machine ({mb} MB)...", flush=True)
        subprocess.run(
            ["podman", "machine", "init", "--memory", str(mb)], check=True
        )
        subprocess.run(["podman", "machine", "start"], check=True)
        _trim_machine()
    else:
        # "Default" marks the machine `podman machine start` (no name)
        # would target; fall back to the first entry if none is
        # marked, which matches Podman's own behavior.
        default = next(
            (m for m in machines if m.get("Default")), machines[0]
        )
        name = default.get("Name", "podman-machine-default")
        # `podman machine list` may suffix the default with "*".
        name = name.rstrip("*")
        _warn_low_memory(name, memory_mb)
        if default.get("Running", False):
            return
        print(f"Starting Podman machine '{name}'...", flush=True)
        subprocess.run(["podman", "machine", "start", name], check=True)

    if not _wait_for_podman_ready():
        sys.exit("error: Podman machine did not become ready in time")


def _image_types() -> list[str]:
    return sorted(
        p.name.removesuffix(".Containerfile")
        for p in _IMAGES_DIR.glob("*.Containerfile")
    )


def _image_name(image_type: str) -> str:
    if image_type == DEFAULT_TYPE:
        return IMAGE_BASE
    return f"{IMAGE_BASE}-{image_type}"


def _image_exists(image_type: str) -> bool:
    r = subprocess.run(
        ["podman", "image", "exists", _image_name(image_type)],
        capture_output=True,
    )
    return r.returncode == 0


def _build(image_type: str, no_cache: bool = False) -> None:
    # Claude Code is installed in the base image, so every other type
    # builds on top of it and needs it present (or refreshed for
    # --update).
    if image_type != DEFAULT_TYPE and (
        no_cache or not _image_exists(DEFAULT_TYPE)
    ):
        _build(DEFAULT_TYPE, no_cache)
    cmd = [
        "podman", "build",
        "-t", _image_name(image_type),
        "-f", str(_IMAGES_DIR / f"{image_type}.Containerfile"),
        "--build-arg", f"BASE={IMAGE_BASE}",
    ]
    if no_cache:
        cmd.append("--no-cache")
    cmd.append(str(_PKG_DIR))
    subprocess.run(cmd, check=True)
    # The multi-stage git build leaves a large dangling image behind.
    subprocess.run(
        ["podman", "image", "prune", "-f"], capture_output=True, check=False
    )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def _wait_for_port(port: int, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def _cleanup_session(session_id: str):
    subprocess.run(
        [
            "podman", "rm", "-f",
            "--filter",
            f"label={SESSION_LABEL_KEY}={session_id}",
        ],
        capture_output=True,
    )
    r = subprocess.run(
        [
            "podman", "images",
            "--filter", f"reference={SESSION_IMAGE_PREFIX}{session_id}*",
            "--format", "{{.ID}}",
        ],
        capture_output=True, text=True,
    )
    ids = r.stdout.split()
    if ids:
        subprocess.run(
            ["podman", "rmi", "-f", *ids], capture_output=True
        )


def _stale_sessions() -> set[str]:
    """Session IDs with leftover containers or images and no live session.

    A live session always has its `claude-<id>` container (removed in
    `_run`'s finally); a killed CLI never got to clean up.
    """
    ids: set[str] = set()
    r = subprocess.run(
        [
            "podman", "ps", "-a", "--filter", f"label={SESSION_LABEL_KEY}",
            "--format", f'{{{{index .Labels "{SESSION_LABEL_KEY}"}}}}',
        ],
        capture_output=True, text=True, check=False,
    )
    ids.update(r.stdout.split())
    r = subprocess.run(
        [
            "podman", "images",
            "--filter", f"reference={SESSION_IMAGE_PREFIX}*",
            "--format", "{{.Repository}}",
        ],
        capture_output=True, text=True, check=False,
    )
    ids.update(
        repo.rsplit("/", 1)[-1].removeprefix(SESSION_IMAGE_PREFIX)
        for repo in r.stdout.split()
    )
    return {
        i for i in ids
        if subprocess.run(
            ["podman", "container", "exists", f"claude-{i}"],
            capture_output=True, check=False,
        ).returncode
    }


def _reclaim_machine() -> None:
    """Return freed space to the host: the VM disk is a sparse file."""
    r = subprocess.run(
        ["podman", "machine", "list", "--format", "json"],
        capture_output=True, text=True, check=False,
    )
    if r.returncode or not r.stdout.strip() or r.stdout.strip() == "[]":
        return  # Linux without a machine: freed space is already free
    subprocess.run(
        ["podman", "machine", "ssh", "sudo", "fstrim", "-a"],
        capture_output=True, check=False,
    )


def _sweep_stale() -> None:
    stale = _stale_sessions()
    for session_id in stale:
        _cleanup_session(session_id)
    if stale:
        print(
            f"Removed leftovers of {len(stale)} dead session(s).",
            flush=True,
        )
    _reclaim_machine()


def _start_mcp_server(
    session_id: str, port: int, project_dir: Path, token: str
) -> tuple[subprocess.Popen, Path]:
    env = {
        **os.environ,
        "CLAUDE_PODMAN_SESSION": session_id,
        "CLAUDE_PODMAN_PROJECT_DIR": str(project_dir),
        "CLAUDE_PODMAN_TOKEN": token,
        "MCP_PORT": str(port),
        "MCP_HOST": "0.0.0.0",
    }
    fd, log_path = tempfile.mkstemp(prefix="claude-podman-mcp-")
    log = os.fdopen(fd, "w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "mcp_podman.server"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    return proc, Path(log_path)


def _claude_config(
    mcp: Optional[tuple[int, str]], workdir: str = "/project"
) -> str:
    config = {
        # Skips the first-launch wizard (theme picker, trust dialog,
        # login screen), which otherwise runs unconditionally whenever
        # this is unset/false, regardless of settings.json/projects
        # below or a CLAUDE_CODE_OAUTH_TOKEN already being valid.
        "hasCompletedOnboarding": True,
        # "/project" is the fixed mount point inside the container
        # (see _run), not the host path — always safe to pre-trust.
        "projects": {
            "/project": {"hasTrustDialogAccepted": True},
            workdir: {"hasTrustDialogAccepted": True},
        },
        "mcpServers": {},
    }
    if mcp:
        port, token = mcp
        config["mcpServers"]["podman"] = {
            "type": "http",
            "url": f"http://host.containers.internal:{port}/mcp",
            "headers": {"Authorization": f"Bearer {token}"},
        }
    return json.dumps(config, indent=2)


# Subagent task output and scratch files pile up in the container's
# writable layer (the machine disk). Only container-local /tmp is
# touched, never /project. Old files only: a running subagent's
# output must survive.
_CLEAN_TMP = (
    "find /tmp/claude-* -type f -mmin +120 -delete 2>/dev/null; true"
)


def _settings() -> str:
    settings = {
        "theme": "dark",
        "skipDangerousModePermissionPrompt": True,
        "autoCompactEnabled": False,
        "idleCompaction": False,
        "awaySummaryEnabled": False,
        "outputStyle": "Concise",
        "permissions": {"defaultMode": "dontAsk"},
        "worktree": {"baseRef": "fresh"},
        "dialogExpiry": "never",
        "pluginConfigs": {
            "cc-plugin-agents-md@builtin": {
                "options": {"instructionFiles": "claude-md-or-agents-md"},
            },
        },
        "editorMode": "normal",
        "preferredNotifChannel": "auto",
        "terminalProgressBarEnabled": False,
        "remoteControlAtStartup": False,
        "crossSessionInbound": "accept",
        "attribution": {"commit": "", "pr": ""},
        "hooks": {
            event: [{"hooks": [{"type": "command", "command": _CLEAN_TMP}]}]
            for event in ("SubagentStop", "Stop")
        },
    }
    return json.dumps(settings, indent=2)


# Relative path -> (content, mode) for files copied into the container.
_Files = dict[str, tuple[bytes, int]]


def _text(content: str, mode: int = 0o644) -> tuple[bytes, int]:
    return content.encode(), mode


def _file(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), path.stat().st_mode & 0o777


def _dir_files(src_dir: Path, dst_name: str) -> _Files:
    if not src_dir.is_dir():
        return {}
    return {
        f"{dst_name}/{src.name}": _file(src)
        for src in sorted(src_dir.glob("*.md"))
    }


def _home_tar(files: _Files) -> bytes:
    """Tar stream for `podman cp - <name>:/home/claude`."""
    buf = io.BytesIO()
    dirs: set[str] = set()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, (data, mode) in files.items():
            # Explicit entries, or implicit parents would be root-owned.
            for parent in reversed(list(Path(name).parents)[:-1]):
                if str(parent) not in dirs:
                    dirs.add(str(parent))
                    d = tarfile.TarInfo(str(parent))
                    d.type = tarfile.DIRTYPE
                    d.mode = 0o755
                    d.uid = d.gid = _CONTAINER_UID
                    tar.addfile(d)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.uid = info.gid = _CONTAINER_UID
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _podman_checked(
    args: list[str], what: str, input: Optional[bytes] = None
) -> None:
    r = subprocess.run(["podman", *args], input=input)
    if r.returncode:
        sys.exit(f"error: {what} failed (exit {r.returncode})")


def _login(image: str) -> None:
    print(
        "Starting container for `claude setup-token` — follow the "
        "browser (or paste-code) prompts it prints, then copy the "
        "token it gives you at the end.",
        flush=True,
    )
    subprocess.run(
        ["podman", "run", "--rm", "-it", image, "claude", "setup-token"]
    )
    token = input("Paste the token here: ").strip().strip("'\"")
    # `claude setup-token` also prints a ready-to-run
    # `export CLAUDE_CODE_OAUTH_TOKEN=...` line — accept that pasted
    # verbatim too, not just the bare token.
    name, _, value = token.partition("=")
    if name.strip().endswith("CLAUDE_CODE_OAUTH_TOKEN") and value:
        token = value.strip().strip("'\"")
    if not token:
        sys.exit("error: no token entered, nothing saved")
    _AUTH_DIR.mkdir(parents=True, exist_ok=True)
    _TOKEN_FILE.write_text(token)
    _TOKEN_FILE.chmod(0o600)
    print(
        f"Token saved to {_TOKEN_FILE} — "
        "future sessions log in automatically."
    )


def _gitconfig(project_dir: Path, with_brain: bool = False) -> str:
    # Only the identity, written to a container-local file, rather than
    # mounting ~/.gitconfig, which would expose credential helpers and
    # other host config to the sandbox.
    lines: list[str] = []
    for key, field in (("user.name", "name"), ("user.email", "email")):
        try:
            r = subprocess.run(
                ["git", "config", "--get", key],
                cwd=project_dir,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            break
        value = r.stdout.strip()
        if value:
            lines.append(f"\t{field} = {json.dumps(value)}")
    config = "[user]\n" + "\n".join(lines) + "\n" if lines else ""
    if with_brain:
        # The mounts keep the host's owner, which git may not trust.
        config += '[safe]\n\tdirectory = /brain\n\tdirectory = /brain/*\n'
    return config


_WORKTREES_DIR = ".claude/worktrees"
# Git 2.48 added relative worktree links (doc/worktrees.md).
_MIN_GIT = (2, 48)


def _git(project_dir: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *args], cwd=project_dir, capture_output=True, text=True
        )
    except FileNotFoundError:
        sys.exit("error: git not found on the host")


def _git_checked(project_dir: Path, *args: str) -> str:
    r = _git(project_dir, *args)
    if r.returncode:
        detail = (r.stderr or r.stdout).strip()
        sys.exit(f"error: git {' '.join(args)} failed: {detail}")
    return r.stdout.strip()


def _check_git_version(project_dir: Path) -> None:
    out = _git_checked(project_dir, "--version")
    m = re.search(r"(\d+)\.(\d+)", out)
    if not m or (int(m[1]), int(m[2])) < _MIN_GIT:
        need = ".".join(map(str, _MIN_GIT))
        sys.exit(
            f"error: --worktree needs git >= {need} on the host "
            f"(relative worktree links), found: {out}"
        )


def _ignore_worktrees(project_dir: Path) -> None:
    # info/exclude, not .gitignore: nothing tracked gets modified.
    exclude = project_dir / ".git" / "info" / "exclude"
    entry = f"/{_WORKTREES_DIR}/"
    existing = exclude.read_text() if exclude.exists() else ""
    if entry not in existing.splitlines():
        exclude.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not existing or existing.endswith("\n") else "\n"
        exclude.write_text(f"{existing}{sep}{entry}\n")


def _prepare_worktree(project_dir: Path, branch: str) -> str:
    """Create the worktree for `branch` if needed; return its path
    inside the container."""
    if not (project_dir / ".git").is_dir():
        sys.exit(
            f"error: {project_dir} is not the root of a git repository"
        )
    _check_git_version(project_dir)
    if _git(project_dir, "check-ref-format", "--branch", branch).returncode:
        sys.exit(f"error: invalid branch name: {branch}")

    # Before anything creates a worktree, or links come out absolute
    # and only resolve on one side of the mount.
    _git_checked(
        project_dir, "config", "worktree.useRelativePaths", "true"
    )
    _git_checked(project_dir, "worktree", "repair", "--relative-paths")
    _ignore_worktrees(project_dir)

    rel = f"{_WORKTREES_DIR}/{branch.replace('/', '-')}"
    if not (project_dir / rel).exists():
        exists = _git(
            project_dir, "show-ref", "--verify", "--quiet",
            f"refs/heads/{branch}",
        ).returncode == 0
        add = ["worktree", "add", "--relative-paths"]
        add += [rel, branch] if exists else ["-b", branch, rel]
        _git_checked(project_dir, *add)
        print(f"Created worktree {rel} on branch {branch}", flush=True)
    return f"/project/{rel}"


def _run(
    project_dir: Path,
    image: str,
    use_mcp: bool,
    worktree: Optional[str] = None,
    brain_mounts: Optional[list[str]] = None,
) -> None:
    workdir = "/project"
    if worktree:
        workdir = _prepare_worktree(project_dir, worktree)
    session_id = uuid.uuid4().hex
    mcp_proc = None
    mcp_log = None
    mcp = None

    if use_mcp:
        try:
            import mcp  # noqa: F401
        except ImportError:
            sys.exit(
                "error: --mcp-podman needs the MCP dependencies "
                "(Python 3.10+): pip install '.[mcp]'"
            )
        port = _free_port()
        token = secrets.token_hex(32)
        print(f"Starting MCP server on port {port}...", flush=True)
        mcp_proc, mcp_log = _start_mcp_server(
            session_id, port, project_dir, token
        )

        if not _wait_for_port(port):
            mcp_proc.terminate()
            output = mcp_log.read_text(errors="replace").strip()
            mcp_log.unlink(missing_ok=True)
            if output:
                print(output, file=sys.stderr)
            sys.exit("error: MCP server did not start in time")
        mcp = (port, token)

    name = f"claude-{session_id}"

    try:
        files: _Files = {
            ".claude.json": _text(_claude_config(mcp, workdir)),
            ".claude/settings.json": _text(_settings()),
            ".claude/CLAUDE.md": _text(_SANDBOX_RULES.read_text()),
            ".claude/statusline.sh": _file(_STATUSLINE),
            ".claude/project-name": _text(project_dir.name),
            **_dir_files(_AGENTS_DIR, ".claude/agents"),
            **_dir_files(_COMMANDS_DIR, ".claude/commands"),
        }
        if brain_mounts:
            # Only sessions with a brain pay for its descriptions.
            files[".claude/skills/brain/SKILL.md"] = _file(_BRAIN_SKILL)
            files[".claude/agents/brain-curator.md"] = _file(_BRAIN_CURATOR)
        if gitconfig := _gitconfig(project_dir, bool(brain_mounts)):
            files[".gitconfig"] = _text(gitconfig)

        cmd = [
            "podman", "create", "--rm", "-it", "--name", name,
            "-v", f"{project_dir}:/project",
            "--workdir", workdir,
        ]
        for spec in brain_mounts or []:
            cmd += ["-v", spec]
        if sys.platform == "linux":
            # Rootless Podman maps the container's claude user to a
            # subuid, so bind mounts owned by the host user would be
            # unreadable; SELinux would deny them as well.
            cmd += [
                "--userns=keep-id:uid=1000,gid=1000",
                "--security-opt", "label=disable",
            ]
        if mcp:
            cmd += ["--add-host=host.containers.internal:host-gateway"]

        oauth_token = _TOKEN_FILE.read_text().strip()
        # Via stdin, so the token isn't in the host process arguments.
        cmd += ["--env-file", "/dev/stdin"]

        cmd += [
            image, "claude", "--dangerously-skip-permissions",
            "--plugin-dir", "/opt/statusline-footer",
        ]

        _podman_checked(
            cmd[1:],
            "podman create",
            input=f"CLAUDE_CODE_OAUTH_TOKEN={oauth_token}\n".encode(),
        )
        _podman_checked(
            ["cp", "-", f"{name}:{_CONTAINER_HOME}"],
            "podman cp",
            input=_home_tar(files),
        )
        subprocess.run(["podman", "start", "-ai", name])
    finally:
        if mcp_proc:
            mcp_proc.terminate()
            mcp_log.unlink(missing_ok=True)
        subprocess.run(["podman", "rm", "-f", name], capture_output=True)
        _cleanup_session(session_id)


def main():
    parser = argparse.ArgumentParser(
        description="Run Claude Code in a sandboxed Podman container",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "project_dir",
        nargs="?",
        default=".",
        help="Project directory to mount (default: .)",
    )
    parser.add_argument(
        "--type",
        choices=_image_types(),
        default=DEFAULT_TYPE,
        help="Container image type (default: %(default)s)",
    )
    parser.add_argument(
        "--build",
        action="store_true",
        help="Force rebuild the container image",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help=(
            "Rebuild the container image without cache, to pull the "
            "latest Claude Code version"
        ),
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help=(
            "Log in once via `claude setup-token` and save the token for "
            "all future sessions"
        ),
    )
    parser.add_argument(
        "--mcp-podman",
        action="store_true",
        help=(
            "Start the Podman MCP server and give the sandboxed Claude "
            "its session-scoped container tools (disabled by default)"
        ),
    )
    parser.add_argument(
        "--worktree",
        metavar="BRANCH",
        help=(
            "Work in .claude/worktrees/<branch> (created if missing, "
            "on a new branch or the existing one) instead of the "
            "project root"
        ),
    )
    parser.add_argument(
        "--memory",
        type=_parse_memory,
        metavar="SIZE",
        help=(
            "Memory for the Podman machine when it is created "
            f"(e.g. 8g; default {_DEFAULT_MACHINE_MB // 1024}g). An "
            "existing machine is not resized; a warning shows how"
        ),
    )
    parser.add_argument(
        "--brain",
        metavar="SET",
        nargs="?",
        const="",
        help=(
            "Mount the brain at /brain: all of it, or only SET (a set "
            "from brain.yaml). Without the flag, only a project with a "
            "brain.yaml entry mounts its set"
        ),
    )
    args = parser.parse_args()

    project_dir = Path(args.project_dir).resolve()
    if not project_dir.is_dir():
        sys.exit(f"error: {project_dir} is not a directory")

    try:
        brain_mounts = brain.mounts(
            project_dir, args.brain or None, required=args.brain is not None
        )
    except brain.BrainError as e:
        sys.exit(f"error: {e}")

    _ensure_podman(args.memory)
    _sweep_stale()

    image_type = args.type
    image = _image_name(image_type)

    if args.build:
        _build(image_type)
        return

    if args.update:
        _build(image_type, no_cache=True)
        return

    if not _image_exists(image_type):
        _build(image_type)

    if args.login:
        _login(image)
        return

    if not _TOKEN_FILE.exists():
        _login(image)

    _run(
        project_dir, image, args.mcp_podman, args.worktree, brain_mounts
    )
