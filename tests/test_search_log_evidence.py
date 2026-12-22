import contextlib
import gzip
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import search_log_evidence as evidence

TASK = "2026AZ111610169"
POINT = "识别医保声明提醒"


def record(message, task=TASK, point=POINT, second=1, service=None):
    service_text = f"[{service}] " if service else ""
    return (f"2026-11-16 11:18:{second:02d}.000 {service_text}INFO "
            f"[TaskID: {task}, Point: {point}] [worker-1] c.n.A :12 : {message}\n")


class EvidenceSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, text, name="source.out"):
        path = self.root / name
        path.write_bytes(text.encode("utf8"))
        return path

    def cli(self, args):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["search_log_evidence.py", *map(str, args)]):
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                status = evidence.main()
        return status, output.getvalue(), errors.getvalue()

    def test_exact_task_point_and_child_context(self):
        source = self.write(record("parent") + record("child", task=TASK+"->a", point=POINT+"->b")
                            + record("wrong task", task=TASK+"9") + record("other point", point="其他"))
        result = evidence.search(source, task=TASK, point=POINT)
        self.assertEqual(result["counts"]["unique_matches"], 2)
        self.assertEqual(result["matches"][1]["point_context"], POINT+"->b")
        self.assertEqual(result["matches"][1]["task_context"], TASK+"->a")

    def test_export_line_hint_is_distinct_from_physical_line(self):
        source = self.write("fount 2 times\nline 27 : " + record("truncated...")
                            + "line 27 : " + record("different"))
        result = evidence.search(source, task=TASK, point=POINT)
        self.assertEqual(result["matches"][0]["physical_line"], 2)
        self.assertEqual(result["matches"][0]["export_line_hint"], 27)
        self.assertEqual(result["counts"]["possibly_truncated_export_matches"], 1)

    def test_service_and_untagged_continuation(self):
        source = self.write(record("anchor", service="svc") + "UNATTRIBUTED body\n")
        result = evidence.search(source, task=TASK, point="svc")
        self.assertEqual(result["counts"]["physical_lines"], 2)
        self.assertEqual(len(result["matches"]), 1)
        self.assertNotIn("UNATTRIBUTED", result["matches"][0]["text"])

    def test_and_or_regex_time_and_thread(self):
        source = self.write(record("rule253 layer1 hit=false", second=1)
                            + record("rule253 layer2 hit=false", second=2)
                            + record("rule252 layer2 hit=false", second=2))
        result = evidence.search(source, task=TASK, point=POINT, contains=["rule253", "hit=false"],
                                 any_terms=["layer2", "layer3"], pattern="layer[23]",
                                 since="2026-11-16 11:18:02.000", until="2026-11-16 11:18:02.000",
                                 thread="worker-1")
        self.assertEqual(result["counts"]["unique_matches"], 1)
        self.assertIn("layer2", result["matches"][0]["text"])

    def test_dedup_and_full_output_with_bounded_preview(self):
        line = record("long " + "x"*900)
        source = self.write(line + line)
        output = self.root / "index.ndjson"
        result = evidence.search(source, task=TASK, point=POINT, limit=1, excerpt=100, output=output)
        self.assertEqual(result["counts"]["exact_duplicate_matches"], 1)
        self.assertEqual(len(result["matches"][0]["text"]), 100)
        self.assertTrue(result["matches"][0]["text_truncated_for_display"])
        self.assertIn("x"*900, json.loads(output.read_text(encoding="utf8"))["text"])
        with self.assertRaises(FileExistsError):
            evidence.search(source, task=TASK, output=output)

    def test_credentials_redacted_in_text_and_message(self):
        source = self.write(record("Authorization: Bearer abc.def.secret"))
        output = self.root / "index.ndjson"
        result = evidence.search(source, task=TASK, output=output)
        self.assertNotIn("abc.def.secret", output.read_text(encoding="utf8"))
        self.assertNotIn("abc.def.secret", json.dumps(result))

    def test_evidence_budget_reports_omissions(self):
        source = self.write(record("first") + record("second"))
        output = self.root / "limited.ndjson"
        with patch.object(evidence, "MAX_EVIDENCE", 10):
            result = evidence.search(source, task=TASK, output=output)
        self.assertEqual(result["counts"]["unique_matches"], 2)
        self.assertEqual(result["counts"]["evidence_output_records_omitted"], 2)
        self.assertEqual(output.stat().st_size, 0)

    def test_json_payload_requires_matching_task_and_point(self):
        payload = {"data": {"task_id": TASK, "auditPoint": {"name": POINT}}}
        source = self.write(json.dumps(payload, ensure_ascii=False)+"\n")
        result = evidence.search(source, task=TASK, point=POINT)
        self.assertEqual(result["counts"]["unique_matches"], 1)
        result = evidence.search(source, task=TASK, point=POINT, since="2026-11-16 11:18:00.000")
        self.assertEqual(result["counts"]["untimed_payloads_excluded"], 1)

    def test_index_refinement_preserves_source_locations(self):
        source = self.write(record("rule253") + record("rule254"))
        index = self.root / "index.ndjson"
        evidence.search(source, task=TASK, point=POINT, output=index)
        result = evidence.search_index(index, TASK, POINT, contains=["rule254"])
        self.assertEqual(result["counts"]["matched_records"], 1)
        item = result["matches"][0]
        self.assertEqual(item["file"], str(source.resolve()))
        self.assertEqual(item["physical_line"], 2)
        self.assertEqual(item["byte_offset"], len(record("rule253").encode("utf8")))

    def test_context_window_uses_seek_and_marks_context_only(self):
        first = record("anchor")
        source = self.write(first + "untagged continuation\n" + record("other", point="其他"))
        output = self.root / "context.ndjson"
        status, stdout, _ = self.cli([source, "--window-at-offset", len(first.encode("utf8")),
                                      "--window-line", 2, "--window-count", 2, "--output", output])
        self.assertEqual(status, 0)
        rows = json.loads(stdout)["rows"]
        self.assertTrue(all(x["context_only"] for x in rows))
        self.assertEqual(rows[0]["physical_line"], 2)
        self.assertIn("其他", rows[1]["text"])
        self.assertEqual(json.loads(output.read_text(encoding="utf8").splitlines()[0])["file"], str(source.resolve()))
        status, _, _ = self.cli([source, "--window-at-offset", 5, "--window-line", 2])
        self.assertEqual(status, 2)

    def test_gzip_oversize_limits_and_sha(self):
        source = self.root / "source.out.gz"
        with gzip.open(source, "wb") as handle:
            handle.write((record("x"*500) + record("ok")).encode("utf8"))
        with patch.object(evidence, "MAX_LINE", 400):
            result = evidence.search(source, task=TASK, with_hash=True)
        self.assertEqual(result["counts"]["oversized_lines_skipped"], 1)
        self.assertEqual(result["counts"]["physical_lines"], 2)
        self.assertIsNone(result["matches"][0]["byte_offset"])
        self.assertEqual(len(result["sha256"]), 64)

    def test_cli_rejects_unscoped_search_and_invalid_windows(self):
        source = self.write(record("ok"))
        for args in [[], ["--task-id", TASK, "--since", "2026-13-01"],
                     ["--task-id", TASK, "--limit", "201"],
                     ["--task-id", TASK, "--since", "2026-11-17 00:00:00.000", "--until", "2026-11-16 00:00:00.000"]]:
            with self.subTest(args=args):
                self.assertEqual(self.cli([source, *args])[0], 2)


if __name__ == "__main__":
    unittest.main()
