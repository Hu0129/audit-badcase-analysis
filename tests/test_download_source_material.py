import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError
import zipfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import download_source_material as material


TASK = "2026AZ122119761"
AUDIT = "a" * 32
ORIGINAL = "20261211/原稿.pptx"
PDF = "20261216/converted.pdf"
PDF_BYTES = b"%PDF-1.4\nsynthetic test PDF"


def response(body, content_type="application/json"):
    result = io.BytesIO(body)
    result.status = 200
    result.headers = {"Content-Type": content_type}
    return result


def detail(*, task_id=TASK, file_id=ORIGINAL, pdf_file_id=PDF,
           file_name="已审核的医学材料.pptx"):
    return response(json.dumps({
        "code": "00000",
        "data": {
            "task_id": task_id,
            "file_id": file_id,
            "pdf_file_id": pdf_file_id,
            "file_name": file_name,
            "version": 3,
        },
    }, ensure_ascii=False).encode("utf-8"))


def pptx_bytes():
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("ppt/presentation.xml", "<presentation/>")
    return memory.getvalue()


class DownloadMaterialTests(unittest.TestCase):
    def test_original_uses_verified_detail_file_id_and_writes_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            document = pptx_bytes()
            opener = Mock()
            opener.open.side_effect = [detail(), response(document, "application/octet-stream")]
            result = material.download(TASK, AUDIT, "uat", "original", output,
                                       allow_network=True, environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"},
                                       opener=opener)
            first, second = [call.args[0] for call in opener.open.call_args_list]
            self.assertEqual(first.method, "POST")
            self.assertEqual(json.loads(first.data), {"id": AUDIT})
            self.assertEqual(second.method, "GET")
            self.assertIn("/web/api/oss/download?fileKey=20261211/", second.full_url)
            self.assertIn("%E5%8E%9F%E7%A8%BF.pptx", second.full_url)
            self.assertEqual(second.get_header("Authorization"), "Bearer fake.token")
            self.assertTrue(second.full_url.startswith("https://ai-pre-review-uat.astrazeneca.cn/"))
            self.assertEqual((output / "original.pptx").read_bytes(), document)
            self.assertEqual(result["sha256"], hashlib.sha256(document).hexdigest())
            self.assertEqual(result["version"], 3)
            self.assertNotIn("fake.token", (output / "material-manifest.json").read_text(encoding="utf-8"))

    def test_review_pdf_uses_pdf_file_id_not_original(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            opener.open.side_effect = [detail(), response(PDF_BYTES, "application/octet-stream")]
            result = material.download(TASK, AUDIT, "prod", "review-pdf", output,
                                       allow_network=True, environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"},
                                       opener=opener)
            request = opener.open.call_args_list[1].args[0]
            self.assertIn("fileKey=20261216/converted.pdf", request.full_url)
            self.assertEqual((output / "review.pdf").read_bytes(), PDF_BYTES)
            self.assertEqual(result["source_field"], "pdf_file_id")

    def test_mismatched_task_does_not_download_or_write(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            opener.open.side_effect = [detail(task_id="2026AZ122119762")]
            with self.assertRaisesRegex(material.MaterialError, "does not match"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertEqual(opener.open.call_count, 1)
            self.assertFalse(output.exists())

    def test_requires_network_permission_and_own_material_token(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            with self.assertRaisesRegex(material.MaterialError, "allow-network"):
                material.download(TASK, AUDIT, "uat", "original", output, opener=opener)
            with self.assertRaisesRegex(material.MaterialError, "AZ_MATERIAL_BEARER_TOKEN"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_CACHE_BEARER_TOKEN": "fake.token"}, opener=opener)
            opener.open.assert_not_called()
            self.assertFalse(output.exists())

    def test_rejects_login_page_and_http_auth_error_without_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            opener.open.side_effect = [detail(), response(b"<html>login</html>", "text/html")]
            with self.assertRaisesRegex(material.MaterialError, "Unexpected response type"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertFalse(output.exists())
            opener.open.side_effect = HTTPError("https://example.invalid", 403, "secret", {}, io.BytesIO())
            with self.assertRaisesRegex(material.MaterialError, "HTTP 403"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertFalse(output.exists())

    def test_rejects_invalid_office_content_and_missing_pdf_id(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            opener.open.side_effect = [detail(), response(b"not an Office document", "application/octet-stream")]
            with self.assertRaisesRegex(material.MaterialError, "ZIP-based"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertFalse(output.exists())
            opener.open.side_effect = [detail(pdf_file_id=None)]
            with self.assertRaisesRegex(material.MaterialError, "invalid file key"):
                material.download(TASK, AUDIT, "uat", "review-pdf", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertFalse(output.exists())

    def test_rejects_unknown_extension_and_untrusted_file_key(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            opener = Mock()
            opener.open.side_effect = [detail(file_id="folder/unrecognized.dat", file_name="material.dat")]
            with self.assertRaisesRegex(material.MaterialError, "Unsupported"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertEqual(opener.open.call_count, 1)
            opener.open.reset_mock()
            opener.open.side_effect = [detail(file_id="../other-task/file.pptx")]
            with self.assertRaisesRegex(material.MaterialError, "invalid file key"):
                material.download(TASK, AUDIT, "uat", "original", output, allow_network=True,
                                  environ={"AZ_MATERIAL_BEARER_TOKEN": "fake.token"}, opener=opener)
            self.assertEqual(opener.open.call_count, 1)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
