"""Pydantic schemas for the deterministic PDF-to-JSON output contract."""

from __future__ import annotations

from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator


class DocumentMetadata(BaseModel):
    """Metadata describing the processed PDF document."""

    filename: str = Field(..., min_length=1)
    total_pages: int = Field(..., ge=1)


class HeadingElement(BaseModel):
    """Extracted heading element."""

    type: Literal["heading"] = "heading"
    text: str = Field(..., min_length=1)
    page_number: int = Field(..., ge=1)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Heading text must not be empty.")
        return cleaned


class ParagraphElement(BaseModel):
    """Extracted paragraph element."""

    type: Literal["paragraph"] = "paragraph"
    text: str = Field(..., min_length=1)
    page_number: int = Field(..., ge=1)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Paragraph text must not be empty.")
        return cleaned


class ListElement(BaseModel):
    """Extracted list element preserving item sequence."""

    type: Literal["list"] = "list"
    items: list[str] = Field(..., min_length=1)
    page_number: int = Field(..., ge=1)

    @field_validator("items")
    @classmethod
    def _validate_items(cls, items: list[str]) -> list[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if not cleaned:
            raise ValueError("List must contain at least one non-empty item.")
        return cleaned


class TableElement(BaseModel):
    """Extracted table element with column headers, records, and page provenance."""

    type: Literal["table"] = "table"
    table_id: str = Field(..., min_length=1)
    source_pages: list[int] = Field(..., min_length=1)
    columns: list[str] = Field(..., min_length=1)
    records: list[dict[str, str]] = Field(default_factory=list)

    @field_validator("source_pages")
    @classmethod
    def _validate_pages(cls, pages: list[int]) -> list[int]:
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


class CaptionElement(BaseModel):
    """Extracted textual figure or table caption element."""

    type: Literal["caption"] = "caption"
    text: str = Field(..., min_length=1)
    page_number: int = Field(..., ge=1)

    @field_validator("text")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Caption text must not be empty.")
        return cleaned


ContentElement = Annotated[
    Union[
        HeadingElement,
        ParagraphElement,
        ListElement,
        TableElement,
        CaptionElement,
    ],
    Field(discriminator="type"),
]


class ExtractionWarning(BaseModel):
    """Structured warning for genuine extraction limitations."""

    code: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)
    page_number: Optional[int] = Field(default=None, ge=1)
    details: Optional[dict[str, Any]] = Field(default=None)


class ExtractedDocument(BaseModel):
    """Top-level authoritative JSON output schema."""

    document: DocumentMetadata
    content: list[ContentElement] = Field(default_factory=list)
    warnings: list[ExtractionWarning] = Field(default_factory=list)
