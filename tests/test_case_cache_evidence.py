import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_case_cache_text as compare
import download_case_cache as download

TASK = "2026AZ112711407"
PDF = "material.pdf"
TERM = "#截至2026年11月19日"


def row(cache_type, data, task=TASK):
    return {"taskId": task, "cacheType": cache_type, "updateTime": "2026-11-27 11:46:29", "data": data}


def response(value):
    handle = io.BytesIO(json.dumps(value).encode("utf8"))
    handle.status = 200
    return handle


class CacheDownloadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "export.json"
        self.opener = Mock()
        self.env = {"AZ_CACHE_BEARER_TOKEN": "fake.test.token", "AZ_CACHE_ACW_TC": "fake-cookie"}

    def export(self, types, **options):
        return download.export(TASK, types, self.path, opener=self.opener, environ=self.env, **options)

    def test_one_explicit_post_per_type_and_no_credentials_in_artifact(self):
        self.opener.open.side_effect = [response({"code": "00000", "data": [row("CASE_PDF_ID", {"pdfId": PDF})]}),
                                       response([])]
        result = self.export(["CASE_PDF_ID", "CASE_MUPDF_LINE", "CASE_PDF_ID"], allow_network=True)
        sent = [call.args[0] for call in self.opener.open.call_args_list]
        self.assertTrue(all(q.full_url == download.ENDPOINT and q.get_method() == "POST" for q in sent))
        self.assertEqual([json.loads(q.data) for q in sent],
                         [{"taskId": TASK, "cacheType": t} for t in ("CASE_PDF_ID", "CASE_MUPDF_LINE")])
        self.assertEqual(sent[0].get_header("Cookie"), "acw_tc=fake-cookie")
        saved = self.path.read_text(encoding="utf8")
        self.assertNotIn("fake.test.token", saved)
        self.assertNotIn("fake-cookie", saved)
        self.assertEqual(json.loads(saved)["caches"]["CASE_PDF_ID"][0]["data"]["pdfId"], PDF)
        self.assertEqual(result["records"], {"CASE_PDF_ID": 1, "CASE_MUPDF_LINE": 0})

    def test_no_network_by_default_or_for_invalid_type_or_existing_file(self):
        with self.assertRaises(download.ExportError):
            self.export(["CASE_PDF_ID"])
        with self.assertRaises(download.ExportError):
            self.export(["UNAPPROVED"], allow_network=True)
        self.path.write_text("keep", encoding="utf8")
        with self.assertRaises(download.ExportError):
            self.export(["CASE_PDF_ID"], allow_network=True)
        self.opener.open.assert_not_called()
        self.assertEqual(self.path.read_text(encoding="utf8"), "keep")

    def test_uat_request_uses_uat_host_and_origin(self):
        self.opener.open.return_value = response([row("CASE_PDF_ID", {"pdfId": PDF})])
        result = self.export(["CASE_PDF_ID"], environment="uat", allow_network=True)
        request = self.opener.open.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://ai-pre-review-uat.astrazeneca.cn/web/api/case_cache/query_by_task_id_and_type",
        )
        self.assertEqual(request.get_header("Origin"), download.ORIGINS["uat"])
        self.assertEqual(result["environment"], "uat")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf8"))["environment"], "uat")

    def test_unknown_environment_cannot_send_request(self):
        with self.assertRaises(download.ExportError):
            self.export(["CASE_PDF_ID"], environment="other", allow_network=True)
        self.opener.open.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_mismatched_row_or_http_error_does_not_write_a_partial_export(self):
        self.opener.open.side_effect = [
            response([row("CASE_PDF_ID", {"pdfId": PDF})]),
            response([row("CASE_MUPDF_LINE", {}, task="2026AZ112711464")]),
        ]
        with self.assertRaises(download.ExportError):
            self.export(["CASE_PDF_ID", "CASE_MUPDF_LINE"], allow_network=True)
        self.assertFalse(self.path.exists())
        self.opener.reset_mock()
        self.opener.open.side_effect = HTTPError(download.ENDPOINT, 403, "secret detail", {}, io.BytesIO())
        with self.assertRaisesRegex(download.ExportError, "^HTTP 403 for CASE_PDF_ID"):
            self.export(["CASE_PDF_ID", "CASE_MUPDF_LINE"], allow_network=True)
        self.opener.open.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_redirect_handler_rejects_redirects(self):
        self.assertIsNone(download.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.test/"))


def fixture():
    return {"taskId": TASK, "caches": {
        "CASE_PDF_ID": [row("CASE_PDF_ID", {"pdfId": PDF})],
        "CASE_PPT_TREE": [row("CASE_PPT_TREE", {"page_by_page_analysis": [
            {"page_number": 23, "page_text": "引用与检索日期", "ppt_struct": {"footnotes": {"text": "引用"}}},
            {"page_number": 9, "page_text": TERM, "ppt_struct": {"footnotes": {"text": TERM}}},
        ]})],
        "CASE_PADDLE_PPT_STRUCT": [row("CASE_PADDLE_PPT_STRUCT", {
            "paddleStructResultBoMap": {"23": {"textBoxs": [{"recText": "非目标文本"}]}},
            "contentBlockMap": {"23": []},
        })],
        "CASE_MUPDF_LINE": [row("CASE_MUPDF_LINE", {"lineTextInfoList": [
            {"page": 23, "line_text": "＃截 至２０２６年11月19日，对照说明"},
            {"page": 9, "line_text": TERM},
        ]})],
    }}


class CacheComparisonTests(unittest.TestCase):
    def test_distinguishes_other_layer_and_page_absence_from_unavailable(self):
        result = compare.summary(fixture(), TASK, 23, [TERM], mode="normalized", expected_pdf_id=PDF)
        self.assertTrue(result["expected_pdf_id_verified"])
        a = result["layers"]
        self.assertEqual(a["mupdf"]["queries"][0]["matched_units"], 1)
        self.assertEqual(a["mupdf"]["queries"][0]["sample"][0]["path"], "lineTextInfoList[0].line_text")
        self.assertEqual(a["ppt_tree_struct"]["queries"][0]["matched_units"], 0)
        self.assertEqual(a["paddle_ocr"]["queries"][0]["matched_units"], 0)
        self.assertEqual(a["structured_blocks"]["status"], "no_usable_text")
        self.assertEqual(a["raw_ppt_struct"]["status"], "unrecognized_schema")
        self.assertEqual(a["tweet_sentences"]["status"], "not_exported")

    def test_pdf_mismatch_and_ambiguous_cache_are_not_negative_evidence(self):
        payload = fixture()
        with self.assertRaisesRegex(ValueError, "PDF ID"):
            compare.summary(payload, TASK, 23, [TERM], expected_pdf_id="other.pdf")
        payload["caches"]["CASE_PPT_TREE"] *= 2
        a = compare.summary(payload, TASK, 23, [TERM])["layers"]
        self.assertEqual(a["ppt_tree_struct"]["status"], "multiple_records")
        self.assertNotIn("queries", a["ppt_tree_struct"])

    def test_zero_sample_limit_does_not_change_match_count(self):
        a = compare.summary(fixture(), TASK, 9, [TERM], limit=0)["layers"]
        self.assertEqual(a["mupdf"]["queries"], [{"matched_units": 1, "sample": []}])
        self.assertEqual(a["paddle_ocr"]["status"], "no_page_data")


if __name__ == "__main__":
    unittest.main()
