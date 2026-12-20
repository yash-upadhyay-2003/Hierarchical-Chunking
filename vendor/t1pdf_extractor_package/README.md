# `t1pdf_extractor`

Self-contained, deterministic PDF extraction package extracted from `T1PDF_Extractor` for integration into downstream hierarchical chunking and RAG pipelines.

All core extraction, layout, table reconstruction, cross-page merging, reading-order, and schema contracts are preserved verbatim without simplification.

---

## Included Capabilities & Modules

| Module | Responsibility |
|---|---|
| `t1pdf_extractor.json_builder` | **Production document orchestrator**: `extract_pdf()`, `extract_pdf_to_dict()`, `extract_pdf_to_json()`, `save_extracted_json()` |
| `t1pdf_extractor.pdf_source` | **Chunking-ready segment adapters**: `extract_text_segments_from_pdf()`, `extract_tables_for_chunking()`, `extract_tables_with_diagnostics()` |
| `t1pdf_extractor.pdf_loader` | PDF path/header validation and `pdfplumber` handle lifecycle (`open_pdf()`, `load_pdf_info()`, `validate_pdf_path()`, `PDFLoadError`) |
| `t1pdf_extractor.text_extractor` | Page line extraction outside table regions, two-column zone/column detection, faux-bold/space handling, body font estimation, block grouping |
| `t1pdf_extractor.table_extractor` | Multi-pass table detection (bordered, horizontal-rule/booktabs, borderless, aligned borderless, 90° rotated, vector fallback), nested sub-table separation, sequential-index headerless handling, cross-page table merging |
| `t1pdf_extractor.vector_table_reconstructor` | Native PDF vector-glyph recognition and contextual numeric/alpha table reconstruction (when `pymupdf` is available) |
| `t1pdf_extractor.caption_extractor` | Deterministic figure/table/chart/diagram caption detection |
| `t1pdf_extractor.structure_detector` | Heading, paragraph, list, and caption classification (`detect_structures()`, `is_heading_block()`) |
| `t1pdf_extractor.reading_order` | Unified reading-order reconstruction across single- and two-column pages (`reconstruct_reading_order()`) |
| `t1pdf_extractor.schemas` | Top-level document output contracts (`ExtractedDocument`, `DocumentMetadata`, `HeadingElement`, `ParagraphElement`, `ListElement`, `TableElement`, `CaptionElement`, `ExtractionWarning`) |
| `t1pdf_extractor.segment_schemas` | Segment-level contracts (`TextSegment`, `TableSegment`, `BBox`) preserving bounding boxes, section context, and captions |

---

## Installation

### Option 1: Install into your project environment (`pip`)

```bash
# Core dependencies (pdfplumber + pydantic)
pip install -e /path/to/t1pdf_extractor_package

# Recommended: include PyMuPDF for vector-outlined table reconstruction
pip install -e "/path/to/t1pdf_extractor_package[vector]"
```

Or install dependencies from `requirements.txt` and copy the `t1pdf_extractor/` directory into your project root:

```bash
pip install -r requirements.txt
```

### Dependencies

- **Required:**
  - `python >= 3.10`
  - `pdfplumber >= 0.11.0`
  - `pydantic >= 2.0.0`
- **Recommended (optional):**
  - `pymupdf >= 1.24.0` — enables vector-outlined table reconstruction (`vector_table_reconstructor.py`). If absent, bordered/borderless/rotated text-layer extraction continues to function normally.
- **Dev / Testing:**
  - `pytest >= 8.0.0`

---

## Usage Examples

### 1. Document-Level Ordered Extraction (`ExtractedDocument`)

```python
from t1pdf_extractor import extract_pdf, extract_pdf_to_dict, save_extracted_json

doc = extract_pdf("path/to/document.pdf")
print(doc.document.filename, doc.document.total_pages)

for element in doc.content:
    if element.type == "heading":
        print(f"[H p.{element.page_number}] {element.text}")
    elif element.type == "paragraph":
        print(f"[P p.{element.page_number}] {element.text[:80]}")
    elif element.type == "list":
        print(f"[L p.{element.page_number}] {len(element.items)} items")
    elif element.type == "caption":
        print(f"[C p.{element.page_number}] {element.text}")
    elif element.type == "table":
        print(f"[T {element.table_id} pages={element.source_pages}] {len(element.columns)} cols x {len(element.records)} rows")

# Or serialize to dict / JSON file:
payload = extract_pdf_to_dict("path/to/document.pdf")
save_extracted_json(doc, "path/to/document.pdf", output_dir="output")
```

### 2. Segment-Level Extraction for Hierarchical Chunking (`TextSegment` & `TableSegment`)

Recommended when your downstream hierarchical chunker needs bounding boxes (`bbox`), `section_heading`, `reading_order`, table `caption`, cross-page `source_pages`, and `UnreadableTableDiagnostic` telemetry:

```python
from t1pdf_extractor import (
    extract_text_segments_from_pdf,
    extract_tables_with_diagnostics,
)

filename, total_pages, text_segments = extract_text_segments_from_pdf("path/to/document.pdf")
_, _, table_segments, unreadable_tables = extract_tables_with_diagnostics("path/to/document.pdf")

for seg in text_segments:
    print(seg.page_number, seg.reading_order, seg.content_type, seg.section_heading, seg.bbox)

for tbl in table_segments:
    print(tbl.table_index, tbl.source_pages, tbl.section_heading, tbl.caption, tbl.columns, len(tbl.rows), tbl.bbox)
```

### 3. Command-Line Interface

```bash
# Full ExtractedDocument JSON
python -m t1pdf_extractor path/to/document.pdf -o extracted_document.json

# Chunk-ready TextSegment + TableSegment + UnreadableTableDiagnostic JSON
python -m t1pdf_extractor path/to/document.pdf --mode segments -o extracted_segments.json
```

---

## Output Schema

### Document Mode (`ExtractedDocument`)

```json
{
  "document": {
    "filename": "example.pdf",
    "total_pages": 12
  },
  "content": [
    { "type": "heading", "text": "1. Introduction", "page_number": 1 },
    { "type": "paragraph", "text": "Body text...", "page_number": 1 },
    { "type": "list", "items": ["First item", "Second item"], "page_number": 1 },
    { "type": "caption", "text": "Table 1: Summary", "page_number": 2 },
    {
      "type": "table",
      "table_id": "table_001",
      "source_pages": [2, 3],
      "columns": ["_1", "_2", "_3"],
      "records": [
        { "_1": "1", "_2": "Field Name", "_3": "Value" }
      ]
    }
  ],
  "warnings": [
    { "code": "...", "message": "...", "page_number": 5, "details": null }
  ]
}
```

### Segment Models (`segment_schemas.py`)

- **`TextSegment`**:
  - `text: str`
  - `page_number: int` (>= 1)
  - `content_type: str` (`"heading" | "paragraph" | "list" | "caption"`)
  - `section_heading: Optional[str]` (active enclosing heading tracked in reading order)
  - `reading_order: int` (>= 0)
  - `section_path: Optional[list[str]]`
  - `heading_level: Optional[int]` (1–6)
  - `bbox: Optional[tuple[float, float, float, float]]` (`(x0, top, x1, bottom)` in PDF points)
- **`TableSegment`**:
  - `table_index: int` (>= 0)
  - `source_pages: list[int]` (sorted, deduplicated 1-based page numbers covered by the merged logical table)
  - `columns: list[str]` (named headers, or positional `_1.._N` for genuinely headerless/sequential-index tables)
  - `rows: list[list[str]]`
  - `bbox: Optional[tuple[float, float, float, float]]`
  - `section_heading: Optional[str]`
  - `caption: Optional[str]`

---

## Running Standalone Tests

```bash
pytest
```
