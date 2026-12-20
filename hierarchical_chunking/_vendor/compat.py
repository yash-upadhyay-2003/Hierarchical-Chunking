"""Small runtime adapters for the upstream parser's framework interfaces."""
from __future__ import annotations

from contextlib import AbstractContextManager
from enum import Enum
from functools import lru_cache
from typing import Any, Callable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from .schema import BaseNode, Document, MetadataMode, NodeRelationship, RelatedNodeInfo, TextNode

DEFAULT_CHUNK_SIZE = 1024


class CBEventType(str, Enum):
    NODE_PARSING = "node_parsing"
    CHUNKING = "chunking"


class EventPayload(str, Enum):
    DOCUMENTS = "documents"
    NODES = "nodes"
    CHUNKS = "chunks"


class _Event(AbstractContextManager):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def on_end(self, payload=None):
        return None


class CallbackManager:
    def __init__(self, handlers=None):
        self.handlers = handlers or []

    def event(self, event_type=None, payload=None):
        return _Event()


def get_tqdm_iterable(items, show_progress=False, desc=None):
    return items


@lru_cache(maxsize=None)
def get_tokenizer(model_name: str = "gpt-3.5-turbo"):
    """Use the same tiktoken encoding selection as LlamaIndex core."""
    import tiktoken

    encoding = tiktoken.encoding_for_model(model_name)
    return lambda text: encoding.encode(text, allowed_special="all")


class _GlobalsHelper:
    @property
    def punkt_tokenizer(self):
        # Use the installed English Punkt model (punkt_tab) so abbreviations and
        # sentence boundaries are handled by NLTK's trained tokenizer.
        from nltk.tokenize import PunktTokenizer

        return PunktTokenizer("english")


globals_helper = _GlobalsHelper()


class NodeParser(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")
    include_metadata: bool = True
    include_prev_next_rel: bool = True
    callback_manager: Any = Field(default_factory=lambda: CallbackManager([]), exclude=True)
    id_func: Callable | None = Field(default=None, exclude=True)

    def get_nodes_from_documents(self, documents: Sequence[Document], show_progress=False, **kwargs):
        nodes = self._parse_nodes(documents, show_progress=show_progress, **kwargs)
        return self._postprocess_parsed_nodes(nodes, {doc.id_: doc for doc in documents})

    def _postprocess_parsed_nodes(self, nodes, parent_doc_map):
        # The upstream splitter sets SOURCE while building each node. This adapter
        # preserves only the adjacent-node relationships used by the splitter.
        if self.include_prev_next_rel:
            for i, node in enumerate(nodes):
                if i and nodes[i - 1].source_node and node.source_node and nodes[i - 1].source_node.node_id == node.source_node.node_id:
                    node.relationships[NodeRelationship.PREVIOUS] = nodes[i - 1].as_related_node_info()
                if i + 1 < len(nodes) and nodes[i + 1].source_node and node.source_node and nodes[i + 1].source_node.node_id == node.source_node.node_id:
                    node.relationships[NodeRelationship.NEXT] = nodes[i + 1].as_related_node_info()
        return nodes

    def _parse_nodes(self, nodes: Sequence[BaseNode], show_progress=False, **kwargs):
        raise NotImplementedError


def default_id_func(i: int, document: BaseNode) -> str:
    from uuid import uuid4

    return str(uuid4())


class TextSplitter(NodeParser):
    def split_text(self, text: str) -> list[str]:
        raise NotImplementedError

    def _parse_nodes(self, nodes: Sequence[BaseNode], show_progress=False, **kwargs):
        return [child for node in nodes for child in build_nodes_from_splits(self.split_text(node.get_content()), node, self.id_func)]


class MetadataAwareTextSplitter(TextSplitter):
    def split_text_metadata_aware(self, text: str, metadata_str: str) -> list[str]:
        raise NotImplementedError

    def _parse_nodes(self, nodes: Sequence[BaseNode], show_progress=False, **kwargs):
        output = []
        for node in nodes:
            metadata = node.get_metadata_str(MetadataMode.LLM) if self.include_metadata else ""
            text = node.get_content(MetadataMode.NONE)
            output.extend(build_nodes_from_splits(self.split_text_metadata_aware(text, metadata), node, self.id_func))
        return output


def build_nodes_from_splits(text_splits: list[str], document: BaseNode, id_func=None):
    id_func = id_func or default_id_func
    source = document.as_related_node_info()
    return [TextNode(id_=id_func(i, document), text=chunk, metadata=dict(document.metadata), relationships={NodeRelationship.SOURCE: source}) for i, chunk in enumerate(text_splits)]
