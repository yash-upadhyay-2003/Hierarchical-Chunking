"""End-to-end orchestration and JSON serialization for PDF extraction."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from t1pdf_extractor.pdf_loader import open_pdf
from t1pdf_extractor.reading_order import reconstruct_reading_order
from t1pdf_extractor.schemas import DocumentMetadata, ExtractedDocument, ExtractionWarning
from t1pdf_extractor.structure_detector import detect_structures
from t1pdf_extractor.table_extractor import (
    ExtractedTableCandidate,
    extract_page_tables,
    merge_cross_page_tables,
)
from t1pdf_extractor.text_extractor import (
    TextLine,
    estimate_body_font_size,
    extract_page_lines,
    group_lines_into_blocks,
)


def extract_pdf(pdf_path: str | Path) -> ExtractedDocument:
    """Run the deterministic PDF-to-ExtractedDocument pipeline."""
    warnings: list[ExtractionWarning] = []
    all_lines: list[TextLine] = []
    all_tables: list[ExtractedTableCandidate] = []
    page_widths: dict[int, float] = {}

    with open_pdf(pdf_path) as (doc_info, pdf):
        for page_index, page in enumerate(pdf.pages, start=1):
            page_widths[page_index] = float(page.width)

            page_tables, table_warnings = extract_page_tables(page, page_number=page_index)
            warnings.extend(table_warnings)
            all_tables.extend(page_tables)

            table_bboxes = [tbl.bbox for tbl in page_tables]
            page_lines = extract_page_lines(
                page,
                page_number=page_index,
                excluded_bboxes=table_bboxes,
            )
            all_lines.extend(page_lines)

    body_font_size = estimate_body_font_size(all_lines)
    blocks = group_lines_into_blocks(all_lines, body_font_size=body_font_size)
    structures = detect_structures(blocks, body_font_size=body_font_size)

    page_line_ranges: dict[int, list[tuple[float, float]]] = {}
    two_column_bands: dict[int, tuple[float, float]] = {}
    for ln in all_lines:
        page_line_ranges.setdefault(ln.page_number, []).append((ln.top, ln.bottom))
        if ln.zone_index == 1:
            if ln.page_number not in two_column_bands:
                two_column_bands[ln.page_number] = (ln.top, ln.bottom)
            else:
                cur_top, cur_bot = two_column_bands[ln.page_number]
                two_column_bands[ln.page_number] = (min(cur_top, ln.top), max(cur_bot, ln.bottom))

    merged_tables = merge_cross_page_tables(all_tables, page_line_ranges=page_line_ranges)
    two_column_pages = {ln.page_number for ln in all_lines if ln.column_index == 1}

    ordered_content = reconstruct_reading_order(
        structures=structures,
        tables=merged_tables,
        two_column_pages=two_column_pages,
        page_widths=page_widths,
        two_column_bands=two_column_bands,
    )

    if not ordered_content:
        warnings.append(
            ExtractionWarning(
                code="empty_content",
                message="No extractable textual or tabular content was found in the PDF.",
            )
        )

    return ExtractedDocument(
        document=DocumentMetadata(
            filename=doc_info.filename,
            total_pages=doc_info.total_pages,
        ),
        content=ordered_content,
        warnings=warnings,
    )


def extract_pdf_to_dict(pdf_path: str | Path) -> dict[str, Any]:
    """Extract a PDF into a validated JSON-serializable Python dictionary."""
    return extract_pdf(pdf_path).model_dump(mode="json")


def extract_pdf_to_json(pdf_path: str | Path, indent: int = 2) -> str:
    """Extract a PDF into a formatted JSON string."""
    payload = extract_pdf_to_dict(pdf_path)
    return json.dumps(payload, indent=indent, ensure_ascii=False)


def save_extracted_json(
    data: ExtractedDocument | dict[str, Any],
    pdf_path: str | Path,
    output_dir: str | Path = "output",
) -> Path:
    """Save the extracted JSON to output_dir using the PDF filename stem."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    pdf_stem = Path(pdf_path).stem
    out_path = out_dir / f"{pdf_stem}.json"

    payload = data.model_dump(mode="json") if isinstance(data, ExtractedDocument) else data
    with out_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
        fh.write("\n")

    return out_path
