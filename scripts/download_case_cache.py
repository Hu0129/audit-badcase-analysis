#!/usr/bin/env python3
"""Optionally export specific cache types for one authorized AZ audit task."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGINS = {
    "prod": "https://ai-pre-review.astrazeneca.cn",
    "uat": "https://ai-pre-review-uat.astrazeneca.cn",
}
ORIGIN = ORIGINS["prod"]
ENDPOINT = ORIGIN + "/web/api/case_cache/query_by_task_id_and_type"
TYPES = ("CASE_PDF_ID", "CASE_PADDLE_PPT_STRUCT", "CASE_MUPDF_LINE", "CASE_PPT_TREE",
         "CASE_TWEET", "CASE_BLOCK", "CASE_PAGE_IMG_KEY", "CASE_PAGE_IMG_MAX_KEY")
MAX_RESPONSE = 48 * 1024 * 1024
MAX_EXPORT = 96 * 1024 * 1024
TIMEOUT = 25


class ExportError(ValueError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def decode_rows(raw, task_id, cache_type):
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        raise ExportError("Response was not a valid cache JSON document.") from None
    if isinstance(payload, dict):
        code = payload.get("code")
        if (payload.get("success") is False or
                (code is not None and str(code) not in {"0", "00000", "200"})):
            raise ExportError("Cache query did not return a successful application result.")
        if "data" in payload and not {"taskId", "cacheType"} <= payload.keys():
            payload = payload["data"]
        if isinstance(payload, dict) and {"taskId", "cacheType", "data"} <= payload.keys():
            payload = [payload]
    if not isinstance(payload, list):
        raise ExportError("Unrecognized cache response schema; use an authorized manual export.")
    if any(not isinstance(row, dict) or row.get("taskId") != task_id
           or row.get("cacheType") != cache_type or "data" not in row for row in payload):
        raise ExportError("Cache response contained a mismatched task/type or incomplete record.")
    return payload


def export(task_id, cache_types, output, *, environment="prod", allow_network=False,
           environ=None, opener=None):
    if not re.fullmatch(r"20[0-9]{2}AZ[0-9]{9}", task_id):
        raise ExportError("Expected a single AZ TaskID.")
    requested = tuple(dict.fromkeys(cache_types))
    if not requested or not set(requested) <= set(TYPES):
        raise ExportError("Request one or more allowed cache types explicitly.")
    if environment not in ORIGINS:
        raise ExportError("Choose the prod or uat cache environment explicitly.")
    output = Path(output)
    if output.exists() or not output.parent.is_dir():
        raise ExportError("Choose a new output file in an existing directory.")
    if not allow_network:
        raise ExportError("No request sent. --allow-network requires explicit permission for this task.")
    environ = os.environ if environ is None else environ
    token = environ.get("AZ_CACHE_BEARER_TOKEN", "")
    cookie = environ.get("AZ_CACHE_ACW_TC", "")
    if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) or len(token) > 8192:
        raise ExportError("Provide valid authorized credentials outside chat in AZ_CACHE_BEARER_TOKEN.")
    if cookie and (not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", cookie) or len(cookie) > 2048):
        raise ExportError("Invalid AZ_CACHE_ACW_TC cookie value.")
    origin = ORIGINS[environment]
    endpoint = origin + "/web/api/case_cache/query_by_task_id_and_type"
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "Authorization": "Bearer " + token, "Origin": origin}
    if cookie:
        headers["Cookie"] = "acw_tc=" + cookie
    opener = opener if opener is not None else build_opener(NoRedirect())
    caches = {}
    size = 0
    for cache_type in requested:
        request = Request(endpoint, data=json.dumps({"taskId": task_id, "cacheType": cache_type}).encode("utf8"),
                          headers=headers, method="POST")
        try:
            with opener.open(request, timeout=TIMEOUT) as response:
                if response.status != 200:
                    raise ExportError(f"Unexpected HTTP status {response.status} for {cache_type}.")
                remaining = min(MAX_RESPONSE, MAX_EXPORT - size)
                raw = response.read(remaining + 1)
        except HTTPError as error:
            status = error.code
            error.close()
            raise ExportError(f"HTTP {status} for {cache_type}; stopped without retrying or following redirects.") from None
        except (URLError, OSError, TimeoutError):
            raise ExportError(f"Cache query connection failed for {cache_type}; stopped.") from None
        if len(raw) > remaining:
            raise ExportError("Cache response exceeded the size budget; request fewer types or use a scoped export.")
        size += len(raw)
        caches[cache_type] = decode_rows(raw, task_id, cache_type)
    artifact = {"taskId": task_id, "environment": environment,
                "queriedAt": datetime.now(timezone.utc).isoformat(),
                "source": "az_readonly_case_cache_api", "caches": caches}
    with output.open("x", encoding="utf8") as handle:
        json.dump(artifact, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    return {"taskId": task_id, "environment": environment, "output": str(output.resolve()),
            "records": {k: len(v) for k, v in caches.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--environment", choices=tuple(ORIGINS), required=True)
    parser.add_argument("--type", action="append", choices=TYPES, required=True, dest="cache_types")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--allow-network", action="store_true")
    args = parser.parse_args()
    try:
        result = export(args.task_id, args.cache_types, args.output,
                        environment=args.environment, allow_network=args.allow_network)
    except ExportError as error:
        parser.exit(2, f"{error}\n")
    except OSError:
        parser.exit(2, "Unable to create the local cache export.\n")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
