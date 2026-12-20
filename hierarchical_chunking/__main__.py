"""Command-line entry point for PDF extraction and hierarchical chunking."""

from __future__ import annotations

import argparse
import json

from .pdf_ingestion import ingest_pdf, save_ingestion_result, extraction_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract a PDF and build hierarchical chunks")
    parser.add_argument("pdf", help="Path to the source PDF")
    parser.add_argument("-o", "--output", default="output/pdf_ingestion.json")
    parser.add_argument("--chunk-sizes", type=int, nargs="+", default=[2048, 512, 128])
    parser.add_argument("--chunk-overlap", type=int, default=20)
    args = parser.parse_args()

    extracted, nodes = ingest_pdf(args.pdf, args.chunk_sizes, args.chunk_overlap)
    output = save_ingestion_result(extracted, nodes, args.output)
    print(json.dumps(extraction_summary(extracted, nodes), ensure_ascii=False, indent=2))
    print(f"Saved details to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
