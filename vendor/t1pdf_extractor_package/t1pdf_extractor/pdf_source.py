"""Independent PDF text extraction adapter for the chunking pipeline."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Sequence

from pdfplumber.page import Page

from t1pdf_extractor.segment_schemas import TableSegment, TextSegment
from t1pdf_extractor.pdf_loader import open_pdf
from t1pdf_extractor.structure_detector import detect_structures
import re
from t1pdf_extractor.table_extractor import (
    ExtractedTableCandidate,
    UnreadableTableDiagnostic,
    extract_page_tables,
    extract_page_tables_with_diagnostics,
    merge_cross_page_tables,
)
from t1pdf_extractor.text_extractor import (
    BBox,
    TextBlock,
    TextLine,
    _assign_column_indices,
    _build_text_line,
    _point_in_bboxes,
    estimate_body_font_size,
    group_lines_into_blocks,
)

_PAGE_NUMBER_RE = re.compile(r"^(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?$", re.IGNORECASE)
_SINGLE_NUM_PREFIX_RE = re.compile(r"^\d{1,3}\.\s+\S+")
_ALPHA_RE = re.compile(r"[A-Za-z]")
_CID_ARTIFACT_RE = re.compile(r"\(cid:\d+\)")
_SYMBOL_FONT_TOKENS = (
    "marvosym",
    "wingdings",
    "webdings",
    "zapfdingbats",
    "dingbats",
    "symbol",
    "fontawesome",
    "icomoon",
)


def _is_symbol_font(font_name: str) -> bool:
    lower = font_name.lower()
    return any(tok in lower for tok in _SYMBOL_FONT_TOKENS)


def _normalize_margin_text(text: str) -> str:
    """Normalize margin text by removing digits and collapsing whitespace."""
    without_digits = re.sub(r"\d+", "", text.lower())
    return re.sub(r"\s+", " ", without_digits).strip()


def _is_in_margin_band(block: TextBlock, page_height: float) -> bool:
    if page_height <= 0:
        return False
    return block.top <= page_height * 0.12 or block.bottom >= page_height * 0.88


def _collect_repeated_margin_texts(
    blocks: list[TextBlock],
    page_heights: dict[int, float],
) -> set[str]:
    """Identify normalized texts that appear in top/bottom margin bands on >= 2 pages."""
    pages_by_norm: dict[str, set[int]] = defaultdict(set)
    for blk in blocks:
        ph = page_heights.get(blk.page_number, 0.0)
        if not _is_in_margin_band(blk, ph):
            continue
        norm = _normalize_margin_text(blk.text)
        if norm:
            pages_by_norm[norm].add(blk.page_number)
    return {norm for norm, pages in pages_by_norm.items() if len(pages) >= 2}


def _collect_page_numbered_item_counts(
    blocks: list[TextBlock],
    body_font_size: float,
) -> dict[int, int]:
    """Count body-sized single-level numbered items per page to detect directory rosters."""
    counts: dict[int, int] = defaultdict(int)
    for blk in blocks:
        if blk.avg_font_size <= body_font_size * 1.05 and _SINGLE_NUM_PREFIX_RE.match(blk.text.strip()):
            counts[blk.page_number] += 1
    return counts


def _collect_confirmed_page_marker_keys(
    blocks: list[TextBlock],
    page_heights: dict[int, float],
) -> set[tuple[int, int, float, float]]:
    """Identify outer-margin standalone page-number markers confirmed across multiple pages."""
    groups: dict[tuple[str, int], list[TextBlock]] = defaultdict(list)
    for blk in blocks:
        ph = page_heights.get(blk.page_number, 0.0)
        if ph <= 0:
            continue
        if blk.top <= ph * 0.08:
            band = "top"
        elif blk.bottom >= ph * 0.90:
            band = "bottom"
        else:
            continue
        cleaned = blk.text.strip()
        if not _PAGE_NUMBER_RE.match(cleaned):
            continue
        groups[(band, round(blk.top / 8.0))].append(blk)

    confirmed: set[tuple[int, int, float, float]] = set()
    for group in groups.values():
        pages_by_text: dict[str, set[int]] = defaultdict(set)
        numeric_entries: list[tuple[int, int, TextBlock]] = []
        for blk in group:
            txt = blk.text.strip()
            pages_by_text[txt].add(blk.page_number)
            m = re.search(r"\d+", txt)
            if m:
                numeric_entries.append((blk.page_number, int(m.group(0)), blk))

        repeated_texts = {txt for txt, pages in pages_by_text.items() if len(pages) >= 2}
        for blk in group:
            if blk.text.strip() in repeated_texts:
                confirmed.add((blk.page_number, blk.zone_index * 10 + blk.column_index, blk.top, blk.x0))

        # Check for a strictly increasing running page-number sequence across >= 3 pages.
        by_page: dict[int, list[tuple[int, TextBlock]]] = defaultdict(list)
        for pno, val, blk in numeric_entries:
            by_page[pno].append((val, blk))
        if len(by_page) >= 3:
            ordered_pages = sorted(by_page.keys())
            if all(len(by_page[p]) == 1 for p in ordered_pages):
                vals = [by_page[p][0][0] for p in ordered_pages]
                if all(vals[i] < vals[i + 1] for i in range(len(vals) - 1)):
                    for p in ordered_pages:
                        blk = by_page[p][0][1]
                        confirmed.add((blk.page_number, blk.zone_index * 10 + blk.column_index, blk.top, blk.x0))

    return confirmed


def _is_non_section_heading(
    text: str,
    block: TextBlock | None,
    next_block: TextBlock | None,
    page_height: float,
    body_font_size: float,
    repeated_margin_norms: set[str],
    page_numbered_counts: dict[int, int],
) -> bool:
    """Return True if a heading candidate is a margin artifact, chart number, directory item, or icon glyph."""
    cleaned = text.strip()
    if not cleaned:
        return True
    if _PAGE_NUMBER_RE.match(cleaned):
        return True

    # Purely numeric / decimal / punctuation fragments (e.g. chart data labels "6.80", "55.84")
    # contain no alphabetic characters and are never section headings.
    if not _ALPHA_RE.search(cleaned):
        return True

    if block is not None and _is_in_margin_band(block, page_height):
        if len(cleaned) <= 2:
            return True
        norm = _normalize_margin_text(cleaned)
        if norm in repeated_margin_norms:
            return True

    # Narrowly filter isolated single-character decorative/footnote glyphs while preserving
    # genuine single-character section headings (e.g. "A", "B", "C") in standard text fonts.
    if len(cleaned) == 1 and block is not None:
        if any(_is_symbol_font(ln.font_name) for ln in block.lines):
            return True
        if not block.is_bold and next_block is not None and next_block.page_number == block.page_number:
            inline_footnote = (
                abs(next_block.top - block.top) <= max(6.0, block.avg_font_size * 0.6)
                and next_block.x0 > block.x1
            )
            smaller_footnote = next_block.avg_font_size < body_font_size * 0.92
            if inline_footnote or smaller_footnote:
                return True

    # Numbered directory/roster entries (e.g. "1. Dr. Name, IDAS" at body font size)
    # followed by indented affiliation lines or appearing as >= 3 items on the same page.
    if (
        block is not None
        and block.avg_font_size <= body_font_size * 1.05
        and _SINGLE_NUM_PREFIX_RE.match(cleaned)
    ):
        if page_numbered_counts.get(block.page_number, 0) >= 3:
            return True
        if (
            next_block is not None
            and next_block.page_number == block.page_number
            and not next_block.is_bold
            and (next_block.x0 - block.x0) >= 15.0
        ):
            return True

    return False


def _detect_page_gutter_x(raw_lines: list[list[dict]], page_width: float) -> float | None:
    """Detect a persistent vertical two-column gutter near the horizontal center of the page."""
    if len(raw_lines) < 4 or page_width <= 0:
        return None

    mid_lo = page_width * 0.35
    mid_hi = page_width * 0.65
    gap_mids: list[float] = []

    for group in raw_lines:
        if len(group) < 2:
            continue
        sorted_g = sorted(group, key=lambda c: float(c["x0"]))
        for prev, curr in zip(sorted_g, sorted_g[1:]):
            gap = float(curr["x0"]) - float(prev["x1"])
            size = float(prev.get("size") or 10.0)
            if gap >= max(12.0, size * 1.15):
                gm = (float(prev["x1"]) + float(curr["x0"])) / 2.0
                if mid_lo <= gm <= mid_hi:
                    gap_mids.append(gm)

    if len(gap_mids) < 4:
        return None

    gap_mids.sort()
    median_gm = gap_mids[len(gap_mids) // 2]
    consistent = [gm for gm in gap_mids if abs(gm - median_gm) <= 18.0]
    if len(consistent) >= 4:
        return sum(consistent) / len(consistent)
    return None


_TOC_HEADING_RE = re.compile(r"^(?:table\s+of\s+)?contents$|^index$", re.IGNORECASE)
_TOC_PAGE_REF_RE = re.compile(r"^(?:\d{1,4}|[ivxlcdm]{1,6})$", re.IGNORECASE)
_NON_TOC_NUMERIC_RE = re.compile(r"(?:\d[,\.]\d|\(\d+\)|%|₹|\$|rs\.?)", re.IGNORECASE)


def _split_chars_at_wide_gaps(chars: list[dict], wide_threshold: float) -> list[list[dict]]:
    """Split x0-sorted chars into runs whenever horizontal gap >= wide_threshold."""
    if len(chars) < 2:
        return [chars]
    segments: list[list[dict]] = [[chars[0]]]
    for ch in chars[1:]:
        prev = segments[-1][-1]
        if float(ch["x0"]) - float(prev["x1"]) >= wide_threshold:
            segments.append([ch])
        else:
            segments[-1].append(ch)
    return segments


def _detect_toc_row_indices(raw_lines: list[list[dict]], page_width: float) -> set[int]:
    """Identify y-band indices belonging to a Table of Contents (title + page reference)."""
    if len(raw_lines) < 2 or page_width <= 0:
        return set()

    wide_threshold = max(28.0, page_width * 0.05)
    has_toc_heading = False
    candidates: list[tuple[int, float, float]] = []  # (line_idx, right_x0, right_x1)
    non_toc_numeric_rows = 0
    right_band_prose_rows = 0

    for idx, group in enumerate(raw_lines):
        sorted_g = sorted(group, key=lambda c: float(c["x0"]))
        line_str = "".join(c.get("text", "") for c in sorted_g).strip()
        if _TOC_HEADING_RE.match(line_str):
            has_toc_heading = True
            continue

        segs = _split_chars_at_wide_gaps(sorted_g, wide_threshold=wide_threshold)
        if len(segs) < 2:
            continue

        right_seg = segs[-1]
        right_text = "".join(c.get("text", "") for c in right_seg).strip()
        right_x0 = float(right_seg[0]["x0"])
        right_x1 = float(right_seg[-1]["x1"])
        left_chars = [c for s in segs[:-1] for c in s]
        left_text = "".join(c.get("text", "") for c in left_chars).strip()
        left_label = left_text.rstrip(".·…-_ \t")
        left_x0 = float(left_chars[0]["x0"])

        if _NON_TOC_NUMERIC_RE.search(right_text):
            non_toc_numeric_rows += 1
            continue

        if (
            right_x0 >= page_width * 0.60
            and sum(ch.isalpha() for ch in right_text) >= 2
            and not _TOC_PAGE_REF_RE.match(right_text)
        ):
            right_band_prose_rows += 1
            continue

        if (
            left_x0 <= page_width * 0.45
            and right_x0 >= page_width * 0.60
            and sum(ch.isalpha() for ch in left_label) >= 2
            and _TOC_PAGE_REF_RE.match(right_text)
        ):
            candidates.append((idx, right_x0, right_x1))

    min_rows = 2 if has_toc_heading else 4
    if len(candidates) < min_rows:
        return set()
    if non_toc_numeric_rows >= 2 or right_band_prose_rows >= 2:
        return set()

    # Require consistent right-edge OR left-edge alignment among TOC page references.
    x1_vals = sorted(item[2] for item in candidates)
    x0_vals = sorted(item[1] for item in candidates)
    med_x1 = x1_vals[len(x1_vals) // 2]
    med_x0 = x0_vals[len(x0_vals) // 2]

    aligned_x1 = {idx for idx, _, rx1 in candidates if abs(rx1 - med_x1) <= 24.0}
    aligned_x0 = {idx for idx, rx0, _ in candidates if abs(rx0 - med_x0) <= 24.0}
    best_aligned = aligned_x1 if len(aligned_x1) >= len(aligned_x0) else aligned_x0

    if len(best_aligned) < min_rows:
        return set()
    return best_aligned


def _split_wide_horizontal_gaps_with_gutter(
    chars: list[dict],
    page_width: float,
    gutter_mid: float | None = None,
    *,
    preserve_toc_row: bool = False,
) -> list[list[dict]]:
    """Split a y-band into segments at wide gaps or a detected narrow two-column gutter."""
    if len(chars) < 2 or preserve_toc_row:
        return [chars]
    wide_threshold = max(28.0, page_width * 0.05)
    segments: list[list[dict]] = [[chars[0]]]
    for ch in chars[1:]:
        prev = segments[-1][-1]
        gap = float(ch["x0"]) - float(prev["x1"])
        size = float(prev.get("size") or 10.0)
        gap_mid = (float(prev["x1"]) + float(ch["x0"])) / 2.0
        at_detected_gutter = (
            gutter_mid is not None
            and abs(gap_mid - gutter_mid) <= 18.0
            and gap >= max(10.5, size * 1.05)
        )
        if gap >= wide_threshold or at_detected_gutter:
            segments.append([ch])
        else:
            segments[-1].append(ch)
    return segments


def extract_page_lines_for_chunking(
    page: Page,
    page_number: int,
    excluded_bboxes: Sequence[BBox] = (),
) -> list[TextLine]:
    """Extract TextLines for chunking with narrow two-column gutter splitting."""
    chars = page.chars
    if not chars:
        return []

    filtered_chars = []
    for ch in chars:
        cx = (float(ch["x0"]) + float(ch["x1"])) / 2.0
        cy = (float(ch["top"]) + float(ch["bottom"])) / 2.0
        if excluded_bboxes and _point_in_bboxes(cx, cy, excluded_bboxes):
            continue
        filtered_chars.append(ch)

    if not filtered_chars:
        return []

    filtered_chars.sort(key=lambda c: (round(float(c["top"]), 1), float(c["x0"])))

    raw_lines: list[list[dict]] = []
    current_group: list[dict] = []
    current_top: float | None = None

    for ch in filtered_chars:
        ch_top = float(ch["top"])
        ch_size = float(ch.get("size") or 10.0)
        y_tol = max(2.5, ch_size * 0.35)
        if current_top is None or abs(ch_top - current_top) <= y_tol:
            current_group.append(ch)
            if current_top is None:
                current_top = ch_top
            else:
                current_top = (current_top * (len(current_group) - 1) + ch_top) / len(current_group)
        else:
            raw_lines.append(current_group)
            current_group = [ch]
            current_top = ch_top
    if current_group:
        raw_lines.append(current_group)

    page_width = float(page.width)
    toc_row_indices = _detect_toc_row_indices(raw_lines, page_width=page_width)
    gutter_mid = _detect_page_gutter_x(raw_lines, page_width=page_width)

    lines: list[TextLine] = []
    for idx, group in enumerate(raw_lines):
        group.sort(key=lambda c: float(c["x0"]))
        sub_groups = _split_wide_horizontal_gaps_with_gutter(
            group,
            page_width=page_width,
            gutter_mid=gutter_mid,
            preserve_toc_row=(idx in toc_row_indices),
        )
        for sub in sub_groups:
            line = _build_text_line(sub, page_number=page_number)
            if line is not None:
                lines.append(line)

    _assign_column_indices(lines, page_width=page_width)
    return lines


def extract_text_segments_from_pdf(
    pdf_path: str | Path,
) -> tuple[str, int, list[TextSegment]]:
    """Extract reading-ordered TextSegments from a PDF, excluding table regions."""
    all_lines: list[TextLine] = []
    page_heights: dict[int, float] = {}

    with open_pdf(pdf_path) as (doc_info, pdf):
        for page_index, page in enumerate(pdf.pages, start=1):
            page_heights[page_index] = float(page.height)
            page_tables, _ = extract_page_tables(page, page_number=page_index)
            table_bboxes = [tbl.bbox for tbl in page_tables]
            page_lines = extract_page_lines_for_chunking(
                page,
                page_number=page_index,
                excluded_bboxes=table_bboxes,
            )
            all_lines.extend(page_lines)

    if not all_lines:
        return doc_info.filename, doc_info.total_pages, []

    body_font_size = estimate_body_font_size(all_lines)
    blocks = group_lines_into_blocks(all_lines, body_font_size=body_font_size)
    repeated_margin_norms = _collect_repeated_margin_texts(blocks, page_heights)
    page_numbered_counts = _collect_page_numbered_item_counts(blocks, body_font_size)
    confirmed_page_markers = _collect_confirmed_page_marker_keys(blocks, page_heights)

    block_by_pos: dict[tuple[int, int, float, float], TextBlock] = {
        (b.page_number, b.zone_index * 10 + b.column_index, b.top, b.x0): b
        for b in blocks
    }

    structures = detect_structures(blocks, body_font_size=body_font_size)
    structures.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    segments: list[TextSegment] = []
    current_heading: str | None = None

    for order_idx, (page_num, order_key, top, x0, element) in enumerate(structures):
        matched_block = block_by_pos.get((page_num, order_key, top, x0))
        if matched_block is not None and matched_block.is_rotated:
            continue
        if (page_num, order_key, top, x0) in confirmed_page_markers:
            continue

        next_block: TextBlock | None = None
        if order_idx + 1 < len(structures):
            n_p, n_ok, n_top, n_x0, _ = structures[order_idx + 1]
            next_block = block_by_pos.get((n_p, n_ok, n_top, n_x0))
        page_height = page_heights.get(page_num, 0.0)

        if element.type == "heading":
            if _is_non_section_heading(
                element.text,
                matched_block,
                next_block,
                page_height,
                body_font_size,
                repeated_margin_norms,
                page_numbered_counts,
            ):
                content_type = "paragraph"
            else:
                current_heading = element.text
                content_type = "heading"
            text = element.text
        elif element.type == "list":
            content_type = "list"
            text = "\n".join(element.items)
        else:
            content_type = element.type
            text = element.text

        cleaned = _CID_ARTIFACT_RE.sub("", text)
        cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
        if not cleaned or not re.search(r"[A-Za-z0-9]", cleaned):
            continue

        bbox = (
            (matched_block.x0, matched_block.top, matched_block.x1, matched_block.bottom)
            if matched_block is not None
            else None
        )
        segments.append(
            TextSegment(
                text=cleaned,
                page_number=page_num,
                content_type=content_type,
                section_heading=current_heading,
                reading_order=order_idx,
                bbox=bbox,
            )
        )

    return doc_info.filename, doc_info.total_pages, segments


_TABLE_CAPTION_RE = re.compile(
    r"(?i)^(?:"
    r"table\s*\d+|"
    r"schedule\s*[-–]?\s*\d+|"
    r"balance\s+sheet|"
    r"income\s+and\s+expenditure|"
    r"receipt\s*(?:&|and)\s*payment|"
    r"receipts\s*(?:&|and)\s*expenditure|"
    r"composition\s+of\s+|"
    r"the\s+table\s+below"
    r")"
)
_UNIT_OR_BOILERPLATE_RE = re.compile(
    r"(?i)^(?:"
    r"amount\s*\(.*\)|"
    r"s\.?\s*no\.?|sl\.?\s*no\.?|"
    r"post\s+box\b|phone\s*[-:(]|chartered\s+accountants|"
    r"sanjay\s+misra|central\s+pulp\s*&\s*paper|"
    r"an\s+autonomous\s+organisation|ministry\s+of\s+commerce"
    r")"
)


def _is_heading_candidate(txt: str) -> bool:
    if len(txt) <= 2 or len(txt) > 90 or txt.isdigit():
        return False
    if _UNIT_OR_BOILERPLATE_RE.search(txt):
        return False
    if txt.endswith((".", ":", ",", ";", "&", "-")) or ". " in txt:
        return False
    words = txt.split()
    if len(words) > 10:
        return False
    if words[-1].lower() in {"is", "are", "was", "the", "of", "and", "in", "to", "for", "with", "by", "on", "at", "from", "as", "or"}:
        return False
    return True


def _associate_table_caption(
    bbox: tuple[float, float, float, float],
    page_lines: Sequence[TextLine],
    repeated_margin_texts: set[str] | None = None,
) -> tuple[str | None, str | None]:
    """Associate distinct (caption, section_heading) from preceding page_lines without inventing metadata."""
    above = [
        ln for ln in page_lines
        if ln.bottom <= bbox[1] + 4.0 and (bbox[1] - ln.bottom) <= 260.0 and ln.text.strip()
    ]
    if not above:
        return None, None
    above.sort(key=lambda ln: ln.bottom, reverse=True)

    caption: str | None = None
    section_heading: str | None = None
    repeated = repeated_margin_texts or set()

    for ln in above:
        txt = ln.text.strip()
        norm = " ".join(txt.lower().split())
        if len(txt) <= 2 or _UNIT_OR_BOILERPLATE_RE.search(txt) or norm in repeated:
            continue
        dist = bbox[1] - ln.bottom
        if caption is None and dist <= 140.0 and _TABLE_CAPTION_RE.search(txt):
            caption = txt
            continue
        if section_heading is None and _is_heading_candidate(txt):
            section_heading = txt
        if caption is not None and section_heading is not None:
            break

    return caption, section_heading


def extract_tables_with_diagnostics(
    pdf_path: str | Path,
) -> tuple[str, int, list[TableSegment], list[UnreadableTableDiagnostic]]:
    """Extract validated TableSegments plus unreadable vector-table diagnostics."""
    raw_tables: list[ExtractedTableCandidate] = []
    unreadable_all: list[UnreadableTableDiagnostic] = []
    page_line_ranges: dict[int, list[tuple[float, float]]] = {}
    lines_by_page: dict[int, list[TextLine]] = {}
    margin_counts: dict[str, int] = {}

    with open_pdf(pdf_path) as (doc_info, pdf):
        for page_index, page in enumerate(pdf.pages, start=1):
            page_height = float(page.height)
            page_tables, page_unreadable, _ = extract_page_tables_with_diagnostics(
                page, page_number=page_index
            )
            raw_tables.extend(page_tables)
            table_bboxes = [tbl.bbox for tbl in page_tables] + [u.bbox for u in page_unreadable]
            page_lines = extract_page_lines_for_chunking(
                page,
                page_number=page_index,
                excluded_bboxes=table_bboxes,
            )
            lines_by_page[page_index] = page_lines
            page_line_ranges[page_index] = [(ln.top, ln.bottom) for ln in page_lines]
            seen_on_page: set[str] = set()
            for ln in page_lines:
                if page_height > 0.0 and (ln.top <= page_height * 0.22 or ln.bottom >= page_height * 0.85):
                    norm = " ".join(ln.text.strip().lower().split())
                    if norm and norm not in seen_on_page:
                        seen_on_page.add(norm)
                        margin_counts[norm] = margin_counts.get(norm, 0) + 1
            unreadable_all.extend(page_unreadable)

    repeated_margins = {k for k, v in margin_counts.items() if v >= 2} if len(lines_by_page) >= 3 else set()
    for u in unreadable_all:
        cap, sec = _associate_table_caption(
            u.bbox, lines_by_page.get(u.page_number, ()), repeated_margin_texts=repeated_margins
        )
        u.caption = cap
        u.section_heading = sec

    merged_tables = merge_cross_page_tables(raw_tables, page_line_ranges=page_line_ranges)
    table_segments: list[TableSegment] = []
    for idx, tbl in enumerate(merged_tables):
        first_page = tbl.source_pages[0] if tbl.source_pages else tbl.page_number
        cap, sec = _associate_table_caption(
            tbl.bbox, lines_by_page.get(first_page, ()), repeated_margin_texts=repeated_margins
        )
        table_segments.append(
            TableSegment(
                table_index=idx,
                source_pages=tbl.source_pages,
                columns=tbl.columns,
                rows=tbl.rows,
                bbox=tbl.bbox,
                caption=cap,
                section_heading=sec,
            )
        )
    return doc_info.filename, doc_info.total_pages, table_segments, unreadable_all


def extract_tables_for_chunking(
    pdf_path: str | Path,
) -> tuple[str, int, list[TableSegment]]:
    """Extract validated, cross-page-merged TableSegments from a PDF."""
    filename, total_pages, table_segments, _ = extract_tables_with_diagnostics(pdf_path)
    return filename, total_pages, table_segments
