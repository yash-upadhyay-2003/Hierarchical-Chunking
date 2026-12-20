"""Standalone deterministic PDF extraction package from T1PDF_Extractor."""

from t1pdf_extractor.caption_extractor import detect_caption, is_caption_text
from t1pdf_extractor.json_builder import (
    extract_pdf,
    extract_pdf_to_dict,
    extract_pdf_to_json,
    save_extracted_json,
)
from t1pdf_extractor.pdf_loader import (
    PDFDocumentInfo,
    PDFLoadError,
    load_pdf_info,
    open_pdf,
    validate_pdf_path,
)
from t1pdf_extractor.pdf_source import (
    extract_page_lines_for_chunking,
    extract_tables_for_chunking,
    extract_tables_with_diagnostics,
    extract_text_segments_from_pdf,
)
from t1pdf_extractor.reading_order import reconstruct_reading_order
from t1pdf_extractor.schemas import (
    CaptionElement,
    ContentElement,
    DocumentMetadata,
    ExtractedDocument,
    ExtractionWarning,
    HeadingElement,
    ListElement,
    ParagraphElement,
    TableElement,
)
from t1pdf_extractor.segment_schemas import BBox, TableSegment, TextSegment
from t1pdf_extractor.structure_detector import (
    PositionedStructure,
    detect_structures,
    is_heading_block,
)
from t1pdf_extractor.table_extractor import (
    ExtractedTableCandidate,
    UnreadableTableDiagnostic,
    extract_page_tables,
    extract_page_tables_with_diagnostics,
    merge_cross_page_tables,
    table_candidate_to_element,
)
from t1pdf_extractor.text_extractor import (
    TextBlock,
    TextLine,
    estimate_body_font_size,
    extract_page_lines,
    group_lines_into_blocks,
)

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "BBox",
    "CaptionElement",
    "ContentElement",
    "DocumentMetadata",
    "ExtractedDocument",
    "ExtractedTableCandidate",
    "ExtractionWarning",
    "HeadingElement",
    "ListElement",
    "PDFDocumentInfo",
    "PDFLoadError",
    "ParagraphElement",
    "PositionedStructure",
    "TableElement",
    "TableSegment",
    "TextBlock",
    "TextLine",
    "TextSegment",
    "UnreadableTableDiagnostic",
    "detect_caption",
    "detect_structures",
    "estimate_body_font_size",
    "is_heading_block",
    "extract_page_lines",
    "extract_page_lines_for_chunking",
    "extract_page_tables",
    "extract_page_tables_with_diagnostics",
    "extract_pdf",
    "extract_pdf_to_dict",
    "extract_pdf_to_json",
    "extract_tables_for_chunking",
    "extract_tables_with_diagnostics",
    "extract_text_segments_from_pdf",
    "group_lines_into_blocks",
    "is_caption_text",
    "load_pdf_info",
    "merge_cross_page_tables",
    "open_pdf",
    "reconstruct_reading_order",
    "save_extracted_json",
    "table_candidate_to_element",
    "validate_pdf_path",
]
