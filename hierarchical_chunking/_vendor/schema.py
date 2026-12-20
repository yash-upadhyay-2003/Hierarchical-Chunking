"""Minimal node records required by the vendored upstream parser.

This module is an isolation adapter, not a copy of LlamaIndex's general schema.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256
from typing import Any
from uuid import uuid4


class NodeRelationship(str, Enum):
    SOURCE = "source"
    PREVIOUS = "previous"
    NEXT = "next"
    PARENT = "parent"
    CHILD = "child"


class MetadataMode(str, Enum):
    NONE = "none"
    LLM = "llm"
    EMBED = "embed"


@dataclass
class RelatedNodeInfo:
    node_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
    hash: str | None = None


@dataclass
class BaseNode:
    id_: str = field(default_factory=lambda: str(uuid4()))
    text: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    relationships: dict[NodeRelationship, Any] = field(default_factory=dict)

    @property
    def node_id(self) -> str:
        return self.id_

    @property
    def source_node(self) -> RelatedNodeInfo | None:
        return self.relationships.get(NodeRelationship.SOURCE)

    @property
    def parent_node(self) -> RelatedNodeInfo | None:
        return self.relationships.get(NodeRelationship.PARENT)

    @property
    def child_nodes(self) -> list[RelatedNodeInfo] | None:
        return self.relationships.get(NodeRelationship.CHILD)

    @property
    def ref_doc_id(self) -> str | None:
        source = self.source_node
        return source.node_id if source else None

    def as_related_node_info(self) -> RelatedNodeInfo:
        fingerprint = sha256(self.text.encode("utf-8")).hexdigest()
        return RelatedNodeInfo(self.node_id, dict(self.metadata), fingerprint)

    def get_content(self, metadata_mode: MetadataMode = MetadataMode.NONE) -> str:
        if metadata_mode == MetadataMode.NONE or not self.metadata:
            return self.text
        return f"{self.get_metadata_str(metadata_mode)}\n\n{self.text}"

    def get_metadata_str(self, mode: MetadataMode = MetadataMode.LLM) -> str:
        return "\n".join(f"{key}: {value}" for key, value in self.metadata.items())


class TextNode(BaseNode):
    """Text chunk record used by the upstream split-node construction path."""


class Document(TextNode):
    """Text input record corresponding to the subset of upstream Document used here."""
