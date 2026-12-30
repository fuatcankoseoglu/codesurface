"""Render the three benchmark figures from the recorded samples."""

import csv
import json
import math
from html import escape
from pathlib import Path
from statistics import median

from resvg_py import svg_to_bytes

DATA = Path(__file__).parent
IMAGES = DATA.parent / "docs" / "images"
INK, MUTED, GRID = "#152840", "#495e74", "#e1e8ee"
TEAL, INDIGO, SLATE = "#007966", "#5351b5", "#75879a"


def summarize(rows):
    calls = sorted(int(v) / 1e6 for row in rows for k, v in row.items() if k.startswith("call_"))
    paired = [row for row in rows if row["mcp_name_hit"] == row["rg_context_hit"] == "True"]
    mcp = sum(int(row["mcp_name_tokens"]) for row in paired)
    rg = sum(int(row["rg_context_tokens"]) for row in paired)
    return {
        "pairs": f"{len(paired)} / {len(rows)}",
        "mcp": mcp,
        "rg": rg,
        "saved": 100 * (1 - mcp / rg) if rg else None,
        "edit": median(int(row["reindex_ns"]) for row in rows) / 1e6,
        "calls": calls,
        "p50": median(calls),
        "p95": calls[math.ceil(0.95 * len(calls)) - 1],
    }


class Chart:
    def __init__(self, title, subtitle, meta, rows, spacing, top):
        self.top = top
        self.bottom = top + spacing * len(rows)
        self.svg = [
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="{self.bottom + 56}" '
                'font-family="Arial, DejaVu Sans, sans-serif">'
            ),
            '<rect width="100%" height="100%" fill="white"/>',
        ]
        self.text(32, 47, title, 30, bold=True)
        self.text(968, 44, f"CodeSurface  v{meta['packages']['codesurface']}", 17, TEAL, "end", True)
        self.text(32, 78, subtitle, 18, MUTED)
        self.rows = []
        for i, row in enumerate(rows):
            y = top + (i + 0.5) * spacing
            self.rows.append((row, y))
            if row.get("repo"):
                name = row["repo"].split("/")[-1]
                self.text(32, y - 2, row["language"], 19, bold=True)
                self.text(32, y + 18, "Vue core" if name == "core" else name, 16, MUTED)
            else:
                self.rect(0, y - spacing / 2, 1000, spacing, "#eff7f6")
                self.text(32, y + 6, row["language"], 18, bold=True)
            self.rect(32, y - spacing / 2, 936, 1, GRID)

    def text(self, x, y, value, size=16, color=INK, align="start", bold=False):
        self.svg.append(
            f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="{align}" '
            f'font-weight="{700 if bold else 400}" fill="{color}">{escape(str(value))}</text>'
        )

    def rect(self, x, y, width, height, color, opacity=1):
        self.svg.append(
            f'<rect x="{x}" y="{y}" width="{width}" height="{height}" fill="{color}" opacity="{opacity}"/>'
        )

    def axis(self, left, width, maximum, step):
        limit = math.ceil(maximum / step) * step
        for tick in range(0, limit + 1, step):
            x = left + width * tick / limit
            self.rect(x, self.top, 1, self.bottom - self.top, GRID if tick else "#b6c4d0")
            self.text(x, self.top - 12, tick, 15, MUTED, "middle")
        return width / limit

    def save(self, name, note):
        self.rect(32, self.bottom, 936, 1, GRID)
        self.text(32, self.bottom + 34, note, 16, MUTED)
        self.svg.append("</svg>")
        (IMAGES / f"benchmark-{name}.png").write_bytes(svg_to_bytes(svg_string="".join(self.svg), zoom=2))


def token_chart(meta, projects, overall):
    rows = sorted(projects, key=lambda p: p["saved"] if p["saved"] is not None else -math.inf, reverse=True)
    rows.append(overall)
    chart = Chart(
        "Output tokens saved with CodeSurface",
        f"Method name only  ·  Project-wide search  ·  ripgrep with 3 context lines  ·  {meta['encoding']}",
        meta,
        rows,
        56,
        138,
    )
    chart.text(32, 126, "Project", 16, MUTED, bold=True)
    chart.text(190, 126, "Reduction in total tokens", 16, TEAL, bold=True)
    for x, title in [(690, "Both found"), (822, "CodeSurface"), (965, "ripgrep")]:
        chart.text(x, 126, title, 16, MUTED, "end", True)
    for project, y in chart.rows:
        saved = project["saved"]
        if saved is not None:
            chart.rect(190, y - 8, 292, 16, GRID)
            chart.rect(190, y - 8, 292 * max(0, saved) / 100, 16, TEAL)
            chart.text(565, y + 7, f"{saved:.1f}%", 20, TEAL if saved >= 0 else "#a63430", "end", True)
        chart.text(690, y + 6, project["pairs"], 18, MUTED, "end")
        chart.text(822, y + 7, f"{project['mcp']:,}", 20, INK, "end", True)
        chart.text(965, y + 7, f"{project['rg']:,}", 20, INK, "end")
    chart.save(
        "tokens",
        "Token totals include only lookups where both tools returned the complete target declaration.",
    )


def index_chart(meta, projects, count):
    rows = sorted(projects, key=lambda p: p["full"], reverse=True)
    repeats = len(rows[0]["full_index_ns"])
    chart = Chart(
        "Index time in milliseconds",
        f"Median of {repeats} full builds and {count} single-file edits per project  ·  {meta['cpu']}",
        meta,
        rows,
        55,
        162,
    )
    for label, key, left, step, color in [
        ("Full index", "full", 190, 100, INDIGO),
        ("After one file change", "edit", 606, 10, TEAL),
    ]:
        chart.text(left, 119, label, 18, color, bold=True)
        scale = chart.axis(left, 280, max(p[key] for p in rows), step)
        for project, y in chart.rows:
            chart.rect(left, y - 7, project[key] * scale, 14, color)
            chart.text(left + 360, y + 6, f"{project[key]:.2f}", 18, color, "end", True)
    chart.save(
        "index",
        "The charts use different scales. Each edit added a blank line. The timer excluded the file write.",
    )


def latency_chart(meta, projects, overall):
    rows = sorted(projects, key=lambda p: p["p95"], reverse=True) + [overall]
    chart = Chart(
        "Signature lookup time in milliseconds",
        f"Warm MCP calls over stdio  ·  {len(rows[0]['calls'])} calls per project  ·  {meta['cpu']}",
        meta,
        rows,
        55,
        138,
    )
    maximum = max(overall["calls"])
    scale = chart.axis(190, 562, maximum, max(1, math.ceil(maximum / 10)))
    for x, label, color in ((838, "Median", TEAL), (935, "p95", INDIGO)):
        chart.text(x, 126, label, 17, color, "middle", True)
    for project, y in chart.rows:
        for value in project["calls"]:
            chart.rect(190 + value * scale, y - 12, 1.6, 24, SLATE, 0.23)
        a, b = (190 + project[key] * scale for key in ("p50", "p95"))
        chart.rect(a, y - 1.5, b - a, 3, INK)
        chart.svg.append(f'<circle cx="{a}" cy="{y}" r="7" fill="{TEAL}"/>')
        chart.rect(b - 6, y - 6, 12, 12, INDIGO)
        chart.text(838, y + 7, f"{project['p50']:.2f}", 21, TEAL, "middle", True)
        chart.text(935, y + 7, f"{project['p95']:.2f}", 21, INDIGO, "middle", True)
    chart.save(
        "latency",
        "Each tick marks one call. The circle marks the median. The square marks the 95th percentile.",
    )


def main():
    meta = json.loads((DATA / "runs.json").read_text())
    with (DATA / "queries.csv").open(newline="") as file:
        queries = list(csv.DictReader(file))
    projects = meta["projects"]
    count = len(queries) // len(projects)
    for project in projects:
        rows = [q for q in queries if q["language"] == project["language"]]
        if len(rows) != count or len({q["file"] for q in rows}) != count:
            raise ValueError(f"Inconsistent sample for {project['repo']}")
        project.update(summarize(rows), full=median(project["full_index_ns"]) / 1e6)
    overall = {"language": "All projects", **summarize(queries)}
    token_chart(meta, projects, overall)
    index_chart(meta, projects, count)
    overall["language"] = f"All {len(overall['calls']):,} calls"
    latency_chart(meta, projects, overall)


if __name__ == "__main__":
    main()
