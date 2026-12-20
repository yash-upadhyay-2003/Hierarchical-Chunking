"""Segment data models for downstream hierarchical chunking integration."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

BBox = tuple[float, float, float, float]


class TextSegment(BaseModel):
    """Input text unit with source page, content type, reading order, and optional layout metadata."""

    text: str
    page_number: int = Field(..., ge=1)
    content_type: str = Field(default="paragraph", min_length=1)
    section_heading: Optional[str] = Field(default=None)
    reading_order: int = Field(default=0, ge=0)
    section_path: Optional[list[str]] = Field(default=None)
    heading_level: Optional[int] = Field(default=None, ge=1, le=6)
    bbox: Optional[BBox] = Field(default=None)
    printed_page_number: Optional[int] = Field(default=None, ge=1)
    element_id: Optional[str] = Field(default=None)
    related_element_id: Optional[str] = Field(default=None)


class TableSegment(BaseModel):
    """Structured table unit extracted from PDF for table-aware and layout-aware chunking."""

    table_index: int = Field(..., ge=0)
    source_pages: list[int] = Field(..., min_length=1)
    columns: list[str] = Field(..., min_length=1)
    rows: list[list[str]] = Field(default_factory=list)
    bbox: Optional[BBox] = Field(default=None)
    section_heading: Optional[str] = Field(default=None)
    caption: Optional[str] = Field(default=None)
    section_path: Optional[list[str]] = Field(default=None)
    heading_level: Optional[int] = Field(default=None, ge=1, le=6)
    printed_source_pages: Optional[list[int]] = Field(default=None)
    caption_element_id: Optional[str] = Field(default=None)
    association_status: str = Field(default="unresolved")
    continuation_of_table_index: Optional[int] = Field(default=None, ge=0)

    @field_validator("source_pages")
    @classmethod
    def _validate_source_pages(cls, pages: list[int]) -> list[int]:
        if any(p < 1 for p in pages):
            raise ValueError("All source_pages must be >= 1.")
        return sorted(set(pages))

    @field_validator("columns")
    @classmethod
    def _validate_columns(cls, columns: list[str]) -> list[str]:
        cleaned = [col.strip() for col in columns]
        if not cleaned or all(not col for col in cleaned):
            raise ValueError("Table must have at least one non-empty column name.")
        return cleaned
