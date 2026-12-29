"""A directory on the server, with a file that says who may read what.

The folder holds a marker file, so that an empty mount is never mistaken for an emptied folder,
and `permissions.json`:

    {"readers": ["all@example.com"], "paths": {"finance/": ["kim@example.com"]}}

The most specific entry wins: the file's own, then its nearest folder, then `readers`. It replaces
what is above it. With no entry, nobody can read the file. A folder's entry ends in "/". An entry
that matches nothing is taken as a mistake that might have been a restriction, so while there is
one, nothing comes in and nobody gains access. Symbolic links are refused.
"""

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from atlas.connectors.base import Item, ItemProblem, Listing, SourceUnavailable

MARKER = ".atlas-source"
PERMISSIONS = "permissions.json"
MAX_ITEMS = 5000
MAX_PERMISSIONS_BYTES = 1_000_000


def _addresses(value: Any) -> frozenset[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise SourceUnavailable(f"{PERMISSIONS} must list e-mail addresses.")
    return frozenset(v.strip().lower() for v in value if v.strip())


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # JSON lets a later key replace an earlier one without a word, restriction and all.
    if len({k for k, _ in pairs}) != len(pairs):
        raise SourceUnavailable(f"{PERMISSIONS} has the same key twice.")
    return dict(pairs)


def _check_key(key: str) -> None:
    parts = key.removesuffix("/").split("/")
    if "\\" in key or any(part in ("", ".", "..") for part in parts):
        raise SourceUnavailable(
            f'Paths in {PERMISSIONS} are written like "folder/file.md" or "folder/".'
        )


def _permissions(root: Path) -> tuple[bytes, frozenset[str], dict[str, frozenset[str]]]:
    path = root / PERMISSIONS
    try:
        if path.is_symlink() or path.stat().st_size > MAX_PERMISSIONS_BYTES:
            raise SourceUnavailable(f"{PERMISSIONS} is a link or too large.")
        raw = path.read_bytes()
        found = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_repeats)
    except (OSError, ValueError) as exc:
        raise SourceUnavailable(f"{PERMISSIONS} is missing or isn't valid JSON.") from exc
    # A misspelled key would silently widen what some file falls back to.
    if not isinstance(found, dict) or set(found) - {"readers", "paths"}:
        raise SourceUnavailable(f'{PERMISSIONS} may only have "readers" and "paths".')
    paths = found.get("paths", {})
    if not isinstance(paths, dict):
        raise SourceUnavailable(f'"paths" in {PERMISSIONS} must be an object.')
    for key in paths:
        _check_key(key)
    readers = _addresses(found.get("readers", []))
    return raw, readers, {k: _addresses(v) for k, v in paths.items()}


def _readers(
    relative: PurePosixPath, default: frozenset[str], paths: dict[str, frozenset[str]]
) -> frozenset[str]:
    """Who may read this file."""
    keys = [str(relative)] + [f"{p}/" for p in relative.parents if str(p) != "."]
    for key in keys:
        if key in paths:
            return paths[key]
    return default


def _walk(root: Path, inside: Path, files: list[Path], dirs: set[str], links: list[str]) -> None:
    with os.scandir(inside) as entries:
        for entry in sorted(entries, key=lambda e: e.name):
            if entry.name.startswith("."):
                continue
            path = Path(entry.path)
            if entry.is_symlink() or path.is_junction():
                links.append(path.relative_to(root).as_posix())
            elif entry.is_dir(follow_symlinks=False):
                dirs.add(path.relative_to(root).as_posix() + "/")
                _walk(root, path, files, dirs, links)
            elif entry.is_file(follow_symlinks=False) and path != root / PERMISSIONS:
                files.append(path)
            if len(files) > MAX_ITEMS:
                raise SourceUnavailable(f"The folder has more than {MAX_ITEMS} files.")


def _marker(info: os.stat_result) -> str:
    return f"{info.st_size}:{info.st_mtime_ns}"


def _loader(
    root: Path, path: Path, limit: int, marker: str, unchanged: Callable[[], bool]
) -> Callable[[], bytes]:
    def load() -> bytes:
        try:
            # Checked again when read: a folder above it could have become a link meanwhile.
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise ItemProblem("Symbolic links aren't followed.")
            flags = os.O_RDONLY
            for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_BINARY"):
                flags |= getattr(os, name, 0)
            with os.fdopen(os.open(path, flags), "rb") as f:
                opened = os.fstat(f.fileno())
                inside = path.resolve()
                if not (
                    stat.S_ISREG(opened.st_mode)
                    and inside.is_relative_to(root.resolve())
                    and os.path.samestat(opened, inside.stat())
                ):
                    raise ItemProblem("Symbolic links aren't followed.")
                data = f.read(limit + 1)
                after = _marker(os.fstat(f.fileno()))
        except OSError as exc:
            raise ItemProblem("The file couldn't be read.", retry=True) from exc
        # What was read must go with the permissions it was listed with.
        if after != marker or not unchanged():
            raise ItemProblem(
                "It changed while being read. It is read again next time.", retry=True
            )
        if len(data) > limit:
            raise ItemProblem(f"The file is larger than {limit // (1024 * 1024)} MB.")
        return data

    return load


def listing(root: Path, max_bytes: int) -> Listing:
    links: list[str] = []
    files: list[Path] = []
    dirs: set[str] = set()
    try:
        if root.is_symlink() or not (root / MARKER).is_file():
            raise SourceUnavailable(f"The marker file {MARKER} isn't there. Is it mounted?")
        raw, default, paths = _permissions(root)

        def unchanged() -> bool:
            try:
                return (root / MARKER).is_file() and (root / PERMISSIONS).read_bytes() == raw
            except OSError:
                return False

        _walk(root, root, files, dirs, links)
        items: list[Item] = []
        there = set(dirs)
        for path in files:
            relative = PurePosixPath(path.relative_to(root).as_posix())
            there.add(str(relative))
            marker = _marker(path.stat(follow_symlinks=False))
            items.append(
                Item(
                    external_id=str(relative),
                    title=str(relative),
                    filename=path.name,
                    marker=marker,
                    readers=_readers(relative, default, paths),
                    load=_loader(root, path, max_bytes, marker, unchanged),
                )
            )
    except OSError as exc:
        raise SourceUnavailable("Part of the folder couldn't be listed.") from exc
    # A drive that dropped out during the walk looks like a folder someone emptied.
    if not unchanged():
        raise SourceUnavailable("The folder changed while it was being listed.")
    notes = [f"{len(links)} symbolic links were left out."] if links else []
    doubt = None
    # Compared with the names as listed, so that a filesystem that ignores case doesn't either.
    if missing := len(set(paths) - there):
        doubt = (
            f"{missing} entries in {PERMISSIONS} match nothing in the folder, so nothing new"
            " comes in and nobody gains access until they are fixed or removed."
        )
    return Listing(items, notes, doubt, unchanged)
