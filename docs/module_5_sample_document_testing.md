# Sample document testing

**Status: COMPLETE**  
**Date:** 2026-12-17

## Scope and environment

Four text fixtures in `sample_documents/` were sent through the public `chunk_text(text)` API without configuration overrides:

| Fixture | Purpose | Input characters | Input tokens (`cl100k_base`) |
|---|---|---:|---:|
| [`short.txt`](../sample_documents/short.txt) | Short field note with abbreviations, a decimal and punctuation | 349 | 82 |
| [`medium.txt`](../sample_documents/medium.txt) | Multi-section service reliability review | 1,390 | 255 |
| [`long_technical.txt`](../sample_documents/long_technical.txt) | Long operational guide exercising recursive splitting | 18,404 | 3,371 |
| [`structured.txt`](../sample_documents/structured.txt) | Headings, paragraphs, checklist bullets, numbered steps, abbreviations and punctuation | 1,749 | 350 |

Default settings: chunk sizes `[2048, 512, 128]`, overlap `20`, project-default NLTK sentence splitting and tiktoken `cl100k_base`. The execution used Python 3.15.2, NLTK 3.10.4 and tiktoken 0.14.0, with `TIKTOKEN_CACHE_DIR` set to the previously located local cache. No packages or tokenizer data were installed or downloaded for this task.

## Actual node counts

| Fixture | Nodes by hierarchy level (0 / 1 / 2) | Total | Roots | Leaves | Token counts by level |
|---|---|---:|---:|---:|---|
| short | 1 / 1 / 1 | 3 | 1 | 1 | 82; 82; 82 |
| medium | 1 / 1 / 3 | 5 | 1 | 3 | 255; 255; 62–114 (sum 286) |
| long technical | 2 / 8 / 36 | 46 | 2 | 36 | 1,418–1,972 (sum 3,390); 71–496 (sum 3,441); 53–126 (sum 3,789) |
| structured | 1 / 1 / 4 | 6 | 1 | 4 | 350; 350; 28–119 (sum 369) |

The per-level token sums can exceed the input token count because sibling chunks overlap. The short document is smaller than every configured size, so all three levels contain the complete text. For longer inputs, parent nodes cover broader spans and their children subdivide those spans.

## Representative output inspection

The short root begins: “# Field Service Note … At 09:15, Dr. Rao inspected the north pump … The reading was 3.14 mm/s …”. At 82 tokens it is below the 128-token leaf target, so the root, middle node and leaf repeat that same text. This is expected from the upstream hierarchical parser for an input that does not require splitting; it is a small-document duplication characteristic, not a loss of content.

For the long guide, the first root node began with “# Regional Telemetry Ingestion Service — Operations and Reliability Guide” and “## 1. Gateway admission …”. It contained 1,972 tokens. Its recorded first child, ID `c5c5e6a3-7bf7-4bab-a11c-bc68a2063fa0`, referenced root `9791d992-62c6-4f62-b916-af845b4f3c06`, had five children and 481 tokens. A representative leaf, ID `154416e0-385d-4e18-ae16-681ba5c31480`, referenced that child and contained 122 tokens. This reflects progressively narrower text spans while preserving the parent context through relationships.

The structured fixture produced one root, one intermediate node and four leaves. Its source includes the headings “## Purpose”, “## Before deployment” and “## Rollout sequence”, plus checklist and numbered items. The default sentence-based splitter treats this as text; it does not provide special semantic handling for headings or list structure.

## Relationships, ordering and content preservation

The actual output inspection checked unique node IDs, that each parent and child reference resolved, reciprocal parent/child links, absence of duplicate child references, reachability from roots, and depth ordering. All four runs had zero relationship issues and zero orphaned nodes. Root-to-leaf traversal returned 1, 3, 36 and 4 leaves respectively, matching the counts above.

Content was checked by reconstructing each input and each parent span from its ordered child text while accounting for overlap. All four inputs reconstructed at word-sequence granularity; each generated parent also reconstructed from its children. These checks establish preservation of the observed text sequence after overlap deduplication and whitespace normalization. They do not establish byte-for-byte preservation of original whitespace or formatting.

Sibling overlap was measured as the common tokenized suffix/prefix between adjacent chunks at the same parent. Observations:

| Fixture | Adjacent sibling pairs with overlap | Observed overlap (tokens) |
|---|---:|---|
| short | 0 | none; only one node at each level |
| medium | 2 | 18 and 13 |
| long technical | 25 | 10–20; maximum 20 |
| structured | 2 | 2 and 17 |

Overlap varies below the configured 20-token maximum because splitting occurs at sentence boundaries. The long sample reached the configured maximum.

## Serialization

The package does not expose a dedicated serialization API. For this check, the returned flat node list was projected to JSON records containing node ID, text, token count, hierarchy level, parent ID and child IDs. The JSON was parsed back and checked for unique IDs and valid relationship references. All four round-trips passed, so the relationship graph remained understandable in the serialized representation. Consumers must retain the explicit ID references; a nested tree export is not provided by this package.

## Defects, fixes and limitations

No confirmed chunker defect was found, so no implementation code was changed. A one-off token-count helper used immediately after creating the long fixture initially ran without the cache environment variable and hit a DNS/cache lookup error. The actual project runs then used the known local cache successfully; no network retry or download was made, and this was not a `chunk_text` failure.

Observed limitations:

- Inputs below the configured sizes repeat their text at multiple levels.
- The hierarchy is based on size-driven recursive text splitting, not document semantics. Headings, lists and paragraphs are not represented as typed structural units.
- Sentence-boundary splitting can produce chunk sizes below the configured target, and overlap can be less than the configured maximum.
- The JSON serialization check used a test projection because the package has no public serializer; downstream users need to preserve and validate relationship IDs themselves.
- Preservation was verified at word-sequence granularity after overlap handling, not at exact whitespace or byte level.

## Final assessment

All four representative text documents completed through the default public API. The observed hierarchy was connected, ordered and traversable; parent/child text coverage and overlap checks passed, and JSON relationship references survived round-trip. No confirmed defect required a fix. This completes sample text-document testing only; no PDF extraction or PDFX integration was performed.
