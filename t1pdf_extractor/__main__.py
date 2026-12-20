"""Command-line entry point for standalone PDF extraction."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from t1pdf_extractor.json_builder import extract_pdf_to_dict
from t1pdf_extractor.pdf_source import (
    extract_tables_with_diagnostics,
    extract_text_segments_from_pdf,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="t1pdf_extractor",
        description="Deterministic PDF extraction to structured JSON or chunk-ready segments.",
    )
    parser.add_argument("pdf_path", type=Path, help="Path to the input .pdf file.")
    parser.add_argument(
        "--mode",
        choices=("document", "segments"),
        default="document",
        help="Output schema mode: 'document' (ExtractedDocument JSON) or 'segments' (TextSegment + TableSegment JSON).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Optional output JSON file path. Prints to stdout if omitted.",
    )
    args = parser.parse_args(argv)

    if args.mode == "document":
        payload = extract_pdf_to_dict(args.pdf_path)
    else:
        filename, total_pages, text_segments = extract_text_segments_from_pdf(args.pdf_path)
        _, _, table_segments, unreadable = extract_tables_with_diagnostics(args.pdf_path)
        payload = {
            "document": {"filename": filename, "total_pages": total_pages},
            "text_segments": [seg.model_dump(mode="json") for seg in text_segments],
            "table_segments": [tbl.model_dump(mode="json") for tbl in table_segments],
            "unreadable_tables": [
                {
                    "page_number": u.page_number,
                    "bbox": list(u.bbox),
                    "row_estimate": u.row_estimate,
                    "col_estimate": u.col_estimate,
                    "status": u.status,
                    "reason": u.reason,
                    "caption": u.caption,
                    "section_heading": u.section_heading,
                }
                for u in unreadable
            ],
        }

    encoded = json.dumps(payload, indent=2, ensure_ascii=False)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
    else:
        sys.stdout.write(encoded + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
