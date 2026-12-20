"""Standalone access to LlamaIndex's hierarchical chunking implementation."""

from __future__ import annotations

from collections.abc import Sequence

from ._vendor.hierarchical import (
    HierarchicalNodeParser,
    get_child_nodes,
    get_deeper_nodes,
    get_leaf_nodes,
    get_root_nodes,
)
from ._vendor.schema import BaseNode, Document, NodeRelationship, TextNode
from ._vendor.sentence import SentenceSplitter
from .pdf_ingestion import (
    ExtractedPDF,
    chunk_extracted_pdf,
    extract_pdf,
    extraction_summary,
    ingest_pdf,
    normalize_pdf,
    save_ingestion_result,
)


def chunk_text(
    text: str,
    chunk_sizes: Sequence[int] | None = None,
    chunk_overlap: int = 20,
    *,
    tokenizer=None,
    chunking_tokenizer_fn=None,
) -> list[BaseNode]:
    """Return the flat multi-level chunk list for one text input."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    sizes = list(chunk_sizes) if chunk_sizes is not None else [2048, 512, 128]
    if tokenizer is None and chunking_tokenizer_fn is None:
        parser = HierarchicalNodeParser.from_defaults(sizes, chunk_overlap)
    else:
        ids = [f"chunk_size_{size}" for size in sizes]
        splitter_map = {
            name: SentenceSplitter(
                chunk_size=size,
                chunk_overlap=chunk_overlap,
                tokenizer=tokenizer,
                chunking_tokenizer_fn=chunking_tokenizer_fn,
            )
            for name, size in zip(ids, sizes)
        }
        parser = HierarchicalNodeParser.from_defaults(
            node_parser_ids=ids,
            node_parser_map=splitter_map,
            chunk_overlap=chunk_overlap,
        )
    return parser.get_nodes_from_documents([Document(text=text)])


__all__ = [
    "BaseNode",
    "Document",
    "ExtractedPDF",
    "HierarchicalNodeParser",
    "NodeRelationship",
    "TextNode",
    "chunk_text",
    "chunk_extracted_pdf",
    "extract_pdf",
    "extraction_summary",
    "get_child_nodes",
    "get_deeper_nodes",
    "get_leaf_nodes",
    "get_root_nodes",
    "ingest_pdf",
    "normalize_pdf",
    "save_ingestion_result",
]
