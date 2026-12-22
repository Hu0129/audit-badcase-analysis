import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from summarize_prescription_qr import summarize

TASK = "2026AZ120118889"
SERVICE = "product-audit-case-concise-prescription-reminder"
TARGET = [1, 40, 50, 100, 110]
FONT = "o.a.pdfbox.pdmodel.font.PDType0Font :403 : Could not get Adobe-GB1-6 UC2 map for font XYZ+Font"


def record(line, message, body="", **override):
    fields = {"task": TASK, "service": SERVICE, "file": "input.out", "physical_line": line, "level": "INFO",
              "text": "logger :1 : " + message + body}
    return dict(fields, **override)


def crop(line, bbox, status="未命中", page=1):
    return record(line, f"【推文-阶段2b】段落page={page}区域[10,10,20,20]裁剪{bbox}条码检测: {status}")


def model(line, actual):
    return record(line, "", "\n===== GPT START =========\nrequest id: call-x\n"
                            'user message: {"ranges":[{"text":"PRIVATE-PROMPT"}]}\n'
                            f"{actual}\n===== GPT END =========")


def response(line, request, findings):
    data = {"task_id": TASK, "request_id": request, "errorMessages": [],
            "output": [{"page_number": 1, "findings": findings}]}
    return record(line, "", "\n>>> RESPONSE <<<\nStatus: 200\n"
                            + json.dumps({"code": "00000", "data": data}, ensure_ascii=False),
                  service=None, point="简明处方提醒", ownership="http_payload_task")


class PrescriptionQrSummaryTests(unittest.TestCase):
    def run_summary(self, rows, metadata=None, **options):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            index = Path(directory) / "task.ndjson"
            index.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            if metadata is not None:
                index.with_name("summary.json").write_text(json.dumps(metadata), encoding="utf-8")
            return summarize(index, TASK, **options)

    def test_geometry_and_structure_distinguish_miss_from_not_cropped(self):
        paragraph = {"paragraphId": "p1", "blockText": "## 回回", "blockTypes": ["TEXT"],
                     "blockLabels": ["paragraph_title"],
                     "sentences": [{"positions": [{"pageNumber": 1, "x1": 39.5, "y1": 49, "x2": 110, "y2": 111}]}]}
        structures = record(1, "tweet-analysis:" + json.dumps({"paragraphsAnalysis": [paragraph]}))
        result = self.run_summary([structures, crop(2, [1, 15, 30, 49]),
                                   crop(3, [20, 60, 80, 100]), crop(4, [35, 45, 110, 120]),
                                   crop(5, [30, 40, 120, 130], page=2)], target=TARGET, limit=1)
        self.assertEqual(result["signals"]["target_cover"]["first"][0]["line"], 4)
        self.assertEqual(result["signals"]["target_partial"]["first"][0]["line"], 3)
        self.assertEqual(result["crop_2b"]["nearest_nonoverlapping"][0]["line"], 2)
        self.assertEqual(result["crop_2b"]["outcomes"], {"miss": 4})
        selected = result["signals"]["tweet_structure"]["first"][0]["sample"][0]
        self.assertEqual((selected["text"], selected["types"], selected["has_image_refs"]),
                         ("## 回回", ["TEXT"], False))
        no_cover = self.run_summary([structures, crop(2, [1, 15, 30, 49])], target=TARGET)
        self.assertNotIn("target_cover", no_cover["signals"])

    def test_qr_format_keeps_anchor_without_payload(self):
        result = self.run_summary([
            crop(2, [35, 45, 110, 120], "命中二维码(QR_CODE，载荷前30字符: PRIVATE-URL)"),
            record(3, "【推文-阶段2b】图片候选单元总数：1"),
            record(4, "【推文-阶段2c】二维码块候选单元总数：0"),
        ])
        self.assertEqual(result["signals"]["crop_2d_hit"]["count"], 1)
        self.assertEqual(result["crop_2b"]["outcomes"], {"QR_CODE": 1})
        self.assertEqual(result["candidate_counts_last_seen"]["image_2b"]["count"], 1)
        self.assertEqual(result["candidate_counts_last_seen"]["qr_block_2c"]["count"], 0)
        self.assertNotIn("PRIVATE-URL", json.dumps(result))

    def test_groups_duplicate_font_warnings_and_keeps_business_error_separate(self):
        result = self.run_summary([
            record(1, FONT, "\nX\nPRIVATE-STACK", end_line=3, level="WARN"),
            record(5, FONT, "\nX\nPRIVATE-STACK", end_line=7, level="WARN"),
            record(8, "【推文】【医学】【规则1结果】不通过 - 材料中缺少简明处方", level="ERROR"),
            record(9, "DB unavailable", level="ERROR"),
            record(10, FONT, level="WARN", task=TASK + "9"),
            record(11, FONT, level="WARN", point="无关审核点"),
            record(12, FONT, level="WARN", ownership="unresolved_candidate"),
        ], limit=1)
        self.assertEqual(result["counts"]["font_warning_lines"], 6)
        self.assertEqual(result["font_groups"][0]["count"], 2)
        self.assertEqual(result["signals"]["business_error"]["count"], 1)
        self.assertEqual(result["signals"]["error"]["count"], 1)
        self.assertNotIn("PRIVATE-STACK", json.dumps(result))

    def test_model_and_transport_signals_are_independent(self):
        result = self.run_summary([
            record(1, '{"az.sdk.message":"Retry attempts have been exhausted.","tryCount":0}'),
            model(2, 'assistant message: ```json\n{"ranges":[]}\n```'),
            model(8, 'assistant message: {"score":0,"reasoning":"no body"}'),
            model(14, "chat completions response is null."),
            response(20, "audit-1", [{"tips": "材料中缺少简明处方"}]),
        ], limit=4)
        self.assertEqual(result["signals"]["sdk_retry_log"]["count"], 1)
        replies = result["signals"]["model_result"]["first"]
        self.assertEqual([item["result"] for item in replies], ["ranges", "score", "null"])
        self.assertEqual(replies[0]["range_count"], 0)
        data = result["signals"]["response"]["first"][0]
        self.assertEqual((data["http_status"], data["finding_count"], data["error_count"]), (200, 1, 0))
        self.assertNotIn("PRIVATE-PROMPT", json.dumps(result))

    def test_reports_multiple_requests_and_bounds_samples_not_counts(self):
        rows = [
            response(20, "audit-1", []), response(40, "audit-2", []),
            *[crop(line, [35, 45, 110, 120]) for line in range(1, 19)],
        ]
        result = self.run_summary(rows, target=TARGET, limit=1)
        self.assertTrue(result["possible_multiple_runs"])
        self.assertEqual(result["signals"]["target_cover"]["count"], 18)
        self.assertEqual(len(result["signals"]["target_cover"]["first"]), 1)
        self.assertEqual(result["signals"]["target_cover"]["last"]["line"], 18)
        selected = self.run_summary(rows, line_range=[30, 45], limit=0)
        self.assertFalse(selected["possible_multiple_runs"])
        self.assertEqual(selected["signals"]["response"], {"count": 1, "first": []})

    def test_reports_incomplete_package_without_turning_unknown_into_zero(self):
        result = self.run_summary([], {"task": TASK, "task_output_omitted": 2,
                                      "counts": {"call_keys_omitted": 3},
                                      "pass2_counts": {"incomplete_records_omitted": 1}})
        package = result["package"]
        self.assertEqual(package["task_output_omitted"], 2)
        self.assertEqual(package["counts"], {"call_keys_omitted": 3})
        self.assertEqual(package["pass2_counts"], {"incomplete_records_omitted": 1})
        self.assertNotIn("image_2b", result["candidate_counts_last_seen"])

    def test_multi_file_anchors_and_line_range_disambiguation(self):
        rows = [record(1, "DB unavailable", file="first.log", level="ERROR"),
                record(1, "DB unavailable", file="second.log", level="ERROR")]
        result = self.run_summary(rows, limit=2)
        self.assertEqual(result["files"], ["first.log", "second.log"])
        self.assertEqual({x["file"] for x in result["signals"]["error"]["first"]},
                         {"first.log", "second.log"})
        with self.assertRaisesRegex(ValueError, "source-file"):
            self.run_summary(rows, line_range=[1, 2])
        filtered = self.run_summary(rows, line_range=[1, 2], source_file="second.log")
        self.assertEqual(filtered["signals"]["error"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
