<!-- mcp-name: io.github.fuatcankoseoglu/codesurface -->

# codesurface

[![PyPI Version](https://img.shields.io/pypi/v/codesurface.svg)](https://pypi.org/project/codesurface/)
[![PyPI Downloads](https://img.shields.io/pypi/dm/codesurface.svg)](https://pypi.org/project/codesurface/)
[![MCP Registry](https://img.shields.io/badge/MCP-Registry-green)](https://registry.modelcontextprotocol.io/?q=codesurface)
[![GitHub Stars](https://img.shields.io/github/stars/fuatcankoseoglu/codesurface)](https://github.com/fuatcankoseoglu/codesurface)
[![GitHub Last Commit](https://img.shields.io/github/last-commit/fuatcankoseoglu/codesurface)](https://github.com/fuatcankoseoglu/codesurface)
[![Release workflow](https://github.com/fuatcankoseoglu/codesurface/actions/workflows/publish.yml/badge.svg)](https://github.com/fuatcankoseoglu/codesurface/actions/workflows/publish.yml)
[![Languages: C#, C++, Go, Java, JavaScript, Python, Rust, TypeScript](https://img.shields.io/badge/languages-C%23%20%7C%20C%2B%2B%20%7C%20Go%20%7C%20Java%20%7C%20JS%20%7C%20Python%20%7C%20Rust%20%7C%20TS-blueviolet)](#supported-languages)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![Benchmarks for 200 lookups](https://img.shields.io/badge/benchmarks-200%20lookups-007966)](#benchmarks)

**CodeSurface indexes the public API of a codebase and serves it through five MCP tools.**

An MCP client can look up a signature, list the members of a type, or find a declaration by keyword. Results include source paths and line numbers.

## Supported languages

CodeSurface detects all supported languages in a project. The optional `--language` flag selects one parser.

| Language | File extensions | `--language` |
|---|---|---|
| C# | `.cs` | `csharp` |
| C++ headers | `.h`, `.hpp`, `.hxx`, `.h++` | `cpp` |
| Go | `.go` | `go` |
| Java | `.java` | `java` |
| [JavaScript](#javascript-and-typescript) | `.js`, `.jsx`, `.mjs`, `.cjs` | `typescript` |
| Python | `.py` | `python` |
| [Rust](#rust) | `.rs` | `rust` |
| [TypeScript](#javascript-and-typescript) | `.ts`, `.tsx` | `typescript` |

## Quick Start

Add to your `.mcp.json`:

```json
{
  "mcpServers": {
    "codesurface": {
      "command": "uvx",
      "args": ["codesurface", "--project", "/path/to/your/src"]
    }
  }
}
```

Set `--project` to the project root or a source directory.

Restart your AI tool and ask: *"What methods does MyService have?"*

## CLAUDE.md Snippet

Add this to your project's `CLAUDE.md` (or equivalent instructions file). **This step is important.** Without it, the AI has the tools but won't know when to reach for them.

````markdown
## Codebase API Lookup (codesurface MCP)

Use codesurface MCP tools BEFORE Grep, Glob, Read, or Task (subagents) to find a class, method, or field declaration. This applies to you AND any subagents you spawn.

The index has declarations only. Use Grep or the type checker for usages. Use Grep for function bodies, comments, strings, data files, and tests.

| Tool | Use when | Example |
|------|----------|---------|
| `search` | Find APIs by keyword | `search("MergeService")` |
| `get_signature` | Need exact signature | `get_signature("TryMerge")` |
| `get_class` | List the public members of a type | `get_class("crate::store::Entry")` |
| `get_stats` | Codebase overview | `get_stats()` |

Every result includes file path + line numbers. Use them for targeted reads:
- `File: Service.cs:32` → `Read("Service.cs", offset=32, limit=15)`
- `File: Converter.java:504-506` → `Read("Converter.java", offset=504, limit=10)`

Never read a full file when you have a line number.
````

## Tools

In Claude Code, `search`, `get_signature`, and `get_class` load at startup. To defer them, change the [tool search settings](https://code.claude.com/docs/en/mcp#configure-tool-search).

| Tool | Purpose | Example |
|------|---------|---------|
| `search` | Find APIs by keyword | "MergeService", "BlastBoard", "GridCoord" |
| `get_signature` | Signature by name or fully qualified path | `get_signature("crate::store::Entry::read")` |
| `get_class` | Public members of a class, struct, enum, interface, or trait | `get_class("BlastBoardModel")` |
| `get_stats` | Overview of indexed codebase | File count, record counts, namespace breakdown |
| `reindex` | Incremental index update (mtime-based) | Updates changed files and their re-exports. A query miss can also trigger an update. |

`search`, `get_signature`, and `get_class` accept two optional filters:

- `file_path`: scope results to a directory prefix or exact file (e.g. `"src/services/"` or `"src/services/MergeService.ts"`)
- `include_tests`: include test files in results (default `false`). Detects `__tests__/`, `tests/`, `test/`, `*.test.*`, `*.spec.*`, `*_test.*`, `test_*`

## Rust

CodeSurface reads Rust source files with Tree-sitter. It requires neither Cargo nor `rustc`. It skips the `target/` directory by default.

- The index includes public functions, structs, enums, traits, type aliases, constants, and static variables.
- Type lookups include public fields, enum variants, and associated items from `impl` blocks.
- Signatures retain generics, return types, and `where` clauses. The first Rustdoc paragraph supplies the summary.
- Local `pub use` paths support aliases, groups, and wildcards. A re-export points to the line of its `pub use` declaration.

For example, a crate can define this type in `src/lib.rs`.

```rust
pub mod store {
    pub struct Entry {
        pub id: u32,
    }

    impl Entry {
        /// Return the entry ID.
        pub fn read(&self) -> u32 {
            self.id
        }
    }
}
```

`get_class("crate::store::Entry")` lists the field and the method. `get_signature("crate::store::Entry::read")` returns `pub fn read(&self) -> u32` and its Rustdoc summary.

The parser follows standard Rust module paths. It excludes restricted items such as `pub(crate)`. It does not expand macros, evaluate `cfg` conditions, or resolve external crates.

## JavaScript and TypeScript

The `typescript` parser handles both languages. It reads static exports without JavaScript execution.

- It indexes ES module exports, default exports, and aliases such as `export { add as sum }`.
- It reads CommonJS assignments to `module.exports` and `exports.name`, including object literals.
- It treats `x => x * 2` as a function. JSDoc `@param` and `@returns` types fill gaps in signatures. Explicit TypeScript types take precedence.

Barrel files re-export names from other files. CodeSurface follows relative paths to indexed files for named re-exports and `export *`. It skips package imports and dynamic export names.

For example, `index.js` can contain `export { add as sum } from './math.js'`. The query `get_signature("sum", file_path="index.js")` returns the signature under the alias and the line of the re-export.

## Line numbers for targeted reads

Each record includes the first and last lines of the declaration in `line_start` and `line_end`. Line numbers start at 1.

For example, which feature enables Tokio's `new_multi_thread` method? An agent can call `get_signature("new_multi_thread")` to get the signature and the location, `runtime/builder.rs:245`.

The agent can then read [seven lines around the declaration](https://github.com/tokio-rs/tokio/blob/5f3296df77ad594779d1fe1a1583078ca9832daf/tokio/src/runtime/builder.rs#L242-L248) to find the `rt-multi-thread` feature.

```sh
sed -n '242,248p' tokio/src/runtime/builder.rs
```

The lookup returned 77 tokens. The read added 88, for **165 tokens** in total. A project-wide ripgrep search with three lines of context returned **2,332 tokens**.

## Benchmarks

CodeSurface v0.10.0 returned **76.4% fewer output tokens** than `rg -C3` across 160 lookups where both tools returned the target declaration. Both tools started with just the method name.

| ripgrep output | Both found the target | CodeSurface tokens | ripgrep tokens | Tokens saved |
|---|---:|---:|---:|---:|
| Matches with three lines of context | 160 of 200 | 40,363 | 170,745 | **130,382 (76.4%)** |
| Matches only | 145 of 200 | 35,579 | 43,607 | **8,028 (18.4%)** |

![Output tokens saved per project compared with ripgrep with three lines of context, from 42.2% to 87.0%](https://raw.githubusercontent.com/fuatcankoseoglu/codesurface/master/docs/images/benchmark-tokens.png)

Across all 200 attempts, CodeSurface returned the target 173 times. Ripgrep returned it 187 times with context and 172 times without context. For common names, `get_signature` can limit the response to ten matches.

The benchmark counts output text with `o200k_base`. It excludes retries and protocol metadata.

### Index and lookup times

CodeSurface scanned **1,052 files** and indexed **11,010 records**. On an Apple M2 Pro, 1,000 warm lookups by fully qualified name took **1.60 ms** at the median. The 95th percentile was **2.56 ms**.

![Median full index time and time after one file change across eight projects](https://raw.githubusercontent.com/fuatcankoseoglu/codesurface/master/docs/images/benchmark-index.png)

[Benchmark report and instructions](https://github.com/fuatcankoseoglu/codesurface/blob/master/workflow-benchmark.md) · [Raw measurements](https://github.com/fuatcankoseoglu/codesurface/blob/master/benchmarks/queries.csv)

## Filtering What Gets Indexed

By default, codesurface skips common vendored, build, and VCS directories: `node_modules`, `vendor`, `bin`, `obj`, `dist`, `build`, `target`, `.git`, `.venv`, `__pycache__`, and a few dozen others. Git worktrees and submodules are also skipped.

To exclude additional paths:

**Project-level (committed):** create a `.codesurfaceignore` file at your project root with one glob per line.

```
generated/**
docs/**
**/*.pb.go
```

**Per-instance (CLI):** pass `--exclude` with comma-separated globs.

```json
{
  "command": "uvx",
  "args": ["codesurface", "--project", "src", "--exclude", "generated/**,vendor/**"]
}
```

Other indexing flags:

- `--include-submodules`: index git submodules (skipped by default)
- `--language <name>`: pin to a single parser (e.g. `--language cpp`) instead of auto-detecting

## Multiple Projects

Each `--project` flag indexes one directory. To index multiple codebases, run separate instances with different server names:

```json
{
  "mcpServers": {
    "codesurface-backend": {
      "command": "uvx",
      "args": ["codesurface", "--project", "/path/to/backend/src"]
    },
    "codesurface-frontend": {
      "command": "uvx",
      "args": ["codesurface", "--project", "/path/to/frontend/src"]
    }
  }
}
```

Each instance gets its own in-memory index and tools. The AI agent sees both and can query across projects.

## Setup Details

<details>
<summary>Alternative installation methods</summary>

**Using pip install:**
```bash
pip install codesurface
```
```json
{
  "mcpServers": {
    "codesurface": {
      "command": "codesurface",
      "args": ["--project", "/path/to/your/src"]
    }
  }
}
```

</details>

<details>
<summary>Project structure</summary>

```
codesurface/
├── src/codesurface/
│   ├── server.py           # MCP server with 5 tools
│   ├── db.py               # SQLite + FTS5 database layer
│   ├── filters.py          # PathFilter (default exclusions, .codesurfaceignore, --exclude)
│   └── parsers/
│       ├── base.py         # BaseParser ABC
│       ├── cpp.py          # C++ header parser
│       ├── csharp.py       # C# parser
│       ├── exports.py      # Shared logic for named and wildcard exports
│       ├── go.py           # Go parser
│       ├── java.py         # Java parser
│       ├── js_exports.py   # JavaScript and TypeScript re-exports
│       ├── python_parser.py # Python parser
│       ├── rust.py         # Rust parser
│       └── typescript.py   # TypeScript/JavaScript parser
├── pyproject.toml
└── README.md
```

</details>

<details>
<summary>Troubleshooting</summary>

**"No codebase indexed"**
- Check that the `--project` directory contains [supported source files](#supported-languages).
- The server indexes at startup. Check stderr for `[codesurface] scanning N files...` and `[codesurface] done:` lines

**Server won't start**
- Check Python version: `python --version` (needs 3.10+)
- Check `mcp[cli]` is installed: `pip install mcp[cli]`

**Stale results after editing source files**
- The index auto-refreshes on query misses. If you add a new class and query it, the server reindexes and retries automatically
- You can also call `reindex()` manually to force an incremental update

</details>

---

## Contact

fuatcankoseoglu@gmail.com

## License

[MIT](LICENSE)
