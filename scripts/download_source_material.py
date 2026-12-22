#!/usr/bin/env python3
"""Download one task's original upload or review PDF from its verified audit detail."""

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, build_opener
import zipfile

from download_case_cache import NoRedirect, ORIGINS


TASK_ID = re.compile(r"20[0-9]{2}AZ[0-9]{9}\Z")
AUDIT_ID = re.compile(r"[a-fA-F0-9]{32}\Z")
TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*\Z")
COOKIE = re.compile(r"[A-Za-z0-9._~+/=-]{1,2048}\Z")
MAX_DETAIL_BYTES = 8 * 1024 * 1024
MAX_MATERIAL_BYTES = 128 * 1024 * 1024
SKILL_ROOT = Path(__file__).resolve().parents[1]
ZIP_MEMBERS = {
    ".pptx": "ppt/presentation.xml",
    ".docx": "word/document.xml",
    ".xlsx": "xl/workbook.xml",
}
OLE_EXTENSIONS = {".ppt", ".doc", ".xls"}
KNOWN_EXTENSIONS = set(ZIP_MEMBERS) | OLE_EXTENSIONS | {
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".zip", ".mp4",
}


class MaterialError(ValueError):
    pass


def _read(request, opener, maximum, timeout):
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                raise MaterialError(f"HTTP {response.status}; stopped without retrying.")
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if content_type in {"text/html", "application/json", "text/plain"}:
                raise MaterialError("Unexpected response type; no file was written.")
            data = response.read(maximum + 1)
    except HTTPError as error:
        status = error.code
        error.close()
        raise MaterialError(f"HTTP {status}; stopped without retrying or following redirects.") from None
    except (URLError, TimeoutError, OSError):
        raise MaterialError("Request failed; stopped without retrying.") from None
    if len(data) > maximum:
        raise MaterialError("Response exceeded the size limit; no file was written.")
    return data


def _validated_key(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 512
            or any(character in value for character in ("\\", "?", "#", ":", "\x00"))
            or any(ord(character) < 32 for character in value)):
        raise MaterialError("Audit detail contains an invalid file key.")
    if value.startswith("/") or any(part in {"", ".", ".."} for part in value.split("/")):
        raise MaterialError("Audit detail contains an invalid file key.")
    return value


def _extension(file_name, file_key, kind):
    if kind == "review-pdf":
        return ".pdf"
    suffix = Path(file_name or "").suffix.lower() or Path(file_key).suffix.lower()
    if suffix not in KNOWN_EXTENSIONS:
        raise MaterialError("Unsupported or missing original material file extension.")
    return suffix


def _validate_content(data, extension):
    if not data or data[:64].lstrip().lower().startswith((
            b"<html", b"<!doctype html", b"{\"code\"", b"{\"message\"", b"{\"success\"")):
        raise MaterialError("Downloaded response is empty or not a material file.")
    if extension == ".pdf" and not data.startswith(b"%PDF-"):
        raise MaterialError("Downloaded material is not a PDF.")
    if extension == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise MaterialError("Downloaded material is not a PNG.")
    if extension in {".jpg", ".jpeg"} and not data.startswith(b"\xff\xd8\xff"):
        raise MaterialError("Downloaded material is not a JPEG.")
    if extension == ".gif" and not data.startswith((b"GIF87a", b"GIF89a")):
        raise MaterialError("Downloaded material is not a GIF.")
    if extension == ".webp" and not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        raise MaterialError("Downloaded material is not a WebP image.")
    if extension == ".bmp" and not data.startswith(b"BM"):
        raise MaterialError("Downloaded material is not a BMP.")
    if extension == ".mp4" and data[4:8] != b"ftyp":
        raise MaterialError("Downloaded material is not an MP4.")
    if extension in OLE_EXTENSIONS and not data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise MaterialError("Downloaded material is not an OLE document.")
    if extension in ZIP_MEMBERS or extension == ".zip":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if extension in ZIP_MEMBERS and ZIP_MEMBERS[extension] not in archive.namelist():
                    raise MaterialError("Downloaded Office document has an unexpected structure.")
        except zipfile.BadZipFile:
            raise MaterialError("Downloaded material is not a ZIP-based document.") from None
    return data


def download(task_id, audit_task_id, environment, kind, output_dir, *,
             allow_network=False, environ=None, opener=None):
    if not TASK_ID.fullmatch(task_id):
        raise MaterialError("Expected one AZ business TaskID.")
    if not AUDIT_ID.fullmatch(audit_task_id):
        raise MaterialError("Expected the 32-character audit detail ID.")
    if environment not in ORIGINS or kind not in {"original", "review-pdf"}:
        raise MaterialError("Choose uat/prod and original/review-pdf explicitly.")
    output_dir = Path(output_dir).expanduser().resolve()
    if output_dir.exists() or not output_dir.parent.is_dir() or output_dir.is_relative_to(SKILL_ROOT):
        raise MaterialError("Choose a new evidence directory outside the Skill repository.")
    if not allow_network:
        raise MaterialError("No request sent. --allow-network is required for this authorized task.")
    environ = os.environ if environ is None else environ
    token = environ.get("AZ_MATERIAL_BEARER_TOKEN", "")
    cookie = environ.get("AZ_MATERIAL_ACW_TC", "")
    if not isinstance(token, str) or len(token) > 8192 or not TOKEN.fullmatch(token):
        raise MaterialError("Set an authorized material-download token in AZ_MATERIAL_BEARER_TOKEN.")
    if cookie and (not isinstance(cookie, str) or not COOKIE.fullmatch(cookie)):
        raise MaterialError("Invalid AZ_MATERIAL_ACW_TC value.")

    host = ORIGINS[environment]
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "Origin": host,
        "Referer": host + "/audit-detail/" + audit_task_id,
        "User-Agent": "audit-badcase-analysis/1.0",
    }
    if cookie:
        headers["Cookie"] = "acw_tc=" + cookie
    opener = opener if opener is not None else build_opener(NoRedirect())
    detail_request = Request(
        host + "/web/api/audit/management/detail",
        data=json.dumps({"id": audit_task_id}).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    # The detail endpoint returns JSON, so read it without the file-content type check.
    detail_bytes = _read_json(detail_request, opener)
    try:
        detail = json.loads(detail_bytes)
    except (ValueError, RecursionError):
        raise MaterialError("Audit detail is not valid JSON.") from None
    if (not isinstance(detail, dict) or detail.get("success") is False
            or str(detail.get("code", "00000")) not in {"00000", "0", "200"}):
        raise MaterialError("Audit detail did not return a successful result.")
    data = detail.get("data")
    if not isinstance(data, dict) or data.get("task_id") != task_id:
        raise MaterialError("Audit detail does not match the requested TaskID.")
    field = "file_id" if kind == "original" else "pdf_file_id"
    file_key = _validated_key(data.get(field))
    extension = _extension(data.get("file_name"), file_key, kind)
    file_request = Request(
        host + "/web/api/oss/download?fileKey=" + quote(file_key, safe="/"),
        headers={**headers, "Accept": "application/octet-stream"},
        method="GET",
    )
    material = _validate_content(_read(file_request, opener, MAX_MATERIAL_BYTES, 180), extension)
    digest = hashlib.sha256(material).hexdigest()
    output_dir.mkdir(exist_ok=False)
    file_path = output_dir / ("original" if kind == "original" else "review")
    file_path = file_path.with_suffix(extension)
    with file_path.open("xb") as handle:
        handle.write(material)
    manifest = {
        "task_id": task_id,
        "audit_task_id": audit_task_id,
        "environment": environment,
        "kind": kind,
        "source_field": field,
        "file_key": file_key,
        "file_name": data.get("file_name"),
        "version": data.get("version"),
        "downloaded_at": datetime.now(timezone.utc).isoformat(),
        "path": str(file_path),
        "bytes": len(material),
        "sha256": digest,
        "source": "/web/api/audit/management/detail -> /web/api/oss/download",
    }
    with (output_dir / "material-manifest.json").open("x", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return manifest


def _read_json(request, opener):
    try:
        with opener.open(request, timeout=45) as response:
            if response.status != 200:
                raise MaterialError(f"HTTP {response.status}; stopped without retrying.")
            raw = response.read(MAX_DETAIL_BYTES + 1)
    except HTTPError as error:
        status = error.code
        error.close()
        raise MaterialError(f"HTTP {status}; stopped without retrying or following redirects.") from None
    except (URLError, TimeoutError, OSError):
        raise MaterialError("Audit detail request failed; stopped without retrying.") from None
    if len(raw) > MAX_DETAIL_BYTES:
        raise MaterialError("Audit detail exceeded the size limit.")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--audit-task-id", required=True, help="The audit-detail URL ID, not the TaskID.")
    parser.add_argument("--environment", choices=tuple(ORIGINS), required=True)
    parser.add_argument("--kind", choices=("original", "review-pdf"), default="original")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--allow-network", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = download(
            args.task_id, args.audit_task_id, args.environment, args.kind,
            args.output_dir, allow_network=args.allow_network,
        )
    except (MaterialError, OSError) as error:
        parser.exit(2, f"ERROR: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
