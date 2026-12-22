import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import extract_task_scope as scope
import search_log_evidence as search
from evidence_manifest import load_integrity, sidecar_path

TASK = "TASK_0001"
POINT = "audit-point"


def log(body):
    return f"2026-12-03 12:00:00.000 INFO [TaskID: {TASK}, Point: {POINT}] [t] {body}\n"


class EvidenceIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.log"
        self.source.write_text(log("first") + log("second"), encoding="utf8")

    def test_omissions_survive_empty_and_repeated_refinement(self):
        package = self.root / "package"
        with patch.object(scope, "TASK_BUDGET", 1):
            scope.collect(self.source, TASK, package)
        first = self.root / "first.ndjson"
        result = search.search_index(package / "task.ndjson", TASK, POINT, output=first)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["package"]["task_output_omitted"], 2)
        self.assertEqual(result["package"]["status"], "incomplete")
        second = self.root / "second.ndjson"
        search.search_index(first, TASK, output=second)
        inherited = load_integrity(second, TASK)
        self.assertEqual(inherited["task_output_omitted"], 2)
        self.assertEqual(len(inherited["filters"]), 2)
        self.assertTrue(inherited["negative_conclusion_blocked"])

    def test_filtered_output_budget_is_inherited(self):
        package = self.root / "package"
        scope.collect(self.source, TASK, package)
        output = self.root / "filtered.ndjson"
        with patch.object(search, "MAX_EVIDENCE", 1):
            search.search_index(package / "task.ndjson", TASK, output=output)
        downstream = search.search_index(output, TASK)
        self.assertEqual(downstream["package"]["derived_output_omitted"], 2)
        self.assertEqual(downstream["package"]["status"], "incomplete")

    def test_modified_package_and_filtered_index_are_rejected(self):
        package = self.root / "package"
        scope.collect(self.source, TASK, package)
        index = package / "task.ndjson"
        output = self.root / "filtered.ndjson"
        search.search_index(index, TASK, output=output)
        output.write_text("", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "changed"):
            search.search_index(output, TASK)
        index.write_text("", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "changed"):
            search.search_index(index, TASK)

    def test_legacy_index_is_unknown_not_complete(self):
        index = self.root / "legacy.ndjson"
        index.write_text("", encoding="utf8")
        result = search.search_index(index, TASK)
        self.assertEqual(result["package"]["status"], "unknown")
        self.assertTrue(result["package"]["negative_conclusion_blocked"])

    def test_wrong_task_metadata_is_rejected(self):
        package = self.root / "package"
        scope.collect(self.source, TASK, package)
        with self.assertRaisesRegex(ValueError, "task-id"):
            search.search_index(package / "task.ndjson", "OTHER")

    def test_untimed_exclusions_remain_visible(self):
        index = self.root / "index.ndjson"
        index.write_text(json.dumps({"file": "source.log", "physical_line": 1,
                                    "text": "body", "task": TASK}) + "\n", encoding="utf8")
        result = search.search_index(index, TASK, since="2026-12-03 00:00:00.000")
        self.assertEqual(result["counts"]["untimed_payloads_excluded"], 1)
        self.assertTrue(result["package"]["negative_conclusion_blocked"])

    def test_existing_sidecar_is_not_overwritten(self):
        index = self.root / "index.ndjson"
        sidecar_path(index).write_text("keep", encoding="utf8")
        with self.assertRaises(FileExistsError):
            search.search(self.source, TASK, output=index)
        self.assertEqual(sidecar_path(index).read_text(encoding="utf8"), "keep")


if __name__ == "__main__":
    unittest.main()
