"""Local parse cache for advisory reads. Only unchanged local file signatures can reuse parsed data."""

from __future__ import annotations

import hashlib
import json

from .coordination import shared
from .util import atomic_write


def cache_path(store):
    # Keep the cache outside commits and separate between checkouts.
    key = hashlib.sha256(str(store.root).encode()).hexdigest()[:16]
    return shared(store.root) / ("index-v2-" + key + ".json")


def read_cache(store):
    path = cache_path(store)
    if path.is_file() and not path.is_symlink():
        try:
            rows = json.loads(path.read_bytes())
            if isinstance(rows, dict):
                return rows
        except (OSError, ValueError):
            pass
    return {}


def signature(stat):
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def cached(cache, path, stat):
    row = cache.get(path.name)
    if (
        isinstance(row, list)
        and len(row) == 3
        and isinstance(row[1], dict)
        and row[2] == signature(stat)
        and "body" in row[1]
    ):
        return {**row[1], "_hash": row[0]}
    return None


def refresh(store, tickets):
    if len(tickets) < 40 or not (store.root / ".git").exists():
        return
    cache = {}
    for ticket in tickets:
        path = ticket["_path"]
        if ticket.get("_signature"):
            cache[path.name] = (
                ticket["_hash"],
                {k: v for k, v in ticket.items() if k not in {"_hash", "_path", "_signature"}},
                ticket["_signature"],
            )
    atomic_write(cache_path(store), json.dumps(cache, separators=(",", ":"), sort_keys=True))
