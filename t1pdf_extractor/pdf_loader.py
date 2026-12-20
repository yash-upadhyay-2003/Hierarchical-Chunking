"""PDF loading and validation utilities."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pdfplumber
from pdfminer.pdfparser import PDFSyntaxError


class PDFLoadError(Exception):
    """Raised when a PDF file cannot be opened or validated."""


@dataclass(frozen=True)
class PDFDocumentInfo:
    """Basic metadata for a validated PDF document."""

    path: Path
    filename: str
    total_pages: int


def validate_pdf_path(pdf_path: str | Path) -> Path:
    """Validate that the given path points to a readable, non-empty PDF file."""
    path = Path(pdf_path)
    if not path.exists():
        raise PDFLoadError(f"PDF file not found: {path}")
    if not path.is_file():
        raise PDFLoadError(f"Path is not a file: {path}")
    if path.suffix.lower() != ".pdf":
        raise PDFLoadError(f"Expected a .pdf file, got: {path.name}")
    if path.stat().st_size == 0:
        raise PDFLoadError(f"PDF file is empty: {path.name}")

    try:
        with path.open("rb") as fh:
            header = fh.read(5)
    except OSError as exc:
        raise PDFLoadError(f"Cannot read PDF file {path.name}: {exc}") from exc

    if header != b"%PDF-":
        raise PDFLoadError(f"Invalid PDF header in file: {path.name}")
    return path


@contextmanager
def open_pdf(pdf_path: str | Path) -> Iterator[tuple[PDFDocumentInfo, pdfplumber.PDF]]:
    """Open and validate a PDF document, yielding its metadata and pdfplumber handle."""
    path = validate_pdf_path(pdf_path)
    try:
        with pdfplumber.open(path) as pdf:
            total_pages = len(pdf.pages)
            if total_pages == 0:
                raise PDFLoadError(f"PDF contains no pages: {path.name}")
            info = PDFDocumentInfo(
                path=path,
                filename=path.name,
                total_pages=total_pages,
            )
            yield info, pdf
    except PDFLoadError:
        raise
    except (PDFSyntaxError, Exception) as exc:
        raise PDFLoadError(f"Failed to parse PDF '{path.name}': {exc}") from exc


def load_pdf_info(pdf_path: str | Path) -> PDFDocumentInfo:
    """Validate and return metadata for a PDF document without returning the handle."""
    with open_pdf(pdf_path) as (info, _):
        return info
