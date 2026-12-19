#!/usr/bin/env python3
"""Register the checkout with selected local plugin managers and install ticketctl."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "agent-ticketing-os"
PLUGIN = ROOT / "plugins" / NAME
ID = NAME + "@" + NAME
CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
CODEX = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))


def invoke(*argv):
    result = subprocess.run([*argv, "--json"], check=False, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise SystemExit(result.stderr or result.stdout)
    return json.loads(result.stdout.strip().splitlines()[-1] if argv[0] == "claude" else result.stdout)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def payload_matches(path):
    def payload(folder):
        return {
            p.relative_to(folder): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file() and p.suffix in {".py", ".md", ".html", ".yaml", ".json"}
        }

    return payload(PLUGIN) == payload(path)


def replace(path, content, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as file:
        file.write(content)
    os.chmod(file.name, mode)
    os.replace(file.name, path)


def register_codex(old):
    if old and Path(old["root"]).resolve() != ROOT:
        invoke("codex", "plugin", "marketplace", "remove", NAME)
    invoke("codex", "plugin", "marketplace", "add", str(ROOT))
    result = invoke("codex", "plugin", "add", ID)
    path = Path(result["installedPath"])
    if not payload_matches(path):
        raise SystemExit("Codex installed a stale snapshot. Check marketplace selection.")
    print("Codex verified", path)


def register_claude():
    invoke("claude", "plugin", "marketplace", "add", str(ROOT))
    invoke("claude", "plugin", "install", ID, "--scope", "user")

    def installed():
        rows = read(CLAUDE / "plugins/installed_plugins.json").get("plugins", {}).get(ID, [])
        return Path(next(r["installPath"] for r in rows if r["scope"] == "user"))

    if not payload_matches(installed()):
        # Refresh a cached release when switching to an unversioned local build.
        invoke("claude", "plugin", "uninstall", ID, "--scope", "user", "--keep-data")
        invoke("claude", "plugin", "install", ID, "--scope", "user")
    if not payload_matches(installed()):
        raise SystemExit("Claude Code installed a stale snapshot. Check marketplace selection.")
    if not read(CLAUDE / "settings.json").get("enabledPlugins", {}).get(ID):
        invoke("claude", "plugin", "enable", ID, "--scope", "user")
    print("Claude Code verified", installed())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true")
    parser.add_argument("--claude", action="store_true")
    parser.add_argument(
        "--replace-marketplace",
        action="store_true",
        help="Switch existing marketplace registrations to this checkout",
    )
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if sys.version_info < (3, 10):  # noqa: UP036 - report the requirement to older interpreters
        raise SystemExit("Python 3.10 or newer is required")
    launcher = args.prefix / "bin/ticketctl"
    marker = "#!/bin/sh\n# Agent Ticketing OS\n"
    if launcher.is_symlink() or (
        launcher.exists() and not launcher.read_bytes().startswith(marker.encode())
    ):
        raise SystemExit(f"Refusing to overwrite an unrelated command {launcher}")
    content = (
        marker
        + "exec "
        + shlex.join([sys.executable, "-B", str(PLUGIN / "scripts/ticketctl.py")])
        + ' "$@"\n'
    )
    old = None
    files = []
    if args.codex:
        old = next(
            (
                m
                for m in invoke("codex", "plugin", "marketplace", "list")["marketplaces"]
                if m["name"] == NAME
            ),
            None,
        )
        if old and Path(old["root"]).resolve() != ROOT and not args.replace_marketplace:
            raise SystemExit(
                "Existing Codex marketplace. Use --replace-marketplace to select this checkout."
            )
        files.append(CODEX / "config.toml")
    if args.claude:
        market = read(CLAUDE / "plugins/known_marketplaces.json").get(NAME)
        if market and Path(market["installLocation"]).resolve() != ROOT and not args.replace_marketplace:
            raise SystemExit(
                "Existing Claude marketplace. Use --replace-marketplace to select this checkout."
            )
        files += [
            CLAUDE / f
            for f in ("settings.json", "plugins/known_marketplaces.json", "plugins/installed_plugins.json")
        ]
    print("Source", ROOT)
    print("Targets", *[str(x) for x in [launcher, *files]])
    if args.dry_run:
        return
    saves = [f for f in [*files, launcher] if f.exists()]
    if saves:
        backup = (
            args.prefix / "share" / NAME / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        )
        backup.mkdir(mode=0o700, parents=True)
        for source in saves:
            shutil.copy2(source, backup / source.name)
        print("Settings backup", backup)
    if args.codex:
        register_codex(old)
    if args.claude:
        register_claude()
    replace(launcher, content, 0o755)
    subprocess.run([str(launcher), "--version"], check=True)
    print("Ready. Restart active agent sessions to reload skills.")


if __name__ == "__main__":
    main()
