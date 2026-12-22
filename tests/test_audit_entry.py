import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import audit_entry


def annotation(task_id="REVIEW_TASK_01", point="个人隐私", record_id="finding-1", page=2):
    return {
        "id": record_id,
        "audit_task_id": "audit-" + record_id,
        "task_id": task_id,
        "finding_type": "FALSE_REPORT",
        "audit_point_code": "PERSONAL_PRIVACY",
        "audit_point_name": point,
        "file_name": "synthetic.docx",
        "content": "tips: Synthetic\nreason: Synthetic reason",
        "positions": [{"page_number": page, "bbox": [1, 2, 3, 4]}],
        "created_time": 1796367363843,
        "updated_time": 1796367363843,
    }


def saved_response(rows):
    return {
        "code": "00000",
        "msg": "ok",
        "data": {"rows": rows, "total": len(rows), "page_num": 1, "page_size": 100, "sorts": []},
    }


def synthetic_log(task_id="REVIEW_TASK_01", point="个人隐私"):
    return (
        f"2026-12-03 12:00:00.000 [privacy-service] INFO "
        f"[TaskID: {task_id}, Point: {point}] [thread-1] c.n.Audit :1 : begin\n"
        f"2026-12-03 12:00:01.000 [privacy-service] INFO "
        f"[TaskID: {task_id}, Point: {point}] [thread-1] c.n.Audit :2 : final response output=[]\n"
    )


class AuditEntryTests(unittest.TestCase):
    def cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = audit_entry.main(list(map(str, args)))
        self.assertEqual(status, 0)
        return json.loads(output.getvalue())

    def test_batch_prepare_creates_annotation_report_and_manual_log_template(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "response.json"
            source.write_text(json.dumps(saved_response([
                annotation(record_id="a"),
                annotation(record_id="b", task_id="REVIEW_TASK_02", page=3),
            ])), encoding="utf-8")
            output_dir = root / "batch"
            result = self.cli(
                "batch", "prepare",
                "--start-date", "2026-12-03",
                "--end-date", "2026-12-03",
                "--input-json", source,
                "--output-dir", output_dir,
            )
            self.assertEqual(result["annotations"], 2)
            manifest = json.loads((output_dir / "batch-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["groups"][0]["tasks"][0]["task_id"], "REVIEW_TASK_01")
            mapping = json.loads((output_dir / "logs-to-add.json").read_text(encoding="utf-8"))
            self.assertEqual(mapping["个人隐私"], [])
            self.assertTrue((output_dir / "false-report-annotations-by-audit-point.md").is_file())

    def test_batch_analyze_builds_scoped_evidence_without_page_filter(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "summary.out"
            log.write_text(synthetic_log(), encoding="utf-8")
            manifest = root / "batch-manifest.json"
            manifest.write_text(json.dumps({
                "schema_version": 1,
                "mode": "batch",
                "groups": [{
                    "name": "个人隐私",
                    "annotation_count": 1,
                    "tasks": [{
                        "task_id": "REVIEW_TASK_01",
                        "point_names": ["个人隐私"],
                        "pages": [2],
                        "annotation_count": 1,
                    }],
                }],
            }, ensure_ascii=False), encoding="utf-8")
            mapping = root / "logs.json"
            mapping.write_text(json.dumps({"个人隐私": [str(log)]}, ensure_ascii=False), encoding="utf-8")
            result = self.cli("batch", "analyze", "--manifest", manifest, "--logs-json", mapping)
            ready = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
            task = ready["groups"][0]["tasks"][0]
            self.assertEqual(task["points"][0]["route"]["id"], "personal-privacy")
            self.assertEqual(task["points"][0]["matched_records"], 2)
            self.assertTrue(Path(task["points"][0]["metadata"]).is_file())
            self.assertTrue(Path(result["start_analysis"]).is_file())

    def test_single_task_prepares_route_and_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "single.out"
            log.write_text(synthetic_log(), encoding="utf-8")
            output_dir = root / "single"
            result = self.cli(
                "single",
                "--task-id", "REVIEW_TASK_01",
                "--point", "个人隐私",
                "--page", "2",
                "--feedback", "p2 出现误报，需要核对最终 finding",
                "--log", log,
                "--output-dir", output_dir,
            )
            self.assertEqual(result["route"]["id"], "personal-privacy")
            brief = json.loads((output_dir / "analysis-ready.json").read_text(encoding="utf-8"))
            self.assertEqual(brief["pages"], [2])
            self.assertEqual(brief["matched_records"], 2)
            self.assertIsNone(brief["material_evidence"])

    def test_single_can_request_verified_material_without_automatic_download(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "single.out"
            log.write_text(synthetic_log(), encoding="utf-8")
            output_dir = root / "single"
            material = {"path": str(output_dir / "material-evidence" / "original.pptx"),
                        "sha256": "a" * 64}
            with patch.object(audit_entry, "download_material", return_value=material) as downloader:
                result = self.cli(
                    "single", "--task-id", "REVIEW_TASK_01", "--point", "个人隐私",
                    "--feedback", "需要核对原稿", "--log", log, "--output-dir", output_dir,
                    "--audit-task-id", "b" * 32, "--environment", "uat",
                    "--fetch-material", "--allow-network",
                )
            downloader.assert_called_once()
            self.assertEqual(downloader.call_args.args[:4],
                             ("REVIEW_TASK_01", "b" * 32, "uat", "original"))
            self.assertEqual(result["material_evidence"], material)

    def test_single_does_not_start_when_material_authorization_inputs_are_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            log = root / "single.out"
            log.write_text(synthetic_log(), encoding="utf-8")
            output_dir = root / "single"
            with self.assertRaises(SystemExit) as raised:
                with contextlib.redirect_stderr(io.StringIO()):
                    audit_entry.main([
                        "single", "--task-id", "REVIEW_TASK_01", "--point", "个人隐私",
                        "--feedback", "需要原稿", "--log", str(log), "--output-dir", str(output_dir),
                        "--fetch-material",
                    ])
            self.assertEqual(raised.exception.code, 2)
            self.assertFalse(output_dir.exists())

    def test_batch_rejects_remote_log_urls(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "schema_version": 1,
                "mode": "batch",
                "groups": [{"name": "个人隐私", "tasks": []}],
            }, ensure_ascii=False), encoding="utf-8")
            mapping = root / "logs.json"
            mapping.write_text(json.dumps({"个人隐私": ["https://example.test/log.zip"]},
                                          ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(SystemExit) as raised:
                with contextlib.redirect_stderr(io.StringIO()):
                    audit_entry.main(["batch", "analyze", "--manifest", str(manifest),
                                      "--logs-json", str(mapping)])
            self.assertEqual(raised.exception.code, 2)

    def test_batch_missing_log_group_keeps_affected_task_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "schema_version": 1,
                "mode": "batch",
                "groups": [{
                    "name": "个人隐私",
                    "annotation_count": 1,
                    "tasks": [{
                        "task_id": "REVIEW_TASK_01",
                        "point_names": ["个人隐私"],
                        "pages": [2],
                        "annotation_count": 1,
                    }],
                }],
            }, ensure_ascii=False), encoding="utf-8")
            mapping = root / "logs.json"
            mapping.write_text(json.dumps({"个人隐私": []}, ensure_ascii=False), encoding="utf-8")
            result = self.cli("batch", "analyze", "--manifest", manifest, "--logs-json", mapping)
            ready = json.loads(Path(result["manifest"]).read_text(encoding="utf-8"))
            group = ready["groups"][0]
            self.assertEqual(group["status"], "missing-logs")
            self.assertEqual(group["tasks"][0]["task_id"], "REVIEW_TASK_01")
            self.assertEqual(group["tasks"][0]["status"], "skipped-missing-log")


if __name__ == "__main__":
    unittest.main()
