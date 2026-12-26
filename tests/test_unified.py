"""End-to-end regressions for the unified local engine."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1] / "plugins/agent-ticketing-os/scripts/ticketctl.py"

with patch.object(sys, "path", [str(ENGINE.parent), *sys.path]):
    from agent_ticketing import cli, evidence


class Unified(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.root = self.workspace / "example"
        self.root.mkdir()
        self.d = self.root / ".tickets"

    def ctl(self, *args, ok=True, root=None, payload=None):
        result = subprocess.run(
            [sys.executable, str(ENGINE), "--root", str(root or self.root), *args],
            check=False,
            capture_output=True,
            text=True,
            input=json.dumps(payload) if payload is not None else None,
        )
        self.assertEqual(result.returncode == 0, ok, (args, result.stdout, result.stderr))
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout.strip()

    def data(self, *args, **kwargs):
        return json.loads(self.ctl(*args, "--json", **kwargs))

    def git(self, *args):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.email=test@example.org",
                "-c",
                "user.name=Example",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            cwd=self.root,
            text=True,
            stderr=subprocess.STDOUT,
        )

    def ready(self, *args, title="Prevent repeated charges", **kw):
        return self.data(
            "new",
            "--title",
            title,
            "--status",
            "ready",
            "--context",
            "Avoid duplicate payments",
            "--acceptance",
            "- [x] one charge",
            "--validation",
            "Exercise payment retry",
            *args,
            **kw,
        )

    def test_aliases_keep_canonical_identity_and_detect_dirty_handoff(self):
        self.git("init", "-q")
        self.ctl("install")
        row = self.ready()
        self.ctl("edit", row["id"], "--external-id", "linear=PAY-42")
        self.assertEqual(self.data("context", row["uid"])["id"], row["id"])
        self.ctl("handoff", "PAY-42", "--next", "Verify checkout")
        (self.root / "app.py").write_text("print(42)")
        self.assertTrue(self.data("resume")["since_handoff"]["source_changed"])
        self.ctl("edit", "PAY-42", "--priority", "P1")
        self.assertEqual(self.data("show", "PAY-42")["id"], row["id"])
        self.ctl("sprint", "start", "--name", "Trial", "--goal", "Checkout", "--tickets", "PAY-42")
        self.assertEqual(self.data("sprint", "status")["tickets"], [row["id"]])

    def test_external_primary_upgrade_preserves_instructions_and_missing_boards(self):
        self.d.mkdir()
        config = {"schema_version": 2, "system_version": "0.4.0", "project": {"name": "Example"},
                  "operating": {"managed_agent_instructions": False, "profile": "compact"},
                  "ticketing": {}, "workflow": {"policy": "standard"},
                  "trackers": {"linear": {"enabled": True, "mode": "external-primary"}}}
        (self.d / "config.json").write_text(json.dumps(config))
        custom = "<!-- agent-ticketing-os:start -->\nLinear only\n<!-- agent-ticketing-os:end -->"
        for name in ("AGENTS.md", "CLAUDE.md"):
            (self.root / name).write_text(custom)
        self.ctl("install")
        upgraded = json.loads((self.d / "config.json").read_text())
        self.assertEqual(upgraded["system_version"], "0.5.1")
        self.assertEqual(upgraded["schema_version"], 2)
        self.ctl("doctor", "--repair")
        self.assertIn("status in Linear", self.ctl("context"))
        self.assertFalse((self.d / "REGISTRY.json").exists())
        self.assertFalse((self.d / "BOARD.md").exists())
        self.assertEqual(self.data("install", "--dry-run")["changes"], [])
        self.ready()
        self.assertTrue((self.d / "BOARD.md").exists())
        self.ctl("uninstall", "--apply")
        for name in ("AGENTS.md", "CLAUDE.md"):
            self.assertEqual((self.root / name).read_text(), custom)

    def test_preflight_ownership_and_detach(self):
        user = self.root / "tickets.md"
        user.write_text("My planning notes")
        self.ctl("install", "--profile", "guarded", "--dry-run", ok=False)
        self.assertFalse(self.d.exists())
        self.ctl("install", "--profile", "guarded", ok=False)
        self.assertEqual(user.read_text(), "My planning notes")
        self.assertFalse((self.d / "config.json").exists())
        self.ctl("install", "--operating", "extended")
        self.ctl("install")
        self.assertEqual(
            json.loads((self.d / "config.json").read_text())["operating"]["profile"], "extended"
        )
        self.assertEqual(self.data("install", "--dry-run")["changes"], [])
        self.ctl("uninstall")
        self.assertTrue((self.root / "AGENTS.md").exists())
        self.ctl("uninstall", "--apply")
        self.assertFalse((self.root / "AGENTS.md").exists())
        self.assertTrue((self.d / "config.json").exists())

    def test_failed_migration_preview_and_retry(self):
        self.d.mkdir()
        config = self.d / "config.json"
        config.write_text('{"schema_version":1}')
        legacy = self.d / "REGISTRY.json"
        legacy.write_text('{"tickets":[{"id":"T-0001","status":"unknown","title":"Legacy"}]}')
        for args in [("migrate", "--dry-run"), ("install",), ("install",)]:
            self.ctl(*args, ok=False)
            self.assertEqual(json.loads(config.read_text())["schema_version"], 1)
            self.assertTrue(json.loads(legacy.read_text())["tickets"])

    def test_markdown_rejection_and_recovery(self):
        self.ctl("install")
        row = self.ready()
        path = self.root / row["file"]
        raw = path.read_text()
        for heading in ("## Reproduction", "## Validation Plan"):
            self.ctl("edit", row["id"], "--notes", "New notes\n" + heading + "\nText", ok=False)
            self.assertEqual(path.read_text(), raw)
        self.ctl("edit", row["id"], "--notes", "```md\n## Reproduction\n```")
        good = self.workspace / "corrected.md"
        good.write_text(path.read_text())
        path.write_text(path.read_text() + "\n## Bad section\n")
        self.ctl("doctor", ok=False)
        self.ctl("recover", path.name, "--from-file", str(good), "--apply")
        self.ctl("doctor")

    def test_dependencies_and_work_selection(self):
        self.ctl("install", "--profile", "guarded")
        a = self.ready()["id"]
        b = self.ready("--blocks", a, title="Payment API")["id"]
        self.assertEqual(self.data("context", "--next")["id"], b)
        self.assertEqual(self.data("recommend")["ranked"][0]["unblocks"], [a])
        self.ctl("move", a, "in_progress", ok=False)
        self.ctl("new", "--title", "Broken", "--depends-on", "T-9999", ok=False)
        self.ctl("doctor")
        self.ctl("edit", b, "--context", "TBD")
        self.assertIsNone(self.data("next"))
        self.ctl("doctor", ok=False)

    def test_doctor_shares_one_lazy_source_scan_per_run(self):
        self.git("init", "-q")
        self.ctl("install")
        a = self.ready()["id"]
        b = self.ready(title="Retry API")["id"]
        for ticket in (a, b):
            self.ctl("move", ticket, "in_progress")
            self.ctl("move", ticket, "review")

        def doctor(expected_scans):
            with (
                patch.object(evidence, "source", wraps=evidence.source) as scan,
                redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(cli.main(["--root", str(self.root), "doctor", "--json"]), 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report["errors"], [])
            self.assertEqual(scan.call_count, expected_scans)
            return report["warnings"]

        self.assertEqual(doctor(0), [])
        self.ctl("validate", a, "--command", "api", "--result", "failed")
        self.ctl("validate", b, "--command", "retry", "--result", "passed")
        failure = f"{a}: failed check: api"
        self.assertEqual(doctor(1), [failure])
        (self.root / "source.py").write_text("print(42)")
        self.ctl("validate", a, "--command", "current", "--result", "passed")
        expected = [failure, f"{a}: stale validation: api", f"{b}: stale validation: retry"]
        self.assertEqual(doctor(1), expected)
        self.ctl("install", "--profile", "guarded")
        self.assertEqual(self.data("doctor", ok=False)["errors"], expected)

    def test_doctor_reports_concurrent_source_and_ticket_changes(self):
        self.git("init", "-q")
        self.ctl("install")
        row = self.ready()
        self.ctl("move", row["id"], "in_progress")
        self.ctl("move", row["id"], "review")
        app = self.root / "app.py"
        app.write_text("print(1)")
        self.ctl("validate", row["id"], "--result", "passed")
        original = evidence.source

        def check_change(path, message):
            def scan(*args, **kwargs):
                result = original(*args, **kwargs)
                with path.open("a", encoding="utf-8") as handle:
                    handle.write("\n")
                return result

            with patch.object(evidence, "source", scan), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(["--root", str(self.root), "doctor", "--json"]), 1)
            self.assertIn(message, json.loads(out.getvalue())["error"])

        check_change(app, "Source changed during doctor")
        check_change(self.root / row["file"], "Ticket data changed during doctor")

    def test_failed_and_stale_checks_reopen(self):
        self.git("init", "-q")
        self.ctl("install", "--profile", "guarded")
        t = self.ready()["id"]
        self.ctl("move", t, "in_progress")
        self.ctl("move", t, "review")
        close = ("close", t, "--resolution", "fixed")
        check = ("validate", t, "--command", "retry", "--result")
        self.ctl(*check, "passed")
        self.ctl(*check, "failed")
        self.ctl(*close, ok=False)
        self.ctl("validate", t, "--command", "unrelated", "--result", "passed")
        self.ctl(*close, ok=False)
        self.ctl(*check, "passed")
        (self.root / "source.py").write_text("print(42)")
        self.ctl(*close, ok=False)
        self.ctl(*check, "passed")
        self.ctl("validate", t, "--command", "unrelated", "--result", "passed")
        self.ctl(*close)
        self.ctl("reopen", t, "--status", "ready", "--reason", "regression")
        self.ctl("move", t, "in_progress")
        self.ctl("move", t, "review")
        self.ctl(*close, ok=False)
        self.ctl(
            "validate",
            t,
            "--criterion",
            "1",
            "--run",
            sys.executable,
            "-c",
            "raise SystemExit(2)",
            ok=False,
        )
        self.assertEqual(self.data("review", t)["checks"][0]["exit_code"], 2)

    def test_claims_and_ids_across_worktrees(self):
        self.git("init", "-q")
        self.ctl("install")
        a = self.ready("--files", "api.py")["id"]
        self.git("add", ".")
        self.git("commit", "-qm", "setup")
        other = self.workspace / "second"
        self.git("worktree", "add", "-b", "parallel", str(other))
        self.ctl("move", a, "in_progress", "--agent", "A")
        self.ctl("move", a, "in_progress", "--agent", "B", root=other, ok=False)
        b = self.ready("--files", "api.py", title="Other task", root=other)["id"]
        self.ctl("claim", b, "--agent", "B", root=other, ok=False)
        c = self.ready(title="Third")["id"]
        self.assertNotEqual(b, c)
        self.ctl("release", a, "--agent", "B", root=other, ok=False)
        self.ctl("release", a, "--agent", "A")
        self.ctl("claim", b, "--agent", "B", root=other)

    def test_linear_preview_import_and_drift(self):
        self.ctl("install")
        self.ctl("tracker-setup", "--provider", "linear", "--mode", "external-primary")
        row = {
            "id": "EX-42",
            "uuid": "immutable",
            "priority": {"value": 0},
            "title": "First task",
            "status": "In Review",
            "statusType": "started",
        }
        p = {"issues": [row], "hasNextPage": True}
        initial = self.data("reconcile", payload=p)
        self.assertEqual(self.data("list"), [])
        self.assertEqual(initial["records"][0]["external"]["status"], "review")
        self.assertNotIn("priority", initial["records"][0]["external"])
        self.data("reconcile", "--apply", initial["approval"], "--ids", "EX-42", "--import-new", payload=p)
        row["id"] = "MOVE-77"
        row["title"] = "Renamed task"
        preview = self.data("reconcile", payload=p)
        self.assertEqual(preview["records"][0]["local"], "T-0001")
        self.ctl("reconcile", "--apply", initial["approval"], "--ids", "MOVE-77", payload=p, ok=False)
        self.ctl(
            "reconcile", "--apply", preview["approval"], "--ids", "MOVE-77", "--fields", "title", payload=p
        )
        ctx = self.data("context", "T-0001")
        self.assertEqual(ctx["external_ids"]["linear"], "MOVE-77")
        self.assertEqual(ctx["title"], "Renamed task")
        self.assertEqual(ctx["status"], "inbox")
        self.ready()
        self.ctl("edit", "T-0002", "--external-id", "linear=move-77", ok=False)
        self.ctl("doctor")

    def test_handoff_recommendations_and_scope(self):
        self.ctl("install")
        a = self.ready("--files", "api.py")["id"]
        b = self.ready("--files", "api.py", title="Related change")["id"]
        self.ctl("claim", a, "--agent", "backend")
        self.assertIsNone(self.data("next"))
        self.assertIn("overlap", self.data("recommend")["excluded"][b][0])
        self.ctl("release", a, "--agent", "backend")
        self.ctl("handoff", a, "--next", "Review the retry tests", "--risk", "Timeout")
        self.ctl("comment", a, "Payment pending")
        d = self.data("resume", a)
        self.assertEqual(d["next_action"], "Review the retry tests")
        self.assertIn("pending", d["since_handoff"]["activity"][0])
        self.ctl("sprint", "start", "--name", "R", "--goal", "Shipping", "--tickets", b)
        self.assertEqual(self.data("context", "--next")["id"], b)
        self.assertEqual(self.data("sprint", "status")["suggested_carryover"], [b])

    def test_rollback_and_views(self):
        self.ctl("install")
        self.ready()
        self.ready("--depends-on", "T-0001", title="Retry UI")
        (self.d / "BOARD.md").write_text("Manually edited")
        self.ctl("comment", "T-0002", "Do not persist", ok=False)
        self.assertNotIn("Do not persist", self.ctl("show", "T-0002"))
        self.ctl("doctor", ok=False)
        self.ctl("doctor", "--repair", "--dry-run")
        self.assertEqual((self.d / "BOARD.md").read_text(), "Manually edited")
        self.ctl("doctor", "--repair")
        self.assertTrue(list((self.d / "backups/views").glob("*/.tickets/BOARD.md")))

    def test_cache_refresh_and_session_limit(self):
        self.git("init", "-q")
        self.ctl("install")
        row = self.ready()
        path = self.root / row["file"]
        raw = path.read_text()
        meta, body = raw.split("---", 2)[1:]
        data = json.loads(meta)
        data.pop("uid")
        for n in range(2, 43):
            key = f"T-{n:04d}"
            data.update(id=key, status="blocked")
            (path.parent / f"{key}-example.md").write_text(
                "---\n" + json.dumps(data) + "\n---" + body.replace(row["id"], key)
            )
        self.ctl("render")
        session = self.data("context", "--brief")
        self.assertEqual(len(session["active"]), 3)
        self.assertEqual(session["omitted"]["active"], 38)
        path.write_text(raw.replace(row["title"], "Changed title"))
        self.assertEqual(self.data("context", row["id"])["title"], "Changed title")

    def test_parallel_recommendations_respect_scope_without_claiming_work(self):
        self.ctl("install")
        self.ready()
        a = self.ready("--files", "api.py", title="API")["id"]
        b = self.ready("--files", "api.py,db.py", title="Storage")["id"]
        c = self.ready("--files", "ui.py", title="Client")["id"]
        self.ctl("edit", c, "--external-id", "linear=ENG-42")
        self.ready("--files", "tests.py", "--depends-on", a, title="Integration")
        before = {p: p.read_bytes() for p in self.d.rglob("*") if p.is_file()}
        plan = self.data("recommend", "--parallel", "3")
        self.assertEqual([r["id"] for r in plan["ranked"]], [a, c])
        self.assertEqual(plan["ranked"][1]["external_ids"]["linear"], "ENG-42")
        self.assertIn(a, plan["excluded"][b][0])
        self.assertEqual(before, {p: p.read_bytes() for p in self.d.rglob("*") if p.is_file()})

    def test_commit_review_rejects_drift(self):
        self.git("init", "-q")
        self.ctl("install")
        key = self.ready("--risk", "high")["id"]
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        head = self.git("rev-parse", "HEAD").strip()
        self.assertEqual(self.data("review", key, "--head", head)["review_effort"], "high")
        (self.root / "file").write_text("change")
        self.ctl("review", key, "--head", head, ok=False)
        self.git("add", ".")
        self.git("commit", "-qm", "update")
        self.ctl("review", key, "--head", head, ok=False)
        review = self.data("review", key, "--head", self.git("rev-parse", "HEAD").strip())
        self.assertEqual(review["workspace"]["changed"], ["file"])

    def test_cli_has_no_automation_or_dashboard(self):
        help_text = self.ctl("--help")
        for name in ("dashboard", "lanes", "batch", "release-check", "investigate"):
            self.assertNotIn(name, help_text)
        self.assertFalse((ENGINE.parent / "lanectl.py").exists())


if __name__ == "__main__":
    unittest.main()
