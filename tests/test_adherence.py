import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def session(calls):
    events = []
    for index, (name, value, outcome) in enumerate(calls):
        arg = "skill" if name == "Skill" else "command"
        call = {"type": "tool_use", "id": str(index), "name": name, "input": {arg: value}}
        events.append({"type": "assistant", "message": {"content": [call]}})
        if outcome is not None:
            result = {"type": "tool_result", "tool_use_id": str(index), "is_error": not outcome}
            events.append({"type": "user", "message": {"content": [result]}})
    return "".join(json.dumps(e) + "\n" for e in events)


class OrderedSessions(unittest.TestCase):
    def test_order_failures_missing_and_quoted_mentions_by_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            entry = ("Skill", "start", True)
            end = ("Skill", "finish", True)
            for sub in [".claude/projects/test", ".codex/pipeline/state/sessions"]:
                root = home / sub
                root.mkdir(parents=True)
                for i, calls in enumerate([[entry, end, ("Bash", "receipts check", True)],
                                            [end, entry], [entry, ("Skill", "finish", False)],
                                            [entry, ("Skill", "finish", None)],
                                            [("Bash", "echo 'receipts observe'", True)],
                                            [("Bash", "receipts check", False)]]):
                    (root / f"{i}.jsonl").write_text(session(calls))
                (root / "quoted.jsonl").write_text(json.dumps({"text": session([entry, end])}))
                (root / "subagents").mkdir()
                (root / "subagents" / "worker.jsonl").write_text(session([entry, end]))
            rollouts = home / ".codex/sessions"
            rollouts.mkdir(parents=True)
            (rollouts / "worker.jsonl").write_text(json.dumps(
                {"type": "session_meta", "payload": {"id": "worker", "source": {"subagent": {}}}}))
            (root / "worker.jsonl").write_text(session([entry, end]))
            (root / "stages.jsonl").write_text(session([
                ("Bash", "runlog.py stage receipt --skipped unavailable", True)]))
            router = home / "custom router"
            router.write_text("use entry")
            r = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "adherence.py"),
                                "--router", str(router), "--entry", "start", "--cli-driven", "other"],
                               capture_output=True, text=True, env=dict(os.environ, HOME=tmp))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            for host in ("Claude", "Codex"):
                self.assertIn(host, r.stdout)
            self.assertEqual(r.stdout.count("ordered 1/4"), 2)
            self.assertEqual(r.stdout.count("receipts check ok=1 failed=1"), 2)
            self.assertEqual(r.stdout.count("finish ok=2 failed=1 missing=1"), 2)
            self.assertIn("stage receipt ok=0 failed=0 missing=0 skipped=1", r.stdout)
            self.assertNotIn("receipts observe", r.stdout)
