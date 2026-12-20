# Third-party notices

This project includes source code from `run-llama/llama_index`, supplied by the user in `llama_index-main.zip`.

Copied algorithm source files:

- `llama-index-core/llama_index/core/node_parser/relational/hierarchical.py` → `hierarchical_chunking/_vendor/hierarchical.py`
- `llama-index-core/llama_index/core/node_parser/text/sentence.py` → `hierarchical_chunking/_vendor/sentence.py`
- `llama-index-core/llama_index/core/node_parser/text/utils.py` → `hierarchical_chunking/_vendor/split_utils.py`
- `llama-index-core/tests/node_parser/test_hierarchical.py` was inspected as the behavioral reference; it is not shipped as a runnable test because it imports the complete LlamaIndex framework.

The three source modules are retained with import-path changes to local adapters. Algorithm bodies were not rewritten. `compat.py`, `schema.py`, and `node_utils.py` are local compatibility implementations for the subset of framework interfaces reached by the copied modules; they are not copied LlamaIndex source. See `docs/extraction_notes.md` for details and known behavioral limits.

Copyright (c) Jerry Liu. LlamaIndex is distributed under the MIT License; the upstream license text is included in `LICENSE`.
