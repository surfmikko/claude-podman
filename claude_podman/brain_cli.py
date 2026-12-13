"""`brain` and `lobe`: host-side git helpers for the brain (issue/brain.md).

They are the only code that clones, fetches or pushes. The sandbox can
edit the clones and use git locally, so before every operation the
repo's `.git/config` is rewritten from a whitelist plus the URL from
`brain.yaml`: a clone cannot add hooks, filters, remotes or other
configuration that would run code or redirect a push on the host.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

import yaml

from claude_podman import brain

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_URL = re.compile(r"[^\s\x00-\x1f-][^\s\x00-\x1f]*\Z")
_KEEP = {
    "core.repositoryformatversion", "core.filemode", "core.bare",
    "core.logallrefupdates", "core.ignorecase", "core.precomposeunicode",
    "core.symlinks",
}
_VALUE = re.compile(r"(true|false|\d+)\Z")
_SAFE = [
    "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
    "-c", "protocol.ext.allow=never",
]
_NOT_PUSHED = ["--branches", "--not", "--remotes=origin"]


class Fail(Exception):
    """A user-facing error."""


def _git(
    cwd: Path, *args: str, check: bool = True
) -> str:
    r = subprocess.run(
        ["git", *_SAFE, *args],
        cwd=cwd, capture_output=True, text=True, check=False,
    )
    if check and r.returncode:
        raise Fail(f"git {args[0]} in {cwd.name}: {r.stderr.strip()}")
    return r.stdout


def _valid_name(name: str) -> str:
    if not _NAME.match(name):
        raise Fail(f"invalid name '{name}'")
    return name


def _valid_url(url: str) -> str:
    if not _URL.match(url):
        raise Fail(f"invalid repository URL '{url}'")
    return url


def _harden(repo: Path, url: str) -> None:
    git_dir = repo / ".git"
    if git_dir.is_symlink() or not git_dir.is_dir():
        raise Fail(f"{repo} is not a git repository")
    config = git_dir / "config"
    listed = subprocess.run(
        ["git", "config", "--file", str(config), "--list"],
        capture_output=True, text=True, check=False,
    ).stdout
    lines = ["[core]"]
    for line in listed.splitlines():
        key, _, value = line.partition("=")
        if key in _KEEP and _VALUE.match(value):
            lines.append(f"\t{key.split('.', 1)[1]} = {value}")
    if url:
        lines += [
            '[remote "origin"]',
            f"\turl = {json.dumps(_valid_url(url), ensure_ascii=False)}",
            "\tfetch = +refs/heads/*:refs/remotes/origin/*",
        ]
    config.write_text("\n".join(lines) + "\n")


def _clone(url: str, dest: Path) -> None:
    r = subprocess.run(
        ["git", *_SAFE, "clone", "--quiet", "--no-recurse-submodules",
         "--", _valid_url(url), str(dest)],
        check=False,
    )
    if r.returncode:
        raise Fail(f"clone of {url} failed")
    _harden(dest, url)


def _branch(repo: Path) -> str:
    return _git(repo, "symbolic-ref", "--short", "-q", "HEAD",
                check=False).strip()


def _count(repo: Path, *args: str) -> int:
    out = _git(repo, "rev-list", "--count", *args, check=False).strip()
    return int(out) if out.isdigit() else 0


def _remotes(data: dict) -> dict[str, str]:
    remote = data.get("remote") or {}
    if not isinstance(remote, dict):
        raise Fail("brain.yaml: 'remote' must be a mapping")
    return {_valid_name(str(n)): str(u or "") for n, u in remote.items()}


def _load() -> dict:
    try:
        return brain.load(brain.BRAIN_DIR)
    except brain.BrainError as e:
        raise Fail(str(e)) from e


def _repos(data: dict) -> list[tuple[str, Path, str]]:
    """The brain repo, then each cloned lobe: (label, path, URL)."""
    found = [("brain", brain.BRAIN_DIR, str(data.get("origin") or ""))]
    for name, url in _remotes(data).items():
        path = brain.BRAIN_DIR / "remote" / name
        if path.is_dir() and not path.is_symlink():
            found.append((f"remote/{name}", path, url))
    return found


def _lobe(data: dict, name: str) -> tuple[str, Path, str]:
    for repo in _repos(data):
        if repo[0] == f"remote/{name}":
            return repo
    raise Fail(f"no cloned lobe '{name}'")


def _sync(label: str, repo: Path, url: str) -> None:
    if not url:
        print(f"{label}: no URL, skipped")
        return
    _harden(repo, url)
    _git(repo, "fetch", "--quiet", "--no-recurse-submodules", "origin")
    branch = _branch(repo)
    remote = f"refs/remotes/origin/{branch}"
    if not branch or not _git(
        repo, "rev-parse", "-q", "--verify", remote, check=False
    ).strip():
        print(f"{label}: nothing to update")
        return
    incoming = _git(repo, "log", "--oneline", f"HEAD..{remote}").strip()
    if not incoming:
        print(f"{label}: up to date")
        return
    print(f"{label}: incoming\n{incoming}")
    forward = not subprocess.run(
        ["git", *_SAFE, "merge-base", "--is-ancestor", "HEAD", remote],
        cwd=repo, check=False,
    ).returncode
    try:
        _git(repo, *(["merge", "--ff-only"] if forward else ["rebase"]),
             remote)
    except Fail as e:
        raise Fail(f"{e}; resolve it in {repo}") from e


def _confirm(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _push(label: str, repo: Path, url: str) -> None:
    if not url:
        raise Fail(f"{label} has no URL in brain.yaml")
    _harden(repo, url)
    branch = _branch(repo)
    if not branch:
        raise Fail(f"{label}: detached HEAD, check out a branch")
    pending = ["HEAD", "--not", "--remotes=origin"]
    if not _count(repo, *pending):
        print(f"{label}: nothing to push")
        return
    print(_git(repo, "log", "--stat", "--format=%h %an: %s", *pending))
    if label == "brain":
        outside = {
            f for f in _git(repo, "log", "--name-only", "--format=",
                            *pending).split()
            if not f.startswith("local/")
        }
        if outside:
            print("WARNING: outside local/: " + ", ".join(sorted(outside)))
    if not _confirm(f"Push {branch} of {label} to {url}?"):
        print("not pushed")
        return
    _git(repo, "push", "origin", f"refs/heads/{branch}:refs/heads/{branch}")
    print(f"{label}: pushed {branch}")


def _status() -> None:
    quiet = True
    for label, repo, url in _repos(_load()):
        _harden(repo, url)
        changed = len(_git(repo, "status", "--porcelain").splitlines())
        unpushed = _count(repo, *_NOT_PUSHED) if url else 0
        if changed or unpushed:
            quiet = False
            print(f"{label}: {_branch(repo) or 'detached'}, "
                  f"{changed} uncommitted, {unpushed} unpushed")
    if quiet:
        print("clean")


def _describe(lobe: Path) -> str:
    """One line from the lobe's `lobe.yaml`; page text is data."""
    try:
        meta = yaml.safe_load((lobe / "lobe.yaml").read_text())
    except (OSError, yaml.YAMLError):
        return ""
    text = meta.get("description") if isinstance(meta, dict) else None
    return " ".join(str(text or "").split())[:200]


_INDEX_HEAD = """# Brain index

Generated by `brain index` from `brain.yaml` and each lobe's
`lobe.yaml`; edit those, not this file.

Lobes in rank order: when they disagree, the first that answers wins.
Open a lobe's `index.md` for its pages, `log.md` for what changed.
Start with `local/rules/`: the user's own rulings.

"""


def _write_index(data: dict) -> None:
    root = brain.BRAIN_DIR
    rows = [("local", "local", _describe(root / "local")
             or "Your own pages, committed with the brain.")]
    for name in _remotes(data):
        about = _describe(root / "remote" / name) or "(no description)"
        rows.append((name, f"remote/{name}", about))
    lines = [
        f"- [{name}]({path}/index.md): {about}"
        for name, path, about in rows
    ]
    (root / "index.md").write_text(_INDEX_HEAD + "\n".join(lines) + "\n")


def _brain_init() -> None:
    root = brain.BRAIN_DIR
    if (root / ".git").exists():
        raise Fail(f"{root} is already a brain")
    (root / "local" / "rules").mkdir(parents=True, exist_ok=True)
    (root / "local" / "rules" / "README.md").write_text("# Rules\n")
    _lobe_files(root / "local", "Your own pages, committed with the brain.")
    (root / ".gitignore").write_text("remote/\ncache/\n")
    brain.save(root, {"remote": {}, "sets": {}, "projects": {}})
    _write_index({})
    _git(root, "init", "--quiet", "-b", "main")
    _harden(root, "")
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "Create the brain")
    print(f"created {root}")


def _lobe_files(path: Path, about: str) -> None:
    """The self-documenting files every lobe starts with."""
    (path / "lobe.yaml").write_text(
        f"description: {json.dumps(about)}\n"
    )
    (path / "index.md").write_text(
        "# Index\n\nOne line per page: a link and its description.\n"
    )
    (path / "log.md").write_text("# Log\n\nNewest last.\n")


def _brain_clone(url: str) -> None:
    root = brain.BRAIN_DIR
    if root.exists() and any(root.iterdir()):
        raise Fail(f"{root} exists and is not empty")
    root.parent.mkdir(parents=True, exist_ok=True)
    _clone(url, root)
    data = _load()
    if not data.get("origin"):
        # Later operations rebuild the remote from brain.yaml.
        data["origin"] = url
        brain.save(root, data)
    for name, lobe_url in _remotes(data).items():
        if lobe_url:
            print(f"cloning {name}")
            _clone(lobe_url, root / "remote" / name)


def _brain_fetch() -> None:
    data = _load()
    for name, url in _remotes(data).items():
        path = brain.BRAIN_DIR / "remote" / name
        if url and not path.exists():
            print(f"cloning {name}")
            _clone(url, path)
    for repo in _repos(data):
        _sync(*repo)


def _add_remote(name: str, url: str) -> None:
    data = _load()
    remote = _remotes(data)
    if name in remote:
        raise Fail(f"lobe '{name}' is already listed in brain.yaml")
    data["remote"] = {**remote, name: url}
    brain.save(brain.BRAIN_DIR, data)
    _write_index(data)


def _lobe_path(name: str) -> Path:
    path = brain.BRAIN_DIR / "remote" / _valid_name(name)
    if path.exists():
        raise Fail(f"{path} already exists")
    return path


def _lobe_init(name: str) -> None:
    path = _lobe_path(name)
    path.mkdir(parents=True)
    _git(path, "init", "--quiet", "-b", "main")
    _harden(path, "")
    _lobe_files(path, "")
    _git(path, "add", "-A")
    _git(path, "commit", "--quiet", "-m", "Create the lobe")
    _add_remote(name, "")
    print(f"created {path}")


def _lobe_clone(url: str, name: Optional[str]) -> None:
    if name is None:
        name = re.split(r"[/:]", url.rstrip("/"))[-1].removesuffix(".git")
    path = _lobe_path(name)
    _clone(url, path)
    _add_remote(name, url)
    print(f"cloned {name}")


def _lobe_diff(repo: Path, url: str) -> None:
    _harden(repo, url)
    print(_git(repo, "status", "--short", "--branch"), end="")
    unpushed = _git(repo, "log", "--oneline", *_NOT_PUSHED).strip()
    if unpushed:
        print(f"unpushed:\n{unpushed}")
    print(_git(repo, "diff", "HEAD", "--no-ext-diff", "--no-textconv",
               check=False), end="")


def _lobe_commit(repo: Path, url: str, rest: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="lobe commit")
    parser.add_argument("-m", "--message", required=True)
    parser.add_argument("-b", "--branch", help="create and switch to it")
    args = parser.parse_args(rest)
    _harden(repo, url)
    if args.branch:
        _git(repo, "switch", "--quiet", "-c", args.branch)
    _git(repo, "add", "-A")
    _git(repo, "commit", "--quiet", "-m", args.message)
    print(f"committed on {_branch(repo)}")


_LOBE_OPS = {"init", "clone", "fetch", "diff", "commit", "push"}


def _cwd_lobe() -> str:
    cwd = Path.cwd().resolve()
    root = (brain.BRAIN_DIR / "remote").resolve()
    if root in cwd.parents:
        return cwd.relative_to(root).parts[0]
    raise Fail("name the lobe, or run inside one")


def _lobe_main(argv: list[str]) -> None:
    usage = "usage: lobe init|clone ... | lobe [name] fetch|diff|commit|push"
    if not argv:
        raise Fail(usage)
    if argv[0] == "init" and len(argv) == 2:
        return _lobe_init(argv[1])
    if argv[0] == "clone" and len(argv) in (2, 3):
        return _lobe_clone(argv[1], argv[2] if len(argv) == 3 else None)
    name, rest = (_cwd_lobe(), argv) if argv[0] in _LOBE_OPS else (
        argv[0], argv[1:]
    )
    if not rest or rest[0] not in _LOBE_OPS - {"init", "clone"}:
        raise Fail(usage)
    label, repo, url = _lobe(_load(), name)
    ops: dict[str, Callable[[], None]] = {
        "fetch": lambda: _sync(label, repo, url),
        "diff": lambda: _lobe_diff(repo, url),
        "commit": lambda: _lobe_commit(repo, url, rest[1:]),
        "push": lambda: _push(label, repo, url),
    }
    return ops[rest[0]]()


def _run(main: Callable[[], None]) -> None:
    try:
        main()
    except Fail as e:
        sys.exit(f"error: {e}")


def brain_main(argv: Optional[list[str]] = None) -> None:
    """Entry point of `brain`."""
    parser = argparse.ArgumentParser(
        prog="brain", description="Manage the brain repo and its lobes"
    )
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("init", help="create the brain repo")
    clone = sub.add_parser("clone", help="clone a brain and its lobes")
    clone.add_argument("repo")
    sub.add_parser("fetch", help="update the brain and every lobe")
    sub.add_parser("index", help="regenerate index.md from the lobes")
    sub.add_parser("status", help="list lobes with changes")
    sub.add_parser("push", help="push the brain repo after review")
    args = parser.parse_args(argv)
    actions: dict[str, Callable[[], None]] = {
        "init": _brain_init,
        "clone": lambda: _brain_clone(args.repo),
        "fetch": _brain_fetch,
        "index": lambda: _write_index(_load()),
        "status": _status,
        "push": lambda: _push(*_repos(_load())[0]),
    }
    _run(actions[args.op])


def lobe_main(argv: Optional[list[str]] = None) -> None:
    """Entry point of `lobe`."""
    _run(lambda: _lobe_main(
        list(sys.argv[1:] if argv is None else argv)
    ))
