# CodeSurface v0.10.0 benchmarks

How much text does an agent receive when it knows a method name but has no file path?

CodeSurface and `rg -C3` both returned the target in 160 lookups. CodeSurface saved **130,382 output tokens (76.4%)** across those lookups. Without context lines, the savings fell to **8,028 tokens (18.4%)** across 145 lookups.

[Individual lookups](benchmarks/queries.csv) · [Run details and revisions](benchmarks/runs.json) · [Reproduction steps](#reproduce-the-results)

## Lookups by method name

Each tool received the same method name for each of 200 targets in eight projects. The sample contains 185 distinct combinations of project and method name. Some names refer to several declarations.

| Search | Targets found out of 200 | Targets both tools found | CodeSurface tokens | ripgrep tokens | Tokens saved |
|---|---:|---:|---:|---:|---:|
| CodeSurface `get_signature` | 173 | — | — | — | — |
| ripgrep with three context lines | 187 | 160 | 40,363 | 170,745 | 130,382 (76.4%) |
| ripgrep with matches only | 172 | 145 | 35,579 | 43,607 | 8,028 (18.4%) |

Each comparison includes only targets that both tools returned in one call. The percentage is `100 × (ripgrep tokens − CodeSurface tokens) / ripgrep tokens` for those targets.

![Output tokens saved with CodeSurface compared with ripgrep with three context lines, by project](docs/images/benchmark-tokens.png)

| Language | Both found the target | CodeSurface tokens | `rg -C3` tokens | Tokens saved |
|---|---:|---:|---:|---:|
| C# | 21 of 25 | 6,208 | 29,083 | 22,875 (78.7%) |
| C++ | 19 of 25 | 6,038 | 10,447 | 4,409 (42.2%) |
| Go | 19 of 25 | 4,984 | 13,199 | 8,215 (62.2%) |
| Java | 22 of 25 | 8,029 | 35,729 | 27,700 (77.5%) |
| JavaScript | 25 of 25 | 2,842 | 10,202 | 7,360 (72.1%) |
| Python | 19 of 25 | 2,714 | 8,656 | 5,942 (68.6%) |
| Rust | 19 of 25 | 7,245 | 55,865 | 48,620 (87.0%) |
| TypeScript | 16 of 25 | 2,303 | 7,564 | 5,261 (69.6%) |

CodeSurface returned fewer tokens in 141 of the 160 comparisons with context. The median was 128 tokens for CodeSurface and 442 for ripgrep.

Without context, CodeSurface returned fewer tokens in 66 of 145 comparisons. The median was 135 tokens for CodeSurface and 131 for ripgrep. A few large ripgrep results account for the lower CodeSurface total.

### What the tools returned

- CodeSurface received `get_signature(name=NAME)` over stdio. A result must contain the complete target record with its signature and source location. CodeSurface can return multiple records. In 25 of its 27 misses, the response indicated that it omitted additional matches.
- Ripgrep searched all files that the parser scanned, except files that CodeSurface classified as tests. The command was `rg --no-config --color=never --heading --sort path -n -F -w -- NAME FILES...`. The second run added `-C3`. The result must include every line of the indexed declaration under the correct file path.
- The runner counts all text in each response. This includes other matches. It uses `tiktoken 0.12.0` with `encode_ordinary` and `o200k_base`. The counts exclude prompts, tool arguments and protocol metadata.

The runner checks whether the target appears anywhere in the output. It does not ask a model to select a match. The results measure output size for one call per tool. They exclude retries and the cost of a complete conversation.

### When an agent needs the source

For example, which feature enables Tokio's `new_multi_thread` method? The search starts with the method name. The feature appears in an attribute above the declaration.

| Step | Result | Output tokens |
|---|---|---:|
| `get_signature("new_multi_thread")` | One signature at `runtime/builder.rs:245` | 77 |
| Read [lines 242 to 248](https://github.com/tokio-rs/tokio/blob/5f3296df77ad594779d1fe1a1583078ca9832daf/tokio/src/runtime/builder.rs#L242-L248) | The attribute specifies `rt-multi-thread` | 88 |
| **Lookup and read** | **Two calls** | **165** |
| **Project-wide ripgrep with `-C3`** | **One call with all matches and context** | **2,332** |

The two calls returned 2,167 fewer tokens in this example. The direct read uses the line number from the first call.

<details>
<summary>Reference measurements when the caller already knows the name, file or line range</summary>

These measurements use different inputs. They exclude the work to find those inputs. The savings chart above uses only the method name.

| Method | Known input | Text that the benchmark counts |
|---|---|---|
| MCP | Fully qualified name | Complete text from `get_signature` over stdio, with the path and any documentation |
| ripgrep | Method name and file | Standard output from `rg --no-config --color=never -n -F -w -C3 -- NAME FILE`, with line numbers and all matches |
| Direct read | File and indexed line range | Declaration with up to three lines on each side, without line numbers |
| Full file | File | Entire file, once per lookup |

### Totals for 25 lookups per project

The first four numeric columns show token totals. The last two columns count lookups.

| Language | MCP | ripgrep | Direct read | Full file | MCP shorter than ripgrep | Incomplete ripgrep ranges |
|---|---:|---:|---:|---:|---:|---:|
| C# | 1,737 | 8,071 | 1,461 | 103,792 | 20 | 0 |
| C++ | 1,544 | 13,485 | 1,592 | 174,642 | 23 | 1 |
| Go | 1,342 | 4,052 | 1,143 | 33,554 | 23 | 0 |
| Java | 1,857 | 8,436 | 1,162 | 94,330 | 21 | 0 |
| JavaScript | 1,595 | 1,941 | 1,139 | 11,137 | 16 | 0 |
| Python | 2,369 | 4,046 | 1,886 | 192,801 | 20 | 5 |
| Rust | 1,739 | 10,206 | 1,325 | 191,019 | 21 | 0 |
| TypeScript | 1,426 | 5,386 | 1,568 | 79,789 | 19 | 7 |
| All | 13,609 | 55,623 | 11,276 | 881,064 | 163 | 13 |

A common name can produce many matches. In the spdlog headers, ripgrep returned 7,936 tokens for `value`. The exact MCP lookup returned 44. This one search accounts for 14% of all ripgrep tokens.

Short files can favor a full read. In axios, the entire [`isCancel.js`](https://github.com/axios/axios/blob/b2cb45d5a533a5465c99559b16987e4d5fc08cbc/lib/cancel/isCancel.js) file took 23 tokens. The MCP response took 36.

The runner checks that ripgrep returns every line in the indexed declaration. In 13 cases, the three lines of context did not cover the full range. The totals include the original output without a second read. For the 187 complete ranges, CodeSurface returned fewer tokens in 157 cases.

</details>

## Index and lookup times

The test ran on December 28, 2026 UTC on an Apple M2 Pro with macOS 26.0 and Python 3.13.14. The [run details](benchmarks/runs.json) list the package versions. The original run at 22:42 UTC supplied the times and reference counts. A separate run at 23:18 UTC with the PyPI package supplied the method name comparisons.

![Median duration of a full index build and a one-file update in milliseconds](docs/images/benchmark-index.png)

- **Full index.** After one warm-up, the runner built five new in-memory indexes per project. The timer covered the file scan, parser and SQLite index. It excluded process startup and downloads.
- **One file change.** The runner appended a blank line to each sample file in turn. It timed one incremental update per change, then checked that the method record stayed the same. An update can also process files that re-export symbols.
- **Warm lookup by fully qualified name.** The runner started a separate MCP server per project and called `get_stats` once. It timed five passes over the 25 names in sequence. Each timer covered the client call and response over stdio. The runner counted output tokens only on the first pass.

![Distribution of 125 warm calls per project with median and 95th percentile markers](docs/images/benchmark-latency.png)

Times are in milliseconds. The table shows medians except for the last column. The chart script uses the nearest rank for the 95th percentile. Overall values use all samples.

| Language | Full index | One file change | Lookup | Lookup p95 |
|---|---:|---:|---:|---:|
| C# | 106.32 | 2.32 | 1.75 | 2.57 |
| C++ | 407.02 | 3.85 | 1.61 | 2.75 |
| Go | 41.91 | 1.31 | 1.57 | 2.29 |
| Java | 140.31 | 2.95 | 1.59 | 2.50 |
| JavaScript | 18.63 | 0.78 | 1.65 | 2.71 |
| Python | 88.55 | 3.16 | 1.60 | 2.76 |
| Rust | 334.29 | 11.20 | 1.59 | 2.34 |
| TypeScript | 79.28 | 57.36 | 1.57 | 2.25 |

## Projects and sample selection

Each link points to the exact source revision. The parser scans the specified directory with the default file filters. A file can produce zero or more API records.

| Language | Project | Source directory | Files scanned | Files with records | Records |
|---|---|---|---:|---:|---:|
| C# | [JamesNK/Newtonsoft.Json](https://github.com/JamesNK/Newtonsoft.Json/tree/0a2e291c0d9c0c7675d445703e51750363a549ef/Src/Newtonsoft.Json) | `Src/Newtonsoft.Json` | 233 | 216 | 1,842 |
| C++ | [gabime/spdlog](https://github.com/gabime/spdlog/tree/8e5613379f5140fefb0b60412fbf1f5406e7c7f8/include/spdlog) | `include/spdlog` | 105 | 88 | 2,881 |
| Go | [gin-gonic/gin](https://github.com/gin-gonic/gin/tree/75ccf94d605a05fe24817fc2f166f6f2959d5cea) | `.` | 53 | 34 | 474 |
| Java | [jhy/jsoup](https://github.com/jhy/jsoup/tree/7c56eb26c8cc772c5c3d0e052dc076a128173c85/src/main/java) | `src/main/java` | 70 | 62 | 1,131 |
| JavaScript | [axios/axios](https://github.com/axios/axios/tree/b2cb45d5a533a5465c99559b16987e4d5fc08cbc/lib) | `lib` | 59 | 58 | 102 |
| Python | [pydantic/pydantic](https://github.com/pydantic/pydantic/tree/df05e69a8a3fb37628a0e3a33518ca0425334bc9/pydantic) | `pydantic` | 103 | 83 | 2,006 |
| Rust | [tokio-rs/tokio](https://github.com/tokio-rs/tokio/tree/5f3296df77ad594779d1fe1a1583078ca9832daf/tokio/src) | `tokio/src` | 364 | 58 | 1,203 |
| TypeScript | [vuejs/core](https://github.com/vuejs/core/tree/6eb29d345aa73746207f80c89ee8b37ff7b949c9/packages/runtime-core/src) | `packages/runtime-core/src` | 65 | 65 | 1,371 |
| **Total** | | | **1,052** | **664** | **11,010** |

The runner sorts indexed methods by the SHA-256 digest of `file_path:fqn`. It takes the first eligible method from each file until it reaches 25 files per project. The selection excludes test files and requires a nonempty signature. The name must match `[A-Za-z_]\w*` and precede `(` or `<` in the indexed lines. The runner excludes the synthetic name `default`.

The targets come from the index. This sample cannot measure which methods the parser missed. The projects differ in size and structure, so these results cannot rank languages.

## Reproduce the results

Use Python 3.13 with `uv`, `curl` and ripgrep 16.0.0. Run the commands from the repository root.

1. Run the [benchmark](benchmarks/run.py) with the published release in an isolated environment.

   ```sh
   uv run --no-project --isolated --python 3.13 \
     --with codesurface==0.10.0 --with tiktoken==0.12.0 --with mcp==1.30.0 \
     --with tree-sitter==0.25.2 --with tree-sitter-rust==0.24.2 \
     --with tree-sitter-typescript==0.23.2 python benchmarks/run.py --out /tmp/codesurface-results
   ```

2. Compare `queries.csv` and `runs.json` in the output directory with the [recorded samples](benchmarks/). Expect time differences across runs.
3. To refresh the repository data from the local checkout, run the next command.

   ```sh
   uv run --python 3.13 --with tiktoken==0.12.0 python benchmarks/run.py
   ```

4. To rebuild the figures from the repository data, run the [chart script](benchmarks/charts.py).

   ```sh
   uv run --python 3.13 --with resvg-py==0.6.0 python benchmarks/charts.py
   ```

The benchmark downloads pinned source archives and the tokenizer vocabulary. It edits only temporary copies of project files. The chart script reads the saved data without a benchmark run.

## Earlier workflow study

The [original report](https://github.com/fuatcankoseoglu/codesurface/blob/v0.10.0/workflow-benchmark.md) and [blog post](https://fuatcankoseoglu.com/blog/reducing-llm-agent-hallucinations-through-constrained-api-retrieval) describe a different workload. The old report used character estimates and simulated searches. Its results do not provide a baseline for changes between releases.
