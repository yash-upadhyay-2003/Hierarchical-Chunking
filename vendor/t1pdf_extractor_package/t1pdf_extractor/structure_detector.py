"""Deterministic detection of headings, paragraphs, lists, and captions."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Union

from t1pdf_extractor.caption_extractor import detect_caption
from t1pdf_extractor.schemas import CaptionElement, HeadingElement, ListElement, ParagraphElement
from t1pdf_extractor.text_extractor import TextBlock

_BULLET_RE = re.compile(r"^(?P<marker>[•▪◦‣●○■□▸▹\-\*]|[\uE000-\uF8FF])\s+(?P<body>.+)$")
_NUMBERED_LIST_RE = re.compile(r"^(?P<marker>\d{1,3}[.)])\s+(?P<body>.+)$")
_LETTERED_LIST_RE = re.compile(r"^(?P<marker>[a-zA-Z][.)])\s+(?P<body>.+)$")
_NUMBERED_HEADING_RE = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S+")

PositionedStructure = tuple[int, int, float, float, Union[HeadingElement, ParagraphElement, ListElement, CaptionElement]]


@dataclass
class _PendingListItem:
    kind: str  # "bullet" | "numbered" | "lettered"
    text: str
    page_number: int
    order_key: int
    top: float
    x0: float


def _parse_list_item(block: TextBlock, body_font_size: float) -> tuple[str, str] | None:
    """Return (kind, item_text) if the block represents a list item, else None."""
    if block.is_rotated:
        return None

    text = block.text.strip()
    if not text:
        return None

    bullet_match = _BULLET_RE.match(text)
    if bullet_match:
        body = bullet_match.group("body").strip()
        # Guard against chart axis/tick fragments such as "- 3 4 7 5 7 6".
        if bullet_match.group("marker") == "-" and not re.search(r"[A-Za-z]{2,}", body):
            return None
        return ("bullet", body)

    # A bold or significantly larger numbered block is likely a numbered heading, not a list item.
    is_heading_styled = block.is_bold or (block.avg_font_size >= body_font_size * 1.15)
    num_match = _NUMBERED_LIST_RE.match(text)
    if num_match and not is_heading_styled:
        body = num_match.group("body").strip()
        if body:
            return ("numbered", body)

    letter_match = _LETTERED_LIST_RE.match(text)
    if letter_match and not is_heading_styled:
        body = letter_match.group("body").strip()
        if body:
            return ("lettered", body)

    return None


def is_heading_block(block: TextBlock, body_font_size: float) -> bool:
    """Determine whether a TextBlock is a heading using layout and typography signals."""
    text = block.text.strip()
    if not text or len(text) > 180:
        return False

    # Captions and bullet items are never headings.
    if detect_caption(block) is not None:
        return False
    if _BULLET_RE.match(text):
        return False

    size_ratio = block.avg_font_size / max(body_font_size, 1.0)
    line_count = len(block.lines)

    # Strong signal: notably larger font than body text.
    if size_ratio >= 1.15 and line_count <= 4 and len(text) <= 220:
        return True

    # Bold short block without sentence-ending prose characteristics.
    if block.is_bold and line_count <= 2 and len(text) <= 120:
        if _NUMBERED_HEADING_RE.match(text):
            return True
        if not text.endswith("."):
            return True
        # Short bold title ending in period only if very short (<= 5 words) and no multiple sentences.
        if text.count(".") == 1 and len(text.split()) <= 5:
            return True

    return False


def detect_structures(
    blocks: list[TextBlock],
    body_font_size: float,
) -> list[PositionedStructure]:
    """Classify TextBlocks into positioned headings, paragraphs, lists, and captions."""
    results: list[PositionedStructure] = []
    pending_list: list[_PendingListItem] = []

    def flush_pending_list() -> None:
        nonlocal pending_list
        if not pending_list:
            return

        # Guardrail: a single isolated lettered item (e.g., "A. Something") is usually prose,
        # unless there are >= 2 consecutive items.
        if len(pending_list) == 1 and pending_list[0].kind == "lettered":
            only = pending_list[0]
            results.append((
                only.page_number,
                only.order_key,
                only.top,
                only.x0,
                ParagraphElement(
                    type="paragraph",
                    text=only.text,
                    page_number=only.page_number,
                ),
            ))
            pending_list = []
            return

        first = pending_list[0]
        results.append((
            first.page_number,
            first.order_key,
            first.top,
            first.x0,
            ListElement(
                type="list",
                items=[item.text for item in pending_list],
                page_number=first.page_number,
            ),
        ))
        pending_list = []

    for block in blocks:
        text = block.text.strip()
        if not text:
            continue

        order_key = block.zone_index * 10 + block.column_index

        # 1. Caption check first (before heading, since captions are often bold).
        caption = detect_caption(block)
        if caption is not None:
            flush_pending_list()
            results.append((block.page_number, order_key, block.top, block.x0, caption))
            continue

        # 2. List item check.
        parsed_list = _parse_list_item(block, body_font_size)
        if parsed_list is not None:
            kind, item_text = parsed_list
            if (
                pending_list
                and pending_list[-1].page_number == block.page_number
                and pending_list[-1].order_key == order_key
                and pending_list[-1].kind == kind
            ):
                pending_list.append(
                    _PendingListItem(
                        kind=kind,
                        text=item_text,
                        page_number=block.page_number,
                        order_key=order_key,
                        top=block.top,
                        x0=block.x0,
                    )
                )
            else:
                flush_pending_list()
                pending_list.append(
                    _PendingListItem(
                        kind=kind,
                        text=item_text,
                        page_number=block.page_number,
                        order_key=order_key,
                        top=block.top,
                        x0=block.x0,
                    )
                )
            continue

        flush_pending_list()

        # 3. Heading check.
        if is_heading_block(block, body_font_size):
            results.append((
                block.page_number,
                order_key,
                block.top,
                block.x0,
                HeadingElement(
                    type="heading",
                    text=text,
                    page_number=block.page_number,
                ),
            ))
            continue

        # 4. Ordinary prose paragraph.
        results.append((
            block.page_number,
            order_key,
            block.top,
            block.x0,
            ParagraphElement(
                type="paragraph",
                text=text,
                page_number=block.page_number,
            ),
        ))

    flush_pending_list()
    return results
