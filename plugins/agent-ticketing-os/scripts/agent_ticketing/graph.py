"""Shared dependency and identity constraints."""

from __future__ import annotations

from typing import Any


def unresolved(ticket: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[str]:
    return [
        dependency
        for dependency in ticket.get("depends_on", [])
        if dependency not in by_id or by_id[dependency].get("status") != "done"
    ]


def dependency_errors(tickets: list[dict[str, Any]]) -> list[str]:
    by_id = {ticket["id"]: ticket for ticket in tickets}
    errors: list[str] = []
    for ticket in tickets:
        for dependency in ticket.get("depends_on", []):
            if dependency == ticket["id"]:
                errors.append(f"{ticket['id']}: depends on itself")
            elif dependency not in by_id:
                errors.append(f"{ticket['id']}: missing dependency {dependency}")
            elif ticket["id"] not in by_id[dependency].get("blocks", []):
                errors.append(
                    f"{ticket['id']}: dependency {dependency} is missing the reciprocal blocks link"
                )
        for blocked in ticket.get("blocks", []):
            if blocked not in by_id:
                errors.append(f"{ticket['id']}: missing blocked ticket {blocked}")
            elif ticket["id"] not in by_id[blocked].get("depends_on", []):
                errors.append(f"{ticket['id']}: blocks {blocked} is missing the reciprocal dependency link")
    identities = {}
    for t in tickets:
        if t.get("uid") and t["uid"] in identities:
            errors.append(f"duplicate stable identity for {identities[t['uid']]} and {t['id']}")
        if t.get("uid"):
            identities[t["uid"]] = t["id"]
    external = {}
    for ticket in tickets:
        for provider, value in ticket.get("external_ids", {}).items():
            key = (provider.casefold(), str(value).strip().casefold())
            if key in external:
                errors.append(f"Duplicate {provider} id {value}: {external[key]} and {ticket['id']}")
            external[key] = ticket["id"]
    # Kahn's algorithm stays linear even for thousands of chained tickets.
    from collections import defaultdict, deque

    incoming = {}
    downstream = defaultdict(list)
    for key, t in by_id.items():
        deps = [k for k in t["depends_on"] if k in by_id]
        incoming[key] = len(deps)
        for dep in deps:
            downstream[dep].append(key)
    queue = deque(key for key, count in incoming.items() if count == 0)
    while queue:
        for key in downstream[queue.popleft()]:
            incoming[key] -= 1
            if not incoming[key]:
                queue.append(key)
    cyclic = [k for k, n in incoming.items() if n]
    if cyclic:
        errors.append("dependency cycle affecting " + ", ".join(cyclic[:12]))
    return list(dict.fromkeys(errors))
