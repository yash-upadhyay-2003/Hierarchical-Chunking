# Extraction notes

## Source provenance

Source archive: `C:\Users\25375\Downloads\llama_index-main.zip` (SHA-256 `61C49EFC360EA222F7AD81C0C229AB96E571EF03247EB92AF348BB6D879AB54D`). The archive was a `main` snapshot with no recorded Git commit ID, so this extraction is pinned by the supplied archive hash, not a commit hash.

The copied algorithm files are the official hierarchical parser, `SentenceSplitter`, and split utility module listed in `THIRD_PARTY_NOTICES.md`. Their source bodies were preserved; only absolute `llama_index.core...` import statements were redirected to the local `_vendor` compatibility modules.

## Minimal local adapters

- `schema.py`: only `BaseNode`, `Document`, relationship enums, and related-node records. It omits the general multimodal, embedding, and storage schema.
- `compat.py`: only the parser/text-splitter interfaces and functions used by the copied code, a no-op callback/event adapter, a pass-through progress adapter, `DEFAULT_CHUNK_SIZE`, and tokenizer access.
- `node_utils.py`: re-exports the ID helper. The compatibility builder for split nodes is in `compat.py` and retains the source-node relationship needed by the parser.

Callbacks and progress reporting are no-ops because they do not affect splitting or hierarchy construction. Image node construction, integrations, settings, instrumentation, and unrelated `utils.py` functionality are excluded. `get_tokenizer` delegates to `tiktoken.encoding_for_model("gpt-3.5-turbo")`, matching upstream's default encoding selection. The compatibility helper loads `nltk.tokenize.PunktTokenizer("english")` from the installed `punkt_tab` resource, without invoking automatic downloads. This was corrected during default-configuration testing after the untrained no-argument `PunktSentenceTokenizer()` split abbreviations such as `Dr.` incorrectly; copied LlamaIndex parser and splitter source remains unchanged.

## Dependencies

Runtime requirements: Pydantic 2, NLTK, and tiktoken. Pytest is listed for development/test execution. The full `llama-index-core` distribution is not a dependency. The archive does not contain the tiktoken encoding cache; tiktoken may download its encoding data on first use unless its cache is pre-populated. No dependencies or tokenizer data were installed or downloaded during this extraction.

## Deliberate limits and risks

- The default behavior still depends on installing runtime requirements and provisioning the tiktoken vocabulary. The tests use injected functions and do not establish that an unconfigured default tokenizer can start offline.
- The compatibility schema is intentionally a small text-only subset, not a drop-in replacement for LlamaIndex's public schema types.
- IDs are generated with UUIDs, consistent with the upstream default helper; results are not byte-for-byte deterministic across runs.
- The upstream hierarchy parser's first generated level has a source relationship to the input document but no parent/child relationship to it; parent/child links connect generated chunk levels as in upstream.
- The upstream `SentenceSplitter` uses NLTK Punkt segmentation and recursive sentence/regex/separator/character splitting. This extraction does not substitute a custom chunking algorithm.

## Behavior verified

Focused tests cover recursion through multiple levels, parent-child relationships, roots/leaves, zero and non-zero overlap, short and empty text, and size boundaries. Tests inject the token counter and sentence tokenizer to avoid package installation or network access. See the final run report for what ran in this environment.
