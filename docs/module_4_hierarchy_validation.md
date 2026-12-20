# Hierarchy and edge-case validation

**Status: COMPLETE**  
**Date:** 2026-12-17

## Environment and test suite

- Python: `C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\python.exe`, version **3.15.2**.
- NLTK: **3.10.4**, installed `punkt_tab` resource.
- tiktoken: **0.14.0**, encoding **`cl100k_base`**.
- `TIKTOKEN_CACHE_DIR` was set to the located cache directory for each process. No package install or data download was performed.
- Existing focused suite: `python.exe -m pytest -q` → **8 passed in 0.17 seconds**. Those tests retain their existing injected functions; all validation below separately used the public API with default NLTK/tiktoken behavior.

## Hierarchy configuration runs

All three configurations used the same **924-token** unique-record input and overlap **8**. The API returned successfully in each case.

| Levels | Chunk sizes | Actual nodes per level | Total | Roots | Leaves | Structural checks |
|---:|---|---|---:|---:|---:|---|
| 2 | `[256, 64]` | `5, 21` | 26 | 5 | 21 | PASS |
| 3 | `[256, 128, 32]` | `5, 11, 45` | 61 | 5 | 45 | PASS |
| 4 | `[256, 128, 64, 32]` | `5, 11, 24, 51` | 91 | 5 | 51 | PASS |

For all configurations, each node ID was unique, every child and parent ID resolved, parent-child links were reciprocal, child references were unique, no cycles were found, and every node was reachable from a root. Flat node order matched increasing hierarchy depth. There were no token-limit violations. Root and leaf helper results matched nodes identified from their relationship fields.

## Content coverage, boundaries, and overlap

For each parent with children, I concatenated the ordered child word sequences while removing their shared overlap and compared the result with the parent's word sequence. There were **zero reconstruction failures** in these inputs:

- 63-record recursive input: **63 nodes**, zero failures.
- Long paragraph: **175 nodes**, zero failures.
- Long unpunctuated sentence: **83 nodes**, zero failures.
- Abbreviation and punctuation sample: **4 nodes**, zero failures.

For chunk size 16 and overlap 0, the actual tiktoken counts and outputs were:

| Input tokens | Output chunk tokens | Result |
|---:|---|---|
| 15 | `[15]` | One chunk below the limit |
| 16 | `[16]` | One chunk exactly at the limit |
| 17 | `[16, 1]` | Split at the configured limit |

For a distinct 600-token input with chunk size 128 and overlap 8, the API produced 7 chunks. All 6 adjacent pairs had detected overlap of **5 tokens**, within the configured maximum.

## Edge-case outputs

The following inputs used `[128, 64]` and overlap 8 unless specified otherwise.

| Case | Input | Nodes / levels | Root/leaf | Result |
|---|---|---|---|---|
| Empty | `""` | 2 nodes, `1, 1`; both texts empty | 1 / 1 | PASS; terminates |
| Whitespace-only | spaces, tabs, and line breaks | 0 nodes | 0 / 0 | PASS; whitespace-only input is discarded |
| Short text | `A short plain sentence.` (5 tokens) | 2 nodes, `1, 1`; text repeated at both levels | 1 / 1 | PASS |
| Long paragraph | 1,680 tokens, no paragraph breaks | 55 nodes, `14, 41` | 14 / 41 | PASS; maximum node sizes stayed within limits |
| Abbreviations and punctuation | `Dr. Ng measured 3.14 units. Prof. Lee checked at 9:30 a.m.; are the results correct? Yes! Absolutely.` (31 tokens) | 2 nodes, `1, 1` | 1 / 1 | PASS |
| Long sentence | 800-token unpunctuated sentence | 27 nodes, `7, 20` | 7 / 20 | PASS; recursive fallback terminates |

The actual sentence helper split the abbreviation sample as:

```text
["Dr. Ng measured 3.14 units. ",
 "Prof. Lee checked at 9:30 a.m.; are the results correct? ",
 "Yes!"]
```

## Failures, fixes, and limitations

- **Failures:** None in this validation run.
- **Fixes made:** None. The copied parser and splitter were not changed.
- With leaf chunk sizes of 32 or 16, upstream `SentenceSplitter` emitted its informational warning that metadata length is close to the chunk size and resulting chunks are under 50 tokens. The tests still completed and all configured token limits held.
- Empty input produces an empty-text node at each configured level. Whitespace-only input produces no nodes because the splitter removes whitespace-only chunks. These are the observed behaviors.
- Hierarchical levels intentionally repeat text across parents and descendants; this is expected. The checks target duplicate node IDs/references and parent-local coverage, not global uniqueness of chunk text.
- No PDF extraction, sample-document benchmarking, upstream comparison, or PDFX modification occurred.

## Final results

**PASS:** 2-, 3-, and 4-level generation; relationship integrity; root/leaf retrieval; ordering and reachability; token limits; overlap bounds; below/at/above-size boundaries; empty, whitespace-only, short, paragraph, abbreviation/punctuation, and long-sentence inputs; termination; existing focused suite.

Module 3 validation is complete. No further module was started.
