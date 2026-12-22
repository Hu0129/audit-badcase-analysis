import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from locate_audit_source import locate


class SourceLocatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "Audit.java"
        self.source.write_text("class Audit {\nvoid execute() {}\n}\n", encoding="utf8")
        self.routes = self.root / "routes.json"
        self.routes.write_text(json.dumps({"points": {"test": [
            {"path": "Audit.java", "anchors": {"entry": "void execute("}}
        ]}}), encoding="utf8")

    def test_hash_match_reuses_anchors_and_changes_refresh_them(self):
        first = locate(self.root, "test", self.routes)
        baseline = self.root / "baseline.json"
        baseline.write_text(json.dumps(first), encoding="utf8")
        second = locate(self.root, "test", self.routes, baseline)
        self.assertEqual(second["points"]["test"][0]["status"], "unchanged")
        self.source.write_text("// inserted\nclass Audit {\nvoid execute() {}\n}\n", encoding="utf8")
        changed = locate(self.root, "test", self.routes, baseline)
        item = changed["points"]["test"][0]
        self.assertEqual(item["status"], "changed")
        self.assertEqual(item["anchors"][0]["lines"], [3])
        self.assertFalse(changed["deployment_revision_verified"])

    def test_missing_file_and_missing_anchor_are_explicit(self):
        self.source.write_text("class Audit {}", encoding="utf8")
        result = locate(self.root, "test", self.routes)
        self.assertEqual(result["points"]["test"][0]["missing_anchors"], ["entry"])
        self.source.unlink()
        result = locate(self.root, "test", self.routes)
        self.assertEqual(result["points"]["test"][0]["status"], "missing")

    def test_changed_route_does_not_reuse_old_anchors(self):
        first = locate(self.root, "test", self.routes)
        baseline = self.root / "baseline.json"
        baseline.write_text(json.dumps(first), encoding="utf8")
        self.routes.write_text(self.routes.read_text(encoding="utf8").replace("void execute(", "missing("),
                               encoding="utf8")
        result = locate(self.root, "test", self.routes, baseline)
        self.assertEqual(result["points"]["test"][0]["missing_anchors"], ["entry"])

    def test_route_cannot_escape_source_root(self):
        self.routes.write_text(json.dumps({"points": {"test": [
            {"path": "../outside.java", "anchors": {}}
        ]}}), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "escapes"):
            locate(self.root, "test", self.routes)


if __name__ == "__main__":
    unittest.main()
