# Standalone hierarchical chunking

This project isolates the upstream LlamaIndex `HierarchicalNodeParser` and its sentence-based recursive splitter. The parser and splitter algorithms are copied from the supplied `llama_index-main.zip`; a small local adapter replaces the broad LlamaIndex framework interfaces they import. No LlamaIndex package is needed at runtime.

## Install

Use Python 3.10 or newer. Install the dependencies in `requirements.txt` in your own environment. Package installation was not performed while preparing this project.

The first use of the default tokenizer may cause `tiktoken` to retrieve the `cl100k_base` encoding data if that data is not already cached. This data is tokenizer vocabulary, not a language model. To use a pre-provisioned encoding, set `TIKTOKEN_CACHE_DIR` before running.

## Usage

```python
from hierarchical_chunking import chunk_text, get_leaf_nodes, get_root_nodes

nodes = chunk_text(
    "Text to split into a multi-level hierarchy.",
    chunk_sizes=[2048, 512, 128],
    chunk_overlap=20,
)
roots = get_root_nodes(nodes)
leaves = get_leaf_nodes(nodes)
```

`nodes` is a flat list containing every level in upstream order. Nodes contain `text`, `node_id`, and `relationships`; relationships include source provenance and, below the first generated level, reciprocal parent/child references. Use `HierarchicalNodeParser.from_defaults(...)` directly for the upstream parser interface. `chunk_text` is the convenience function for a single text string.

## PDF ingestion

The supplied `t1pdf_extractor` package is bundled as the independent PDF extraction layer. `hierarchical_chunking.pdf_ingestion` adapts its positioned text and structured table segments to the existing hierarchical parser while retaining page, bbox, section, table, and document metadata on every node.

```powershell
python -m hierarchical_chunking Inputs/reporttt.pdf -o output/reporttt_ingestion.json
```

The CLI writes extraction segments and the hierarchical node graph to JSON. Table rows remain structured in node metadata; their tabular text view is used only as input to the existing text chunker. PyMuPDF remains optional and enables vector-outlined table reconstruction when installed.

The default splitter uses LlamaIndex's upstream `SentenceSplitter`, `tiktoken` token counting, and NLTK's `PunktSentenceTokenizer`. Chunk sizes and overlap are measured in tokenizer tokens, not characters or words. Parent chunks can overlap by design; set overlap to zero to disable overlap.

## Run tests

```powershell
python -m pytest
```

Focused tests inject a deterministic token counter and sentence boundary function, so they exercise the copied splitting and hierarchy algorithms without downloading tokenizer data. Install runtime dependencies separately before using the unmodified upstream defaults.

## Source and license

See [the extraction notes](docs/extraction_notes.md) and [third-party notices](THIRD_PARTY_NOTICES.md) for source paths, adaptations, dependency scope, and upstream attribution. LlamaIndex's MIT license is included in `LICENSE`.
