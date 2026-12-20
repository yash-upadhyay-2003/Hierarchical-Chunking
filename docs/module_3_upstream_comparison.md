# Extracted hierarchical chunker compared with upstream LlamaIndex

**Comparison status: COMPLETE**  
**Date:** 2026-12-17

## Method and scope

The original `hierarchical.py`, `sentence.py`, and `node_parser/text/utils.py` were loaded directly from the supplied `llama_index-main.zip` and executed. Their imports were satisfied by a small compatibility shim for LlamaIndex schema, parser interfaces, callbacks, and tokenizer access; the baseline sentence helper reproduced upstream's no-argument `PunktSentenceTokenizer()` behavior. The extracted public `chunk_text(...)` used the project adapter and installed English Punkt model.

Before execution, each vendored algorithm file was compared with the corresponding archive source after only the documented import-path replacements. All three matched. No package was installed, no network or tokenizer-data download was used, and no copied LlamaIndex parser or splitter source was modified.

Both sides used the same inputs and configuration: chunk sizes `[2048, 512, 128]`, overlap `20`, and tiktoken `cl100k_base`. The exact cache directory was set in the process environment. The harness normalized UUID relationships to node list indices before comparing parent-child structures.

**Scope limitation:** This executes the original algorithm files from the archive with compatibility shims; it does not import the complete LlamaIndex framework. Consequently, comparisons cover text splitting, hierarchy construction, relationships, and root/leaf selection for plain text. They do not establish equivalence for full-framework metadata behavior, callbacks, progress reporting, multimodal nodes, or other schema features.

## Representative input results

| Input | Input tokens | Original nodes / levels | Extracted nodes / levels | Chunk text equal | Parent-child topology | Roots / leaves |
|---|---:|---|---|---|---|---|
| Ordinary paragraphs | 20 | 3 / `1, 1, 1` | 3 / `1, 1, 1` | Yes | Equal | Equal |
| Multi-section text | 33 | 3 / `1, 1, 1` | 3 / `1, 1, 1` | Yes | Equal | Equal |
| Abbreviations and punctuation | 35 | 3 / `1, 1, 1` | 3 / `1, 1, 1` | Yes | Equal | Equal |
| Long recursive input (63 unique records) | 2,205 | 34 / `2, 6, 26` | 34 / `2, 6, 26` | **No** — 33 of 34 text values differ | Equal by normalized node indices | Equal: 2 roots, 26 leaves |

For the first three inputs, each input was below the smallest configured chunk size, so both implementations returned the same text at each generated level without recursive splitting. The long case contained `Dr.` abbreviations repeatedly and forced splitting at every configured size tier.

## Sentence-boundary behavior

For `Dr. Lee measured 3.14 units. Prof. Chen asked, "Is the result valid?" Yes! The sample was reviewed at 10:30 a.m.` the helpers returned:

| Source | Actual sentence pieces |
|---|---|
| Original archive helper | `Dr. ` · `Lee measured 3.14 units. ` · `Prof. ` · `Chen asked, "Is the result valid?" ` · `Yes! ` · `The sample was reviewed at 10:30 a.m.` |
| Extracted project helper | `Dr. Lee measured 3.14 units. ` · `Prof. Chen asked, "Is the result valid?" ` · `Yes! ` · `The sample was reviewed at 10:30 a.m.` |

The source of this difference is the local NLTK compatibility adapter. Upstream's `GlobalsHelper` constructs `PunktSentenceTokenizer()` without trained parameters. The extracted project was corrected during default testing to use `PunktTokenizer("english")` and its installed `punkt_tab` resource, which recognizes these abbreviations.

The short abbreviation input did not exceed any configured size, so the final chunk text still matched. The difference becomes observable in the long case: different sentence units change where the sentence-aware merge closes chunks.

## Long-input token and overlap comparison

There were 2 roots, 6 level-one chunks, and 26 leaves in each implementation. Both kept every node within its level's configured limit, and both returned the same normalized parent/child signature, root indices, and leaf indices.

| Level | Limit | Upstream nodes; token min–max; token sum | Extracted nodes; token min–max; token sum |
|---:|---:|---:|---:|
| 0 | 2048 | 2; 473–1748; 2,221 | 2; 428–1785; 2,213 |
| 1 | 512 | 6; 68–473; 2,289 | 6; 59–447; 2,270 |
| 2 | 128 | 26; 68–107; 2,546 | 26; 53–111; 2,540 |

Each implementation had **25** adjacent sibling pairs with measurable text overlap. With the same tiktoken counter, detected overlap ranged from **8 to 17 tokens** for both; summed detected overlap was 341 tokens upstream and 335 extracted. Whole-sentence overlap is constrained by sentence boundaries, so the configured 20-token overlap is an upper target rather than an exact amount.

An example first root had 1,748 tokens upstream and 1,785 extracted; the second root had 473 upstream and 428 extracted. These values show boundary movement while all chunks remain within their 2,048-token limit.

## Relationship and retrieval comparison

- Parent/child signatures were equal for all four inputs after mapping random IDs to node-list indices.
- Root retrieval matched for every input; the long case returned the same 2 root indices.
- Leaf retrieval matched for every input; the long case returned the same 26 leaf indices.
- Node ordering and level counts matched for every input.
- The source and extracted node IDs are independently generated UUIDs, so literal IDs are not expected to match. Parent and child references were compared structurally, not by UUID string.

## Origin of differences

| Area | Finding |
|---|---|
| Import-path adaptations | No observed behavior difference. The three copied algorithm files exactly match the archive after import-only rewrites. |
| Local NLTK adapter | Causes the observed sentence-boundary and long-input chunk-text differences: trained English `PunktTokenizer("english")` versus upstream's untrained `PunktSentenceTokenizer()`. |
| Local tiktoken adapter | Both used `cl100k_base`; token counts for identical chunk text match. Cache/global-tokenizer management differs from full LlamaIndex, but no tokenization difference was observed. |
| Local schema/interface adapters | Parent/child, ordering, root, and leaf behavior matched in these text-only cases. Full metadata, callback, ID payload, and multimodal behavior were outside this shimmed comparison. |
| Upstream chunking algorithm | Recursive levels, size limits, overlap behavior, ordering, and relationship topology matched. The boundary differences follow the distinct NLTK tokenizer configuration rather than a change to the parser or splitter source. |

## Final assessment

The extracted **parser and splitter algorithms are source-equivalent** to the supplied upstream files after import redirects. The tested hierarchy topology, level counts, parent-child relationships, root/leaf retrieval, token-size limits, and overlap range were equivalent. The project is **not byte-for-byte behavior-equivalent under default sentence splitting**: its local adapter uses trained English Punkt data, while the original helper uses an untrained Punkt instance. This intentional adapter difference preserves sentence-aware chunking while improving abbreviation handling; on the long input it changes chunk boundaries and per-node token counts.

No full-framework equivalence is claimed. No PDF testing, section-aware chunking, or Module 3 work was started.
