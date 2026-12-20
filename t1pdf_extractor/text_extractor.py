"""Layout-aware text line and text block extraction from PDF pages."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Sequence

from pdfplumber.page import Page

BBox = tuple[float, float, float, float]

_BOLD_FONT_TOKENS = ("bold", "black", "heavy", "demi", "semibold", "extrabold", "-b", ",bold")
_ITALIC_FONT_TOKENS = ("italic", "oblique", "slant")

_LIST_START_RE = re.compile(
    r"^(?:[•▪◦‣●○■□▸▹\-\*]|[\uE000-\uF8FF]|\d+[.)]|[a-zA-Z][.)])\s+"
)
_CAPTION_START_RE = re.compile(
    r"^(?:Figure|Fig\.?|Table|Chart|Diagram|Plate)\s+\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)
_NUMBERED_HEADING_START_RE = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S+")


@dataclass
class TextLine:
    """A single horizontal line of text on a PDF page."""

    page_number: int
    text: str
    x0: float
    top: float
    x1: float
    bottom: float
    font_size: float
    is_bold: bool
    is_italic: bool
    font_name: str
    column_index: int = 0
    zone_index: int = 0
    is_rotated: bool = False


@dataclass
class TextBlock:
    """A logical block of one or more merged TextLine objects."""

    page_number: int
    lines: list[TextLine] = field(default_factory=list)
    column_index: int = 0
    zone_index: int = 0

    @property
    def text(self) -> str:
        """Return joined text of all lines in the block."""
        return _join_lines_text([line.text for line in self.lines])

    @property
    def x0(self) -> float:
        return min(line.x0 for line in self.lines)

    @property
    def top(self) -> float:
        return min(line.top for line in self.lines)

    @property
    def x1(self) -> float:
        return max(line.x1 for line in self.lines)

    @property
    def bottom(self) -> float:
        return max(line.bottom for line in self.lines)

    @property
    def avg_font_size(self) -> float:
        if not self.lines:
            return 0.0
        return sum(line.font_size for line in self.lines) / len(self.lines)

    @property
    def is_bold(self) -> bool:
        if not self.lines:
            return False
        bold_chars = sum(len(line.text) for line in self.lines if line.is_bold)
        total_chars = sum(len(line.text) for line in self.lines)
        return total_chars > 0 and (bold_chars / total_chars) >= 0.7

    @property
    def is_rotated(self) -> bool:
        if not self.lines:
            return False
        rotated_chars = sum(len(line.text) for line in self.lines if line.is_rotated)
        total_chars = sum(len(line.text) for line in self.lines)
        return total_chars > 0 and (rotated_chars / total_chars) >= 0.5


def _join_lines_text(lines: Sequence[str]) -> str:
    """Join wrapped lines into a clean string, handling trailing hyphenation."""
    if not lines:
        return ""
    parts: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if parts and parts[-1].endswith("-") and len(parts[-1]) > 1 and parts[-1][-2].isalpha():
            parts[-1] = parts[-1][:-1] + stripped
        else:
            parts.append(stripped)
    return " ".join(parts)


def _is_bold_font(font_name: str) -> bool:
    lower = font_name.lower()
    return any(token in lower for token in _BOLD_FONT_TOKENS)


def _is_italic_font(font_name: str) -> bool:
    lower = font_name.lower()
    return any(token in lower for token in _ITALIC_FONT_TOKENS)


def _point_in_bboxes(cx: float, cy: float, bboxes: Sequence[BBox], pad: float = 1.5) -> bool:
    for x0, top, x1, bottom in bboxes:
        if (x0 - pad) <= cx <= (x1 + pad) and (top - pad) <= cy <= (bottom + pad):
            return True
    return False


def extract_page_lines(
    page: Page,
    page_number: int,
    excluded_bboxes: Sequence[BBox] = (),
) -> list[TextLine]:
    """Extract horizontal TextLine objects from a page, excluding table regions."""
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

    # Group characters into visual lines by vertical top coordinate.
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

    lines: list[TextLine] = []
    for group in raw_lines:
        # Sort left-to-right; split if there is a wide column gutter gap.
        group.sort(key=lambda c: float(c["x0"]))
        sub_groups = _split_wide_horizontal_gaps(group, page_width=page_width)
        for sub in sub_groups:
            line = _build_text_line(sub, page_number=page_number)
            if line is not None:
                lines.append(line)

    _assign_column_indices(lines, page_width=page_width)
    return lines


def _split_wide_horizontal_gaps(chars: list[dict], page_width: float) -> list[list[dict]]:
    """Split a single y-band into separate segments when a column gutter gap is present."""
    if len(chars) < 2:
        return [chars]
    wide_threshold = max(28.0, page_width * 0.05)
    segments: list[list[dict]] = [[chars[0]]]
    for ch in chars[1:]:
        prev = segments[-1][-1]
        gap = float(ch["x0"]) - float(prev["x1"])
        if gap >= wide_threshold:
            segments.append([ch])
        else:
            segments[-1].append(ch)
    return segments


def _is_overprint_duplicate(cand: dict, ref: dict) -> bool:
    """Return True if *cand* is a micro-offset overprint duplicate of *ref*."""
    cand_text = cand.get("text", "")
    if not cand_text or cand_text != ref.get("text", ""):
        return False

    cand_font = str(cand.get("fontname") or "")
    ref_font = str(ref.get("fontname") or "")
    if cand_font and ref_font and cand_font != ref_font:
        return False

    cand_size = float(cand.get("size") or 10.0)
    ref_size = float(ref.get("size") or 10.0)
    min_size = min(cand_size, ref_size)
    if abs(cand_size - ref_size) > max(0.5, min_size * 0.1):
        return False

    pos_tol = min(1.5, max(0.6, min_size * 0.12))

    cand_x0 = float(cand["x0"])
    cand_x1 = float(cand["x1"])
    cand_top = float(cand["top"])
    cand_bottom = float(cand["bottom"])

    ref_x0 = float(ref["x0"])
    ref_x1 = float(ref["x1"])
    ref_top = float(ref["top"])
    ref_bottom = float(ref["bottom"])

    dx0 = abs(cand_x0 - ref_x0)
    dx1 = abs(cand_x1 - ref_x1)
    dtop = abs(cand_top - ref_top)
    dbottom = abs(cand_bottom - ref_bottom)

    if dx0 > pos_tol or dx1 > pos_tol or dtop > pos_tol or dbottom > pos_tol:
        return False

    ref_width = max(0.0, ref_x1 - ref_x0)
    if ref_width > 0.0 and dx0 > max(0.5, ref_width * 0.45):
        return False

    return True


def _suppress_duplicate_overprint_glyphs(chars: list[dict]) -> list[dict]:
    """Suppress repeated glyphs drawn at nearly identical positions (synthetic bold/shadow)."""
    if len(chars) < 2:
        return chars

    kept: list[dict] = []
    for ch in chars:
        ch_x0 = float(ch["x0"])
        ch_size = float(ch.get("size") or 10.0)
        lookback_tol = min(1.5, max(0.6, ch_size * 0.12))

        is_dup = False
        for prev in reversed(kept):
            if ch_x0 - float(prev["x0"]) > lookback_tol:
                break
            if _is_overprint_duplicate(ch, prev):
                is_dup = True
                break

        if not is_dup:
            kept.append(ch)

    return kept


def _build_text_line(chars: list[dict], page_number: int) -> TextLine | None:
    """Assemble characters into a TextLine with aggregated font metadata."""
    if not chars:
        return None

    chars = _suppress_duplicate_overprint_glyphs(chars)

    parts: list[str] = []
    prev_x1: float | None = None
    sizes: list[float] = []
    font_counts: Counter[str] = Counter()
    bold_count = 0
    italic_count = 0
    rotated_count = 0
    non_space_count = 0

    for ch in chars:
        text_ch = ch.get("text", "")
        x0 = float(ch["x0"])
        x1 = float(ch["x1"])
        size = float(ch.get("size") or 10.0)
        fontname = str(ch.get("fontname") or "")

        if prev_x1 is not None:
            gap = x0 - prev_x1
            space_threshold = max(1.2, size * 0.18)
            if gap > space_threshold and (not parts or not parts[-1].endswith(" ")) and text_ch != " ":
                parts.append(" ")

        parts.append(text_ch)
        prev_x1 = x1

        if text_ch.strip():
            sizes.append(round(size, 1))
            font_counts[fontname] += 1
            non_space_count += 1
            if _is_bold_font(fontname):
                bold_count += 1
            if _is_italic_font(fontname):
                italic_count += 1
            if not ch.get("upright", True):
                rotated_count += 1

    joined = re.sub(r"\s+", " ", "".join(parts)).strip()
    if not joined:
        return None

    dominant_size = Counter(sizes).most_common(1)[0][0] if sizes else 10.0
    dominant_font = font_counts.most_common(1)[0][0] if font_counts else ""
    is_bold = non_space_count > 0 and (bold_count / non_space_count) >= 0.7
    is_italic = non_space_count > 0 and (italic_count / non_space_count) >= 0.7
    is_rotated = non_space_count > 0 and (rotated_count / non_space_count) >= 0.5

    return TextLine(
        page_number=page_number,
        text=joined,
        x0=min(float(c["x0"]) for c in chars),
        top=min(float(c["top"]) for c in chars),
        x1=max(float(c["x1"]) for c in chars),
        bottom=max(float(c["bottom"]) for c in chars),
        font_size=dominant_size,
        is_bold=is_bold,
        is_italic=is_italic,
        font_name=dominant_font,
        is_rotated=is_rotated,
    )


def _assign_column_indices(lines: list[TextLine], page_width: float) -> None:
    """Detect two-column regions and assign zone_index and column_index."""
    if len(lines) < 4 or page_width <= 0:
        return

    mid = page_width * 0.5
    left_lines = [ln for ln in lines if ln.x1 <= mid + 10.0]
    right_lines = [ln for ln in lines if ln.x0 >= mid - 10.0]

    # Require genuine multi-line content in both columns to avoid false 2-col splits.
    if len(left_lines) >= 2 and len(right_lines) >= 2:
        right_top = min(ln.top for ln in right_lines)
        right_bottom = max(ln.bottom for ln in right_lines)
        overlapping_left = [
            ln for ln in left_lines if ln.bottom >= right_top - 5.0 and ln.top <= right_bottom + 5.0
        ]
        if len(overlapping_left) >= 2:
            col_top = min(right_top, min(ln.top for ln in overlapping_left))
            col_bottom = max(right_bottom, max(ln.bottom for ln in overlapping_left))

            for ln in lines:
                if ln.bottom <= col_top + 2.0:
                    ln.zone_index = 0
                    ln.column_index = 0
                elif ln.top >= col_bottom - 2.0:
                    ln.zone_index = 2
                    ln.column_index = 0
                elif ln in right_lines:
                    ln.zone_index = 1
                    ln.column_index = 1
                else:
                    ln.zone_index = 1
                    ln.column_index = 0


def estimate_body_font_size(lines: Sequence[TextLine]) -> float:
    """Estimate the dominant body font size across extracted lines."""
    if not lines:
        return 10.0
    weighted: Counter[float] = Counter()
    for ln in lines:
        weighted[round(ln.font_size, 1)] += max(1, len(ln.text))
    return weighted.most_common(1)[0][0]


def _estimate_typical_line_gap(ordered_lines: Sequence[TextLine], body_font_size: float) -> float:
    """Estimate normal intra-paragraph vertical line gap from consecutive same-style lines."""
    gaps: list[float] = []
    for prev, curr in zip(ordered_lines, ordered_lines[1:]):
        if (
            prev.page_number == curr.page_number
            and prev.zone_index == curr.zone_index
            and prev.column_index == curr.column_index
            and abs(prev.font_size - curr.font_size) <= 1.0
        ):
            gap = curr.top - prev.bottom
            if 0.0 <= gap <= body_font_size * 0.65:
                gaps.append(gap)
    if not gaps:
        return body_font_size * 0.25
    gaps.sort()
    return gaps[len(gaps) // 4]


def group_lines_into_blocks(
    lines: Sequence[TextLine],
    body_font_size: float | None = None,
) -> list[TextBlock]:
    """Merge consecutive compatible TextLines into logical TextBlocks."""
    if not lines:
        return []

    if body_font_size is None:
        body_font_size = estimate_body_font_size(lines)

    ordered = sorted(lines, key=lambda ln: (ln.page_number, ln.zone_index, ln.column_index, ln.top, ln.x0))
    typical_gap = _estimate_typical_line_gap(ordered, body_font_size)
    blocks: list[TextBlock] = []
    current = TextBlock(
        page_number=ordered[0].page_number,
        lines=[ordered[0]],
        column_index=ordered[0].column_index,
        zone_index=ordered[0].zone_index,
    )

    for ln in ordered[1:]:
        prev = current.lines[-1]
        if _should_merge_lines(prev, ln, body_font_size, typical_gap):
            current.lines.append(ln)
        else:
            blocks.append(current)
            current = TextBlock(
                page_number=ln.page_number,
                lines=[ln],
                column_index=ln.column_index,
                zone_index=ln.zone_index,
            )

    blocks.append(current)
    return blocks


def _base_font_family(font_name: str) -> str:
    """Extract normalized base font family from PDF font name (stripping subset prefix)."""
    name = font_name.split("+", 1)[-1].lower()
    return name.split("-", 1)[0].split(",", 1)[0].strip()


def _headings_compatible_alignment(prev: TextLine, curr: TextLine) -> bool:
    """Check if two heading lines share left, centered, or right alignment."""
    if abs(prev.x0 - curr.x0) <= 12.0:
        return True
    if abs(prev.x1 - curr.x1) <= 12.0:
        return True
    prev_cx = (prev.x0 + prev.x1) / 2.0
    curr_cx = (curr.x0 + curr.x1) / 2.0
    return abs(prev_cx - curr_cx) <= max(20.0, prev.font_size * 0.8)


def _should_merge_lines(
    prev: TextLine,
    curr: TextLine,
    body_font_size: float,
    typical_gap: float = 3.0,
) -> bool:
    """Determine whether two consecutive lines belong to the same paragraph/block."""
    if (
        prev.page_number != curr.page_number
        or prev.zone_index != curr.zone_index
        or prev.column_index != curr.column_index
    ):
        return False

    # Do not merge across list item boundaries or caption starts.
    if _LIST_START_RE.match(curr.text) or _CAPTION_START_RE.match(curr.text):
        return False
    if _CAPTION_START_RE.match(prev.text) and (curr.top - prev.bottom) > prev.font_size * 0.6:
        return False

    # Bold-to-non-bold or upright-to-rotated transitions do not merge.
    if prev.is_bold != curr.is_bold or prev.is_rotated != curr.is_rotated:
        return False

    is_prominent_heading = (
        prev.font_size >= body_font_size * 1.15
        and curr.font_size >= body_font_size * 1.15
    )

    if is_prominent_heading:
        # Allow minor font size variation in multi-line headings if family & alignment match.
        if abs(prev.font_size - curr.font_size) > 1.5:
            return False
        if _base_font_family(prev.font_name) != _base_font_family(curr.font_name):
            return False
        if not _headings_compatible_alignment(prev, curr):
            return False
        # Do not merge independent numbered headings or sentence-ended headings.
        if _NUMBERED_HEADING_START_RE.match(curr.text):
            return False
        if prev.text.rstrip().endswith((".", "!", "?")):
            return False
        line_height = max(prev.bottom - prev.top, prev.font_size)
        vertical_gap = curr.top - prev.bottom
        return vertical_gap <= line_height * 0.65

    # Body / non-prominent lines: strict font size match.
    if abs(prev.font_size - curr.font_size) > 1.0:
        return False

    # First-line indentation indicates a new paragraph.
    indent_delta = curr.x0 - prev.x0
    if indent_delta >= max(12.0, body_font_size * 1.1):
        return False

    line_height = max(prev.bottom - prev.top, prev.font_size, body_font_size)
    vertical_gap = curr.top - prev.bottom

    # After a sentence-ending line, a noticeable vertical gap signals a paragraph boundary.
    if prev.text.rstrip().endswith((".", "!", "?")) and vertical_gap > max(
        typical_gap * 1.6, body_font_size * 0.45
    ):
        return False

    # General large vertical gap signals a paragraph break.
    if vertical_gap > max(typical_gap * 1.8, line_height * 0.75):
        return False

    # Significant left-margin shift after a list item.
    if abs(curr.x0 - prev.x0) > max(24.0, body_font_size * 2.0) and _LIST_START_RE.match(prev.text):
        return False

    return True
