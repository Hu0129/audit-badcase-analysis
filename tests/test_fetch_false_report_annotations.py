import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_false_report_annotations as tool


def annotation(task_id, code, point, *, record_id, content="tips: sample\nreason: reason", positions=None):
    return {
        "id": record_id,
        "audit_task_id": "audit-" + record_id,
        "task_id": task_id,
        "file_name": "file-" + record_id + ".docx",
        "annotation_id": "annotation-" + record_id,
        "finding_type": "FALSE_REPORT",
        "audit_point_code": code,
        "audit_point_name": point,
        "annotation_type_name": None,
        "content": content,
        "positions": positions or [],
        "created_time": 1796367363843,
        "updated_time": 1796367363843,
        "creator": "Test User",
        "updater": "Test User",
    }


def page(page_num, page_size, total, rows):
    payload = {
        "code": "00000",
        "msg": "成功",
        "data": {
            "rows": rows,
            "total": total,
            "page_num": page_num,
            "page_size": page_size,
            "sorts": [],
        },
    }
    response = io.BytesIO(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    response.status = 200
    return response


class ApiFetchTests(unittest.TestCase):
    def test_fetches_all_pages_with_exact_date_scope_and_no_token_in_output(self):
        opener = Mock()
        rows = [
            annotation("2026AZ113011576", "PRICE_REMINDER", "价格公示提醒", record_id="a"),
            annotation("2026AZ113011575", "PRICE_REMINDER", "价格公示提醒", record_id="b"),
            annotation("2026AZ120111775", "IDENTIFY_DECLARATION", "识别声明提醒", record_id="c"),
        ]
        opener.open.side_effect = [page(1, 2, 3, rows[:2]), page(2, 2, 3, rows[2:])]

        result = tool.fetch_rows(
            "2026-12-04",
            "2026-12-04",
            "fake.token.value",
            page_size=2,
            opener=opener,
        )

        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual([json.loads(request.data)["page_num"] for request in requests], [1, 2])
        self.assertTrue(all(request.full_url == tool.ENDPOINT for request in requests))
        self.assertTrue(all(request.get_header("Authorization") == "Bearer fake.token.value"
                            for request in requests))
        first_body = json.loads(requests[0].data)
        self.assertEqual(first_body["finding_type"], "FALSE_REPORT")
        self.assertEqual(first_body["created_time_start"], tool.date_epoch_ms("2026-12-04"))
        self.assertEqual(first_body["created_time_end"], tool.date_epoch_ms("2026-12-04", end=True))
        self.assertEqual(result["rows"], rows)
        self.assertEqual(result["pages"], 2)

    def test_stops_on_http_error_without_exposing_response_body(self):
        opener = Mock()
        opener.open.side_effect = HTTPError(
            tool.ENDPOINT, 403, "secret response", {}, io.BytesIO(b"secret response body")
        )
        with self.assertRaisesRegex(tool.ToolError, "^HTTP 403 on page 1"):
            tool.fetch_rows("2026-12-04", "2026-12-04", "fake.token", opener=opener)
        opener.open.assert_called_once()

    def test_rejects_partial_or_changed_page_results(self):
        opener = Mock()
        opener.open.side_effect = [
            page(1, 2, 3, [annotation("2026AZ113011576", "X", "point", record_id="a")]),
            page(2, 2, 4, [annotation("2026AZ113011577", "X", "point", record_id="b")]),
        ]
        with self.assertRaisesRegex(tool.ToolError, "metadata changed"):
            tool.fetch_rows("2026-12-04", "2026-12-04", "fake.token", page_size=2, opener=opener)

    def test_no_redirects_and_token_format(self):
        self.assertIsNone(tool.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.test"))
        with self.assertRaisesRegex(tool.ToolError, "without the Bearer prefix"):
            tool.validate_token("Bearer fake.token")


class ReportRenderTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            annotation("2026AZ120111775", "IDENTIFY_AE_REPORT_DECLARATION", "識別AE声明",
                       record_id="decl-later"),
            annotation("2026AZ113011576", "PRICE_ANNOUNCEMENT_REMINDER", "价格公示提醒",
                       record_id="price"),
            annotation("2026AZ113011575", "IDENTIFY_MEDICAL_INSURANCE_DECLARATION", "医保声明",
                       record_id="decl-earlier",
                       content="tips: 提示<br>reason: 原因",
                       positions=[{"page_number": 1, "bbox": [1, 2, 3, 4], "page_width": 595,
                                   "page_height": 842, "match_text": "匹配文本"}]),
        ]
        self.response = {
            "code": "00000",
            "rows": self.rows,
            "total": 3,
            "pages": 1,
            "page_size": 20,
        }

    def test_overview_groups_sorts_and_formats_like_sample(self):
        markdown = tool.render_markdown(
            self.response,
            "2026-12-04",
            "2026-12-04",
            {"声明类审核点": r"C:\logs\declaration.out", "价格公示提醒": "https://logs.example/a.zip?sig=secret"},
        )
        header = "|排序|审核点分组|注解条数|任务编号（按任务日期正序）|任务日期范围（任务号解析）|综合日志地址|"
        self.assertIn(header, markdown)
        self.assertIn("|1|声明类审核点|2|`2026AZ113011575`<br>`2026AZ120111775`|2026-11-30 至 2026-12-01|", markdown)
        self.assertIn("|2|价格公示提醒|1|`2026AZ113011576`|2026-11-30 至 2026-11-30|", markdown)
        self.assertIn(r"`C:\logs\declaration.out`", markdown)
        self.assertIn("https://logs.example/a.zip?<签名参数已隐藏>", markdown)
        self.assertNotIn("sig=secret", markdown)
        self.assertIn("末尾数字仅作序列排序键，不解释为时刻", markdown)
        self.assertLess(markdown.index("### 1. 2026AZ113011575"), markdown.index("### 2. 2026AZ120111775"))
        self.assertIn("bbox `[1,2,3,4]`", markdown)

    def test_rejects_log_mapping_for_unknown_group(self):
        with self.assertRaisesRegex(tool.ToolError, "group names"):
            tool.render_markdown(self.response, "2026-12-04", "2026-12-04", {"不存在": "log.out"})

    def test_empty_response_still_has_a_valid_summary_table(self):
        response = {"code": "00000", "rows": [], "total": 0, "pages": 1, "page_size": 20}
        markdown = tool.render_markdown(response, "2026-12-04", "2026-12-04")
        self.assertIn("|-|无记录|0|-|无法解析|-|", markdown)


class OfflineCliTests(unittest.TestCase):
    def test_saved_complete_response_writes_report_without_network(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temp_dir:
            root = Path(temp_dir)
            input_path = root / "response.json"
            output_path = root / "report.md"
            payload = {
                "code": "00000",
                "msg": "成功",
                "data": {
                    "rows": [annotation("2026AZ113011576", "PRICE", "价格公示提醒", record_id="a")],
                    "total": 1,
                    "page_num": 1,
                    "page_size": 20,
                    "sorts": [],
                },
            }
            input_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(tool.main([
                    "--start-date", "2026-12-04",
                    "--end-date", "2026-12-04",
                    "--output", str(output_path),
                    "--input-json", str(input_path),
                ]), 0)
            report = output_path.read_text(encoding="utf-8")
            self.assertIn("|排序|审核点分组|注解条数|任务编号（按任务日期正序）|", report)
            self.assertIn('"annotations": 1', output.getvalue())

    def test_saved_partial_response_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temp_dir:
            path = Path(temp_dir) / "partial.json"
            path.write_text(json.dumps({
                "code": "00000",
                "data": {
                    "rows": [annotation("2026AZ113011576", "PRICE", "价格公示提醒", record_id="a")],
                    "total": 2,
                    "page_num": 1,
                    "page_size": 20,
                },
            }), encoding="utf-8")
            with self.assertRaisesRegex(tool.ToolError, "partial"):
                tool.load_saved_response(path)


if __name__ == "__main__":
    unittest.main()
