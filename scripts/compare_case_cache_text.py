#!/usr/bin/env python3
"""Compare selected text evidence by page in an existing AZ case-cache export."""

import argparse
import json
from pathlib import Path
import re
import sys
import unicodedata

from analyze_logs import scrub

MAX_INPUT = 128 * 1024 * 1024
TEXT_FIELDS = {"text", "content", "block_content", "blockContent", "original_text", "originalText"}


class Unavailable(ValueError):
    pass


def get(obj, *keys):
    if isinstance(obj, dict):
        for key in keys:
            if key in obj:
                return obj[key]
    return None


def cache_record(caches, task, cache_type):
    if cache_type not in caches:
        raise Unavailable("not_exported")
    records = caches[cache_type]
    if records == []:
        raise Unavailable("no_cache_record")
    if not isinstance(records, list):
        raise Unavailable("unrecognized_schema")
    if len(records) != 1:
        raise Unavailable("multiple_records")
    record = records[0]
    if get(record, "taskId") != task or get(record, "cacheType") != cache_type:
        raise Unavailable("identity_mismatch")
    if not isinstance(record.get("data"), dict):
        raise Unavailable("unrecognized_schema")
    return record


def page_map(data, key, page):
    mapping = get(data, key)
    if not isinstance(mapping, dict):
        raise Unavailable("unrecognized_schema")
    if str(page) not in mapping:
        raise Unavailable("no_page_data")
    return mapping[str(page)]


def page_tree(data, page):
    pages = get(data, "page_by_page_analysis", "pageByPageAnalysis")
    if not isinstance(pages, list):
        raise Unavailable("unrecognized_schema")
    matches = [(index, value) for index, value in enumerate(pages)
               if get(value, "page_number", "pageNumber") == page]
    if len(matches) > 1:
        raise Unavailable("duplicate_page")
    if not matches:
        raise Unavailable("no_page_data")
    index, value = matches[0]
    return value, f"page_by_page_analysis[{index}]"


def from_list(items, base, *keys):
    if not isinstance(items, list):
        raise Unavailable("unrecognized_schema")
    for i, item in enumerate(items):
        for key in keys:
            text = get(item, key)
            if isinstance(text, str) and text.strip():
                yield f"{base}[{i}].{key}", text
                break


def ppt_text_fields(node, prefix):
    if not isinstance(node, dict):
        raise Unavailable("unrecognized_schema")

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in TEXT_FIELDS and isinstance(child, str) and child.strip():
                    yield path + "." + key, child
                elif isinstance(child, (dict, list)) and key not in {"image_elements", "imageElements", "chars"}:
                    yield from walk(child, path + "." + key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                yield from walk(child, f"{path}[{index}]")

    yield from walk(node, prefix)


def read_units(layer, data, page):
    if layer == "paddle_ocr":
        ocr = page_map(data, "paddleStructResultBoMap", page)
        yield from from_list(get(ocr, "textBoxs"), f"paddleStructResultBoMap.{page}.textBoxs", "recText")
    elif layer == "structured_blocks":
        yield from from_list(page_map(data, "contentBlockMap", page), f"contentBlockMap.{page}", "text", "content")
    elif layer == "raw_ppt_struct":
        yield from ppt_text_fields(page_map(data, "pptStructMap", page), f"pptStructMap.{page}")
    elif layer in {"ppt_tree_struct", "ppt_tree_page_text"}:
        item, path = page_tree(data, page)
        if layer == "ppt_tree_struct":
            yield from ppt_text_fields(get(item, "ppt_struct", "pptStruct"), path + ".ppt_struct")
        else:
            text = get(item, "page_text", "pageText")
            if isinstance(text, str) and text.strip():
                yield path + ".page_text", text
    elif layer == "mupdf":
        lines = get(data, "lineTextInfoList")
        if not isinstance(lines, list):
            raise Unavailable("unrecognized_schema")
        lines_on_page = False
        for i, line in enumerate(lines):
            if get(line, "page", "page_number", "pageNumber") != page:
                continue
            lines_on_page = True
            text = get(line, "line_text", "lineText")
            if isinstance(text, str) and text.strip():
                yield f"lineTextInfoList[{i}].line_text", text
        if not lines_on_page:
            raise Unavailable("no_page_data")
    elif layer == "tweet_sentences":
        paragraphs = get(data, "paragraphs_analysis", "paragraphsAnalysis")
        if not isinstance(paragraphs, list):
            raise Unavailable("unrecognized_schema")
        for i, paragraph in enumerate(paragraphs):
            paragraph_pages = get(paragraph, "associated_pages", "associatedPages")
            sentences = get(paragraph, "sentences")
            if not isinstance(sentences, list):
                continue
            for k, sentence in enumerate(sentences):
                positions = get(sentence, "positions")
                if isinstance(positions, list) and positions:
                    pages = {get(pos, "pageNumber", "page_number") for pos in positions}
                else:
                    pages = set(paragraph_pages) if isinstance(paragraph_pages, list) else set()
                text = get(sentence, "text")
                if pages == {page} and isinstance(text, str) and text.strip():
                    yield f"paragraphs_analysis[{i}].sentences[{k}].text", text


LAYERS = {
    "paddle_ocr": "CASE_PADDLE_PPT_STRUCT",
    "structured_blocks": "CASE_PADDLE_PPT_STRUCT",
    "raw_ppt_struct": "CASE_PADDLE_PPT_STRUCT",
    "ppt_tree_struct": "CASE_PPT_TREE",
    "ppt_tree_page_text": "CASE_PPT_TREE",
    "mupdf": "CASE_MUPDF_LINE",
    "tweet_sentences": "CASE_TWEET",
}


def normalized(text, mode):
    if mode == "literal":
        return text
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


def summary(payload, task, page, queries, *, mode="literal", limit=1, expected_pdf_id=None):
    if get(payload, "taskId") != task or not isinstance(payload.get("caches"), dict):
        raise ValueError("The export does not match --task-id or has an unsupported envelope.")
    caches = payload["caches"]
    pdf_id = None
    try:
        pdf_record = cache_record(caches, task, "CASE_PDF_ID")
        pdf_id = get(pdf_record["data"], "pdfId")
    except Unavailable:
        pass
    if expected_pdf_id is not None and pdf_id != expected_pdf_id:
        raise ValueError("Expected PDF ID is missing or differs from the export; stop before attributing differences.")
    terms = [normalized(q, mode) for q in queries]
    if not terms or any(not term for term in terms):
        raise ValueError("Provide nonempty text anchors.")
    layers = {}
    for layer, cache_type in LAYERS.items():
        entry = {"cache_type": cache_type}
        try:
            record = cache_record(caches, task, cache_type)
            units = list(read_units(layer, record["data"], page))
        except Unavailable as error:
            entry["status"] = str(error)
        else:
            entry.update(status="searched" if units else "no_usable_text",
                         updated_at=record.get("updateTime"), unit_count=len(units))
            if units:
                hits = [{"matched_units": 0, "sample": []} for _ in terms]
                for path, text in units:
                    text = normalized(text, mode)
                    for term, result in zip(terms, hits):
                        at = text.find(term)
                        if at < 0:
                            continue
                        result["matched_units"] += 1
                        if len(result["sample"]) < limit:
                            excerpt = text[max(at - 28, 0):at + min(len(term) + 45, 155)]
                            result["sample"].append({"path": path, "fragment": scrub(" ".join(excerpt.split()))})
                entry["queries"] = hits
        layers[layer] = entry
    return {"taskId": task, "page": page, "pdf_id": pdf_id, "expected_pdf_id_verified": expected_pdf_id is not None,
            "mode": mode, "coverage": "Searches individual units on this page, not joined audit input.",
            "queries": [scrub(q) for q in queries], "layers": layers}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--page", type=int, required=True)
    parser.add_argument("--query", action="append", required=True)
    parser.add_argument("--mode", choices=("literal", "normalized"), default="literal")
    parser.add_argument("--limit", type=int, default=1, help="Samples per query/layer (0-4). Counts are uncapped.")
    parser.add_argument("--expected-pdf-id")
    args = parser.parse_args()
    if not 1 <= args.page or not 0 <= args.limit <= 4 or not 1 <= len(args.query) <= 5:
        parser.error("Use a positive page, 0-4 samples and 1-5 text anchors.")
    if any(not q.strip() or len(q) > 180 for q in args.query):
        parser.error("Use short, nonempty text anchors (up to 180 characters).")
    try:
        with args.input.open("rb") as handle:
            raw = handle.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            raise ValueError("Input exceeds the 128 MiB limit; use a scoped cache export.")
        result = summary(json.loads(raw), args.task_id, args.page, args.query, mode=args.mode, limit=args.limit,
                         expected_pdf_id=args.expected_pdf_id)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        parser.exit(2, f"{error}\n")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
