import gzip
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prepare_task_package as prepare

TASK = "TASK_0001"
TEXT = f"2026-12-03 12:00:00.000 INFO [TaskID: {TASK}, Point: audit-point] [t] first\n"


class PackageReuseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.log"
        self.source.write_text(TEXT, encoding="utf8")
        self.cache = self.root / "cache"

    def run_prepare(self, **kwargs):
        return prepare.prepare([self.source], TASK, self.cache, **kwargs)

    def test_verified_reuse_does_not_reparse_original(self):
        first = self.run_prepare()
        with patch.object(prepare, "collect", side_effect=AssertionError("unexpected extraction")):
            second = self.run_prepare()
        self.assertEqual(first["mode"], "collected")
        self.assertEqual(second["mode"], "reused")
        self.assertEqual(first["output"], second["output"])
        self.assertEqual(second["source_validation"], "full_content_sha256")

    def test_content_change_with_preserved_size_and_mtime_invalidates(self):
        first = self.run_prepare()
        original = self.source.stat()
        self.source.write_text(TEXT.replace("first", "other"), encoding="utf8")
        os.utime(self.source, ns=(original.st_atime_ns, original.st_mtime_ns))
        second = self.run_prepare()
        self.assertEqual(second["mode"], "collected")
        self.assertNotEqual(first["output"], second["output"])
        self.assertEqual(second["rejected_candidates"], 1)
        self.assertEqual(self.run_prepare()["mode"], "reused")

    def test_parser_change_and_force_use_new_directories(self):
        first = self.run_prepare()
        with patch.object(prepare, "parser_fingerprint", return_value={"test": "new-version"}):
            second = self.run_prepare()
        forced = self.run_prepare(force=True)
        self.assertEqual(len({first["output"], second["output"], forced["output"]}), 3)

    def test_corrupt_artifact_and_summary_are_not_reused(self):
        first = self.run_prepare()
        Path(first["task_index"]).write_text("", encoding="utf8")
        second = self.run_prepare()
        self.assertEqual(second["mode"], "collected")
        (Path(second["output"]) / "summary.json").write_text("{}", encoding="utf8")
        third = self.run_prepare()
        self.assertEqual(third["mode"], "collected")

    def test_gzip_uses_same_digest_during_collection_and_reuse(self):
        self.source = self.root / "source.log.gz"
        with gzip.open(self.source, "wb") as handle:
            handle.write(TEXT.encode("utf8"))
        first = self.run_prepare()
        second = self.run_prepare()
        self.assertEqual(second["mode"], "reused")
        self.assertEqual(first["output"], second["output"])

    def test_incomplete_package_remains_incomplete_when_reused(self):
        with patch("extract_task_scope.TASK_BUDGET", 1):
            first = self.run_prepare()
        second = self.run_prepare()
        self.assertEqual(first["package"]["status"], "incomplete")
        self.assertEqual(second["package"]["status"], "incomplete")
        self.assertTrue(second["package"]["negative_conclusion_blocked"])


if __name__ == "__main__":
    unittest.main()
