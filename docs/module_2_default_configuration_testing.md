# Default hierarchical chunker execution and testing

**Status: COMPLETE**  
**Date:** 2026-12-17

## Environment and tokenizer setup

- Python executable: `C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\python.exe`
- Python version: **3.15.2**.
- NLTK: **3.10.4**; `punkt_tab` found at `C:\Users\25375\AppData\Roaming\nltk_data\tokenizers\punkt_tab`.
- tiktoken: **0.14.0**; the project's `gpt-3.5-turbo` mapping resolves to **`cl100k_base`**.
- The supplied cache directory and hash-named cache file were readable. File size was **1,681,126 bytes** and SHA-256 matched tiktoken's expected hash: `223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7`.
- `TIKTOKEN_CACHE_DIR` was set to `C:\Users\25375\AppData\Local\Temp\data-gym-cache` for the Python process. `get_tokenizer()` initialized successfully; no download was attempted.
- The `py -3.15` launcher alias could not start inside the Codex execution sandbox. The direct Python executable above was used; its `sys.executable` and version were confirmed.

## Existing test suite

Command:

```powershell
C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\python.exe -m pytest -q
```

Result: **8 passed in 0.17 seconds**.

The existing tests are in `tests/test_hierarchical_chunking.py`. They inject deterministic tokenization helpers, so they validate hierarchy/splitting behavior but do not, by themselves, validate the default tokenizer. The actual default API path was separately exercised below. Tests were not modified.

## Default API execution

Called the public API as `chunk_text(text)` without tokenizer, sentence-splitter, chunk-size, or overlap arguments. It used the defaults:

- Chunk sizes: **[2048, 512, 128]** tokens.
- Chunk overlap: **20** tokens.
- Tokenizer: project's `get_tokenizer()` → tiktoken `cl100k_base`.
- Sentence boundaries: project's NLTK Punkt path using the installed English `punkt_tab` model.

The sample contained 63 uniquely numbered records, **2,205 input tokens**, with sentences, `Dr.` abbreviations, decimal values, questions, and exclamations. The output contained **34 nodes** in three levels: **2 roots, 6 middle-level nodes, and 26 leaves**.

Default sentence split of `Dr. Lee measured 3.14 units. The result is ready! Is that clear? Yes.`:

```text
["Dr. Lee measured 3.14 units. ", "The result is ready! ",
 "Is that clear? ", "Yes."]
```

### Sample generated nodes

IDs are UUIDs and change across runs. Text excerpts are shown; all token counts below came from the configured tiktoken counter.

| Level | Node ID | Parent ID | Child IDs | Tokens | Text excerpt |
|---:|---|---|---|---:|---|
| 0 | `9fd8d029-09e1-4191-805c-224178acfaba` | none | `2323f582-2130-48a0-af08-00f486ddd134`, `2746fb49-0740-447b-9bec-42892248da2a`, `d487bc8a-662e-4902-811e-11ac1fc7dc64`, `e599af1e-1c7c-4d9f-ad1b-84af984ae09e`, `96915749-f8e0-4f45-9cf7-a390f3f1fb69` | 1,785 | `Record 0001: The parser preserves reading order. Child chunks contain smaller spans...` |
| 0 | `994b5fc5-7b42-443d-9249-0abe000072d9` | none | `651fb080-c737-436a-b220-80064b807379` | 428 | `Is record 51 valid? Absolutely! Record 0052: The parser preserves reading order...` |
| 1 | `2323f582-2130-48a0-af08-00f486ddd134` | `9fd8d029-09e1-4191-805c-224178acfaba` | `db5a8457-5f2c-4f46-85ad-996d4ff917d9`, `ea47d808-387a-474e-9918-a4b030997832`, `e2310039-81df-4733-b505-4e5c331d6fa5`, `44ed3383-1243-4bb0-ad93-6a8688eb2eeb`, `7738ba05-39c6-4c7b-bce4-d2b0d65ae90b` | 447 | `Record 0001: The parser preserves reading order. Child chunks contain smaller spans...` |
| 2 | `db5a8457-5f2c-4f46-85ad-996d4ff917d9` | `2323f582-2130-48a0-af08-00f486ddd134` | none | 105 | `Record 0001: The parser preserves reading order. Child chunks contain smaller spans...` |

The flat output order was level 0, then descendants. Every parent reference resolved; parent/child links were reciprocal. `get_root_nodes()` returned 2 nodes and `get_leaf_nodes()` returned 26. Every node was within its level's configured token limit.

### Overlap

Adjacent chunk text spans were inspected for shared suffix/prefix content across levels and within parent child groups. **55** adjacent pairs had detected overlap; measured overlap was **8–17 tokens**, with a maximum of 17, within the configured 20-token limit. The splitter retains whole sentence units, so observed overlap need not equal exactly 20 tokens.

### Empty and short input

- `chunk_text("")` returned 3 empty nodes (one at each configured level); 1 root and 1 leaf.
- `chunk_text("One short sentence.")` returned the text once at each of 3 levels; 1 root and 1 leaf.

## Defect found and correction

The initial actual default run showed the local compatibility adapter constructing bare `nltk.tokenize.PunktSentenceTokenizer()` without trained parameters. That split `Dr. Lee` into `"Dr. "` and `"Lee ..."` despite `punkt_tab` being installed.

I changed only `hierarchical_chunking/_vendor/compat.py` to construct NLTK's English `PunktTokenizer("english")`, which loads the already-installed `punkt_tab` resource. The copied LlamaIndex hierarchical parser, `SentenceSplitter`, and split utility source files were not modified. Re-running the actual default API produced the correct `Dr. Lee ...` sentence boundary shown above. The focused suite was rerun after the adapter change and passed all 8 tests.

## Check results and limitations

| Check | Result |
|---|---|
| Supplied cache directory/file readable and expected hash valid | PASS |
| Project tiktoken default initialized from supplied cache | PASS |
| Default NLTK sentence tokenizer uses installed English resource | PASS |
| Focused existing tests | PASS — 8 passed |
| Default `chunk_text(...)` generates all three hierarchy levels | PASS — 2 / 6 / 26 nodes |
| Parent-child references and root/leaf retrieval | PASS — reciprocal links verified |
| Configured token-size limits | PASS |
| Configured overlap behavior | PASS — observed 8–17 tokens, max 17 <= 20 |
| Default empty and short text | PASS |
| Upstream equivalence or PDF/document benchmarks | NOT RUN, out of scope |

One intermediate inspection script had an import typo (`get_roots` instead of `get_root_nodes`) and raised `ImportError`; the import was corrected and the actual execution completed. This was not a project defect. No packages were installed, no tokenizer data was downloaded, no copied upstream source was changed, and PDFX was not modified.
