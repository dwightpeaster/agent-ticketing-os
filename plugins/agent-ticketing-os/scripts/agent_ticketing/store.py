"""Canonical Markdown ticket storage with locking and migration support."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import SCHEMA_VERSION, SYSTEM_VERSION, coordination, index
from .constants import CLOSED_STATUSES
from .defaults import default_config
from .model import (
    TicketFormatError,
    normalize_ticket,
    readiness_problems,
    render_ticket,
    summary,
    validate_ticket,
)
from .util import (
    atomic_write,
    load_json,
    now,
    slugify,
    transaction,
    write_if_missing,
    write_json,
)


class StoreError(RuntimeError):
    """Raised when local ticket state is unavailable or unsafe to modify."""


class TicketStore:
    def __init__(self, root: Path):
        self.advisory = False
        self._tickets = None
        self.root = root.expanduser().resolve()
        self.directory = self.root / ".tickets"
        self.config_path = self.directory / "config.json"
        self.registry_path = self.directory / "REGISTRY.json"
        self.ticket_directory = self.directory / "tickets"

    def ensure_initialized(self) -> None:
        self._ensure_local_directory(self.directory, ".tickets")
        for name in (
            "sprints",
            "templates",
            "backups",
            "reports",
            "trackers",
            "agent-ticketing-local",
            "REGISTRY.json",
            "views.json",
            "operating.json",
            "sprints/current.json",
        ):
            if (self.directory / name).is_symlink():
                raise StoreError(f"Refusing symbolic-link .tickets/{name}")
        if self.config_path.is_symlink():
            raise StoreError("Refusing symbolic-link ticket configuration: .tickets/config.json")
        if not self.config_path.exists():
            raise StoreError("No .tickets/config.json found. Run the Agent Ticketing OS installer.")

    def _ensure_local_directory(self, path: Path, label: str) -> None:
        if path.is_symlink():
            raise StoreError(f"Refusing symbolic-link ticket directory: {label}")
        try:
            path.resolve().relative_to(self.root)
        except ValueError as exc:
            raise StoreError(f"Refusing ticket directory outside the repository: {label}") from exc

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        self._ensure_local_directory(self.directory, ".tickets")
        self.directory.mkdir(parents=True, exist_ok=True)
        shared = coordination.shared(self.root)
        with (
            coordination.exclusive(shared / "lock"),
            coordination.exclusive(self.directory / ".lock"),
            transaction(),
        ):
            self._tickets = None
            if self.config_path.exists():
                self.load_config()
                # Legacy installations did not carry file hashes. Preserve
                # changed generated documents before adopting them.
                self.repair = not (self.directory / "views.json").exists()
            yield

    def load_config(self) -> dict[str, Any]:
        self.ensure_initialized()
        config = load_json(self.config_path, {})
        if not isinstance(config, dict):
            raise StoreError(".tickets/config.json must contain a JSON object")
        version = int(config.get("schema_version", 1))
        if version > SCHEMA_VERSION:
            raise StoreError(
                f"Ticket schema {version} is newer than this installation supports ({SCHEMA_VERSION})."
            )
        return config

    def initialize(self, profile: str = "standard") -> dict[str, Any]:
        if self.config_path.exists():
            raise StoreError(".tickets/config.json already exists; run install to upgrade or repair it.")
        for name in (
            "REGISTRY.json",
            "views.json",
            "operating.json",
            "BOARD.md",
            "BACKLOG.md",
            "CHANGELOG.md",
            "reports/current-sprint.md",
        ):
            if (self.directory / name).exists():
                raise StoreError(
                    f"Existing .tickets/{name} without configuration. Restore config or move it first."
                )
        self.root.mkdir(parents=True, exist_ok=True)
        for relative in ("tickets", "reports", "sprints", "trackers", "backups"):
            (self.directory / relative).mkdir(parents=True, exist_ok=True)
        write_if_missing(self.directory / ".gitignore", ".lock\n.*.tmp\nbackups/\nagent-ticketing-local/\n")
        config = default_config(self.root, profile)
        write_json(self.config_path, config)
        self.render_all()
        return config

    def _safe_path(self, path: Path) -> Path:
        self._ensure_local_directory(self.ticket_directory, ".tickets/tickets")
        if path.is_symlink():
            raise StoreError(f"Refusing symbolic-link ticket file: {path}")
        resolved = path.resolve()
        try:
            resolved.relative_to(self.ticket_directory.resolve())
        except ValueError as exc:
            raise StoreError(f"Refusing to access a ticket outside .tickets/tickets: {path}") from exc
        return resolved

    def ticket_paths(self) -> list[Path]:
        if not self.ticket_directory.exists():
            return []
        self._ensure_local_directory(self.ticket_directory, ".tickets/tickets")
        candidates = sorted(self.ticket_directory.glob("*.md"))
        symlinks = [path for path in candidates if path.is_symlink()]
        if symlinks:
            names = ", ".join(str(path.relative_to(self.root)) for path in symlinks)
            raise StoreError(f"Refusing symbolic-link ticket files: {names}")
        return [path for path in candidates if path.is_file()]

    def _ticket_entries(self) -> Iterator[os.DirEntry[str]]:
        if not self.ticket_directory.exists():
            return
        self._ensure_local_directory(self.ticket_directory, ".tickets/tickets")
        with os.scandir(self.ticket_directory) as items:
            entries = sorted(
                (item for item in items if item.name.endswith(".md")), key=lambda item: item.name
            )
        for entry in entries:
            if entry.is_symlink():
                raise StoreError(f"Refusing symbolic-link ticket files: {entry.name}")
            if not entry.is_file():
                continue
            yield entry

    def tickets_changed(self, tickets: list[dict[str, Any]]) -> bool:
        expected = {ticket["_path"].name: ticket["_signature"] for ticket in tickets}
        return expected != {entry.name: index.signature(entry.stat()) for entry in self._ticket_entries()}

    def load_tickets(self) -> list[dict[str, Any]]:
        if self._tickets is not None:
            return self._tickets
        tickets: list[dict[str, Any]] = []
        seen: set[str] = set()
        errors: list[str] = []
        from .model import parse_text

        cache = index.read_cache(self) if self.advisory else {}
        for entry in self._ticket_entries():
            path = self.ticket_directory / entry.name
            try:
                stat = entry.stat()
                ticket = index.cached(cache, path, stat)
                if ticket is None:
                    raw = path.read_bytes()
                    ticket, _legacy = parse_text(raw.decode("utf-8"))
                    ticket["_hash"] = hashlib.sha256(raw).hexdigest()
                ticket["_signature"] = index.signature(stat)
            except TicketFormatError as exc:
                errors.append(f"{path.relative_to(self.root)}: {exc}")
                continue
            ticket_id = str(ticket.get("id", ""))
            if ticket_id in seen:
                errors.append(f"duplicate ticket id: {ticket_id}")
            seen.add(ticket_id)
            ticket["_path"] = path
            errors.extend(validate_ticket(ticket))
            tickets.append(ticket)
        if errors:
            raise StoreError("Invalid ticket state:\n- " + "\n- ".join(errors))
        self._tickets = tickets
        return tickets

    def find(self, ticket_id: str, tickets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        rows = tickets if tickets is not None else self.load_tickets()
        matches = []
        provider, sep, value = ticket_id.partition(":")
        for ticket in rows:
            if ticket.get("id") == ticket_id or ticket.get("uid") == ticket_id:
                return ticket
            for key in ("external_ids", "external_uuid"):
                for source, external in ticket.get(key, {}).items():
                    if (not sep or source == provider) and str(external).casefold() == (
                        value if sep else ticket_id
                    ).casefold():
                        matches.append(ticket)
        if len({t["id"] for t in matches}) > 1:
            raise StoreError(f"Ambiguous id {ticket_id}. Use provider:id")
        if matches:
            return matches[0]
        raise StoreError(f"Ticket not found: {ticket_id}")

    def next_id(self, config: dict[str, Any], tickets: list[dict[str, Any]]) -> str:
        prefix = str(config.get("ticketing", {}).get("prefix", "T")).upper()
        pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
        numbers = [int(match.group(1)) for ticket in tickets if (match := pattern.match(str(ticket.get("id", ""))))]
        return f"{prefix}-{(max(numbers, default=0) + 1):04d}"

    def create(self, fields: dict[str, Any], *, render=True) -> dict[str, Any]:
        config = self.load_config()
        tickets = self.load_tickets()
        created = now()
        ticket = normalize_ticket(
            {
                "uid": str(uuid.uuid4()),
                "id": coordination.reserve(self.root, self.next_id(config, tickets)),
                "title": fields["title"].strip(),
                "type": fields.get("type", "feature"),
                "status": fields.get("status") or config["ticketing"].get("default_status", "inbox"),
                "priority": fields.get("priority") or config["ticketing"].get("default_priority", "P2"),
                "severity": fields.get("severity", ""),
                "area": fields.get("area") or "repo",
                "owner": fields.get("owner") or "agent",
                "estimate": fields.get("estimate", ""),
                "risk": fields.get("risk") or "medium",
                "labels": fields.get("labels", []),
                "depends_on": fields.get("depends_on", []),
                "blocks": fields.get("blocks", []),
                "source": fields.get("source") or "agent",
                "external_ids": fields.get("external_ids", {}),
                **{key: fields[key] for key in ("files", "rollback") if fields.get(key)},
                "created": created,
                "updated": created,
                "body": {
                    "context": fields.get("context") or "Context to be expanded.",
                    "acceptance": fields.get("acceptance") or "- [ ] Acceptance criteria to be confirmed.",
                    "notes": fields.get("notes") or "Implementation notes to be added.",
                    "validation": fields.get("validation") or "- [ ] Validation plan to be confirmed.",
                    "evidence": "Not recorded.",
                    "handoff": fields.get("handoff") or "No handoff notes yet.",
                    "closure": "Open.",
                },
                "activity": [f"{created} created by ticketctl."],
            }
        )
        errors = validate_ticket(ticket)
        if ticket["status"] in CLOSED_STATUSES:
            errors.append(f"{ticket['id']}: create open work first and use close for closed statuses")
        if (
            config.get("workflow", {}).get("policy") == "guarded"
            and ticket["status"] in {"ready", "in_progress", "review"}
        ):
            errors.extend(f"{ticket['id']}: {problem}" for problem in readiness_problems(ticket))
        if errors:
            raise StoreError("Cannot create ticket:\n- " + "\n- ".join(errors))
        path = self.ticket_directory / f"{ticket['id']}-{slugify(ticket['title'])}.md"
        ticket["_path"] = path
        from .graph import dependency_errors

        tickets.append(ticket)
        by_id = {item["id"]: item for item in tickets}
        changed = {}
        for key, reverse in (("depends_on", "blocks"), ("blocks", "depends_on")):
            for other in ticket[key]:
                if other not in by_id:
                    raise StoreError(f"Missing dependency {other}")
                peer = by_id[other]
                if ticket["id"] not in peer[reverse]:
                    peer[reverse].append(ticket["id"])
                    peer["updated"] = created
                    peer["activity"].append(f"{created} linked with {ticket['id']}.")
                    changed[other] = peer
        errors = dependency_errors(tickets)
        if errors:
            raise StoreError("; ".join(errors))
        if path.exists():
            raise StoreError(f"Ticket file already exists: {path.name}")
        for peer in changed.values():
            self.save_ticket(peer)
        self.save_ticket(ticket)
        if render:
            self.render_all()
        return ticket

    def save_ticket(self, ticket: dict[str, Any]) -> bool:
        path = ticket.get("_path")
        if not isinstance(path, Path):
            path = self.ticket_directory / f"{ticket['id']}-{slugify(ticket['title'])}.md"
        path = self._safe_path(path)
        ticket["_path"] = path
        errors = validate_ticket(ticket)
        if errors:
            raise StoreError("Cannot save ticket:\n- " + "\n- ".join(errors))
        from .model import check_roundtrip

        text = render_ticket(ticket)
        check_roundtrip(ticket, text)
        from .model import parse_text

        normalized, _ = parse_text(text)
        ticket.update(normalized)
        if ticket.get("_hash") and (
            not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != ticket["_hash"]
        ):
            raise StoreError(f"Concurrent Markdown change to {path.name}. Reload first.")
        ticket["_hash"] = hashlib.sha256(text.encode()).hexdigest()
        changed = atomic_write(path, text)
        ticket["_signature"] = index.signature(path.stat())
        return changed

    def needs_views(self, config, tickets):
        """Preserve tracker-only repositories that have opted out of local boards."""
        external = any(t.get("enabled") and t.get("mode") == "external-primary"
                       for t in config.get("trackers", {}).values())
        return bool(tickets or not external or self.registry_path.exists()
                    or (self.directory / "views.json").exists()
                    or (self.directory / "sprints/current.json").exists())

    def render_all(self) -> dict[str, int]:
        from .render import render_views

        if self.registry_path.is_symlink():
            raise StoreError("Refusing symbolic-link generated registry: .tickets/REGISTRY.json")
        config = self.load_config()
        if int(config.get("schema_version", 1)) != SCHEMA_VERSION:
            raise StoreError("Upgrade legacy tickets with install before editing")
        tickets = self.load_tickets()
        if not self.needs_views(config, tickets):
            return {}
        changed = render_views(self, config, tickets)
        registry = {
            "schema_version": SCHEMA_VERSION,
            "system_version": SYSTEM_VERSION,
            "generated_from": "canonical Markdown ticket files",
            "generated_at": max(
                [str(ticket.get("updated", "")) for ticket in tickets] + [str(config.get("updated", config.get("created", "")))]
            ),
            "next_number": int(self.next_id(config, tickets).split("-", 1)[1]),
            "tickets": [
                summary(ticket, str(ticket["_path"].relative_to(self.root)))
                for ticket in sorted(tickets, key=lambda item: str(item.get("id", "")))
            ],
        }
        if write_json(self.registry_path, registry):
            changed["registry"] = 1
        index.refresh(self, tickets)
        return changed

    def _backup_v1(self) -> Path:
        stamp = now().replace(":", "").replace("+", "-")
        backup = self.directory / "backups" / f"schema-v1-{stamp}"
        counter = 1
        while backup.exists():
            backup = self.directory / "backups" / f"schema-v1-{stamp}-{counter}"
            counter += 1
        self._ensure_local_directory(self.directory / "backups", ".tickets/backups")
        backup.mkdir(parents=True)
        for path in (self.config_path, self.registry_path):
            if path.exists():
                shutil.copy2(path, backup / path.name)
        if self.ticket_directory.exists():
            if any(p.is_symlink() for p in self.ticket_directory.rglob("*")):
                raise StoreError("Refusing symbolic links in migration backup")
            shutil.copytree(self.ticket_directory, backup / "tickets")
        return backup

    def migration_report(self) -> dict[str, Any]:
        config = load_json(self.config_path, {})
        version = int(config.get("schema_version", 1)) if isinstance(config, dict) else 1
        return {
            "from_schema": version,
            "to_schema": SCHEMA_VERSION,
            "ticket_files": len(self.ticket_paths()),
            "needs_migration": version < SCHEMA_VERSION,
        }

    def migrate(self, dry_run: bool = False) -> dict[str, Any]:
        self.ensure_initialized()
        old_config = load_json(self.config_path, {})
        old_version = int(old_config.get("schema_version", 1))
        report = self.migration_report()
        if old_version == SCHEMA_VERSION:
            report["status"] = "current"
            return report
        if old_version > SCHEMA_VERSION:
            raise StoreError(f"Cannot downgrade schema {old_version} to {SCHEMA_VERSION}.")
        backup = self.directory / "backups"
        legacy_registry = load_json(self.registry_path, {"tickets": []})
        registry_by_id = {
            str(item.get("id")): item
            for item in legacy_registry.get("tickets", [])
            if isinstance(item, dict) and item.get("id")
        }
        migrated: list[dict[str, Any]] = []
        seen: set[str] = set()
        for path in self.ticket_paths():
            try:
                from .model import parse_text

                ticket, _legacy = parse_text(path.read_text(encoding="utf-8"), migrating=True)
            except TicketFormatError as exc:
                raise StoreError(
                    f"Cannot migrate {path.relative_to(self.root)} safely: {exc}. "
                    "No migration changes were applied."
                ) from exc
            ticket["_path"] = path
            migrated.append(ticket)
            seen.add(str(ticket.get("id")))
        for ticket_id, item in registry_by_id.items():
            if ticket_id in seen:
                continue
            ticket = normalize_ticket(item)
            relative = item.get("file")
            path = self._safe_path(self.root / relative) if relative else self.ticket_directory / f"{ticket_id}-{slugify(ticket['title'])}.md"
            ticket["_path"] = path
            migrated.append(ticket)

        problems = [error for item in migrated for error in validate_ticket(item)]
        if len(registry_by_id) != len(legacy_registry.get("tickets", [])):
            problems.append("duplicate or invalid registry identity")
        for key in ("id", "_path"):
            if len({item[key] for item in migrated}) != len(migrated):
                problems.append(f"duplicate {key} in migration")
        from .graph import dependency_errors

        by_id = {item["id"]: item for item in migrated}
        for item in migrated:
            for key, reverse in (("depends_on", "blocks"), ("blocks", "depends_on")):
                for target in item[key]:
                    if target in by_id and item["id"] not in by_id[target][reverse]:
                        by_id[target][reverse].append(item["id"])
        problems.extend(dependency_errors(migrated))
        if problems:
            raise StoreError("Migration blocked: " + "; ".join(problems))
        report["tickets"] = len(migrated)
        if dry_run:
            report["status"] = "dry-run"
            return report
        backup = self._backup_v1()
        self.repair = True
        old_profile = str(old_config.get("project", {}).get("profile", "generic"))
        profile = "guarded" if old_profile == "strict" or old_config.get("ticketing", {}).get("layout") == "split-board" else "standard"
        base_config = default_config(self.root, profile)
        config = default_config(self.root, profile)
        for key, value in old_config.items():
            if key not in config and key != "sync":
                config[key] = value
        config["created"] = old_config.get("created", legacy_registry.get("created", config["created"]))
        for section in ("project", "ticketing", "validation", "trackers"):
            if isinstance(old_config.get(section), dict):
                config[section].update(old_config[section])
        config["project"].pop("profile", None)
        legacy_missions = {
            "Track repo work clearly enough that any agent can continue it.",
            "Track work with one readable working board, a deferred backlog, one-line completed archives, and strict agent handoffs.",
        }
        if config["project"].get("mission") in legacy_missions:
            config["project"]["mission"] = base_config["project"]["mission"]
        legacy_area_sets = {
            ("app", "components", "api", "data", "tests", "docs", "repo"),
            (
                "dashboard",
                "customers",
                "leads",
                "calls",
                "inventory",
                "navigation",
                "components",
                "hooks",
                "types",
                "repo",
            ),
            (
                "backend",
                "mobile",
                "dashboard",
                "public",
                "notifications",
                "security",
                "deployment",
                "docs",
                "repo",
            ),
        }
        if tuple(config["ticketing"].get("areas", [])) in legacy_area_sets:
            config["ticketing"]["areas"] = base_config["ticketing"]["areas"]
        if config["ticketing"].get("default_status") == "ready":
            config["ticketing"]["default_status"] = "inbox"
        config["ticketing"].pop("phase_ranges", None)
        config["ticketing"].pop("readiness_gate", None)
        config["ticketing"].pop("locations", None)
        config["ticketing"].pop("display_statuses", None)
        old_done = config.get("validation", {}).get("definition_of_done", [])
        if old_done and (
            old_done[0] in {"Acceptance criteria satisfied", "The change maps to one active ticket"}
        ):
            config["validation"]["definition_of_done"] = base_config["validation"]["definition_of_done"]
        config["schema_version"] = SCHEMA_VERSION
        config["system_version"] = SYSTEM_VERSION
        config["updated"] = now()
        legacy_trackers = old_config.get("sync", {})
        if isinstance(legacy_trackers, dict):
            mode_map = {"local-first": "local-primary", "external-first": "external-primary"}
            for provider, legacy in legacy_trackers.items():
                if not isinstance(legacy, dict):
                    continue
                config["trackers"][provider] = {
                    **{
                        k: legacy[k]
                        for k in ("team", "labels", "work_lanes", "changelog_title")
                        if legacy.get(k)
                    },
                    "provider": provider,
                    "mode": mode_map.get(
                        str(legacy.get("mode", "hybrid")), str(legacy.get("mode", "hybrid"))
                    ),
                    "external_project": legacy.get("external_project", legacy.get("project", "")),
                    "connector": legacy.get("mcp_server", provider),
                    "enabled": bool(legacy.get("enabled", True)),
                    "automatic_sync": False,
                    "updated": config["updated"],
                }
        config["migration"] = {
            "from_schema": old_version,
            "backup": str(backup.relative_to(self.root)),
            "migrated_at": config["updated"],
        }
        write_json(self.config_path, config)
        write_if_missing(self.directory / ".gitignore", ".lock\n.*.tmp\nbackups/\nagent-ticketing-local/\n")
        for ticket in migrated:
            self.save_ticket(ticket)
        self.render_all()
        report.update({"status": "migrated", "backup": str(backup.relative_to(self.root)), "tickets": len(migrated)})
        return report
