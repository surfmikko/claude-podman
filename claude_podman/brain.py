"""Resolve which parts of the host's brain a session mounts.

The brain layout and `brain.yaml` are specified in `issue/brain.md`.
Mounting is bind mounts only: no copying, indexing or git at start-up.
"""
from pathlib import Path
from typing import Optional

import yaml

BRAIN_DIR = Path.home() / "scratch" / "brain"
CONTAINER_BRAIN = "/brain"


class BrainError(Exception):
    """The brain configuration cannot be mounted."""


def load(brain_dir: Path) -> dict:
    """Parse `brain.yaml`."""
    path = brain_dir / "brain.yaml"
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise BrainError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict):
        raise BrainError(f"{path} must be a mapping")
    return data


def save(brain_dir: Path, data: dict) -> None:
    """Write `brain.yaml`; comments in an edited file are not kept."""
    text = yaml.safe_dump(data, sort_keys=False)
    (brain_dir / "brain.yaml").write_text(text)


def _mapping(data: dict, key: str) -> dict:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        raise BrainError(f"brain.yaml: '{key}' must be a mapping")
    return value


def _expand(name: str, sets: dict, seen: set[str]) -> list[str]:
    """Lobe names of a set, nested sets expanded in place, first wins."""
    if name in seen:
        raise BrainError(f"brain.yaml: set '{name}' contains itself")
    members = sets.get(name)
    if not isinstance(members, list):
        raise BrainError(f"brain.yaml: no set '{name}'")
    lobes: list[str] = []
    for member in members:
        found = (
            _expand(member, sets, seen | {name})
            if member in sets else [member]
        )
        lobes += [lobe for lobe in found if lobe not in lobes]
    return lobes


def _set_name(
    data: dict, project_dir: Path, override: Optional[str]
) -> Optional[str]:
    if override:
        return override
    entry = _mapping(data, "projects").get(str(project_dir))
    if entry is None:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("use"), str):
        raise BrainError(f"brain.yaml: project {project_dir} needs 'use'")
    return entry["use"]


def _real_dir(path: Path, what: str) -> Path:
    if path.is_symlink() or not path.is_dir():
        raise BrainError(f"{what}: {path} is not a real directory")
    return path


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _lobe_names(name: Optional[str], data: dict, remote: dict) -> list[str]:
    """Remote lobes to mount: all of them, or those the set names."""
    if name is None:
        return list(remote)
    # A set may also name `local/<folder>`; the whole local lobe is
    # mounted, since its .git covers all of it.
    lobes = [
        lobe for lobe in _expand(name, _mapping(data, "sets"), set())
        if not lobe.startswith("local/")
    ]
    for lobe in lobes:
        if lobe not in remote:
            raise BrainError(f"brain.yaml: set '{name}' names unknown {lobe}")
    return lobes


def _repo_specs(brain_dir: Path) -> list[str]:
    """The brain repo's own pieces: .git, config, map and local lobe."""
    specs = [
        f"{_real_dir(brain_dir / '.git', 'brain repo')}"
        f":{CONTAINER_BRAIN}/.git",
        f"{brain_dir / 'brain.yaml'}:{CONTAINER_BRAIN}/brain.yaml:ro",
    ]
    if (brain_dir / "index.md").is_file():
        specs.append(f"{brain_dir / 'index.md'}:{CONTAINER_BRAIN}/index.md:ro")
    local = _real_dir(brain_dir / "local", "local lobe")
    return specs + [f"{local}:{CONTAINER_BRAIN}/local"]


def mounts(
    project_dir: Path,
    override: Optional[str] = None,
    brain_dir: Optional[Path] = None,
    required: bool = False,
) -> list[str]:
    """`podman -v` specs for the project's brain; empty if it has none.

    `required` (the user passed `--brain`) makes a missing brain an
    error, and with no set selected mounts every lobe in listed order.
    """
    required = required or bool(override)
    brain_dir = (brain_dir or BRAIN_DIR).resolve()
    if not (brain_dir / "brain.yaml").is_file():
        if required:
            raise BrainError(f"no brain at {brain_dir}")
        return []
    data = load(brain_dir)
    name = _set_name(data, project_dir, override)
    if name is None and not required:
        return []
    if _overlaps(project_dir, brain_dir):
        raise BrainError(
            f"project {project_dir} and the brain {brain_dir} overlap"
        )

    remote = _mapping(data, "remote")
    lobes = _lobe_names(name, data, remote)
    specs = _repo_specs(brain_dir)
    for lobe in lobes:
        path = _real_dir(brain_dir / "remote" / lobe, f"lobe {lobe}")
        specs.append(f"{path}:{CONTAINER_BRAIN}/remote/{lobe}")
    return specs
