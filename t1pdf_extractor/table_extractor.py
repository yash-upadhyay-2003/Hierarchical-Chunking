"""Deterministic genuine table extraction, validation, and cross-page merging."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pdfplumber.page import Page

from t1pdf_extractor.schemas import ExtractionWarning, TableElement

BBox = tuple[float, float, float, float]


@dataclass
class ExtractedTableCandidate:
    """Internal representation of an extracted table with layout geometry."""

    page_number: int
    page_height: float
    bbox: BBox
    columns: list[str]
    rows: list[list[str]]
    is_bordered: bool
    source_pages: list[int] = field(default_factory=list)
    last_page_bottom: float = 0.0
    last_page_height: float = 0.0
    page_width: float = 612.0
    last_page_width: float = 612.0
    row_source_pages: list[int] = field(default_factory=list)
    continuation_decisions: list[dict[str, object]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.source_pages:
            self.source_pages = [self.page_number]
        if self.last_page_bottom == 0.0:
            self.last_page_bottom = self.bbox[3]
        if self.last_page_height == 0.0:
            self.last_page_height = self.page_height
        if self.last_page_width == 612.0 and self.page_width != 612.0:
            self.last_page_width = self.page_width
        if not self.row_source_pages and self.rows:
            self.row_source_pages = [self.page_number] * len(self.rows)


@dataclass
class UnreadableTableDiagnostic:
    """Diagnostic record for a geometrically valid table grid with vector-outlined (non-text) cells."""

    page_number: int
    bbox: BBox
    row_estimate: int
    col_estimate: int
    curve_count: int
    rect_count: int
    line_count: int
    char_count: int
    status: str = "VECTOR_TABLE_UNREADABLE"
    reason: str = "vector_outlined_glyphs_no_embedded_text"
    caption: str | None = None
    section_heading: str | None = None


def _clean_cell(value: str | None) -> str:
    """Clean a table cell string, collapsing multiline whitespace without inventing values."""
    if value is None:
        return ""
    lines = [" ".join(part.split()) for part in str(value).splitlines()]
    cleaned = " ".join(part for part in lines if part)
    if cleaned.lower() == "nan":
        return ""
    return cleaned


def _bboxes_overlap(a: BBox, b: BBox, pad: float = 2.0) -> bool:
    ax0, atop, ax1, abottom = a
    bx0, btop, bx1, bbottom = b
    return not (ax1 + pad < bx0 or bx1 + pad < ax0 or abottom + pad < btop or bbottom + pad < atop)


def _borderless_dividers_cut_chars(page: Page, tbl: object) -> bool:
    """Return True if any vertical boundary of a borderless table slices through a character."""
    cols = getattr(tbl, "columns", None)
    bbox = getattr(tbl, "bbox", None)
    if not cols or not bbox or len(cols) < 2:
        return False

    t_top, t_bottom = float(bbox[1]), float(bbox[3])
    # Check both internal column dividers and outer left/right table edges.
    dividers = [float(bbox[0])] + [float(col.bbox[2]) for col in cols[:-1]] + [float(bbox[2])]
    for ch in page.chars:
        if not ch.get("text", "").strip():
            continue
        cy = (float(ch["top"]) + float(ch["bottom"])) / 2.0
        if not (t_top <= cy <= t_bottom):
            continue
        cx0, cx1 = float(ch["x0"]), float(ch["x1"])
        for x_div in dividers:
            if cx0 + 0.5 < x_div < cx1 - 0.5:
                return True
    return False


def _trim_leading_title_row(
    tbl: object,
    bbox: tuple[float, ...],
    matrix: list[list[str | None]],
) -> tuple[tuple[float, ...], list[list[str | None]]]:
    """Strip leading single-cell title rows absorbed by borderless text table detection."""
    tbl_rows = getattr(tbl, "rows", None)
    if not tbl_rows or len(matrix) < 3 or len(tbl_rows) != len(matrix):
        return bbox, matrix

    idx = 0
    while idx < len(matrix) - 2:
        cleaned = [_clean_cell(c) for c in matrix[idx]]
        non_empty = sum(1 for c in cleaned if c)
        if non_empty <= 1:
            idx += 1
        else:
            break

    if idx > 0 and idx < len(matrix):
        new_top = float(tbl_rows[idx].bbox[1])
        new_bbox = (bbox[0], new_top, bbox[2], bbox[3])
        return new_bbox, matrix[idx:]

    return bbox, matrix


_WRAPPED_DIGIT_FRAGMENT_RE = re.compile(r"^\d{1,3}$")
_INCOMPLETE_ONE_DECIMAL_RE = re.compile(r"^-?[\d,]+\.\d$")


def _merge_pass2b_wrapped_numeric_rows(
    matrix: list[list[str | None]],
    row_bboxes: list[tuple[float, float, float, float]] | None = None,
    cell_bboxes: list[list[tuple[float, float, float, float] | None] | None] | None = None,
) -> tuple[list[list[str | None]], list[tuple[float, float, float, float]] | None]:
    """Merge orphan trailing-digit rows into incomplete 1-decimal cells above with geometry checks."""
    if len(matrix) < 2:
        return matrix, row_bboxes

    merged: list[list[str | None]] = []
    merged_bboxes: list[tuple[float, float, float, float]] | None = [] if row_bboxes is not None else None
    merged_cells: list[list[tuple[float, float, float, float] | None] | None] | None = (
        [] if cell_bboxes is not None else None
    )

    for idx, row in enumerate(matrix):
        cleaned = [_clean_cell(c) for c in row]
        non_empty_cols = [c for c, val in enumerate(cleaned) if val]
        pattern_ok = (
            bool(merged)
            and bool(non_empty_cols)
            and len(cleaned) == len(merged[-1])
            and all(_WRAPPED_DIGIT_FRAGMENT_RE.match(cleaned[c]) for c in non_empty_cols)
            and all(_INCOMPLETE_ONE_DECIMAL_RE.match(_clean_cell(merged[-1][c])) for c in non_empty_cols)
        )
        geom_ok = True
        if pattern_ok and merged_bboxes is not None and row_bboxes is not None and idx < len(row_bboxes):
            px0, ptop, px1, pbot = merged_bboxes[-1]
            cx0, ctop, cx1, cbot = row_bboxes[idx]
            prev_h = max(6.0, pbot - ptop)
            v_gap = ctop - pbot
            # Require plausible vertical adjacency and horizontal row overlap.
            geom_ok = (v_gap <= max(8.0, prev_h * 0.45)) and (min(px1, cx1) >= max(px0, cx0))
            if geom_ok and merged_cells is not None and cell_bboxes is not None and idx < len(cell_bboxes):
                p_cells = merged_cells[-1]
                c_cells = cell_bboxes[idx]
                if p_cells and c_cells and len(p_cells) == len(cleaned) and len(c_cells) == len(cleaned):
                    for c in non_empty_cols:
                        pc = p_cells[c]
                        cc = c_cells[c]
                        if pc is not None and cc is not None:
                            if min(pc[2], cc[2]) < max(pc[0], cc[0]) - 2.0:
                                geom_ok = False
                                break

        if pattern_ok and geom_ok:
            for c in non_empty_cols:
                merged[-1][c] = f"{_clean_cell(merged[-1][c])}{cleaned[c]}"
            if merged_bboxes is not None and row_bboxes is not None and idx < len(row_bboxes):
                px0, ptop, px1, pbot = merged_bboxes[-1]
                cx0, ctop, cx1, cbot = row_bboxes[idx]
                merged_bboxes[-1] = (min(px0, cx0), ptop, max(px1, cx1), max(pbot, cbot))
            continue

        merged.append(list(row))
        if merged_bboxes is not None and row_bboxes is not None and idx < len(row_bboxes):
            merged_bboxes.append(row_bboxes[idx])
        if merged_cells is not None and cell_bboxes is not None and idx < len(cell_bboxes):
            merged_cells.append(cell_bboxes[idx])

    return merged, merged_bboxes


def _pass2b_has_missing_left_column(
    page: Page,
    bbox: tuple[float, ...],
    matrix: list[list[str | None]],
    row_bboxes: list[tuple[float, float, float, float]] | None,
    accepted_bboxes: list[BBox],
) -> tuple[bool, list[tuple[float, float, float, float, str]]]:
    """Check if aligned non-prose label lines exist immediately left of a Pass 2b candidate."""
    if not row_bboxes or len(row_bboxes) != len(matrix) or len(matrix) < 3 or bbox[0] <= 40.0:
        return False, []
    if not hasattr(page, "extract_words"):
        return False, []

    words = page.extract_words(keep_blank_chars=False) or []
    left_words: list[dict] = []
    for w in words:
        wx0, wtop, wx1, wbot = float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])
        if wx1 > bbox[0] - 8.0:
            continue
        if wbot < bbox[1] - 4.0 or wtop > bbox[3] + 4.0:
            continue
        if any(_bboxes_overlap((wx0, wtop, wx1, wbot), ex) for ex in accepted_bboxes):
            continue
        left_words.append(w)

    if not left_words:
        return False, []

    left_words.sort(key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
    lines: list[tuple[float, float, float, float, str]] = []
    cur_line: list[dict] = []
    cur_top: float | None = None
    for w in left_words:
        wt = float(w["top"])
        wh = max(6.0, float(w["bottom"]) - wt)
        tol = max(3.0, wh * 0.35)
        if cur_top is None or abs(wt - cur_top) <= tol:
            cur_line.append(w)
            cur_top = wt if cur_top is None else (cur_top * (len(cur_line) - 1) + wt) / len(cur_line)
        else:
            cur_line.sort(key=lambda item: float(item["x0"]))
            lines.append((
                min(float(item["top"]) for item in cur_line),
                max(float(item["bottom"]) for item in cur_line),
                min(float(item["x0"]) for item in cur_line),
                max(float(item["x1"]) for item in cur_line),
                " ".join(item["text"] for item in cur_line),
            ))
            cur_line = [w]
            cur_top = wt
    if cur_line:
        cur_line.sort(key=lambda item: float(item["x0"]))
        lines.append((
            min(float(item["top"]) for item in cur_line),
            max(float(item["bottom"]) for item in cur_line),
            min(float(item["x0"]) for item in cur_line),
            max(float(item["x1"]) for item in cur_line),
            " ".join(item["text"] for item in cur_line),
        ))

    if len(lines) < 2:
        return False, []

    # Reject nearby prose paragraphs.
    prose_hits = sum(
        1
        for _, _, _, _, txt in lines
        if len(txt) >= 60 and (len(txt.split()) >= 8 or txt.rstrip().endswith("."))
    )
    if (prose_hits / len(lines)) >= 0.5:
        return False, []

    # Require alignment with >= 50% of the candidate's numeric data rows.
    data_row_indices = [
        r_idx
        for r_idx in range(1, len(matrix))
        if any(_NUMERIC_CELL_RE.match(_clean_cell(c).replace(" ", "")) for c in matrix[r_idx] if _clean_cell(c))
    ]
    if len(data_row_indices) < 2:
        return False, []

    aligned_count = 0
    for r_idx in data_row_indices:
        _, r_top, _, r_bot = row_bboxes[r_idx]
        if any(
            abs(l_top - r_top) <= 6.0 or (r_top - 4.0 <= (l_top + l_bot) / 2.0 <= r_bot + 4.0)
            for l_top, l_bot, _, _, _ in lines
        ):
            aligned_count += 1

    if aligned_count < max(2, (len(data_row_indices) + 1) // 2):
        return False, []

    return True, lines


def _recover_pass2b_left_column(
    bbox: tuple[float, ...],
    matrix: list[list[str | None]],
    row_bboxes: list[tuple[float, float, float, float]],
    left_lines: list[tuple[float, float, float, float, str]],
) -> tuple[tuple[float, ...], list[list[str | None]]]:
    """Prepend recovered left-column labels and merge 2-line blank-stub headers when present."""
    left_col = [""] * len(matrix)
    for l_top, _, _, _, l_txt in left_lines:
        target_idx = 0
        for idx, (_, r_top, _, _) in enumerate(row_bboxes):
            if r_top <= l_top + 6.0:
                target_idx = idx
            else:
                break
        left_col[target_idx] = f"{left_col[target_idx]} {l_txt}".strip() if left_col[target_idx] else l_txt

    new_matrix: list[list[str | None]] = [
        [left_col[idx], *row] for idx, row in enumerate(matrix)
    ]

    # Merge 2-line column headers (e.g. '2016-17' + 'Actuals') when stub is empty on both lines.
    if (
        len(new_matrix) >= 4
        and not _clean_cell(new_matrix[0][0])
        and not _clean_cell(new_matrix[1][0])
        and sum(1 for c in new_matrix[1][1:] if _clean_cell(c)) >= 2
        and not any(_NUMERIC_CELL_RE.match(_clean_cell(c).replace(" ", "")) for c in new_matrix[1][1:] if _clean_cell(c))
        and any(
            _NUMERIC_CELL_RE.match(_clean_cell(c).replace(" ", ""))
            for r in new_matrix[2:]
            for c in r[1:]
            if _clean_cell(c)
        )
    ):
        merged_hdr = [
            f"{_clean_cell(new_matrix[0][c])} {_clean_cell(new_matrix[1][c])}".strip()
            for c in range(len(new_matrix[0]))
        ]
        new_matrix = [merged_hdr, *new_matrix[2:]]

    min_left_x0 = min(l_x0 for _, _, l_x0, _, _ in left_lines)
    new_bbox = (min(bbox[0], min_left_x0), bbox[1], bbox[2], bbox[3])
    return new_bbox, new_matrix


def _normalize_headers(raw_header: list[str], allow_multi_blank: bool = False) -> list[str]:
    """Normalize header names while rejecting fabricated Col_N placeholders."""
    seen: dict[str, int] = {}
    normalized: list[str] = []
    blank_count = 0
    for col in raw_header:
        name = col.strip()
        if not name:
            if allow_multi_blank:
                blank_count += 1
                normalized.append("" if blank_count == 1 else f"_{blank_count}")
            else:
                normalized.append("")
            continue
        count = seen.get(name, 0) + 1
        seen[name] = count
        normalized.append(name if count == 1 else f"{name}_{count}")
    return normalized


def _is_valid_table_matrix(
    matrix: list[list[str | None]],
    is_bordered: bool,
) -> tuple[bool, list[str], list[list[str]]]:
    """Validate that a candidate matrix represents a genuine table, not prose or decoration."""
    non_empty_rows = [
        [_clean_cell(cell) for cell in row]
        for row in matrix
        if any(_clean_cell(cell) for cell in row)
    ]
    if len(non_empty_rows) < 2:
        return False, [], []

    num_cols = max(len(row) for row in non_empty_rows)
    if num_cols < 2:
        return False, [], []

    padded = [row + [""] * (num_cols - len(row)) for row in non_empty_rows]

    active_col_indices = [
        c for c in range(num_cols) if any(row[c] for row in padded)
    ]
    if len(active_col_indices) < 2:
        return False, [], []

    trimmed = [[row[c] for c in active_col_indices] for row in padded]

    # For bordered tables with a merged single-cell title banner in row 0,
    # promote row 1 as the header row ONLY if row 0 has no trailing numeric data
    # and row 1 is a text header (not a numeric data row).
    if is_bordered and len(trimmed) >= 3:
        row0_non_empty = [h for h in trimmed[0] if h]
        row1_non_empty = [h for h in trimmed[1] if h]
        row0_has_number = bool(row0_non_empty and re.search(r"\d+$", row0_non_empty[0]))
        row1_has_number = any(_NUMERIC_CELL_RE.match(c.replace(" ", "")) for c in trimmed[1][1:] if c)
        if len(row0_non_empty) == 1 and bool(trimmed[0][0]) and len(row1_non_empty) >= 2 and not row0_has_number and not row1_has_number:
            trimmed = trimmed[1:]

    header_raw = trimmed[0]
    data_rows = trimmed[1:]

    if not data_rows:
        return False, [], []

    if not is_bordered and len(trimmed) < 3:
        return False, [], []

    non_empty_headers = sum(1 for h in header_raw if h)
    # In sparse bordered grids where row 0 is itself a data row (e.g. only 1 populated cell
    # or numeric data in value columns), preserve all rows in data_rows and use deterministic
    # positional keys instead of promoting a data row to headers.
    def _seq_int(val: str) -> int | None:
        m = re.match(r"^(\d{1,3})\.?$", val.strip())
        return int(m.group(1)) if m else None

    r0_seq = _seq_int(header_raw[0])
    r1_seq = _seq_int(trimmed[1][0]) if len(trimmed) >= 2 else None
    r2_seq = _seq_int(trimmed[2][0]) if len(trimmed) >= 3 else None
    row0_has_seq_index = is_bordered and len(active_col_indices) >= 2 and (
        (r0_seq is not None and r1_seq is not None and r1_seq == r0_seq + 1)
        or (not header_raw[0].strip() and r1_seq is not None and r2_seq is not None and r2_seq == r1_seq + 1)
    )
    row0_is_data_in_sparse = row0_has_seq_index or (
        is_bordered
        and len(trimmed) >= 5
        and len(active_col_indices) >= 2
        and (
            non_empty_headers < 2
            or any(_NUMERIC_CELL_RE.match(c.replace(" ", "")) for c in header_raw[1:] if c)
        )
    )
    if row0_is_data_in_sparse:
        data_rows = trimmed
        header_raw = [f"_{i + 1}" for i in range(len(active_col_indices))]
        non_empty_headers = len(header_raw)

    if non_empty_headers < 2:
        return False, [], []

    # Allow a blank top-left corner header only in 3+ column tables where all value columns have headers.
    has_blank_corner_only = len(header_raw) >= 3 and not header_raw[0] and all(h for h in header_raw[1:])
    if not is_bordered and any(not h for h in header_raw) and not has_blank_corner_only:
        return False, [], []

    if any(len(h) > 80 or (h.endswith(".") and len(h.split()) > 8) for h in header_raw):
        return False, [], []

    # Reject numeric-only header rows (e.g. chart data labels) unless they are 4-digit years.
    non_empty_hdr_cells = [h for h in header_raw if h]
    if non_empty_hdr_cells and all(re.match(r"^\d+(?:\.\d+)?$", h) for h in non_empty_hdr_cells):
        all_four_digit_years = all(
            re.match(r"^(?:19|20)\d{2}$", h) for h in non_empty_hdr_cells
        )
        if not all_four_digit_years:
            return False, [], []

    if not is_bordered:
        non_empty_val_headers = [h for h in header_raw[1:] if h]
        if non_empty_val_headers and all(re.match(r"^\d+(?:\.\d+)?$", h) for h in non_empty_val_headers):
            all_four_digit_years = all(
                re.match(r"^(?:19|20)\d{2}$", h) for h in non_empty_val_headers
            )
            if not all_four_digit_years:
                return False, [], []

    total_data_cells = len(data_rows) * len(header_raw)
    non_empty_data_cells = sum(1 for row in data_rows for cell in row if cell)
    rows_with_two_plus = sum(1 for row in data_rows if sum(1 for c in row if c) >= 2)
    is_sparse_bordered_grid = (
        is_bordered
        and len(trimmed) >= 5
        and len(active_col_indices) >= 2
        and rows_with_two_plus >= max(3, int(len(data_rows) * 0.45))
        and total_data_cells > 0
        and (non_empty_data_cells / total_data_cells) >= 0.28
    )
    if total_data_cells == 0 or (
        (non_empty_data_cells / total_data_cells) < 0.45 and not is_sparse_bordered_grid
    ):
        return False, [], []

    if not is_bordered:
        first_col_non_empty = [v.strip() for v in ([header_raw[0]] + [row[0] for row in data_rows]) if v.strip()]
        bullet_only_re = re.compile(r"^(?:[•▪◦‣●○■□▸▹]|[\uE000-\uF8FF])$")
        list_marker_re = re.compile(r"^(?:[•▪◦‣●○■□▸▹\-\*]|[\uE000-\uF8FF]|\d{1,3}[.)]|[a-zA-Z][.)])$")
        if header_raw[0].strip() and bullet_only_re.match(header_raw[0].strip()):
            return False, [], []
        marker_hits = sum(1 for val in first_col_non_empty if list_marker_re.match(val))
        if first_col_non_empty and marker_hits >= 2 and (marker_hits / len(first_col_non_empty)) >= 0.5:
            return False, [], []

        non_empty_cells = [cell for row in data_rows for cell in row if cell]
        avg_words = sum(len(cell.split()) for cell in non_empty_cells) / max(len(non_empty_cells), 1)
        avg_chars = sum(len(cell) for cell in non_empty_cells) / max(len(non_empty_cells), 1)
        sentence_cells = sum(1 for cell in non_empty_cells if len(cell) > 90 and ". " in cell)
        hyphen_wraps = sum(
            1 for cell in non_empty_cells if len(cell) >= 4 and cell.endswith("-") and cell[-2].isalpha()
        )
        if avg_words > 10 or sentence_cells > len(data_rows) * 0.4 or hyphen_wraps >= 3:
            return False, [], []
        # Reject 2-column wrapped prose (including tight-kerned academic columns).
        if len(header_raw) == 2 and len(data_rows) >= 8 and avg_chars > 30.0:
            return False, [], []

    headers = _normalize_headers(header_raw, allow_multi_blank=is_sparse_bordered_grid)
    allow_single_blank = has_blank_corner_only or (
        is_bordered and non_empty_headers >= 2 and sum(1 for h in headers if not h) == 1
    )
    if any(not h for h in headers) and not allow_single_blank and not is_sparse_bordered_grid:
        return False, [], []

    return True, headers, data_rows


def _count_primitives_in_bbox(page: Page, bbox: BBox, pad: float = 2.0) -> tuple[int, int, int, int]:
    """Return (chars, curves, rects, lines) whose centers fall inside bbox."""
    x0, top, x1, bottom = bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad

    def _in(item: dict) -> bool:
        cx = (float(item.get("x0", 0.0)) + float(item.get("x1", 0.0))) / 2.0
        cy = (float(item.get("top", 0.0)) + float(item.get("bottom", 0.0))) / 2.0
        return x0 <= cx <= x1 and top <= cy <= bottom

    chars = sum(1 for c in (page.chars or []) if c.get("text", "").strip() and _in(c))
    curves = sum(1 for c in (page.curves or []) if _in(c))
    rects = sum(1 for r in (page.rects or []) if _in(r))
    lines = sum(1 for ln in (page.lines or []) if _in(ln))
    return chars, curves, rects, lines


def extract_page_tables(
    page: Page,
    page_number: int,
) -> tuple[list[ExtractedTableCandidate], list[ExtractionWarning]]:
    """Extract validated genuine tables from a single PDF page."""
    candidates, _, warnings = extract_page_tables_with_diagnostics(page, page_number)
    return candidates, warnings


def _bbox_contains(outer: BBox, inner: BBox, tol: float = 2.0) -> bool:
    return (
        outer[0] - tol <= inner[0]
        and inner[2] <= outer[2] + tol
        and outer[1] - tol <= inner[1]
        and inner[3] <= outer[3] + tol
    )


def _extract_bordered_table_with_nested(
    page: Page,
    tbl: Any,
    inner_bboxes: list[BBox],
) -> tuple[list[list[str]], list[tuple[BBox, list[list[str]]]]]:
    """Extract a bordered table matrix, excluding inner-table text and splitting absorbed sub-table rows."""
    raw_matrix = tbl.extract() or []
    tbl_rows = getattr(tbl, "rows", None) or []
    if not raw_matrix or len(tbl_rows) != len(raw_matrix):
        return raw_matrix, []

    # Step 1: Remove duplicated text from parent cells that strictly contain another detected inner table.
    cleaned_matrix: list[list[str]] = []
    for r_idx, row_vals in enumerate(raw_matrix):
        row_cells = tbl_rows[r_idx].cells
        new_row = [str(v or "") for v in row_vals]
        if inner_bboxes and len(row_cells) == len(new_row):
            for c_idx, c_box in enumerate(row_cells):
                if c_box is None:
                    continue
                cb = tuple(float(v) for v in c_box)
                contained = [ib for ib in inner_bboxes if _bbox_contains(cb, ib)]  # type: ignore[arg-type]
                if contained:
                    try:
                        cropped = page.crop(cb)
                        filtered = cropped.filter(
                            lambda obj: not any(
                                ib[0] - 1.0 <= (float(obj.get("x0", 0.0)) + float(obj.get("x1", 0.0))) / 2.0 <= ib[2] + 1.0
                                and ib[1] - 1.0 <= (float(obj.get("top", 0.0)) + float(obj.get("bottom", 0.0))) / 2.0 <= ib[3] + 1.0
                                for ib in contained
                            )
                        )
                        new_row[c_idx] = (filtered.extract_text() or "").strip()
                    except Exception:
                        pass
        cleaned_matrix.append(new_row)

    # Step 2: Detect absorbed sub-tables inside a wide parent column (e.g., max_cols >= 5 where most rows
    # have 3 active parent columns [c0, c1, c2_wide] and some rows have sub-cells strictly inside c2_wide).
    max_cols = max((len(r) for r in cleaned_matrix), default=0)
    if max_cols < 5 or len(tbl_rows) < 3:
        return cleaned_matrix, []

    parent_rows_idx: list[int] = []
    parent_x2_starts: list[float] = []
    tbl_x1 = float(tbl.bbox[2])
    for r_idx, r_obj in enumerate(tbl_rows):
        cells = r_obj.cells
        if (
            len(cells) >= 3
            and cells[0] is not None
            and cells[1] is not None
            and cells[2] is not None
            and all(c is None for c in cells[3:])
            and float(cells[2][2]) >= tbl_x1 - 2.5
            and (float(cells[2][2]) - float(cells[2][0])) >= 80.0
        ):
            parent_rows_idx.append(r_idx)
            parent_x2_starts.append(float(cells[2][0]))

    if len(parent_rows_idx) < 2:
        return cleaned_matrix, []

    parent_col2_x0 = min(parent_x2_starts)
    # Identify rows containing absorbed sub-table cells inside [parent_col2_x0, tbl_x1]
    sub_row_flags: list[bool] = []
    for r_idx, r_obj in enumerate(tbl_rows):
        cells = r_obj.cells
        has_sub_cells = sum(
            1 for c in cells[2:]
            if c is not None
            and float(c[0]) >= parent_col2_x0 - 1.0
            and (float(c[2]) - float(c[0])) > 10.0
            and cleaned_matrix[r_idx][cells.index(c)].strip() != ""
        ) >= 2
        c0_empty = (not cleaned_matrix[r_idx][0].strip()) and (not cleaned_matrix[r_idx][1].strip())
        sub_row_flags.append(has_sub_cells and (c0_empty or cells[0] is None))

    if not any(sub_row_flags):
        return cleaned_matrix, []

    # Group contiguous sub-table rows into separate sub-tables and rebuild clean 3-col parent matrix.
    sub_tables: list[tuple[BBox, list[list[str]]]] = []
    parent_matrix: list[list[str]] = []
    r_idx = 0
    while r_idx < len(tbl_rows):
        if not sub_row_flags[r_idx]:
            row_vals = cleaned_matrix[r_idx]
            parent_matrix.append([row_vals[0], row_vals[1], row_vals[2] if len(row_vals) > 2 else ""])
            r_idx += 1
            continue

        run_indices: list[int] = []
        while r_idx < len(tbl_rows) and sub_row_flags[r_idx]:
            run_indices.append(r_idx)
            r_idx += 1

        # Determine active sub-column indices inside [parent_col2_x0, tbl_x1]
        active_sub_cols = [
            ci for ci in range(2, max_cols)
            if any(
                tbl_rows[ri].cells[ci] is not None
                and (float(tbl_rows[ri].cells[ci][2]) - float(tbl_rows[ri].cells[ci][0])) > 10.0
                and cleaned_matrix[ri][ci].strip() != ""
                for ri in run_indices
                if ci < len(tbl_rows[ri].cells)
            )
        ]
        if len(active_sub_cols) >= 2:
            sub_boxes = [
                tuple(float(v) for v in tbl_rows[ri].cells[ci])
                for ri in run_indices
                for ci in active_sub_cols
                if ci < len(tbl_rows[ri].cells) and tbl_rows[ri].cells[ci] is not None
            ]
            if sub_boxes:
                sub_bbox: BBox = (
                    min(b[0] for b in sub_boxes),
                    min(b[1] for b in sub_boxes),
                    max(b[2] for b in sub_boxes),
                    max(b[3] for b in sub_boxes),
                )
                sub_mat = [
                    [cleaned_matrix[ri][ci] if ci < len(cleaned_matrix[ri]) else "" for ci in active_sub_cols]
                    for ri in run_indices
                ]
                sub_tables.append((sub_bbox, sub_mat))

    return parent_matrix, sub_tables


def extract_page_tables_with_diagnostics(
    page: Page,
    page_number: int,
) -> tuple[list[ExtractedTableCandidate], list[UnreadableTableDiagnostic], list[ExtractionWarning]]:
    """Extract validated genuine tables plus diagnostics for unreadable vector-outlined tables."""
    candidates: list[ExtractedTableCandidate] = []
    unreadable: list[UnreadableTableDiagnostic] = []
    warnings: list[ExtractionWarning] = []
    accepted_bboxes: list[BBox] = []
    page_height = float(page.height)

    bordered_settings = {
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "snap_tolerance": 4,
        "join_tolerance": 4,
        "edge_min_length": 12,
    }
    try:
        bordered_found = page.find_tables(table_settings=bordered_settings)
    except Exception as exc:
        warnings.append(
            ExtractionWarning(
                code="table_detection_error",
                message=f"Bordered table detection failed on page {page_number}: {exc}",
                page_number=page_number,
            )
        )
        bordered_found = []

    # Precompute inner bordered tables strictly contained within an outer table
    all_bordered_bboxes = [tuple(float(v) for v in ft.bbox) for ft in bordered_found]
    for tbl_idx, tbl in enumerate(bordered_found):
        bbox = all_bordered_bboxes[tbl_idx]
        outer_area = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
        inner_bboxes: list[BBox] = [
            ib  # type: ignore[misc]
            for j, ib in enumerate(all_bordered_bboxes)
            if j != tbl_idx
            and _bbox_contains(bbox, ib)  # type: ignore[arg-type]
            and ((ib[2] - ib[0]) * (ib[3] - ib[1])) < 0.75 * outer_area
        ]
        matrix, absorbed_subs = _extract_bordered_table_with_nested(page, tbl, inner_bboxes)
        valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=True)
        if valid:
            # For sparse multi-section bordered grids where partial vertical lines
            # caused misaligned columns or merged label/value cells, reconstruct
            # per-row cell phrases directly from word geometry inside each row band.
            # Only reconstruct sparse bordered rows when pdfplumber merged multiple columns
            # into a single cell (e.g. col 0 populated while remaining columns are empty).
            if (
                not absorbed_subs
                and headers == [f"_{i + 1}" for i in range(len(headers))]
                and data_rows
                and sum(1 for c in data_rows[0] if c) == 1
                and bool(data_rows[0][0])
            ):
                reconstructed = _reconstruct_sparse_bordered_rows(page, tbl)
                if reconstructed is not None:
                    headers, data_rows = reconstructed
            accepted_bboxes.append(bbox)  # type: ignore[arg-type]
            candidates.append(
                ExtractedTableCandidate(
                    page_number=page_number,
                    page_height=page_height,
                    bbox=bbox,  # type: ignore[arg-type]
                    columns=headers,
                    rows=data_rows,
                    is_bordered=True,
                )
            )
            for sub_bbox, sub_mat in absorbed_subs:
                sub_valid, sub_hdrs, sub_rows = _is_valid_table_matrix(sub_mat, is_bordered=True)
                if sub_valid:
                    candidates.append(
                        ExtractedTableCandidate(
                            page_number=page_number,
                            page_height=page_height,
                            bbox=sub_bbox,
                            columns=sub_hdrs,
                            rows=sub_rows,
                            is_bordered=True,
                        )
                    )
        else:
            row_est = len(matrix)
            col_est = max((len(r) for r in matrix), default=0)
            ch_cnt, cv_cnt, rc_cnt, ln_cnt = _count_primitives_in_bbox(page, bbox)  # type: ignore[arg-type]
            if (col_est >= 2 or rc_cnt >= 10) and row_est >= 1:
                if ch_cnt <= 10 and cv_cnt >= 50 and cv_cnt >= ch_cnt * 10 and (rc_cnt >= 4 or ln_cnt >= 4):
                    unreadable.append(
                        UnreadableTableDiagnostic(
                            page_number=page_number,
                            bbox=bbox,  # type: ignore[arg-type]
                            row_estimate=row_est,
                            col_estimate=col_est,
                            curve_count=cv_cnt,
                            rect_count=rc_cnt,
                            line_count=ln_cnt,
                            char_count=ch_cnt,
                        )
                    )

    # Pass 2: Horizontal-rule-only (booktabs) tables.
    hrule_candidates = _extract_horizontal_rule_tables(
        page=page,
        page_number=page_number,
        page_height=page_height,
        accepted_bboxes=accepted_bboxes,
    )
    for cand in hrule_candidates:
        accepted_bboxes.append(cand.bbox)
        candidates.append(cand)

    borderless_settings = {
        "vertical_strategy": "text",
        "horizontal_strategy": "text",
        "min_words_vertical": 3,
        "min_words_horizontal": 1,
        "text_x_tolerance": 5,
        "text_y_tolerance": 3,
    }
    try:
        borderless_found = page.find_tables(table_settings=borderless_settings)
    except Exception:
        borderless_found = []

    for tbl in borderless_found:
        bbox = tuple(float(v) for v in tbl.bbox)
        if any(_bboxes_overlap(bbox, existing) for existing in accepted_bboxes):  # type: ignore[arg-type]
            continue
        if _borderless_dividers_cut_chars(page, tbl):
            continue
        matrix = tbl.extract() or []
        bbox, matrix = _trim_leading_title_row(tbl, bbox, matrix)
        tbl_rows = getattr(tbl, "rows", None)
        raw_row_bboxes: list[tuple[float, float, float, float]] | None = (
            [tuple(float(v) for v in r.bbox) for r in tbl_rows[-len(matrix):]]  # type: ignore[misc]
            if tbl_rows and matrix and len(tbl_rows) >= len(matrix)
            else None
        )
        raw_cell_bboxes: list[list[tuple[float, float, float, float] | None] | None] | None = (
            [
                [tuple(float(v) for v in c) if c is not None else None for c in getattr(r, "cells", [])]
                if getattr(r, "cells", None) is not None
                else None
                for r in tbl_rows[-len(matrix):]
            ]
            if tbl_rows and matrix and len(tbl_rows) >= len(matrix)
            else None
        )
        # Drop all-empty spacer rows produced by pdfplumber's text strategy before
        # wrapped numeric merging and left-column row alignment.
        filtered_matrix: list[list[str | None]] = []
        row_bboxes: list[tuple[float, float, float, float]] | None = [] if raw_row_bboxes is not None else None
        cell_bboxes: list[list[tuple[float, float, float, float] | None] | None] | None = (
            [] if raw_cell_bboxes is not None else None
        )
        for r_idx, row in enumerate(matrix):
            if any(_clean_cell(c) for c in row):
                filtered_matrix.append(row)
                if row_bboxes is not None and raw_row_bboxes is not None:
                    row_bboxes.append(raw_row_bboxes[r_idx])
                if cell_bboxes is not None and raw_cell_bboxes is not None:
                    cell_bboxes.append(raw_cell_bboxes[r_idx])
        matrix = filtered_matrix

        matrix, row_bboxes = _merge_pass2b_wrapped_numeric_rows(
            matrix,
            row_bboxes=row_bboxes,
            cell_bboxes=cell_bboxes,
        )
        has_left, left_lines = _pass2b_has_missing_left_column(
            page=page,
            bbox=bbox,
            matrix=matrix,
            row_bboxes=row_bboxes,
            accepted_bboxes=accepted_bboxes,
        )
        if has_left and row_bboxes is not None:
            bbox, matrix = _recover_pass2b_left_column(bbox, matrix, row_bboxes, left_lines)
        valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=False)
        if valid:
            accepted_bboxes.append(bbox)  # type: ignore[arg-type]
            candidates.append(
                ExtractedTableCandidate(
                    page_number=page_number,
                    page_height=page_height,
                    bbox=bbox,  # type: ignore[arg-type]
                    columns=headers,
                    rows=data_rows,
                    is_bordered=False,
                    page_width=float(getattr(page, "width", 612.0) or 612.0),
                )
            )

    # Pass 3: Column-aligned borderless tables (e.g. financial grids with shaded/unstroked rows).
    aligned_candidates = _extract_aligned_borderless_tables(
        page=page,
        page_number=page_number,
        page_height=page_height,
        accepted_bboxes=accepted_bboxes,
        warnings=warnings,
    )
    for cand in aligned_candidates:
        accepted_bboxes.append(cand.bbox)
        candidates.append(cand)

    # Pass 4: 90-degree rotated text-layer tables (e.g. landscape academic tables on portrait pages).
    if not candidates and not unreadable:
        rot_candidates = _extract_rotated_text_tables(
            page=page,
            page_number=page_number,
            accepted_bboxes=accepted_bboxes,
            warnings=warnings,
        )
        for cand in rot_candidates:
            accepted_bboxes.append(cand.bbox)
            candidates.append(cand)

    # Fallback for rotated/vector-outlined grids missed by find_tables(lines) (e.g., 90-deg landscape schedules).
    if not candidates and not unreadable:
        body_rects = [
            r for r in (page.rects or [])
            if float(r.get("bottom", 0.0)) < page_height * 0.90
            and float(r.get("top", 0.0)) > page_height * 0.08
        ]
        if len(body_rects) >= 20:
            rbbox: BBox = (
                min(float(r["x0"]) for r in body_rects),
                min(float(r["top"]) for r in body_rects),
                max(float(r["x1"]) for r in body_rects),
                max(float(r["bottom"]) for r in body_rects),
            )
            ch_cnt, cv_cnt, rc_cnt, ln_cnt = _count_primitives_in_bbox(page, rbbox)
            if ch_cnt <= 10 and cv_cnt >= 200 and rc_cnt >= 20:
                unreadable.append(
                    UnreadableTableDiagnostic(
                        page_number=page_number,
                        bbox=rbbox,
                        row_estimate=0,
                        col_estimate=0,
                        curve_count=cv_cnt,
                        rect_count=rc_cnt,
                        line_count=ln_cnt,
                        char_count=ch_cnt,
                    )
                )

    if unreadable:
        pdf_stream = getattr(getattr(page, "pdf", None), "stream", None)
        pdf_path = getattr(pdf_stream, "name", None)
        if isinstance(pdf_path, str) and pdf_path:
            try:
                import pymupdf
                from t1pdf_extractor.vector_table_reconstructor import get_cached_font_templates

                with pymupdf.open(pdf_path) as fdoc:
                    if 1 <= page_number <= len(fdoc):
                        templates = get_cached_font_templates(pdf_path, fdoc)
                        candidates, unreadable, warnings = _apply_vector_reconstruction(
                            page=page,
                            page_number=page_number,
                            candidates=candidates,
                            unreadable=unreadable,
                            warnings=warnings,
                            accepted_bboxes=accepted_bboxes,
                            fpg=fdoc[page_number - 1],
                            templates=templates,
                        )
            except Exception:
                pass

    candidates.sort(key=lambda t: (t.bbox[1], t.bbox[0]))
    return candidates, unreadable, warnings


def _apply_vector_reconstruction(
    *,
    page: Page,
    page_number: int,
    candidates: list[ExtractedTableCandidate],
    unreadable: list[UnreadableTableDiagnostic],
    warnings: list[ExtractionWarning],
    accepted_bboxes: list[BBox],
    fpg: object,
    templates: list[object],
) -> tuple[list[ExtractedTableCandidate], list[UnreadableTableDiagnostic], list[ExtractionWarning]]:
    """Reconstruct eligible UnreadableTableDiagnostic regions and replace successfully validated ones."""
    from t1pdf_extractor.vector_table_reconstructor import reconstruct_vector_table_region

    found_bordered = page.find_tables(
        table_settings={
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "snap_tolerance": 4,
            "join_tolerance": 4,
            "edge_min_length": 12,
        }
    )
    remaining_unreadable: list[UnreadableTableDiagnostic] = []
    page_height = float(page.height)
    page_width = float(getattr(page, "width", 612.0) or 612.0)

    for u in unreadable:
        if any(_bboxes_overlap(u.bbox, ex) for ex in accepted_bboxes):
            continue
        grid_rows = None
        for ft in found_bordered:
            if _bboxes_overlap(u.bbox, tuple(float(v) for v in ft.bbox)):
                grid_rows = [
                    [tuple(float(v) for v in c) if c is not None else None for c in r.cells]
                    for r in ft.rows
                ]
                break

        matrix, diag, _ = reconstruct_vector_table_region(
            fpg,  # type: ignore[arg-type]
            page_number,
            u.bbox,
            templates,  # type: ignore[arg-type]
            grid_rows=grid_rows,
        )
        valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=True) if matrix else (False, [], [])
        if not valid and matrix:
            valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=False)

        if valid and diag.status == "reconstructed":
            accepted_bboxes.append(diag.bbox)
            candidates.append(
                ExtractedTableCandidate(
                    page_number=page_number,
                    page_height=page_height,
                    bbox=diag.bbox,
                    columns=headers,
                    rows=data_rows,
                    is_bordered=bool(grid_rows),
                    page_width=page_width,
                )
            )
            if diag.ambiguous_count > 0 or diag.unknown_count > 0:
                warnings.append(
                    ExtractionWarning(
                        code="vector_table_partial_recognition_uncertainty",
                        message=(
                            f"Reconstructed vector table on page {page_number} with "
                            f"{diag.ambiguous_count} ambiguous and {diag.unknown_count} unknown glyphs."
                        ),
                        page_number=page_number,
                        details={
                            "bbox": [round(v, 1) for v in diag.bbox],
                            "total_glyphs": diag.total_glyphs,
                            "high_confidence_count": diag.high_confidence_count,
                            "ambiguous_count": diag.ambiguous_count,
                            "unknown_count": diag.unknown_count,
                            "rotated_degrees": diag.rotated_degrees,
                        },
                    )
                )
        else:
            remaining_unreadable.append(u)

    return candidates, remaining_unreadable, warnings


def extract_page_tables_with_vector_reconstruction(
    page: Page,
    page_number: int,
    *,
    fpg: object | None = None,
    templates: list[object] | None = None,
) -> tuple[list[ExtractedTableCandidate], list[UnreadableTableDiagnostic], list[ExtractionWarning]]:
    """Explicit wrapper for callers providing an open PyMuPDF page and prebuilt templates."""
    candidates, unreadable, warnings = extract_page_tables_with_diagnostics(page, page_number)
    if not unreadable or fpg is None or templates is None:
        return candidates, unreadable, warnings
    accepted_bboxes = [c.bbox for c in candidates]
    candidates, unreadable, warnings = _apply_vector_reconstruction(
        page=page,
        page_number=page_number,
        candidates=candidates,
        unreadable=unreadable,
        warnings=warnings,
        accepted_bboxes=accepted_bboxes,
        fpg=fpg,
        templates=templates,
    )
    candidates.sort(key=lambda t: (t.bbox[1], t.bbox[0]))
    return candidates, unreadable, warnings


def _extract_horizontal_rule_tables(
    page: Page,
    page_number: int,
    page_height: float,
    accepted_bboxes: list[BBox],
) -> list[ExtractedTableCandidate]:
    """Detect horizontal-rule-only (booktabs-style) tables bounded by top, header, and bottom rules."""
    raw_lines = [
        (float(ln["x0"]), float(ln["top"]), float(ln["x1"]))
        for ln in (page.lines or [])
        if abs(float(ln["bottom"]) - float(ln["top"])) <= 3.0
        and (float(ln["x1"]) - float(ln["x0"])) >= 80.0
    ]
    if len(raw_lines) < 3:
        return []

    raw_lines.sort(key=lambda r: (r[1], r[0]))
    words = page.extract_words(keep_blank_chars=False) or []
    if not words:
        return []

    results: list[ExtractedTableCandidate] = []
    used_indices: set[int] = set()

    for i in range(len(raw_lines)):
        if i in used_indices:
            continue
        x0_a, y_top, x1_a = raw_lines[i]

        # Find matching header-separator rule and bottom rule with aligned [x0, x1].
        matching = [
            (j, raw_lines[j][1])
            for j in range(i + 1, len(raw_lines))
            if j not in used_indices
            and abs(raw_lines[j][0] - x0_a) <= 8.0
            and abs(raw_lines[j][2] - x1_a) <= 8.0
        ]
        if len(matching) < 2:
            continue

        j_hdr, y_hdr = matching[0]
        if not (8.0 <= (y_hdr - y_top) <= 45.0):
            continue

        j_bot, y_bot = matching[1]
        if (y_bot - y_hdr) < 18.0:
            continue

        cand_bbox: BBox = (x0_a, y_top, x1_a, y_bot)
        if any(_bboxes_overlap(cand_bbox, ex) for ex in accepted_bboxes):
            continue

        region_words = [
            w
            for w in words
            if float(w["x0"]) >= x0_a - 3.0
            and float(w["x1"]) <= x1_a + 3.0
            and float(w["top"]) >= y_top - 2.0
            and float(w["bottom"]) <= y_bot + 2.0
        ]
        if len(region_words) < 6:
            continue

        # Group words inside the rule box into visual rows.
        region_words.sort(key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
        rows_words: list[list[dict]] = []
        cur_row: list[dict] = []
        cur_top: float | None = None
        for w in region_words:
            wt = float(w["top"])
            wh = max(6.0, float(w["bottom"]) - wt)
            if cur_top is None or abs(wt - cur_top) <= max(2.5, wh * 0.35):
                cur_row.append(w)
                cur_top = wt if cur_top is None else (cur_top * (len(cur_row) - 1) + wt) / len(cur_row)
            else:
                rows_words.append(cur_row)
                cur_row = [w]
                cur_top = wt
        if cur_row:
            rows_words.append(cur_row)

        if len(rows_words) < 3:
            continue

        # Merge closely spaced words within each row into cell phrases.
        row_phrases: list[list[tuple[float, float, str]]] = []
        for rw in rows_words:
            rw.sort(key=lambda w: float(w["x0"]))
            avg_h = sum(max(6.0, float(w["bottom"]) - float(w["top"])) for w in rw) / len(rw)
            phrase_gap = max(8.0, avg_h * 0.55)
            phrases: list[tuple[float, float, str]] = []
            px0, px1, ptxt = float(rw[0]["x0"]), float(rw[0]["x1"]), [rw[0]["text"]]
            for w in rw[1:]:
                if float(w["x0"]) - px1 <= phrase_gap:
                    px1 = max(px1, float(w["x1"]))
                    ptxt.append(w["text"])
                else:
                    phrases.append((px0, px1, " ".join(ptxt)))
                    px0, px1, ptxt = float(w["x0"]), float(w["x1"]), [w["text"]]
            phrases.append((px0, px1, " ".join(ptxt)))
            row_phrases.append(phrases)

        # Cluster x-intervals into disjoint column bands.
        all_intervals = sorted(
            [(px0, px1) for phrases in row_phrases for px0, px1, _ in phrases],
            key=lambda iv: (iv[0], iv[1]),
        )
        col_bands: list[tuple[float, float]] = []
        for ix0, ix1 in all_intervals:
            if not col_bands or ix0 > col_bands[-1][1] + 3.0:
                col_bands.append((ix0, ix1))
            else:
                col_bands[-1] = (min(col_bands[-1][0], ix0), max(col_bands[-1][1], ix1))

        if len(col_bands) < 2 or len(col_bands) > 15:
            continue

        matrix: list[list[str]] = []
        for phrases in row_phrases:
            row_cells = [""] * len(col_bands)
            for px0, px1, ptext in phrases:
                pc = (px0 + px1) / 2.0
                best_col = min(
                    range(len(col_bands)),
                    key=lambda ci: 0.0 if col_bands[ci][0] <= pc <= col_bands[ci][1] else min(
                        abs(pc - col_bands[ci][0]), abs(pc - col_bands[ci][1])
                    ),
                )
                row_cells[best_col] = f"{row_cells[best_col]} {ptext}".strip() if row_cells[best_col] else ptext
            matrix.append(row_cells)

        valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=True)
        if not valid:
            continue

        used_indices.update({i, j_hdr, j_bot})
        accepted_bboxes.append(cand_bbox)
        results.append(
            ExtractedTableCandidate(
                page_number=page_number,
                page_height=page_height,
                bbox=cand_bbox,
                columns=headers,
                rows=data_rows,
                is_bordered=True,
            )
        )

    return results


def _reconstruct_sparse_bordered_rows(
    page: Page,
    tbl: object,
) -> tuple[list[str], list[list[str]]] | None:
    """Reconstruct cell boundaries per row using horizontal word gaps inside a sparse bordered grid."""
    tbl_rows = getattr(tbl, "rows", None)
    tbl_bbox = getattr(tbl, "bbox", None)
    if not tbl_rows or not tbl_bbox:
        return None

    words = page.extract_words(keep_blank_chars=False) or []
    if not words:
        return None

    tx0, ttop, tx1, tbot = (float(v) for v in tbl_bbox)
    region_words = [
        w
        for w in words
        if float(w["x0"]) >= tx0 - 3.0
        and float(w["x1"]) <= tx1 + 3.0
        and float(w["top"]) >= ttop - 2.0
        and float(w["bottom"]) <= tbot + 2.0
    ]
    if not region_words:
        return None

    reconstructed_rows: list[list[str]] = []
    for row_obj in tbl_rows:
        rx0, rtop, rx1, rbot = (float(v) for v in row_obj.bbox)
        row_words = [
            w
            for w in region_words
            if ((float(w["top"]) + float(w["bottom"])) / 2.0) >= rtop - 1.0
            and ((float(w["top"]) + float(w["bottom"])) / 2.0) <= rbot + 1.0
        ]
        if not row_words:
            continue

        # Group words into visual lines (by top) first so multi-line cells preserve reading order.
        row_words.sort(key=lambda w: (float(w["top"]), float(w["x0"])))
        avg_h = sum(max(6.0, float(w["bottom"]) - float(w["top"])) for w in row_words) / len(row_words)
        line_tol = max(3.0, avg_h * 0.45)
        word_lines: list[list[dict]] = []
        for w in row_words:
            if not word_lines or abs(float(w["top"]) - float(word_lines[-1][0]["top"])) > line_tol:
                word_lines.append([w])
            else:
                word_lines[-1].append(w)

        cell_gap = max(14.0, avg_h * 1.5)
        row_cell_lines: list[list[str]] = []
        for wl in word_lines:
            wl.sort(key=lambda w: float(w["x0"]))
            line_cells: list[str] = []
            cur_x1 = float(wl[0]["x1"])
            cur_tokens = [wl[0]["text"]]
            for w in wl[1:]:
                if float(w["x0"]) - cur_x1 <= cell_gap:
                    cur_x1 = max(cur_x1, float(w["x1"]))
                    cur_tokens.append(w["text"])
                else:
                    line_cells.append(" ".join(cur_tokens))
                    cur_x1 = float(w["x1"])
                    cur_tokens = [w["text"]]
            line_cells.append(" ".join(cur_tokens))
            for ci, txt in enumerate(line_cells):
                while len(row_cell_lines) <= ci:
                    row_cell_lines.append([])
                row_cell_lines[ci].append(txt)
        cells = [" ".join(parts) for parts in row_cell_lines]
        reconstructed_rows.append(cells)

    if len(reconstructed_rows) < 2:
        return None

    max_cols = max(len(r) for r in reconstructed_rows)
    if max_cols < 2:
        return None

    headers = [f"_{i + 1}" for i in range(max_cols)]
    padded_rows = [r + [""] * (max_cols - len(r)) for r in reconstructed_rows]
    return headers, padded_rows


_NUMERIC_CELL_RE = re.compile(r"^[\(\-\+]?[\$€£¥₹]?\d[\d,\.]*%?[\)]?$")


def _phrase_anchor(x0: float, x1: float, txt: str) -> float:
    return (x0 + x1) / 2.0 if _NUMERIC_CELL_RE.match(txt.replace(" ", "")) else x0


def _split_page_into_columns_robust(
    words: list[dict],
    page_width: float,
    page_height: float,
) -> list[list[dict]]:
    """Split words into left/right page columns only when a genuine 2-column prose gutter exists."""
    if not words or page_width <= 0.0 or len(words) < 20:
        return [words] if words else []
    body = [
        w for w in words
        if page_height <= 0.0 or (page_height * 0.08 <= float(w["top"]) <= page_height * 0.92)
    ]
    if len(body) < 20:
        return [words]

    best_x: float | None = None
    min_cross = len(body)
    lo, hi = int(page_width * 0.40), int(page_width * 0.60)
    for x in range(lo, hi + 1, 2):
        cross = sum(1 for w in body if float(w["x0"]) < x < float(w["x1"]))
        if cross < min_cross:
            min_cross = cross
            best_x = float(x)

    if best_x is None or (min_cross / len(body)) > 0.03:
        return [words]

    left = [w for w in words if (float(w["x0"]) + float(w["x1"])) / 2.0 < best_x]
    right = [w for w in words if (float(w["x0"]) + float(w["x1"])) / 2.0 >= best_x]
    if len(left) < 8 or len(right) < 8:
        return [words]

    def _prose_line_count(col_words: list[dict]) -> int:
        ordered = sorted(col_words, key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
        rows_cnt = 0
        cur_len = 0
        cur_top: float | None = None
        for w in ordered:
            wt = float(w["top"])
            if cur_top is None or abs(wt - cur_top) <= 4.0:
                cur_len += 1
                cur_top = wt if cur_top is None else cur_top
            else:
                if cur_len >= 5:
                    rows_cnt += 1
                cur_len = 1
                cur_top = wt
        if cur_len >= 5:
            rows_cnt += 1
        return rows_cnt

    left_body = [w for w in body if (float(w["x0"]) + float(w["x1"])) / 2.0 < best_x]
    right_body = [w for w in body if (float(w["x0"]) + float(w["x1"])) / 2.0 >= best_x]
    if left_body and right_body:
        gutter_gap = min(float(w["x0"]) for w in right_body) - max(float(w["x1"]) for w in left_body)
        if gutter_gap < max(28.0, page_width * 0.04):
            return [words]

    if _prose_line_count(left) < 2 and _prose_line_count(right) < 2:
        return [words]
    return [left, right]


def _infer_column_anchors(
    run: list[tuple[float, float, list[tuple[float, float, str]]]],
    tol: float = 28.0,
) -> list[float]:
    """Infer logical column center anchors from non-outlier phrase spans."""
    spans = _infer_column_spans(run, tol=tol)
    return [round((cx0 + cx1) / 2.0, 1) for cx0, cx1 in spans]


def _infer_column_spans(
    run: list[tuple[float, float, list[tuple[float, float, str]]]],
    tol: float = 28.0,
) -> list[tuple[float, float]]:
    """Infer logical column [x0, x1] spans from non-outlier phrase spans."""
    normal_ivs = sorted(
        [
            (px0, px1)
            for _, _, phrases in run
            if len(phrases) >= 2
            for px0, px1, ptxt in phrases
            if len(ptxt) < 30
        ],
        key=lambda iv: (iv[0], iv[1]),
    )
    if normal_ivs:
        cols: list[tuple[float, float]] = []
        for x0, x1 in normal_ivs:
            merged = False
            for idx, (cx0, cx1) in enumerate(cols):
                if not (x1 < cx0 - 4.0 or cx1 < x0 - 4.0):
                    cols[idx] = (min(cx0, x0), max(cx1, x1))
                    merged = True
                    break
            if not merged:
                cols.append((x0, x1))
        cols.sort(key=lambda c: c[0])
        return cols

    pts = [
        _phrase_anchor(px0, px1, ptxt)
        for _, _, phrases in run
        if len(phrases) >= 2
        for px0, px1, ptxt in phrases
    ]
    if not pts:
        return []
    pts.sort()
    clusters: list[list[float]] = [[pts[0]]]
    for p in pts[1:]:
        if p - (sum(clusters[-1]) / len(clusters[-1])) <= tol:
            clusters[-1].append(p)
        else:
            clusters.append([p])
    return [(round(min(c), 1), round(max(c), 1)) for c in clusters]


def _span_distance(px0: float, px1: float, txt: str, span: tuple[float, float]) -> float:
    cx0, cx1 = span
    pt = _phrase_anchor(px0, px1, txt)
    if cx0 <= pt <= cx1 or not (px1 < cx0 or cx1 < px0):
        return 0.0
    return min(abs(pt - cx0), abs(pt - cx1))


def _assign_phrases_confident(
    phrases: list[tuple[float, float, str]],
    anchors: list[float] | list[tuple[float, float]],
) -> tuple[list[str], list[dict[str, object]]]:
    """Ordered DP assignment validating every phrase by its own index i (never by text)."""
    cells = [""] * len(anchors)
    unresolved: list[dict[str, object]] = []
    if not phrases or not anchors:
        return cells, unresolved

    spans: list[tuple[float, float]] = [
        a if isinstance(a, tuple) else (a, a) for a in anchors
    ]
    centers = [(s[0] + s[1]) / 2.0 for s in spans]
    max_dist = (
        max(25.0, min(75.0, min(centers[k + 1] - centers[k] for k in range(len(centers) - 1)) * 0.65))
        if len(centers) >= 2
        else 45.0
    )

    if len(phrases) <= len(spans):
        n, m = len(phrases), len(spans)
        inf = 1e12
        dp = [[inf] * m for _ in range(n)]
        parent = [[-1] * m for _ in range(n)]
        for j in range(m):
            dp[0][j] = _span_distance(phrases[0][0], phrases[0][1], phrases[0][2], spans[j])
        for i in range(1, n):
            for j in range(i, m):
                cost = _span_distance(phrases[i][0], phrases[i][1], phrases[i][2], spans[j])
                for prev_j in range(i - 1, j):
                    if dp[i - 1][prev_j] + cost < dp[i][j]:
                        dp[i][j] = dp[i - 1][prev_j] + cost
                        parent[i][j] = prev_j
        best_j = min(range(n - 1, m), key=lambda j: dp[n - 1][j])
        chosen = [0] * n
        cur_j = best_j
        for i in range(n - 1, -1, -1):
            chosen[i] = cur_j
            cur_j = parent[i][cur_j]

        for i, ci in enumerate(chosen):
            x0, x1, txt = phrases[i]
            dist = _span_distance(x0, x1, txt, spans[ci])
            if dist > max_dist:
                unresolved.append({
                    "phrase_index": i,
                    "text": txt,
                    "x0": round(x0, 1),
                    "x1": round(x1, 1),
                    "nearest_col": ci,
                    "distance": round(dist, 1),
                    "reason": "distant_from_all_anchors",
                })
            else:
                cells[ci] = txt
        return cells, unresolved

    for i, (x0, x1, txt) in enumerate(phrases):
        ci = min(range(len(spans)), key=lambda k: _span_distance(x0, x1, txt, spans[k]))
        dist = _span_distance(x0, x1, txt, spans[ci])
        if dist > max_dist:
            unresolved.append({
                "phrase_index": i,
                "text": txt,
                "x0": round(x0, 1),
                "x1": round(x1, 1),
                "nearest_col": ci,
                "distance": round(dist, 1),
                "reason": "distant_from_all_anchors",
            })
        elif cells[ci]:
            unresolved.append({
                "phrase_index": i,
                "text": txt,
                "x0": round(x0, 1),
                "x1": round(x1, 1),
                "target_col": ci,
                "reason": "phrase_count_exceeds_anchors_collision",
            })
        else:
            cells[ci] = txt
    return cells, unresolved


class _RotatedTextPageProxy:
    """Lightweight coordinate-rotated page adapter for 90-degree rotated text-layer pages."""

    def __init__(self, page: Page, clockwise_90: bool) -> None:
        pw = float(getattr(page, "width", 612.0) or 612.0)
        ph = float(getattr(page, "height", 792.0) or 792.0)
        self._orig_w = pw
        self._orig_h = ph
        self._cw90 = clockwise_90
        self.width = ph
        self.height = pw
        self.lines = [self._rot_obj(ln) for ln in (getattr(page, "lines", None) or [])]
        self.rects = [self._rot_obj(r) for r in (getattr(page, "rects", None) or [])]
        self._rot_chars = [
            self._rot_obj(c)
            for c in (getattr(page, "chars", None) or [])
            if not c.get("upright", True)
        ]

    def _rot_bbox(self, x0: float, top: float, x1: float, bottom: float) -> BBox:
        if self._cw90:
            return (self._orig_h - bottom, x0, self._orig_h - top, x1)
        return (top, self._orig_w - x1, bottom, self._orig_w - x0)

    def unrotate_bbox(self, bbox: BBox) -> BBox:
        nx0, ntop, nx1, nbot = bbox
        if self._cw90:
            return (ntop, self._orig_h - nx1, nbot, self._orig_h - nx0)
        return (self._orig_w - nbot, nx0, self._orig_w - ntop, nx1)

    def _rot_obj(self, obj: dict) -> dict:
        nx0, ntop, nx1, nbot = self._rot_bbox(
            float(obj["x0"]), float(obj["top"]), float(obj["x1"]), float(obj["bottom"])
        )
        out = dict(obj)
        out["x0"], out["top"], out["x1"], out["bottom"] = nx0, ntop, nx1, nbot
        return out

    def extract_words(self, keep_blank_chars: bool = False) -> list[dict]:
        del keep_blank_chars
        chars = [c for c in self._rot_chars if str(c.get("text", "")).strip()]
        if not chars:
            return []
        chars.sort(key=lambda c: ((float(c["top"]) + float(c["bottom"])) / 2.0, float(c["x0"])))
        lines_chars: list[list[dict]] = []
        cur: list[dict] = []
        mean_mid = 0.0
        mean_h = 8.0
        for c in chars:
            ct, cb = float(c["top"]), float(c["bottom"])
            ch = max(3.0, cb - ct)
            mid = (ct + cb) / 2.0
            if not cur:
                cur = [c]
                mean_mid = mid
                mean_h = ch
            elif abs(mid - mean_mid) <= max(2.5, mean_h * 0.45):
                cur.append(c)
                n = len(cur)
                mean_mid = (mean_mid * (n - 1) + mid) / n
                mean_h = (mean_h * (n - 1) + ch) / n
            else:
                lines_chars.append(cur)
                cur = [c]
                mean_mid = mid
                mean_h = ch
        if cur:
            lines_chars.append(cur)

        words: list[dict] = []
        for lc in lines_chars:
            lc.sort(key=lambda c: float(c["x0"]))
            med_h = sorted(max(3.0, float(c["bottom"]) - float(c["top"])) for c in lc)[len(lc) // 2]
            word_gap = max(1.0, med_h * 0.16)
            wx0, wtop, wx1, wbot = float(lc[0]["x0"]), float(lc[0]["top"]), float(lc[0]["x1"]), float(lc[0]["bottom"])
            buf = [str(lc[0]["text"])]
            for c in lc[1:]:
                cx0, ctop, cx1, cbot = float(c["x0"]), float(c["top"]), float(c["x1"]), float(c["bottom"])
                if cx0 - wx1 <= word_gap:
                    buf.append(str(c["text"]))
                    wx1 = max(wx1, cx1)
                    wtop = min(wtop, ctop)
                    wbot = max(wbot, cbot)
                else:
                    words.append({"text": "".join(buf), "x0": wx0, "top": wtop, "x1": wx1, "bottom": wbot})
                    wx0, wtop, wx1, wbot = cx0, ctop, cx1, cbot
                    buf = [str(c["text"])]
            words.append({"text": "".join(buf), "x0": wx0, "top": wtop, "x1": wx1, "bottom": wbot})
        return words


def _extract_rotated_text_tables(
    page: Page,
    page_number: int,
    accepted_bboxes: list[BBox],
    warnings: list[ExtractionWarning] | None = None,
) -> list[ExtractedTableCandidate]:
    """Detect tables on predominantly 90-degree rotated text-layer pages."""
    chars = getattr(page, "chars", None) or []
    if len(chars) < 40:
        return []
    rot_chars = [c for c in chars if not c.get("upright", True)]
    if (len(rot_chars) / len(chars)) < 0.70:
        return []

    b_vals = [float(c["matrix"][1]) for c in rot_chars if isinstance(c.get("matrix"), (list, tuple)) and len(c["matrix"]) >= 2]
    cw90 = (sum(1 for b in b_vals if b > 0) >= sum(1 for b in b_vals if b < 0)) if b_vals else True
    proxy = _RotatedTextPageProxy(page, clockwise_90=cw90)
    orig_h = float(page.height)
    orig_w = float(getattr(page, "width", 612.0) or 612.0)

    rot_accepted: list[BBox] = []
    cands = _extract_horizontal_rule_tables(
        page=proxy,  # type: ignore[arg-type]
        page_number=page_number,
        page_height=proxy.height,
        accepted_bboxes=rot_accepted,
    )
    if not cands:
        cands = _extract_aligned_borderless_tables(
            page=proxy,  # type: ignore[arg-type]
            page_number=page_number,
            page_height=proxy.height,
            accepted_bboxes=rot_accepted,
            warnings=warnings,
        )

    out: list[ExtractedTableCandidate] = []
    for c in cands:
        unrot_box = proxy.unrotate_bbox(c.bbox)
        if any(_bboxes_overlap(unrot_box, ex) for ex in accepted_bboxes):
            continue
        out.append(
            ExtractedTableCandidate(
                page_number=page_number,
                page_height=orig_h,
                bbox=unrot_box,
                columns=c.columns,
                rows=c.rows,
                is_bordered=c.is_bordered,
                page_width=orig_w,
            )
        )
    return out


def _extract_aligned_borderless_tables(
    page: Page,
    page_number: int,
    page_height: float,
    accepted_bboxes: list[BBox],
    warnings: list[ExtractionWarning] | None = None,
) -> list[ExtractedTableCandidate]:
    """Detect borderless tables from horizontally separated, column-aligned word groups."""
    words = page.extract_words(keep_blank_chars=False) or []
    if len(words) < 8:
        return []

    filtered = []
    for w in words:
        wx0, wtop, wx1, wbottom = float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])
        wbbox: BBox = (wx0, wtop, wx1, wbottom)
        if any(_bboxes_overlap(wbbox, ex) for ex in accepted_bboxes):
            continue
        filtered.append(w)

    if len(filtered) < 8:
        return []

    page_width = float(getattr(page, "width", 612.0) or 612.0)
    page_cols = _split_page_into_columns_robust(filtered, page_width, page_height)
    results: list[ExtractedTableCandidate] = []

    for col_words in page_cols:
        col_words_sorted = sorted(col_words, key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))

        # Group words into visual rows.
        rows_words: list[list[dict]] = []
        cur_row: list[dict] = []
        cur_top: float | None = None
        for w in col_words_sorted:
            wtop = float(w["top"])
            wh = max(6.0, float(w["bottom"]) - wtop)
            tol = max(3.0, wh * 0.35)
            if cur_top is None or abs(wtop - cur_top) <= tol:
                cur_row.append(w)
                cur_top = wtop if cur_top is None else (cur_top * (len(cur_row) - 1) + wtop) / len(cur_row)
            else:
                rows_words.append(cur_row)
                cur_row = [w]
                cur_top = wtop
        if cur_row:
            rows_words.append(cur_row)

        # Merge closely spaced words within each row into cell phrases.
        row_phrases: list[tuple[float, float, list[tuple[float, float, str]]]] = []
        for rw in rows_words:
            rw.sort(key=lambda w: float(w["x0"]))
            avg_h = sum(max(6.0, float(w["bottom"]) - float(w["top"])) for w in rw) / len(rw)
            phrase_gap = max(10.0, avg_h * 0.55)
            phrases: list[tuple[float, float, str]] = []
            p_x0 = float(rw[0]["x0"])
            p_x1 = float(rw[0]["x1"])
            p_txt = [rw[0]["text"]]
            for w in rw[1:]:
                gap = float(w["x0"]) - p_x1
                if gap <= phrase_gap:
                    p_x1 = max(p_x1, float(w["x1"]))
                    p_txt.append(w["text"])
                else:
                    phrases.append((p_x0, p_x1, " ".join(p_txt)))
                    p_x0 = float(w["x0"])
                    p_x1 = float(w["x1"])
                    p_txt = [w["text"]]
            phrases.append((p_x0, p_x1, " ".join(p_txt)))
            r_top = min(float(w["top"]) for w in rw)
            r_bottom = max(float(w["bottom"]) for w in rw)
            row_phrases.append((r_top, r_bottom, phrases))

        # Find contiguous runs of rows with >= 2 phrases (plus trailing wrapped continuation rows).
        idx = 0
        while idx < len(row_phrases):
            if len(row_phrases[idx][2]) < 2:
                idx += 1
                continue

            run_start = idx
            run_end = idx + 1
            while run_end < len(row_phrases):
                prev_bot = row_phrases[run_end - 1][1]
                curr_top = row_phrases[run_end][0]
                curr_phrases = row_phrases[run_end][2]
                dy = curr_top - prev_bot
                if len(curr_phrases) >= 2 and dy <= 40.0:
                    run_end += 1
                elif len(curr_phrases) == 1 and (
                    dy <= 14.0
                    or (
                        dy <= 40.0
                        and run_end + 1 < len(row_phrases)
                        and len(row_phrases[run_end + 1][2]) >= 2
                        and (row_phrases[run_row_next_top := run_end + 1][0] - row_phrases[run_end][1]) <= 14.0
                    )
                ):
                    run_end += 1
                else:
                    break

            run = row_phrases[run_start:run_end]
            idx = run_end

            if sum(1 for _, _, phs in run if len(phs) >= 2) < 4:
                continue

            col_spans = _infer_column_spans(run)
            # Require >= 3 disjoint columns (prevents matching 2-column prose or bullet lists).
            if len(col_spans) < 3 or len(col_spans) > 15:
                continue

            # Map each row's phrases into column slots via ordered confidence-based DP,
            # merging valid single-phrase wrapped continuation/prefix rows vertically.
            matrix: list[list[str]] = []
            run_unresolved: list[tuple[int, float, float, dict[str, object]]] = []
            pending_prefix: tuple[float, float, str] | None = None
            for run_row_idx, (r_top, r_bot, phrases) in enumerate(run):
                if len(phrases) == 1:
                    px0, px1, ptext = phrases[0]
                    ci = min(range(len(col_spans)), key=lambda k: _span_distance(px0, px1, ptext, col_spans[k]))
                    if _span_distance(px0, px1, ptext, col_spans[ci]) <= 24.0:
                        is_prefix = (
                            run_row_idx + 1 < len(run)
                            and len(run[run_row_idx + 1][2]) >= 2
                            and (run[run_row_idx + 1][0] - r_bot) <= 14.0
                            and (not matrix or (r_top - run[run_row_idx - 1][1]) > 14.0)
                        )
                        if is_prefix:
                            pending_prefix = (px0, px1, ptext)
                            continue
                        if matrix:
                            matrix[-1][ci] = f"{matrix[-1][ci]} {ptext}".strip() if matrix[-1][ci] else ptext
                            continue
                row_cells, unresolved = _assign_phrases_confident(phrases, col_spans)
                if pending_prefix is not None:
                    px0, px1, ptext = pending_prefix
                    ci = min(range(len(col_spans)), key=lambda k: _span_distance(px0, px1, ptext, col_spans[k]))
                    row_cells[ci] = f"{ptext} {row_cells[ci]}".strip() if row_cells[ci] else ptext
                    pending_prefix = None
                if unresolved:
                    for item in unresolved:
                        run_unresolved.append((run_row_idx, r_top, r_bot, item))
                if any(row_cells):
                    matrix.append(row_cells)

            if len(matrix) < 4:
                continue

            # Require numeric data density in value columns (at least 35% of non-empty data cells).
            data_cells = [c for row in matrix[1:] for c in row[1:] if c]
            if not data_cells:
                continue
            numeric_hits = sum(1 for c in data_cells if _NUMERIC_CELL_RE.match(c.replace(" ", "")))
            if (numeric_hits / len(data_cells)) < 0.35:
                continue

            # Reject if any column is predominantly long prose (e.g. adjacent 2-col body text).
            prose_col_detected = False
            for col_idx in range(len(col_spans)):
                col_vals = [row[col_idx] for row in matrix if row[col_idx]]
                if not col_vals:
                    continue
                long_prose = sum(
                    1
                    for v in col_vals
                    if len(v) >= 40 and ("," in v or "(" in v or v.endswith("-") or v.endswith("."))
                )
                if (long_prose / len(col_vals)) >= 0.5:
                    prose_col_detected = True
                    break
            if prose_col_detected:
                continue

            # Reject aligned prize/ordinal lists (e.g. "1st Prize | Rs 5000/- | 1. Name").
            prize_col0 = sum(
                1 for row in matrix if row[0] and re.match(r"^(?:\d+\s*(?:st|nd|rd|th)\s+prize|prize\s*\d+)$", row[0].strip(), re.I)
            )
            if prize_col0 >= 2:
                continue
            numbered_list_col = False
            for col_idx in range(1, len(col_spans)):
                col_vals = [row[col_idx].strip() for row in matrix if row[col_idx].strip()]
                if len(col_vals) >= 3:
                    list_hits = sum(1 for v in col_vals if re.match(r"^\d{1,3}[.)]\s+\D", v))
                    if (list_hits / len(col_vals)) >= 0.5:
                        numbered_list_col = True
                        break
            if numbered_list_col:
                continue

            valid, headers, data_rows = _is_valid_table_matrix(matrix, is_bordered=False)
            if not valid:
                continue

            bbox: BBox = (
                min(px0 for _, _, phrases in run for px0, _, _ in phrases),
                run[0][0],
                max(px1 for _, _, phrases in run for _, px1, _ in phrases),
                run[-1][1],
            )
            results.append(
                ExtractedTableCandidate(
                    page_number=page_number,
                    page_height=page_height,
                    bbox=bbox,
                    columns=headers,
                    rows=data_rows,
                    is_bordered=False,
                    page_width=page_width,
                )
            )
            if warnings is not None and run_unresolved:
                table_bbox = [round(v, 1) for v in bbox]
                for row_idx, r_top, r_bot, item in run_unresolved:
                    phrase_bbox = [
                        float(item["x0"]),
                        round(r_top, 1),
                        float(item["x1"]),
                        round(r_bot, 1),
                    ]
                    details: dict[str, object] = {
                        "phrase_text": item["text"],
                        "phrase_index": item["phrase_index"],
                        "bbox": phrase_bbox,
                        "row_index": row_idx,
                        "row_top": round(r_top, 1),
                        "row_bottom": round(r_bot, 1),
                        "reason": item["reason"],
                        "table_bbox": table_bbox,
                    }
                    if "nearest_col" in item:
                        details["nearest_col"] = item["nearest_col"]
                    if "distance" in item:
                        details["distance"] = item["distance"]
                    if "target_col" in item:
                        details["target_col"] = item["target_col"]
                    warnings.append(
                        ExtractionWarning(
                            code="borderless_unresolved_phrase_assignment",
                            message=(
                                f"Unresolved borderless table phrase '{item['text']}' on page {page_number} "
                                f"(row {row_idx}, reason={item['reason']}, bbox={phrase_bbox})."
                            ),
                            page_number=page_number,
                            details=details,
                        )
                    )

    return results


def _classify_borderless_continuation(
    prev: ExtractedTableCandidate,
    curr: ExtractedTableCandidate,
    page_line_ranges: dict[int, list[tuple[float, float]]] | None = None,
) -> tuple[str, str, dict[str, object]]:
    """Classify cross-page relationship between two borderless ExtractedTableCandidates."""
    last_prev_page = prev.source_pages[-1]
    if curr.page_number != last_prev_page + 1:
        return "independent_table", "non_consecutive_pages", {"prev_page": last_prev_page, "curr_page": curr.page_number}
    if len(prev.columns) != len(curr.columns):
        return "independent_table", "column_count_mismatch", {"prev_cols": len(prev.columns), "curr_cols": len(curr.columns)}

    prev_w = prev.last_page_width if prev.last_page_width > 0 else 612.0
    curr_w = curr.page_width if curr.page_width > 0 else 612.0
    norm_left_diff = abs((prev.bbox[0] / prev_w) - (curr.bbox[0] / curr_w))
    norm_right_diff = abs((prev.bbox[2] / prev_w) - (curr.bbox[2] / curr_w))
    raw_left_diff = abs(prev.bbox[0] - curr.bbox[0])
    raw_right_diff = abs(prev.bbox[2] - curr.bbox[2])
    geom_ok = (norm_left_diff <= 0.12 and norm_right_diff <= 0.12) or (raw_left_diff <= 35.0 and raw_right_diff <= 35.0)
    if not geom_ok:
        return "independent_table", "column_geometry_mismatch", {
            "norm_left_diff": round(norm_left_diff, 3), "norm_right_diff": round(norm_right_diff, 3),
        }

    if page_line_ranges:
        for line_top, _ in page_line_ranges.get(last_prev_page, ()):
            if line_top > prev.last_page_bottom + 2.0:
                return "independent_table", "intervening_text_below_prev", {"line_top": line_top}
        for _, line_bottom in page_line_ranges.get(curr.page_number, ()):
            if line_bottom < curr.bbox[1] - 2.0:
                return "independent_table", "intervening_text_or_heading_above_curr", {"line_bottom": line_bottom}

    prev_h = prev.last_page_height if prev.last_page_height > 0 else 792.0
    curr_h = curr.page_height if curr.page_height > 0 else 792.0
    prev_near_bottom = prev.last_page_bottom >= prev_h * 0.45
    curr_near_top = curr.bbox[1] <= curr_h * 0.35

    prev_cols_norm = [_norm_col(c) for c in prev.columns]
    curr_cols_norm = [_norm_col(c) for c in curr.columns]
    repeated_header = prev_cols_norm == curr_cols_norm
    curr_looks_like_data = any(
        _NUMERIC_CELL_RE.match(c.replace(" ", "")) for c in curr.columns[1:] if c
    )

    evidence: dict[str, object] = {
        "prev_page": last_prev_page,
        "curr_page": curr.page_number,
        "repeated_header": repeated_header,
        "prev_near_bottom": prev_near_bottom,
        "curr_near_top": curr_near_top,
        "curr_looks_like_data": curr_looks_like_data,
    }

    if repeated_header and prev_near_bottom and curr_near_top:
        return "confirmed_continuation", "repeated_header_and_page_boundary", evidence
    if not repeated_header and prev_near_bottom and curr_near_top and curr_looks_like_data:
        return "probable_continuation", "data_continuation_without_repeated_header", evidence
    return "uncertain_continuation", "ambiguous_boundary_or_header_signal", evidence


def merge_cross_page_tables(
    tables: list[ExtractedTableCandidate],
    page_line_ranges: dict[int, list[tuple[float, float]]] | None = None,
) -> list[ExtractedTableCandidate]:
    """Merge tables that continue across consecutive pages into single logical tables."""
    if len(tables) < 2:
        return tables

    ordered = sorted(tables, key=lambda t: (t.page_number, t.bbox[1], t.bbox[0]))
    merged: list[ExtractedTableCandidate] = [ordered[0]]

    for curr in ordered[1:]:
        target_prev: ExtractedTableCandidate | None = None
        decision_record: dict[str, object] | None = None
        for cand_prev in reversed(merged):
            if cand_prev.source_pages[-1] < curr.page_number - 1:
                break
            if cand_prev.source_pages[-1] != curr.page_number - 1:
                continue
            if cand_prev.is_bordered != curr.is_bordered:
                if decision_record is None:
                    decision_record = {
                        "decision": "independent_table",
                        "reason": "mixed_bordered_and_borderless",
                    }
                continue
            if cand_prev.is_bordered and curr.is_bordered:
                if _should_merge_cross_page(cand_prev, curr, page_line_ranges=page_line_ranges):
                    target_prev = cand_prev
                    decision_record = None
                    break
            else:
                decision, reason, evidence = _classify_borderless_continuation(
                    cand_prev, curr, page_line_ranges=page_line_ranges
                )
                if decision in {"confirmed_continuation", "probable_continuation"}:
                    target_prev = cand_prev
                    decision_record = {"decision": decision, "reason": reason, **evidence}
                    break
                if decision_record is None:
                    decision_record = {"decision": decision, "reason": reason, **evidence}

        if target_prev is not None:
            prev = target_prev
            prev_cols_norm = [_norm_col(c) for c in prev.columns]
            curr_cols_norm = [_norm_col(c) for c in curr.columns]
            curr_is_synthetic_pos = curr.columns == [f"_{i + 1}" for i in range(len(curr.columns))]
            curr_row_pages = curr.row_source_pages if len(curr.row_source_pages) == len(curr.rows) else [curr.page_number] * len(curr.rows)
            if not prev.row_source_pages and prev.rows:
                prev.row_source_pages = [prev.page_number] * len(prev.rows)
            if prev_cols_norm == curr_cols_norm or curr_is_synthetic_pos:
                prev.rows.extend(curr.rows)
                prev.row_source_pages.extend(curr_row_pages)
            else:
                prev.rows.append(curr.columns)
                prev.row_source_pages.append(curr.page_number)
                prev.rows.extend(curr.rows)
                prev.row_source_pages.extend(curr_row_pages)
            for p in curr.source_pages:
                if p not in prev.source_pages:
                    prev.source_pages.append(p)
            prev.source_pages.sort()
            prev.last_page_bottom = curr.last_page_bottom
            prev.last_page_height = curr.last_page_height
            prev.last_page_width = curr.last_page_width
            if decision_record is not None:
                prev.continuation_decisions.append(decision_record)
        else:
            if decision_record is not None:
                curr.continuation_decisions.append(decision_record)
            merged.append(curr)

    return merged


def _norm_col(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())


def _should_merge_cross_page(
    prev: ExtractedTableCandidate,
    curr: ExtractedTableCandidate,
    page_line_ranges: dict[int, list[tuple[float, float]]] | None = None,
) -> bool:
    """Determine if curr on page p+1 is a continuation of prev on page p."""
    last_prev_page = prev.source_pages[-1]
    if curr.page_number != last_prev_page + 1:
        return False
    if len(prev.columns) != len(curr.columns):
        return False

    if abs(prev.bbox[0] - curr.bbox[0]) > 35.0 or abs(prev.bbox[2] - curr.bbox[2]) > 35.0:
        return False

    # Require prev to end in the lower portion of its page and curr to start near the top.
    prev_near_bottom = prev.last_page_bottom >= prev.last_page_height * 0.55
    curr_near_top = curr.bbox[1] <= curr.page_height * 0.30
    if not (prev_near_bottom and curr_near_top):
        return False

    # Reject merge if intervening non-table text exists below prev (excluding bottom-margin page footers) or above curr.
    if page_line_ranges:
        footer_threshold = prev.last_page_height * 0.94 if prev.last_page_height > 0 else float("inf")
        for line_top, _ in page_line_ranges.get(last_prev_page, ()):
            if prev.last_page_bottom + 2.0 < line_top < footer_threshold:
                return False
        for _, line_bottom in page_line_ranges.get(curr.page_number, ()):
            if line_bottom < curr.bbox[1] - 2.0:
                return False

    return True


def table_candidate_to_element(
    candidate: ExtractedTableCandidate,
    table_index: int,
) -> TableElement:
    """Convert an internal ExtractedTableCandidate into a validated TableElement."""
    records: list[dict[str, str]] = []
    for row in candidate.rows:
        record = {
            col: (row[idx] if idx < len(row) else "")
            for idx, col in enumerate(candidate.columns)
        }
        if any(val for val in record.values()):
            records.append(record)

    return TableElement(
        type="table",
        table_id=f"table_{table_index:03d}",
        source_pages=sorted(set(candidate.source_pages)),
        columns=candidate.columns,
        records=records,
    )
