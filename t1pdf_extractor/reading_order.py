"""Deterministic reading-order reconstruction for mixed PDF content."""

from __future__ import annotations

from t1pdf_extractor.schemas import ContentElement
from t1pdf_extractor.structure_detector import PositionedStructure
from t1pdf_extractor.table_extractor import ExtractedTableCandidate, table_candidate_to_element


def _element_signature(element: ContentElement) -> tuple:
    """Build a comparable signature to prevent accidental duplicate emissions."""
    if element.type == "list":
        return (element.type, element.page_number, tuple(element.items))
    if element.type == "table":
        return (
            element.type,
            tuple(element.source_pages),
            tuple(element.columns),
            tuple(tuple(sorted(r.items())) for r in element.records),
        )
    return (element.type, element.page_number, element.text)


def reconstruct_reading_order(
    structures: list[PositionedStructure],
    tables: list[ExtractedTableCandidate],
    two_column_pages: set[int] | None = None,
    page_widths: dict[int, float] | None = None,
    two_column_bands: dict[int, tuple[float, float]] | None = None,
) -> list[ContentElement]:
    """Merge and sort text structures and tables into document reading order."""
    two_col = two_column_pages or set()
    widths = page_widths or {}
    bands = two_column_bands or {}

    # Sort tables first so sequential table_id assignment follows reading order.
    def _table_order_key(tbl: ExtractedTableCandidate) -> int:
        if tbl.page_number not in two_col:
            return 0
        band = bands.get(tbl.page_number)
        zone = 1
        if band is not None:
            col_top, col_bottom = band
            if tbl.bbox[3] <= col_top + 2.0:
                return 0
            if tbl.bbox[1] >= col_bottom - 2.0:
                return 20
        pw = widths.get(tbl.page_number, 0.0)
        col = 1 if (pw > 0 and tbl.bbox[0] >= pw * 0.48) else 0
        return zone * 10 + col

    ordered_tables = sorted(
        tables,
        key=lambda t: (t.page_number, _table_order_key(t), t.bbox[1], t.bbox[0]),
    )

    combined: list[tuple[int, int, float, float, ContentElement]] = list(structures)
    for idx, tbl in enumerate(ordered_tables, start=1):
        table_el = table_candidate_to_element(tbl, table_index=idx)
        combined.append((
            tbl.page_number,
            _table_order_key(tbl),
            tbl.bbox[1],
            tbl.bbox[0],
            table_el,
        ))

    combined.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    deduped: list[ContentElement] = []
    seen_sigs: set[tuple] = set()
    for _, _, _, _, element in combined:
        sig = _element_signature(element)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        deduped.append(element)

    return deduped
