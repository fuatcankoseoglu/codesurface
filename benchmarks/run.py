"""Measure CodeSurface output, index time, and warm MCP calls on pinned source trees."""

import argparse
import asyncio
import contextlib
import csv
import hashlib
import io
import json
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

import tiktoken
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from codesurface import db, server
from codesurface.filters import PathFilter

PROJECTS = [
    (
        "C#",
        "csharp",
        "JamesNK/Newtonsoft.Json",
        "Src/Newtonsoft.Json",
        "0a2e291c0d9c0c7675d445703e51750363a549ef",
    ),
    ("C++", "cpp", "gabime/spdlog", "include/spdlog", "8e5613379f5140fefb0b60412fbf1f5406e7c7f8"),
    ("Go", "go", "gin-gonic/gin", ".", "75ccf94d605a05fe24817fc2f166f6f2959d5cea"),
    ("Java", "java", "jhy/jsoup", "src/main/java", "7c56eb26c8cc772c5c3d0e052dc076a128173c85"),
    ("JavaScript", "typescript", "axios/axios", "lib", "b2cb45d5a533a5465c99559b16987e4d5fc08cbc"),
    ("Python", "python", "pydantic/pydantic", "pydantic", "df05e69a8a3fb37628a0e3a33518ca0425334bc9"),
    ("Rust", "rust", "tokio-rs/tokio", "tokio/src", "5f3296df77ad594779d1fe1a1583078ca9832daf"),
    (
        "TypeScript",
        "typescript",
        "vuejs/core",
        "packages/runtime-core/src",
        "6eb29d345aa73746207f80c89ee8b37ff7b949c9",
    ),
]
SAMPLE_SIZE = 25
REPEATS = 5
ENCODING = tiktoken.get_encoding("o200k_base")


def source_tree(directory, repo, revision, scope):
    archive = directory / "source.tar.gz"
    url = f"https://codeload.github.com/{repo}/tar.gz/{revision}"
    subprocess.run(["curl", "-fsSL", "--retry", "2", "-o", archive, url], check=True)
    with tarfile.open(archive) as tar:
        tar.extractall(directory, members=(m for m in tar if m.isfile()), filter="data")
    return (directory / f"{repo.split('/')[-1]}-{revision}" / scope).resolve(strict=True)


def build_index(root, parser):
    server._language = parser
    server._path_filter = PathFilter(root)
    times = []
    for attempt in range(REPEATS + 1):
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            start = perf_counter_ns()
            server._index_full(root, parser)
            elapsed = perf_counter_ns() - start
        if "failed to parse" in log.getvalue():
            raise RuntimeError(log.getvalue())
        if attempt:
            times.append(elapsed)
        if attempt < REPEATS:
            server._conn.close()
    stats = db.get_stats(server._conn)
    return {
        "scanned": len(server._file_mtimes),
        "files": stats["files"],
        "records": stats["total"],
        "full_index_ns": times,
    }


def sample(root):
    def rank(row):
        return hashlib.sha256(f"{row['file_path']}:{row['fqn']}".encode()).digest()

    rows = server._conn.execute(
        "SELECT * FROM api_records WHERE member_type = 'method' AND signature != ''"
    )
    chosen = {}
    for row in sorted(rows, key=rank):
        path, name = row["file_path"], row["member_name"]
        if path in chosen or server._is_test_file(path):
            continue
        if name == "default" or not re.fullmatch(r"[A-Za-z_]\w*", name):
            continue
        lines = (root / path).read_bytes().decode().splitlines(keepends=True)
        first, last = row["line_start"], row["line_end"]
        if not 1 <= first <= last <= len(lines):
            continue
        declaration = "".join(lines[first - 1 : last])
        if not re.search(rf"\b{name}\s*[(<]", declaration):
            continue
        chosen[path] = dict(row)
        if len(chosen) == SAMPLE_SIZE:
            return list(chosen.values())
    raise ValueError(f"Only {len(chosen)} eligible files in {root}")


def tokens(text):
    return len(ENCODING.encode_ordinary(text))


def search_project(root, files, row):
    args = ["rg", "--no-config", "--color=never", "--heading", "--sort", "path", "-n", "-F", "-w"]
    results = {}
    for key, options in (("rg_lines", []), ("rg_context", ["-C3"])):
        text = subprocess.check_output(
            [*args, *options, "--", row["member_name"], *files], cwd=root
        ).decode()
        returned = set()
        for group in text.split("\n\n"):
            path, _, lines = group.partition("\n")
            if path == row["file_path"]:
                returned.update(int(n) for n in re.findall(r"^(\d+)[:-]", lines, re.MULTILINE))
        results[f"{key}_tokens"] = tokens(text)
        results[f"{key}_hit"] = returned.issuperset(range(row["line_start"], row["line_end"] + 1))
    return results


def measure_source(root, row, files):
    path, name = row["file_path"], row["member_name"]
    first, last = row["line_start"], row["line_end"]
    source = (root / path).read_bytes().decode()
    lines = source.splitlines(keepends=True)
    context = "".join(lines[max(first - 4, 0) : last + 3])
    output = subprocess.check_output(
        ["rg", "--no-config", "--color=never", "-n", "-F", "-w", "-C3", "--", name, path],
        cwd=root,
    ).decode()
    returned = {int(n) for n in re.findall(r"^(\d+)[:-]", output, re.MULTILINE)}
    return {
        "file": path,
        "first": first,
        "last": last,
        "member": name,
        "fqn": row["fqn"],
        **search_project(root, files, row),
        "rg_tokens": tokens(output),
        "rg_full_span": returned.issuperset(range(first, last + 1)),
        "context_tokens": tokens(context),
        "file_tokens": tokens(source),
    }


async def measure_mcp(root, parser, rows, results, log):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "codesurface.server", "--project", str(root), "--language", parser],
    )
    async with stdio_client(params, errlog=log) as streams, ClientSession(*streams) as client:
        await client.initialize()
        if (await client.call_tool("get_stats", {})).isError:
            raise RuntimeError("MCP warm-up failed")
        for attempt in range(REPEATS):
            for row, result in zip(rows, results, strict=True):
                args = {"name": row["fqn"]}
                start = perf_counter_ns()
                response = await client.call_tool("get_signature", args)
                elapsed = perf_counter_ns() - start
                if (
                    response.isError
                    or len(response.content) != 1
                    or response.content[0].text != server._format_record(row)
                ):
                    raise RuntimeError(f"Unexpected signature response for {row['fqn']}")
                if not attempt:
                    result["mcp_tokens"] = tokens(response.content[0].text)
                result[f"call_{attempt + 1}_ns"] = elapsed
        for row, result in zip(rows, results, strict=True):
            response = await client.call_tool("get_signature", {"name": row["member_name"]})
            if response.isError or len(response.content) != 1:
                raise RuntimeError(f"Failed lookup for {row['member_name']}")
            text = response.content[0].text
            result["mcp_name_tokens"] = tokens(text)
            result["mcp_name_hit"] = f"\n{server._format_record(row)}\n" in f"\n{text}\n"
            result["mcp_name_truncated"] = bool(re.search(r"\n\.\.\. and \d+ more$", text))


def measure_edits(root, rows, results):
    for row, result in zip(rows, results, strict=True):
        with (root / row["file_path"]).open("ab") as file:
            file.write(b"\n")
        start = perf_counter_ns()
        message, changed = server._index_incremental(root)
        result["reindex_ns"] = perf_counter_ns() - start
        if not changed or "updated 1 file(s)" not in message:
            raise RuntimeError(message)
        if db.get_by_fqn(server._conn, row["fqn"]) != row:
            raise RuntimeError(f"Record changed after a blank line in {row['file_path']}")


def main(output):
    packages = (
        "codesurface",
        "mcp",
        "tiktoken",
        "tree-sitter",
        "tree-sitter-typescript",
        "tree-sitter-rust",
    )
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta = {
        "utc": started,
        "name_lookup_utc": started,
        "platform": platform.platform(),
        "cpu": (
            subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
            if sys.platform == "darwin"
            else platform.processor() or platform.machine()
        ),
        "python": platform.python_version(),
        "packages": {name: version(name) for name in packages},
        "encoding": ENCODING.name,
        "rg": subprocess.check_output(["rg", "--version"], text=True).splitlines()[0],
        "projects": [],
    }
    queries = []
    for language, parser, repo, scope, revision in PROJECTS:
        print(f"Measure {repo}", flush=True)
        with tempfile.TemporaryDirectory() as temp:
            root = source_tree(Path(temp), repo, revision, scope)
            stats = build_index(root, parser)
            meta["projects"].append(
                dict(language=language, repo=repo, scope=scope, revision=revision, parser=parser, **stats)
            )
            rows = sample(root)
            files = sorted(path for path in server._file_mtimes if not server._is_test_file(path))
            results = [dict(language=language, **measure_source(root, r, files)) for r in rows]
            with tempfile.TemporaryFile(mode="w+") as log:
                try:
                    asyncio.run(measure_mcp(root, parser, rows, results, log))
                except Exception:
                    log.seek(0)
                    print(log.read(), file=sys.stderr)
                    raise
            measure_edits(root, rows, results)
            server._conn.close()
            queries.extend(results)

    output.mkdir(parents=True, exist_ok=True)
    (output / "runs.json").write_text(json.dumps(meta, indent=2) + "\n")
    with (output / "queries.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=queries[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(queries)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, default=Path(__file__).parent)
    main(cli.parse_args().out)
