import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CommandWorkflowTests(unittest.TestCase):
    def call(self, script, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script),
                                 *map(str, args)], capture_output=True, text=True, encoding="utf8",
                                env=env, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_prepare_refine_reuse_with_unicode_paths(self):
        with tempfile.TemporaryDirectory(prefix="audit-") as directory:
            root = Path(directory)
            logs = sorted((ROOT / "tests" / "fixtures").glob("rotation-*.log"))
            prepared = self.call("prepare_task_package.py", *logs, "--task-id", "REVIEW_TASK_01",
                                 "--cache-root", root / "cache")
            self.assertEqual(prepared["mode"], "collected")
            point = root / "point.ndjson"
            result = self.call("search_log_evidence.py", prepared["task_index"], "--from-index",
                               "--task-id", "REVIEW_TASK_01", "--point", "privacy-review",
                               "--limit", "1", "--output", point)
            self.assertEqual(result["counts"]["matched_records"], 6)
            self.assertEqual(len(result["matches"]), 1)
            self.assertTrue(Path(str(point) + ".meta.json").exists())
            next_result = self.call("search_log_evidence.py", point, "--from-index",
                                    "--task-id", "REVIEW_TASK_01", "--contains", "assistant message")
            self.assertEqual(next_result["counts"]["matched_records"], 1)
            self.assertEqual(len(next_result["package"]["filters"]), 2)
            self.assertTrue(next_result["package"]["negative_conclusion_blocked"])
            reused = self.call("prepare_task_package.py", *logs, "--task-id", "REVIEW_TASK_01",
                               "--cache-root", root / "cache")
            self.assertEqual(reused["mode"], "reused")
            self.assertEqual(reused["task_index"], prepared["task_index"])


if __name__ == "__main__":
    unittest.main()
