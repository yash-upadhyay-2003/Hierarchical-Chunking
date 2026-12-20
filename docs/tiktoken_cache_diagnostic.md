# Tiktoken cache discrepancy diagnostic

**Date:** 2026-12-17  
**Scope:** Read-only inspection; no tiktoken initialization, network retry, file changes outside documentation, or cache modification was performed.

## Interpreter identity

- The project execution environment reports `sys.executable` as `C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\python.exe`, Python **3.15.2**.
- The available PowerShell terminal history shows the successful command was run through `py -3.15`. Its pip output identifies scripts under `C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\Scripts` and shows pip's corresponding `...\pythoncore-3.15-64\python.exe -m pip ...` command. This identifies the same Python installation path, but the successful tiktoken command did not print `sys.executable`; an exact runtime-path confirmation from that process is not present in the captured output.

## Cache selection and project environment

The installed `tiktoken 0.14.0` source at `...\site-packages\tiktoken\load.py` selects its cache as follows:

1. `TIKTOKEN_CACHE_DIR`, if set.
2. Otherwise `DATA_GYM_CACHE_DIR`, if set.
3. Otherwise `os.path.join(tempfile.gettempdir(), "data-gym-cache")`.

The cache filename is the SHA-1 of the encoding data URL. For `cl100k_base`, URL `https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken`, the key is:

`9b5ad71b2ce5302211f9c61530b329a4922fc6a`

The project Python process reported both cache variables unset. Its actual `tempfile.gettempdir()` was an execution-scoped Codex sandbox temp directory. The correctly resolved cache path for that execution was:

`C:\Users\25375\AppData\Local\Packages\openai.codex_2p2nqsd0c76g0\AC\#!sandbox.{1d01fa1c-3d08-4489-9848-64a7fe3fedb7}\Temp\data-gym-cache\9b5ad71b2ce5302211f9c61530b329a4922fc6a`

That file was **not present**. The sandbox temp path was observed to vary between execution calls. Also, an earlier Module 2 cache check omitted tiktoken's `data-gym-cache` subdirectory; this diagnostic corrects that path construction. The correctly constructed cache file is still absent in the measured project execution environment.

## PowerShell environment: evidence limits

The captured successful PowerShell output proves `tiktoken.get_encoding("cl100k_base")` returned an encoding named `cl100k_base`, and that it counted the supplied text as 8 tokens. It does **not** show:

- `sys.executable` from that successful process;
- that process's `TIKTOKEN_CACHE_DIR` or `DATA_GYM_CACHE_DIR` values;
- its `tempfile.gettempdir()` or resolved default cache directory;
- whether the success used an existing cache file or fetched the data during that command.

Therefore, the exact PowerShell cache directory and the physical cache file's existence cannot be established from the available execution record. I did not guess a user-temp path or search candidate directories. The prior project execution's DNS failure is consistent with an uncached sandbox, but it does not prove which path the successful PowerShell process used.

## Finding and recommended resolution

The project and successful command use the same **identified Python installation path** to the best of the available execution evidence. A Python executable does not determine tiktoken's cache location by itself: the cache environment variables and `tempfile.gettempdir()` do. In the project process, both variables are unset and tiktoken falls back to a per-execution sandbox temp directory; this explains why the project process did not find the encoding there. The successful PowerShell process's cache settings are not in the captured output, so it is not possible to establish that both processes can access the same existing cache or to configure the project safely yet.

Recommended next step: in the successful PowerShell session, print `sys.executable`, `TIKTOKEN_CACHE_DIR`, `DATA_GYM_CACHE_DIR`, `tempfile.gettempdir()`, and the computed `<cache directory>\\9b5ad71b2ce5302211f9c61530b329a4922fc6a` existence/size. If that confirms a persistent cache directory accessible to the project, set `TIKTOKEN_CACHE_DIR` for the project's Python process to the **directory containing that hash-named file**. This changes only runtime cache configuration and does not require modifying the chunking implementation. No such setting was applied because the successful process's actual cache path is currently unknown.

## Summary

| Item | Finding |
|---|---|
| Project interpreter | `C:\Users\25375\AppData\Local\Python\pythoncore-3.15-64\python.exe`, Python 3.15.2 |
| Successful PowerShell interpreter | Same install path indicated by captured pip output; `sys.executable` not directly captured |
| Project `TIKTOKEN_CACHE_DIR` | Unset |
| Project `DATA_GYM_CACHE_DIR` | Unset |
| Project default cache directory | Measured sandbox `tempfile.gettempdir()` + `data-gym-cache` |
| `cl100k_base` cache file in that directory | Absent |
| PowerShell cache variables/directory/file | Not recorded; cannot confirm shared access or cache hit |
| Project cache configured to existing cache | No; actual shared cache path is not evidenced |
