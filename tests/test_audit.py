import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AuditTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cc = self.home / ".claude"
        self.file = self.cc / "skills" / "synced" / "demo" / "SKILL.md"
        self.file.parent.mkdir(parents=True)
        self.file.write_text('---\nname: demo\ndescription: "A: B"\n---\n')
        (self.cc / "CLAUDE.md").write_text('use \x60demo\x60')
        self.script = self.home / "my hook.py"
        self.script.touch()
        (self.cc / "settings.json").write_text(json.dumps(
            {"hooks": [{"command": f'{sys.executable} "{self.script}"'}]}))
        codex = self.home / ".codex"
        (codex / "pipeline").mkdir(parents=True)
        (codex / "skills").mkdir()
        (codex / "skills" / "demo").symlink_to(self.file.parent)
        self.manifest = codex / "pipeline" / "sources.json"
        self.manifest.write_text(json.dumps({"skills": {"demo": {
            "link_name": "demo", "path": str(self.file),
            "sha256": hashlib.sha256(self.file.read_bytes()).hexdigest()}}}))

    def audit(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "audit.py"), *args], text=True,
                              cwd=self.home, capture_output=True, env=dict(os.environ, HOME=str(self.home)))

    def test_both_hosts_quoted_path_and_nested_skills(self):
        r = self.audit()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("codex:1", r.stdout)
        self.assertNotIn("[hooks]", r.stdout)
        self.assertNotIn("[skill]", r.stdout)
        self.assertFalse((self.cc / "skills/setup-audit/snapshot.json").exists())

    def test_claude_only_with_optional_router(self):
        (self.home / ".codex").rename(self.home / "unused")
        router = self.cc / "CLAUDE.md"
        router.unlink()
        r = self.audit()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("WARN", r.stdout)
        router.write_text("@rules.md\n`@ignored.md`\n")
        rules = self.cc / "rules.md"
        rules.write_text("## The spine\n| 1 | start | `demo` | - |\n")
        r = self.audit("--full")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("nodes 1", r.stdout)
        self.assertNotIn("Codex: sessions", r.stdout)
        rules.write_text("@CLAUDE.md")
        r = self.audit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("import cycle", r.stdout)

    def test_invalid_yaml_detected_with_no_manifest(self):
        (self.home / ".codex").rename(self.home / "unused")
        self.file.write_text("---\nname: demo\ndescription: invalid: colon\n---\n")
        r = self.audit()
        self.assertEqual(r.returncode, 1)
        self.assertIn("YAML", r.stdout)

    def test_missing_script_not_hidden_by_interpreter(self):
        self.script.unlink()
        self.assertEqual(self.audit().returncode, 1)

    def test_relative_and_quoted_hook_scripts(self):
        (self.home / "hooks").mkdir()
        (self.home / "hooks/ok.py").touch()
        for script, status in [("hooks/gone.py", 1), ("hooks/ok.py", 0),
                               ("-I -B hooks/gone.py", 1), ("-B -I hooks/ok.py", 0),
                               ("'$HOME/my hook.py'", 1), ('"$HOME/my hook.py"', 0),
                               (f"'{self.script}'", 0)]:
            with self.subTest(script=script):
                (self.cc / "settings.json").write_text(json.dumps(
                    {"hooks": [{"command": f'"{sys.executable}" {script}'}]}))
                r = self.audit()
                self.assertEqual(r.returncode, status, r.stdout + r.stderr)
                self.assertEqual("[hooks]" in r.stdout, bool(status), r.stdout)

    def test_manifest_drift_fails(self):
        self.file.write_text(self.file.read_text() + "updated")
        self.assertEqual(self.audit().returncode, 1)

    def test_native_binding_must_match_pinned_source_even_with_root(self):
        other = self.home / "other"
        other.mkdir()
        (other / "SKILL.md").write_text(self.file.read_text() + "different instructions")
        link = self.home / ".codex/skills/demo"
        link.unlink()
        link.symlink_to(other)
        manifest = json.loads(self.manifest.read_text())
        manifest["skills"]["demo"]["root"] = str(other)
        self.manifest.write_text(json.dumps(manifest))
        r = self.audit()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("[codex] demo: native binding", r.stdout)

    def test_child_failure_and_options_forwarded(self):
        r = self.audit("--adherence", "--router", str(self.home / "missing router"),
                       "--entry", "demo", "--cli-driven", "other")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing router", r.stderr)
        self.assertNotIn("expected one argument", r.stderr)

    def test_graph_failure_is_visible(self):
        r = self.audit("--graph", "--router", str(self.home / "missing router"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("missing router", r.stdout + r.stderr)
