"""Offline reconciliation of connector snapshots. Never sends credentials or writes remotely."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from .constants import STATUSES
from .util import csv_items, now

LINEAR_STATES = {
    "triage": "inbox",
    "backlog": "backlog",
    "todo": "ready",
    "unstarted": "ready",
    "started": "in_progress",
    "in progress": "in_progress",
    "in review": "review",
    "review": "review",
    "blocked": "blocked",
    "done": "done",
    "completed": "done",
    "duplicate": "wont_do",
    "canceled": "wont_do",
    "cancelled": "wont_do",
}
LINEAR_PRIORITY = {1: "P0", 2: "P1", 3: "P2", 4: "P3"}


def read_input(path):
    return json.loads(sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8"))


def normalize(row, provider, mapping):
    key = str(row.get("identifier") or row.get("key") or row.get("id") or "").strip()
    if not key:
        raise ValueError("Every external record requires an id")
    uid = row.get("uuid") or (row.get("id") if row.get("identifier") else None)
    result = {
        "id": key,
        "uuid": uid,
        "updated": row.get("updatedAt"),
        "team": row.get("team"),
        "project": row.get("project"),
        "cycle": row.get("cycleId"),
    }
    for field in ("title", "assignee", "priority", "status"):
        value = row.get(field)
        if value is None:
            continue
        if isinstance(value, dict):
            value = value.get("value") if field == "priority" else value.get("name")
        if field == "status":
            raw = str(value).casefold()
            result["remote_status"] = value
            value = mapping.get(raw)
            if not value and provider == "linear":
                value = LINEAR_STATES.get(raw) or LINEAR_STATES.get(
                    str(row.get("statusType", "")).casefold()
                )
            if not value and raw in STATUSES:
                value = raw
            if value not in STATUSES:
                result["unmapped"] = raw
                continue
        if field == "priority" and provider == "linear":
            result["remote_priority"] = value
            value = LINEAR_PRIORITY.get(value)
            if value is None:
                continue
        if isinstance(value, str) and value.strip():
            result["owner" if field == "assignee" else field] = " ".join(value.split())
    return result


def reconciliation(store, args):
    config = store.load_config()
    provider = args.provider
    tracker = config.get("trackers", {}).get(provider)
    if not tracker or not tracker.get("enabled"):
        raise ValueError(f"Configure {provider} with tracker-setup first")
    mode = tracker["mode"]
    raw = read_input(args.input)
    rows = raw if isinstance(raw, list) else raw.get("issues", [raw])
    tickets = store.load_tickets()
    links = {}
    for t in tickets:
        for key in (t["external_ids"].get(provider), t.get("external_uuid", {}).get(provider)):
            if key:
                if key.casefold() in links and links[key.casefold()] is not t:
                    raise ValueError(f"Ambiguous external identity {key}")
                links[key.casefold()] = t
    plan = []
    matched = set()
    seen = set()
    for item in rows:
        row = normalize(item, provider, tracker.get("states", {}))
        if provider == "linear" and tracker.get("team"):
            team = tracker["team"].casefold()
            if team not in (row["id"].split("-")[0].casefold(), str(row.get("team", "")).casefold()):
                raise ValueError(f"Out-of-team snapshot row {row['id']}")
        if tracker.get("external_project") and row.get("project"):
            project = str(tracker["external_project"]).casefold()
            if project not in (str(row["project"]).casefold(), str(item.get("projectId", "")).casefold()):
                raise ValueError(f"Out-of-project snapshot row {row['id']}")
        keys = {str(k).casefold() for k in (row["id"], row["uuid"]) if k}
        if keys & seen:
            raise ValueError(f"Duplicate external record {row['id']}")
        seen.update(keys)
        found = {links[k]["id"]: links[k] for k in keys if k in links}
        if len(found) > 1:
            raise ValueError("External key and immutable UUID match different tickets")
        t = next(iter(found.values()), None)
        diffs = {}
        outcome = {"external": row, "local": t["id"] if t else None, "differences": diffs}
        plan.append(outcome)
        if not t:
            outcome["action"] = "unlinked"
            outcome["possible_matches"] = [
                x["id"] for x in tickets if x["title"].casefold() == row.get("title", "").casefold()
            ]
            continue
        if t["id"] in matched:
            raise ValueError(f"Multiple matches for {t['id']}")
        matched.add(t["id"])
        previous = t.get("external_uuid", {}).get(provider)
        if previous and row["uuid"] and previous != row["uuid"]:
            raise ValueError(f"Immutable UUID conflict for {row['id']}")
        for field in ("title", "status", "priority", "owner"):
            if field in row and t.get(field) != row[field]:
                remote = mode == "external-primary" or (mode == "hybrid" and field == "owner")
                diffs[field] = {
                    "local": t.get(field),
                    "remote": row[field],
                    "authority": "remote" if remote else "local",
                }
        outcome["action"] = "review" if diffs or row.get("unmapped") else "matched"
    result = {
        "provider": provider,
        "mode": mode,
        "records": plan,
        "not_in_snapshot": sorted({t["id"] for t in links.values()} - matched),
        "partial": bool(isinstance(raw, dict) and raw.get("hasNextPage")),
    }
    binding = [result, tracker, sorted((t["id"], t["_hash"]) for t in tickets)]
    result["approval"] = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    if args.apply:
        if args.apply != result["approval"]:
            raise ValueError("Snapshot or local differences changed. Preview again.")
        allowed = set(csv_items(args.fields))
        if allowed - {"title", "owner", "priority"}:
            raise ValueError(
                "Only title, owner and priority can be applied. Use guarded transitions for status."
            )
        selected = set(csv_items(args.ids))
        if not selected or not selected <= {r["external"]["id"] for r in plan}:
            raise ValueError("Select exact external ids with --ids")
        for entry in plan:
            ext = entry["external"]
            if ext["id"] not in selected:
                continue
            if not entry["local"]:
                if not args.import_new or entry.get("possible_matches") or not ext.get("title"):
                    raise ValueError(f"Review possible duplicate or missing link for {ext['id']}")
                t = store.create(
                    {
                        "title": ext["title"],
                        "source": provider,
                        "type": "change",
                        "status": "inbox",
                        "priority": ext.get("priority"),
                        "owner": ext.get("owner")
                        if "owner" in allowed and mode != "local-primary"
                        else None,
                        "external_ids": {provider: ext["id"]},
                    },
                    render=False,
                )
            else:
                t = store.find(entry["local"])
            from .coordination import enforce

            enforce(store.root, t)
            for key in allowed:
                diff = entry["differences"].get(key)
                if diff:
                    if diff["authority"] != "remote":
                        raise ValueError(f"{key} is locally owned")
                    if key == "title" and t["status"] in ("done", "wont_do"):
                        raise ValueError("Reopen before accepting a changed title")
                    if key == "title":
                        from .evidence import reset

                        reset(t, "External title changed")
                    t[key] = diff["remote"]
            if ext.get("uuid"):
                t.setdefault("external_uuid", {})[provider] = ext["uuid"]
            t["external_ids"][provider] = ext["id"]
            t.setdefault("tracker_checkpoint", {})[provider] = {
                k: ext[k]
                for k in ("updated", "remote_status", "remote_priority", "cycle")
                if ext.get(k) is not None
            }
            t["updated"] = now()
            t["activity"].append(f"{t['updated']} reconciled {provider} {ext['id']} ({args.apply[:12]}).")
            store.save_ticket(t)
        from .graph import dependency_errors

        errors = dependency_errors(store.load_tickets())
        if errors:
            raise ValueError("; ".join(errors))
        store.render_all()
        result["applied_local"] = sorted(selected)
    return result


def policies(config):
    return {
        key: {k: row[k] for k in ("mode", "team", "external_project") if row.get(k)}
        for key, row in config.get("trackers", {}).items()
        if row.get("enabled")
    }


def links(store, config, issue):
    rows = [store.find("linear:" + issue)] if issue else store.load_tickets()
    return {
        "policy": config.get("trackers", {}).get("linear"),
        "links": [
            {
                "ticket": t["id"],
                "issue": t["external_ids"]["linear"],
                "title": t["title"],
                "uuid": t.get("external_uuid", {}).get("linear"),
                "local_status": t["status"],
                "last_observation": t.get("tracker_checkpoint", {}).get("linear"),
            }
            for t in rows
            if "linear" in t["external_ids"]
        ],
    }
