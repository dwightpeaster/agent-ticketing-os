"""Repository installation preview, file ownership and reversible integration."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from pathlib import Path

from .operating import COMPACT_DOCS, EXTENDED_DOCS, MANAGED_END, MANAGED_START
from .util import atomic_write, load_json, remove_file


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def preview(store, args):
    """Run the real installer in a disposable mirror of its inputs."""
    import argparse
    import contextlib
    import io
    import json

    from .cli import cmd_install
    from .store import StoreError

    root = store.root
    with tempfile.TemporaryDirectory() as folder:
        mirror = Path(folder) / (root.name or "project")
        mirror.mkdir()
        sources = []
        if root.exists():
            for item in root.iterdir():
                if item.is_symlink():
                    if item.name in (".tickets", "docs", "AGENTS.md", "CLAUDE.md", "tickets.md"):
                        raise StoreError(f"Refusing symbolic-link {item.name}")
                    continue
                if item.name == ".tickets":
                    sources.extend(
                        p
                        for p in item.rglob("*")
                        if not {"backups", "agent-ticketing-local", ".lock"}.intersection(p.parts)
                    )
                elif item.is_dir() and not item.name.startswith("."):
                    (mirror / item.name).mkdir()
                    if item.name == "tests" and any(item.glob("test*.py")):
                        (mirror / item.name / "test_fixture.py").touch()
                elif item.is_file() and not item.name.startswith("."):
                    if item.name in ("AGENTS.md", "CLAUDE.md", "tickets.md", "package.json"):
                        sources.append(item)
                    else:
                        (mirror / item.name).touch()
        cfg = store.load_config() if store.config_path.exists() else {}
        docs = (root / cfg.get("operating", {}).get("docs_root", "docs/agent-workflow")).resolve()
        docs.relative_to(root)
        sources.extend(docs / f for f in COMPACT_DOCS + EXTENDED_DOCS)
        sources.extend(root / "docs/tickets" / f for f in ("BACKLOG.md", "COMPLETED.md"))
        for file in sources:
            if file.is_symlink():
                raise StoreError(f"Refusing symbolic-link {file.name}")
            if file.is_file():
                target = mirror / file.resolve().relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(file, target)

        def snapshot():
            return {
                str(p.relative_to(mirror)): p.read_bytes()
                for p in mirror.rglob("*")
                if p.is_file() and p.name != ".lock" and "agent-ticketing-local" not in p.parts
            }

        before = snapshot()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cmd_install(
                argparse.Namespace(**{**vars(args), "root": str(mirror), "dry_run": False, "json": True})
            )
        after = snapshot()
        report = json.loads(output.getvalue())
        if report.get("migration", {}) and report["migration"]["status"] == "migrated":
            report["migration"]["status"] = "dry-run"
            report["migration"].pop("backup", None)
        return {
            **report,
            "dry_run": True,
            "changes": sorted(k for k, v in after.items() if before.get(k) != v),
        }


def uninstall(store, apply):
    """Detach agent instructions and unchanged installed guides, retaining work."""
    cfg = store.load_config()
    marker = load_json(store.directory / "operating.json", {})
    docs = (store.root / cfg.get("operating", {}).get("docs_root", "docs/agent-workflow")).resolve()
    docs.relative_to(store.root)
    changes = []
    instructions = ("AGENTS.md", "CLAUDE.md") if cfg.get("operating", {}).get("managed_agent_instructions", True) else ()
    for name in instructions:
        path = store.root / name
        if not path.is_file() or path.is_symlink():
            continue
        text = path.read_text()
        if text.count(MANAGED_START) != 1 or text.count(MANAGED_END) != 1:
            continue
        left, rest = text.split(MANAGED_START)
        _, right = rest.split(MANAGED_END)
        remainder = (left.rstrip() + "\n\n" + right.lstrip()).strip()
        changes.append(name)
        if apply:
            if remainder == "# Agent Instructions" and name in marker.get("created_instructions", []):
                remove_file(path)
            else:
                atomic_write(path, remainder + "\n")
    for name in COMPACT_DOCS + EXTENDED_DOCS:
        path = docs / name
        rel = str(path.relative_to(store.root))
        if rel not in marker.get("created_docs", []) or path.is_symlink() or not path.is_file():
            continue
        if digest(path.read_text()) == marker.get("files", {}).get(rel):
            changes.append(rel)
            if apply:
                remove_file(path)
    return {"applied": apply, "detach": changes, "retained": ".tickets/"}


def recover(store, args):
    from .model import parse_ticket, validate_ticket

    if Path(args.filename).name != args.filename or not args.filename.endswith(".md"):
        raise ValueError("Specify one canonical ticket filename")
    target = store._safe_path(store.ticket_directory / args.filename)
    replacement = Path(args.from_file)
    t, _ = parse_ticket(replacement)
    errors = validate_ticket(t)
    if errors or not target.name.startswith(t["id"] + "-"):
        raise ValueError("Invalid replacement or mismatched id: " + ", ".join(errors))
    content = target.read_text(encoding="utf-8")
    backup = (
        store.directory
        / "backups"
        / "tickets"
        / hashlib.sha256(content.encode()).hexdigest()
        / args.filename
    )
    if args.apply:
        atomic_write(backup, content)
        atomic_write(target, replacement.read_text(encoding="utf-8"))
        store.render_all()
    return {"applied": args.apply, "restore": args.filename, "backup": str(backup.relative_to(store.root))}
