"""Standalone verification tests for the self-contained t1pdf_extractor package."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from t1pdf_extractor import (
    PDFLoadError,
    extract_pdf,
    extract_pdf_to_dict,
    extract_tables_with_diagnostics,
    extract_text_segments_from_pdf,
    save_extracted_json,
)
from t1pdf_extractor.__main__ import main as cli_main
from tests.pdf_factory import SyntheticPage, build_pdf


def test_document_and_segment_extraction_with_cross_page_table(tmp_path: Path) -> None:
    p1 = SyntheticPage()
    p1.add_text("1. Section Overview", x=72, top=72, font_size=16, bold=True)
    p1.add_text(
        "This narrative paragraph introduces the quarterly financial metrics.",
        x=72,
        top=105,
        font_size=11,
    )
    p1.add_text("1.1 Financial Summary", x=72, top=435, font_size=14, bold=True)
    p1.add_text("Table 1: Quarterly Revenue", x=72, top=460, font_size=11, bold=True)
    p1.add_bordered_table(
        x=72,
        top=485,
        col_widths=[120, 160, 120],
        row_heights=[26, 26, 26, 26, 26],
        rows=[
            ["Quarter", "Region", "Revenue"],
            ["Q1", "North", "1200"],
            ["Q2", "South", "1450"],
            ["Q3", "East", "1600"],
            ["Q4", "West", "1850"],
        ],
    )

    p2 = SyntheticPage()
    p2.add_bordered_table(
        x=72,
        top=72,
        col_widths=[120, 160, 120],
        row_heights=[26, 26, 26],
        rows=[
            ["Quarter", "Region", "Revenue"],
            ["Q5", "Central", "2100"],
            ["Q6", "Total", "8200"],
        ],
    )
    p2.add_text("2. Summary Notes", x=72, top=220, font_size=15, bold=True)
    p2.add_text("- Revenue grew across every region.", x=72, top=250, font_size=11)
    p2.add_text("- Forecasts remain deterministic.", x=72, top=270, font_size=11)

    pdf_path = build_pdf([p1, p2], tmp_path / "sample_standalone.pdf")

    doc = extract_pdf(pdf_path)
    assert doc.document.filename == "sample_standalone.pdf"
    assert doc.document.total_pages == 2

    tables = [el for el in doc.content if el.type == "table"]
    assert len(tables) == 1
    assert tables[0].source_pages == [1, 2]
    assert tables[0].columns == ["Quarter", "Region", "Revenue"]
    assert len(tables[0].records) == 6
    assert tables[0].records[-1] == {"Quarter": "Q6", "Region": "Total", "Revenue": "8200"}

    headings = [el for el in doc.content if el.type == "heading"]
    assert any("1. Section Overview" in h.text for h in headings)
    assert any("2. Summary Notes" in h.text for h in headings)

    lists = [el for el in doc.content if el.type == "list"]
    assert len(lists) == 1
    assert len(lists[0].items) == 2

    # Segment-level adapters (for hierarchical chunking)
    fname, pages, text_segs = extract_text_segments_from_pdf(pdf_path)
    assert (fname, pages) == ("sample_standalone.pdf", 2)
    assert any(s.section_heading == "1. Section Overview" and s.bbox is not None for s in text_segs)

    _, _, tbl_segs, unreadable = extract_tables_with_diagnostics(pdf_path)
    assert len(tbl_segs) == 1
    assert unreadable == []
    assert tbl_segs[0].source_pages == [1, 2]
    assert tbl_segs[0].caption == "Table 1: Quarterly Revenue"
    assert tbl_segs[0].section_heading == "1.1 Financial Summary"
    assert len(tbl_segs[0].rows) == 6

    out_json = save_extracted_json(doc, pdf_path, output_dir=tmp_path / "out")
    assert out_json.exists()
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded == extract_pdf_to_dict(pdf_path)


def test_sequential_headerless_table_preserves_all_rows(tmp_path: Path) -> None:
    p = SyntheticPage()
    p.add_bordered_table(
        x=72,
        top=80,
        col_widths=[60, 220, 140],
        row_heights=[24, 24, 24, 24],
        rows=[
            ["23", "Legal Acts and Other Agreements", "-"],
            ["24", "Data Sharing Practices", "MS Excel; PDF"],
            ["42", "Metadata last posted", "-"],
            ["43", "Metadata Last Updated", "-"],
        ],
        bold_header=False,
    )
    pdf_path = build_pdf([p], tmp_path / "seq_table.pdf")
    _, _, tbl_segs, _ = extract_tables_with_diagnostics(pdf_path)
    assert len(tbl_segs) == 1
    assert tbl_segs[0].columns == ["_1", "_2", "_3"]
    assert len(tbl_segs[0].rows) == 4
    assert tbl_segs[0].rows[0][0] == "23"
    assert tbl_segs[0].rows[-2][0] == "42"
    assert tbl_segs[0].rows[-1][0] == "43"


def test_cli_segments_mode_and_invalid_pdf_error(tmp_path: Path) -> None:
    bad_pdf = tmp_path / "not_a_pdf.pdf"
    bad_pdf.write_text("not pdf bytes", encoding="utf-8")
    with pytest.raises(PDFLoadError):
        extract_pdf(bad_pdf)

    p = SyntheticPage()
    p.add_text("Heading", x=72, top=72, font_size=15, bold=True)
    p.add_text("Paragraph line.", x=72, top=105, font_size=11)
    good_pdf = build_pdf([p], tmp_path / "cli_test.pdf")
    out_file = tmp_path / "segments.json"
    rc = cli_main([str(good_pdf), "--mode", "segments", "-o", str(out_file)])
    assert rc == 0
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["document"] == {"filename": "cli_test.pdf", "total_pages": 1}
    assert len(payload["text_segments"]) >= 1
