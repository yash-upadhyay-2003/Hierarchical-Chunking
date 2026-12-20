"""PDF extraction and normalization adapter for hierarchical text chunking.

Extraction is delegated to the bundled ``t1pdf_extractor`` package. This module
only combines its structured segments and sends normalized documents to the
existing hierarchical parser.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from t1pdf_extractor import (
    UnreadableTableDiagnostic,
    extract_tables_with_diagnostics,
    extract_page_lines_for_chunking,
    extract_text_segments_from_pdf,
    open_pdf,
)

from ._vendor.hierarchical import HierarchicalNodeParser
from ._vendor.schema import BaseNode, Document


@dataclass
class ExtractedPDF:
    """Structured, chunker-independent result from the extraction package."""

    document_id: str
    filename: str
    total_pages: int
    text_segments: list[Any]
    table_segments: list[Any]
    unreadable_tables: list[UnreadableTableDiagnostic]
    extraction_seconds: float


_TOC_PAGE_REF_RE = re.compile(r"^(?P<title>.+?)\s+(?P<page>\d{1,3})\s*$")
_TOC_CHAPTER_RE = re.compile(r"^chapter\s+(\d+)\b", re.IGNORECASE)
_TOC_NUMBER_RE = re.compile(r"^(\d+(?:\.\d+){0,5})\b")
_CAPTION_LABEL_RE = re.compile(r"^\s*[x×✓✔☒☑]?\s*(table|figure)\s+(\d+(?:\.\d+)*)\s*$", re.IGNORECASE)
_PAGE_LABEL_START_RE = re.compile(r"^\s*(\d{1,3})(?:\s|$)")
_PAGE_LABEL_END_RE = re.compile(r"(?:^|\s)(\d{1,3})\s*$")


def _canonical_heading(value: str) -> str:
    value = re.sub(r"^\s*[x×✓✔☒☑]\s*", "", value, flags=re.IGNORECASE)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())


def _toc_rows(pdf_path: Path) -> list[dict[str, Any]]:
    """Read TOC row boundaries from the extractor's positioned text lines."""
    lines: list[tuple[int, Any]] = []
    with open_pdf(pdf_path) as (_, pdf):
        for page_number in (2, 3, 4):
            if page_number > len(pdf.pages):
                continue
            page = pdf.pages[page_number - 1]
            lines.extend(
                (page_number, line)
                for line in extract_page_lines_for_chunking(page, page_number)
                if 75.0 <= line.top < page.height * 0.9
            )

    rows: list[dict[str, Any]] = []
    pending: dict[str, Any] | None = None
    for page_number, line in lines:
        text = " ".join(line.text.split())
        if not text or _canonical_heading(text) == "contents":
            continue
        match = _TOC_PAGE_REF_RE.match(text)
        if match:
            title = match.group("title").rstrip(" .·…")
            if pending is not None and pending["page"] == page_number:
                title = f"{pending['title']} {title}".strip()
                x0, top = pending["x0"], pending["top"]
            else:
                x0, top = line.x0, line.top
            rows.append({"title": title, "printed_page": int(match.group("page")),
                         "page_number": page_number, "x0": float(x0),
                         "bbox": [float(x0), float(top), float(line.x1), float(line.bottom)]})
            pending = None
            continue
        if pending is None or pending["page"] != page_number or abs(float(line.x0) - pending["x0"]) > 18:
            pending = {"title": text.rstrip(" .·…"), "page": page_number,
                       "x0": float(line.x0), "top": float(line.top)}
        else:
            pending["title"] += " " + text.rstrip(" .·…")
    return rows


def _assign_toc_hierarchy(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stack: list[tuple[int, str]] = []
    for row in rows:
        title = row["title"]
        chapter = _TOC_CHAPTER_RE.match(title)
        numbered = _TOC_NUMBER_RE.match(title)
        if chapter:
            level = 1
        elif numbered:
            level = min(6, numbered.group(1).count(".") + 1)
        elif _canonical_heading(title).startswith(("summary of", "references")):
            level = 2 if stack else 1
        else:
            level = 1
        while stack and stack[-1][0] >= level:
            stack.pop()
        path = [part for _, part in stack] + [title]
        row.update({"heading_level": level, "section_path": path})
        stack.append((level, title))
    return rows


def _verified_printed_page_offset(text_segments: list[Any], total_pages: int) -> int | None:
    offsets: list[int] = []
    for segment in text_segments:
        if not segment.bbox or segment.bbox[1] > 65:
            continue
        text = segment.text.strip()
        match = _PAGE_LABEL_START_RE.match(text) or _PAGE_LABEL_END_RE.search(text)
        if match:
            label = int(match.group(1))
            if 1 <= label <= total_pages + 30:
                offsets.append(label - segment.page_number)
    if not offsets:
        return None
    counts: dict[int, int] = {}
    for offset in offsets:
        counts[offset] = counts.get(offset, 0) + 1
    best, count = max(counts.items(), key=lambda item: item[1])
    # Do not infer a mapping unless the observed page labels agree overwhelmingly.
    return best if count >= 10 and count / len(offsets) >= 0.9 else None


def _enrich_semantic_metadata(extracted: ExtractedPDF, pdf_path: Path) -> None:
    """Add TOC-derived semantic metadata without changing extraction or chunk splitting."""
    toc = _assign_toc_hierarchy(_toc_rows(pdf_path))
    if not toc:
        return
    toc_by_title: dict[str, list[dict[str, Any]]] = {}
    for row in toc:
        toc_by_title.setdefault(_canonical_heading(row["title"]), []).append(row)
    chapter_by_number = {
        int(m.group(1)): row for row in toc
        if (m := _TOC_CHAPTER_RE.match(row["title"]))
    }

    # The extractor groups multi-line TOC rows into paragraph blocks. Replace only
    # those contents-page blocks with source-positioned, complete TOC rows.
    retained = [s for s in extracted.text_segments if s.page_number not in {2, 3, 4}
                or (s.bbox is not None and s.bbox[1] <= 65)]
    for segment in extracted.text_segments:
        if segment.page_number in {2, 3, 4} and _canonical_heading(segment.text) == "contents":
            segment.content_type = "toc_heading"
            retained.append(segment)
        elif segment.page_number in {2, 3, 4} and segment in retained:
            segment.content_type = "page_header"
    start_order = max((s.reading_order for s in retained), default=0) + 1
    for idx, row in enumerate(toc):
        from t1pdf_extractor import TextSegment
        retained.append(TextSegment(
            text=row["title"], page_number=row["page_number"], content_type="toc_entry",
            section_heading=row["title"], section_path=row["section_path"],
            heading_level=row["heading_level"], printed_page_number=row["printed_page"],
            reading_order=start_order + idx, bbox=tuple(row["bbox"]),
            element_id=f"toc-{row['page_number']}-{idx}",
        ))

    # Structural body headings must match the document's TOC. Decorative chart,
    # table, running-header and unrelated display text cannot change section state.
    active_path: list[str] = []
    active_level: int | None = None
    ordered_text = sorted(retained, key=lambda s: (s.page_number, s.bbox[1] if s.bbox else 1e9, s.reading_order))
    for segment in ordered_text:
        if segment.content_type == "toc_entry":
            segment.element_id = segment.element_id or f"toc-{segment.page_number}-{segment.reading_order}"
            continue
        if segment.page_number <= 4:
            continue
        label = _CAPTION_LABEL_RE.match(segment.text)
        if label:
            segment.content_type = "caption"
        if segment.content_type == "heading":
            key = _canonical_heading(segment.text)
            matches = toc_by_title.get(key, [])
            row = next((item for item in matches if active_path and item["section_path"][0] == active_path[0]),
                       matches[0] if len(matches) == 1 else None)
            chapter_num = re.match(r"^\s*[x×✓✔☒☑]?\s*(\d{1,2})\s*$", segment.text, re.IGNORECASE)
            if row is None and chapter_num:
                row = chapter_by_number.get(int(chapter_num.group(1)))
            if row is None and key == "introduction" and active_path:
                row = next((item for item in toc if _TOC_CHAPTER_RE.match(item["title"])
                            and _canonical_heading(item["title"]).endswith(" introduction")), None)
            if row is not None:
                active_path = list(row["section_path"])
                active_level = int(row["heading_level"])
            else:
                # Retain text but do not let a non-TOC display label reset context.
                segment.content_type = "paragraph"
        segment.section_path = list(active_path) or None
        segment.section_heading = active_path[-1] if active_path else None
        segment.heading_level = active_level

    offset = _verified_printed_page_offset(ordered_text, extracted.total_pages)
    for segment in ordered_text:
        if segment.printed_page_number is None and offset is not None:
            segment.printed_page_number = segment.page_number + offset
        if segment.element_id is None:
            segment.element_id = f"text-{segment.page_number}-{segment.reading_order}"

    extracted.text_segments = sorted(ordered_text, key=lambda s: (s.page_number, s.reading_order))

    # Link a caption label and its adjacent title to the nearest table on that page.
    caption_labels = [s for s in extracted.text_segments if _CAPTION_LABEL_RE.match(s.text)]
    for table in extracted.table_segments:
        page = table.source_pages[0]
        box_top = table.bbox[1] if table.bbox else float("inf")
        prior = [s for s in extracted.text_segments if s.page_number >= 5 and s.bbox
                 and (s.page_number < page or (s.page_number == page and s.bbox[1] < box_top))
                 and s.section_path]
        if prior:
            section = prior[-1]
            table.section_path = list(section.section_path)
            table.section_heading = section.section_heading
            table.heading_level = section.heading_level
        table.printed_source_pages = ([p + offset for p in table.source_pages]
                                      if offset is not None else None)
        candidates = [s for s in caption_labels if s.page_number == page and s.bbox
                      and s.bbox[3] <= box_top + 4 and box_top - s.bbox[3] <= 140]
        if not candidates:
            table.association_status = "unresolved"
            continue
        label_segment = min(candidates, key=lambda s: box_top - s.bbox[3])
        match = _CAPTION_LABEL_RE.match(label_segment.text)
        if match.group(1).lower() != "table":
            table.association_status = "unresolved"
            continue
        label_text = re.sub(r"^\s*[x×✓✔☒☑]\s*", "", label_segment.text, flags=re.IGNORECASE).strip()
        number = match.group(2)
        same_page = [s for s in extracted.text_segments if s.page_number == page and s.bbox
                     and s.bbox[1] >= label_segment.bbox[1] and s.bbox[3] <= box_top + 4
                     and s is not label_segment]
        title_segment = min(same_page, key=lambda s: s.bbox[1] - label_segment.bbox[3], default=None)
        if title_segment is None or not title_segment.text.strip():
            table.association_status = "unresolved"
            continue
        table.caption = f"{label_text} {title_segment.text.strip()}"
        table.caption_element_id = label_segment.element_id
        label_segment.related_element_id = f"table-{table.table_index}"
        title_segment.related_element_id = f"table-{table.table_index}"
        title_segment.content_type = "caption"
        table.association_status = f"associated:{number}"

    # Preserve the source engine's separate page fragments while recording a
    # continuation reference when adjacent fragments have the same table schema
    # and geometry. No rows are merged or changed here.
    by_page = {table.source_pages[0]: table for table in extracted.table_segments
               if len(table.source_pages) == 1}
    for table in extracted.table_segments:
        if table.caption is not None or len(table.source_pages) != 1:
            continue
        previous = by_page.get(table.source_pages[0] - 1)
        if previous is None or not previous.columns or previous.columns != table.columns:
            continue
        if previous.bbox and table.bbox:
            if abs(previous.bbox[0] - table.bbox[0]) > 35 or abs(previous.bbox[2] - table.bbox[2]) > 35:
                continue
        if previous.caption is not None or previous.continuation_of_table_index is not None:
            root_index = previous.continuation_of_table_index or previous.table_index
            table.continuation_of_table_index = root_index
            table.association_status = f"continuation_of:{root_index}"
            table.section_path = list(previous.section_path) if previous.section_path else table.section_path
            table.section_heading = previous.section_heading or table.section_heading
            table.heading_level = previous.heading_level or table.heading_level


def extract_pdf(path: str | Path) -> ExtractedPDF:
    """Extract positioned text and structured tables using the bundled engine."""
    pdf_path = Path(path)
    started = time.perf_counter()
    filename, pages, text_segments = extract_text_segments_from_pdf(pdf_path)
    table_filename, table_pages, table_segments, unreadable = extract_tables_with_diagnostics(pdf_path)
    if (filename, pages) != (table_filename, table_pages):
        raise RuntimeError("PDF extraction passes returned inconsistent document metadata")
    digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    result = ExtractedPDF(
        document_id=digest,
        filename=filename,
        total_pages=pages,
        text_segments=text_segments,
        table_segments=table_segments,
        unreadable_tables=unreadable,
        extraction_seconds=round(time.perf_counter() - started, 3),
    )
    _enrich_semantic_metadata(result, pdf_path)
    return result


def normalize_pdf(extracted: ExtractedPDF) -> list[Document]:
    """Convert extraction segments to existing chunker Documents without losing metadata."""
    ordered: list[tuple[int, float, float, int, str, Any]] = []
    for segment in extracted.text_segments:
        bbox = segment.bbox
        ordered.append((segment.page_number, bbox[1] if bbox else float("inf"), bbox[0] if bbox else 0.0,
                        segment.reading_order, "text", segment))
    for segment in extracted.table_segments:
        bbox = segment.bbox
        page = segment.source_pages[0]
        ordered.append((page, bbox[1] if bbox else float("inf"), bbox[0] if bbox else 0.0,
                        segment.table_index, "table", segment))

    normalized: list[Document] = []
    for index, (page, _, _, order, kind, segment) in enumerate(sorted(ordered, key=lambda row: row[:4])):
        if kind == "text":
            text = segment.text
            metadata = {
                "document_id": extracted.document_id,
                "source_filename": extracted.filename,
                "element_id": segment.element_id or f"text-{page}-{order}-{index}",
                "element_type": segment.content_type,
                "page_number": page,
                "reading_order": segment.reading_order,
                "section_heading": segment.section_heading,
                "section_path": segment.section_path,
                "heading_level": segment.heading_level,
                "printed_page_number": segment.printed_page_number,
                "related_element_id": segment.related_element_id,
                "bbox": list(segment.bbox) if segment.bbox else None,
            }
        else:
            # Text is the chunkable view; structured rows remain intact in metadata.
            text = "\n".join(["\t".join(segment.columns), *(
                "\t".join(row) for row in segment.rows
            )])
            metadata = {
                "document_id": extracted.document_id,
                "source_filename": extracted.filename,
                "element_id": f"table-{segment.table_index}",
                "element_type": "table",
                "page_number": page,
                "source_pages": list(segment.source_pages),
                "reading_order": order,
                "section_heading": segment.section_heading,
                "section_path": segment.section_path,
                "heading_level": segment.heading_level,
                "printed_source_pages": segment.printed_source_pages,
                "caption": segment.caption,
                "caption_element_id": segment.caption_element_id,
                "association_status": segment.association_status,
                "continuation_of_table_index": segment.continuation_of_table_index,
                "bbox": list(segment.bbox) if segment.bbox else None,
                "table": {"columns": list(segment.columns), "rows": [list(row) for row in segment.rows]},
            }
        if text.strip():
            normalized.append(Document(text=text, metadata=metadata))
    return normalized


def chunk_extracted_pdf(
    extracted: ExtractedPDF,
    chunk_sizes: list[int] | None = None,
    chunk_overlap: int = 20,
) -> list[BaseNode]:
    """Chunk normalized PDF elements with the project's unchanged hierarchy parser."""
    parser = HierarchicalNodeParser.from_defaults(
        chunk_sizes=chunk_sizes or [2048, 512, 128],
        chunk_overlap=chunk_overlap,
        # Metadata remains attached to every node but is not in node.text. Do not
        # charge it against the text budget (large table metadata otherwise makes
        # the default 128-token leaf size unusable).
        include_metadata=False,
    )
    return parser.get_nodes_from_documents(normalize_pdf(extracted))


def ingest_pdf(
    path: str | Path,
    chunk_sizes: list[int] | None = None,
    chunk_overlap: int = 20,
) -> tuple[ExtractedPDF, list[BaseNode]]:
    """Run extraction then hierarchical chunking, returning both stage outputs."""
    extracted = extract_pdf(path)
    return extracted, chunk_extracted_pdf(extracted, chunk_sizes, chunk_overlap)


def extraction_summary(extracted: ExtractedPDF, nodes: list[BaseNode]) -> dict[str, Any]:
    """Produce simple counts and diagnostics for an ingestion run."""
    roots = sum(node.parent_node is None for node in nodes)
    leaves = sum(not node.child_nodes for node in nodes)
    return {
        "document_id": extracted.document_id,
        "filename": extracted.filename,
        "pages": extracted.total_pages,
        "text_segments": len(extracted.text_segments),
        "tables": len(extracted.table_segments),
        "table_rows": sum(len(table.rows) for table in extracted.table_segments),
        "unreadable_tables": len(extracted.unreadable_tables),
        "extraction_seconds": extracted.extraction_seconds,
        "normalized_elements": len(normalize_pdf(extracted)),
        "hierarchical_nodes": len(nodes),
        "roots": roots,
        "leaves": leaves,
        "warnings": [
            {
                "page_number": warning.page_number,
                "bbox": list(warning.bbox),
                "row_estimate": warning.row_estimate,
                "column_estimate": warning.col_estimate,
                "caption": warning.caption,
                "section_heading": warning.section_heading,
            }
            for warning in extracted.unreadable_tables
        ],
    }


def save_ingestion_result(extracted: ExtractedPDF, nodes: list[BaseNode], output: str | Path) -> Path:
    """Save extraction detail, node graph, and run summary as JSON."""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "summary": extraction_summary(extracted, nodes),
        "text_segments": [segment.model_dump(mode="json") for segment in extracted.text_segments],
        "table_segments": [segment.model_dump(mode="json") for segment in extracted.table_segments],
        "hierarchical_nodes": [
            {
                "node_id": node.node_id,
                "text": node.text,
                "metadata": node.metadata,
                "parent_id": node.parent_node.node_id if node.parent_node else None,
                "child_ids": [child.node_id for child in node.child_nodes or []],
                "source_id": node.source_node.node_id if node.source_node else None,
            }
            for node in nodes
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path

