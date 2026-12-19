"""Ticket checkpoints and local Git changes for the next session."""

from __future__ import annotations

import subprocess

from . import coordination, evidence
from .constants import CLOSED_STATUSES
from .model import closure_problems
from .util import now


def active(tickets):
    candidates = [t for t in tickets if t.get("checkpoint") and t["status"] not in CLOSED_STATUSES]
    if not candidates:
        candidates = [t for t in tickets if t["status"] in ("in_progress", "review", "blocked")]
    if not candidates:
        raise ValueError("No open handoff or active work.")
    if len(candidates) > 1:
        raise ValueError("Select a ticket to resume: " + ", ".join(t["id"] for t in candidates))
    return candidates[0]


def workspace(root, base, head=None):
    git = coordination.git
    revision = git(root, "rev-parse", "--verify", "HEAD")
    if head is not None and (not revision or revision != head):
        raise ValueError("Checked-out commit does not match the requested full commit ID")
    ref = revision
    if base:
        commit = git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")
        ref = commit and git(root, "merge-base", commit, "HEAD")
        if not ref:
            raise ValueError("Missing review base or no common ancestor")
    paths = git(root, "ls-files", "-z", "--others", "--exclude-standard").split("\0")
    if head and not base:
        paths += git(root, "show", "--first-parent", "--format=", "--name-only", "-z", head).split("\0")
    elif ref:
        paths += git(root, "diff", "--name-only", "-z", ref, "--").split("\0")
    else:
        paths += git(root, "ls-files", "-z").split("\0")
    ignored = {"", "tickets.md", "docs/tickets/COMPLETED.md", "docs/tickets/BACKLOG.md"}
    return {
        "revision": revision or None,
        "branch": git(root, "branch", "--show-current") or None,
        "base": base,
        "changed": sorted(p for p in set(paths) - ignored if not p.startswith(".tickets/")),
    }


def details(store, ticket, args):
    work = workspace(store.root, args.base, getattr(args, "head", None))
    saved = ticket.get("checkpoint")
    status = ticket["status"]
    result = {"workspace": work, "checks": list(evidence.current(ticket).values())}
    if args.operation == "review":
        issues = closure_problems(ticket)
        if status not in ("review", "done"):
            issues.append("not in review")
        if status != "done":
            issues.extend("outdated evidence: " + name for name in evidence.stale(ticket, store.root))
        outside = sorted(set(work["changed"]) - set(ticket["files"])) if ticket.get("files") else []
        if outside:
            issues.append("changes outside declared scope")
        if args.head is not None:
            dirty = subprocess.check_output(
                ["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal"], cwd=store.root
            )
            if dirty or coordination.git(store.root, "rev-parse", "HEAD") != args.head:
                raise ValueError("Commit review requires a clean, unchanged checkout")
        deeper = ticket["risk"] == "high" or ticket["type"] == "security" or bool(outside)
        return {**result, "criteria": evidence.matrix(ticket), "outside_scope": outside, "issues": issues,
                "review_effort": "high" if deeper else "standard"}
    if args.operation == "handoff" and args.next is not None:
        if not args.next.strip() or status in CLOSED_STATUSES:
            raise ValueError("Saving a handoff requires an open ticket and a next action")
        coordination.enforce(store.root, ticket)
        stamp = ticket["updated"] = now()
        saved = ticket["checkpoint"] = {
            "at": stamp,
            "next": args.next,
            "risk": args.risk,
            "decision": args.decision,
            "workspace": work,
            "source": evidence.source(store.root).get("source"),
        }
        result["handoff"] = ticket["body"]["handoff"] = "\n".join(
            filter(None, [args.decision, args.risk, args.next])
        )
        ticket["activity"].append(stamp + " saved handoff.")
        store.save_ticket(ticket)
        store.render_all()
    elif args.operation == "handoff" and (args.risk or args.decision):
        raise ValueError("Saving a handoff requires --next")
    if saved:
        result["checkpoint"] = saved
        if status not in CLOSED_STATUSES:
            result["next_action"] = saved["next"]
        if args.operation == "resume":
            before = saved["workspace"]
            log = ticket["activity"]
            start = max(
                (n + 1 for n, line in enumerate(log) if line.endswith(" saved handoff.")), default=0
            )
            result["since_handoff"] = {
                "source_changed": saved["source"] != evidence.source(store.root).get("source")
                if saved.get("source")
                else None,
                "revision_changed": before["revision"] != work["revision"],
                "branch_changed": before["branch"] != work["branch"],
                "new_paths": sorted(set(work["changed"]) - set(before["changed"])),
                "activity": log[start:][-10:],
            }
    return result
