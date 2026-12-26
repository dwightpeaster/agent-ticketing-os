"""Per-check evidence. A new attempt keeps the history but resets eligibility."""

from __future__ import annotations

import hashlib
import re
import stat
import subprocess
import time

from . import index
from .coordination import git
from .util import now


def criteria(ticket):
    return [
        re.sub(r"^\s*(?:[-*+]|\d+[.)])?\s*(?:\[[ xX]\])?\s*", "", line).strip()
        for line in ticket["body"]["acceptance"].splitlines()
        if line.strip()
    ]


def requirements(ticket):
    fields = [ticket["title"], *ticket.get("files", []), *ticket.get("depends_on", [])]
    fields.extend(ticket["body"][field].strip() for field in ("context", "validation"))
    fields.extend(criteria(ticket))
    return hashlib.sha256("\n".join(fields).encode()).hexdigest()


def current(ticket):
    if "checks" in ticket:
        key = requirements(ticket)
        return {c["command"]: c for c in ticket["checks"] if c.get("requirements") == key}
    rows = {}
    for line in ticket["body"]["evidence"].splitlines():
        match = re.fullmatch(r"- \S+ \[(PASSED|FAILED|SKIPPED)\] `([^`]+)`(?: — (.+))?", line)
        if match:
            result, command, note = match.groups()
            if result != "SKIPPED" or note:
                rows[command] = {"result": result.lower(), "command": command, "notes": note or ""}
    return rows


def reset(ticket, reason):
    ticket["checks"] = []
    if ticket["body"]["evidence"] != "Not recorded.":
        ticket["body"]["evidence"] += f"\n- {now()} [RESET] {reason}"


def _source_files(root):
    if not (root / ".git").exists():
        return
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    for name in sorted(set(result.stdout.split(b"\0")) - {b""}):
        path = root / name.decode(errors="surrogateescape")
        if path.relative_to(root).parts[0] == ".tickets" or name in (
            b"tickets.md",
            b"docs/tickets/BACKLOG.md",
            b"docs/tickets/COMPLETED.md",
        ):
            continue
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        yield name, path, info


def _signature(info):
    return [info.st_mode, *index.signature(info)] if info else None


def source_changed(root, signatures):
    """Check membership and metadata without reading file contents again."""
    count = 0
    for name, _, info in _source_files(root):
        if name not in signatures or signatures[name] != _signature(info):
            return True
        count += 1
    return count != len(signatures)


def source(root, *, signatures=None):
    """Fingerprint source content, excluding ticket churn and ignored build outputs."""
    if not (root / ".git").exists():
        return {}
    head = git(root, "rev-parse", "--verify", "HEAD")
    digest = hashlib.sha256()
    for name, path, info in _source_files(root):
        if signatures is not None:
            signatures[name] = _signature(info)
        digest.update(name + b"\0")
        if info and stat.S_ISLNK(info.st_mode):
            digest.update(str(path.readlink()).encode())
        elif info and stat.S_ISREG(info.st_mode):
            digest.update(str(info.st_mode & 0o111).encode())
            with path.open("rb") as f:
                for chunk in iter(lambda: f.read(262144), b""):
                    digest.update(chunk)
        else:
            digest.update(b"missing")
    return {"revision": head or "unborn", "source": digest.hexdigest()}


def stale(ticket, root):
    return stale_checks(current(ticket), lambda: source(root))


def stale_checks(checks, get_source):
    recorded = [row for row in checks.values() if row.get("source")]
    if not recorded:
        return []
    fingerprint = get_source().get("source")
    return [c["command"] for c in recorded if c["source"] != fingerprint]


def execute(root, argv, timeout):
    if not argv or timeout < 1:
        raise ValueError("A command and positive timeout are required")
    before = source(root)
    start = time.monotonic()
    try:
        result = subprocess.run(
            argv,
            check=False,
            cwd=root,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        code = result.returncode
    except subprocess.TimeoutExpired:
        code = 124
    return {
        **before,
        "exit_code": code,
        "seconds": round(time.monotonic() - start, 3),
        "result": "passed" if code == 0 else "failed",
    }


def record(ticket, command, result, notes, indexes, extra):
    if not command or any(x in command for x in ("\n", "\r", "`")):
        raise ValueError("Use a single-line check name without backticks")
    if any(i < 1 or i > len(criteria(ticket)) for i in indexes):
        raise ValueError("Unknown criterion number")
    if result == "skipped" and not notes:
        raise ValueError("Skipped validation requires --notes with the reason and remaining risk.")
    stamp = now()
    checks = current(ticket)
    checks[command] = {
        "command": command,
        "result": result,
        "at": stamp,
        "notes": notes,
        "criteria": indexes,
        **extra,
    }
    ticket["checks"] = [{**row, "requirements": requirements(ticket)} for row in checks.values()]
    note = f"- {stamp} [{result.upper()}] `{command}`"
    if indexes:
        note += " #" + ",#".join(map(str, indexes))
    if notes:
        note += " — " + notes
    old = ticket["body"]["evidence"].strip()
    ticket["body"]["evidence"] = note if old in ("", "Not recorded.") else old + "\n" + note
    ticket["updated"] = stamp
    ticket["activity"].append(f"{stamp} recorded {result} validation: {command}.")


def matrix(ticket):
    checks = list(current(ticket).values())
    return [
        {
            "id": i,
            "criterion": text,
            "evidence": [c["command"] for c in checks if i in c.get("criteria", [])],
            "results": [c["result"] for c in checks if i in c.get("criteria", [])],
        }
        for i, text in enumerate(criteria(ticket), 1)
    ]
