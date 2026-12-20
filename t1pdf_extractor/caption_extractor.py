"""Deterministic extraction of textual figure and table captions."""

from __future__ import annotations

import re

from t1pdf_extractor.schemas import CaptionElement
from t1pdf_extractor.text_extractor import TextBlock

_CAPTION_PATTERN = re.compile(
    r"^(?P<label>(?:Figure|Fig\.?|Table|Chart|Diagram|Plate)\s+\d+(?:\.\d+)*)"
    r"(?:\s*(?:[:.\-–—]\s*|\s+)(?P<body>.+))?$",
    re.IGNORECASE,
)


def is_caption_text(text: str) -> bool:
    """Return True if text matches a deterministic figure/table caption pattern."""
    cleaned = " ".join(text.split()).strip()
    if not cleaned or len(cleaned) > 350:
        return False

    match = _CAPTION_PATTERN.match(cleaned)
    if not match:
        return False

    body = (match.group("body") or "").strip()
    # Require either a punctuation separator or concise caption phrasing.
    if not body:
        return True

    # Avoid classifying multi-sentence prose that happens to start with "Table 1 shows..."
    # when there is no separator and the text is long prose.
    has_separator = bool(re.match(r"^(?:Figure|Fig\.?|Table|Chart|Diagram|Plate)\s+\d+(?:\.\d+)*\s*[:.\-–—]", cleaned, re.IGNORECASE))
    if not has_separator and len(cleaned) > 140:
        return False

    return True


def detect_caption(block: TextBlock) -> CaptionElement | None:
    """Convert a TextBlock into a CaptionElement if it is a valid caption."""
    text = block.text.strip()
    if not is_caption_text(text):
        return None
    return CaptionElement(
        type="caption",
        text=text,
        page_number=block.page_number,
    )
