"""Local worktree coordination. No shared service or tracked machine state."""

from __future__ import annotations

import contextlib
import os
import subprocess
from pathlib import Path

from .util import load_json, now, write_json


def git(root, *args):
    if not (root / ".git").exists():
        return ""
    result = subprocess.run(
        ["git", "--no-optional-locks", *args],
        check=False,
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=20,
    )
    return result.stdout.strip() if not result.returncode else ""


def shared(root):
    if (root / ".git").is_dir() and not (root / ".git").is_symlink():
        path = root / ".git"
    else:
        common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        path = Path(common) if common else root / ".tickets"
    folder = path / "agent-ticketing-local"
    if folder.is_symlink():
        raise ValueError("Refusing symbolic-link coordination directory")
    return folder


@contextlib.contextmanager
def exclusive(path):
    if path.is_symlink():
        raise ValueError(f"Refusing symbolic-link lock {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write("0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def claims(root):
    path = shared(root) / "claims.json"
    if path.is_symlink():
        raise ValueError("Refusing symbolic-link claims")
    return load_json(path, {})


def enforce(root, ticket, agent=None):
    entry = claims(root).get(ticket["id"])
    if entry and (entry["worktree"] != str(root) or agent and entry["agent"] != agent):
        raise ValueError(f"{ticket['id']} claimed by {entry['agent']} in {entry['worktree']}")


def claim(root, ticket, agent, *, release=False, reason=None):
    entries = claims(root)
    key = ticket["id"]
    previous = entries.get(key)
    if not (reason or "").strip():
        enforce(root, ticket, agent)
    if release:
        if not previous:
            raise ValueError("No active claim")
        entries.pop(key)
    else:
        if ticket["status"] in ("done", "wont_do"):
            raise ValueError("Cannot claim a closed ticket")
        if not agent.strip():
            raise ValueError("An agent is required")
        for other, entry in entries.items():
            overlap = set(entry.get("files", [])) & set(ticket.get("files", []))
            if other != key and overlap and not (reason or "").strip():
                raise ValueError(f"Overlapping claim {other}: {', '.join(sorted(overlap))}")
        entries[key] = {
            "worktree": str(root),
            "branch": git(root, "branch", "--show-current"),
            "agent": agent,
            "at": now(),
            "files": ticket.get("files", []),
        }
    write_json(shared(root) / "claims.json", entries)
    return entries.get(key)


def reserve(root, candidate):
    prefix, number = candidate.split("-")
    path = shared(root) / "numbers.json"
    if path.is_symlink():
        raise ValueError("Refusing symbolic-link sequence")
    counters = load_json(path, {})
    value = max(int(number), counters.get(prefix, 0) + 1)
    counters[prefix] = value
    write_json(path, counters)
    return f"{prefix}-{value:04d}"
