#!/usr/bin/env python3
"""Check the MANSIO architecture page.

Static checks (no browser):
  * 12 mermaid blocks, each selecting the ELK layout;
  * every node carries one of done / doing / todo / gap, and each block
    defines the four status classes;
  * every remaining 现状/目标 pair has the same node set and edge set;
  * no handwritten line counts in diagram labels.

Browser checks (headless Chromium):
  * every block renders an SVG (``data-ok="1"``);
  * no mermaid errors, no ``NaN`` in generated paths;
  * ELK actually loaded (``data-elk="1"``);
  * no page-level horizontal scroll at 1500px and at 400px.

Usage: python3 check.py [directory]
"""

from __future__ import annotations

import html
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PAIRS = [(10, 11)]
STATUS_CLASSES = ("done", "doing", "todo", "gap")
CLASS_ASSIGN = re.compile(r"^\s*class\s+([\w,]+)\s+(done|doing|todo|gap)\s*$", re.M)
BLOCK_COUNT = 12
ELK_PREFIX = '%%{init: {"layout": "elk"}}%%'
LINE_COUNT = re.compile(r"\d[\d,.]*\s*k?\s*行")
ARROW = re.compile(r"-\.->|-->|---")
EDGE_LABEL = re.compile(r"\|[^|]*\|")
NODE_DEF = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*(?:\[|\(|\{|>)")
SKIP = ("%%", "subgraph ", "end", "class ", "classDef ", "style ",
        "linkStyle ", "direction ", "click ")


def extract_sources(page: str) -> list[str]:
    blocks = re.findall(r'<pre class="mermaid">(.*?)</pre>', page, re.S)
    return [html.unescape(block).strip() for block in blocks]


def skeleton(source: str) -> tuple[set[str], set[tuple[str, str]]]:
    """Return the node IDs and directed edges a mermaid flowchart declares.

    Labels are ignored, as are subgraph IDs, class assignments and styling.
    Chained edges (``A --> B --> C``) yield two edges.
    """
    nodes: set[str] = set()
    edges: set[tuple[str, str]] = set()
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line.startswith(SKIP):
            continue
        # Drop quoted labels so function calls inside them are not read as nodes.
        clean = re.sub(r'"[^"]*"', '""', line)
        for match in NODE_DEF.finditer(clean):
            nodes.add(match.group(1))
        if not ARROW.search(clean):
            continue
        parts = ARROW.split(EDGE_LABEL.sub(" ", clean))
        ids: list[str | None] = []
        for part in parts:
            match = re.match(r"\s*([A-Za-z_]\w*)", part)
            ids.append(match.group(1) if match else None)
        for left, right in zip(ids, ids[1:]):
            if left and right:
                nodes.update((left, right))
                edges.add((left, right))
    return nodes, edges


def dump_dom(page: Path, width: int) -> str:
    chromium = shutil.which("chromium") or "/usr/bin/chromium"
    if not Path(chromium).exists():
        raise RuntimeError("chromium not found; install it or set PATH")
    with tempfile.TemporaryDirectory(prefix="mansio-arch-check-") as profile:
        cmd = [
            chromium,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            f"--user-data-dir={profile}",
            "--dump-dom",
            "--virtual-time-budget=30000",
            f"--window-size={width},4000",
            page.resolve().as_uri(),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if result.returncode != 0:
            raise RuntimeError(f"chromium exited {result.returncode}: {result.stderr[-400:]}")
        return result.stdout


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    page_path = root / "index.html"
    page = page_path.read_text(encoding="utf-8")
    sources = extract_sources(page)
    problems: list[str] = []

    if len(sources) != BLOCK_COUNT:
        problems.append(f"expected {BLOCK_COUNT} mermaid blocks, found {len(sources)}")

    for index, source in enumerate(sources):
        if not source.startswith(ELK_PREFIX):
            problems.append(f"block {index}: missing ELK init directive")
        count = LINE_COUNT.search(source)
        if count:
            problems.append(f"block {index}: handwritten line count {count.group(0)!r}")

    for index, source in enumerate(sources):
        nodes, _ = skeleton(source)
        classed: set[str] = set()
        for names, _kind in CLASS_ASSIGN.findall(source):
            classed.update(name for name in names.split(",") if name)
        missing = sorted(nodes - classed)
        if missing:
            problems.append(f"block {index}: nodes without a status class: {missing}")
        absent = [c for c in STATUS_CLASSES if f"classDef {c} " not in source]
        if absent:
            problems.append(f"block {index}: missing classDef for {absent}")

    for left, right in PAIRS:
        if left >= len(sources) or right >= len(sources):
            continue
        left_nodes, left_edges = skeleton(sources[left])
        right_nodes, right_edges = skeleton(sources[right])
        if left_nodes != right_nodes:
            problems.append(
                f"pair {left}/{right}: nodes differ; "
                f"only-left={sorted(left_nodes - right_nodes)} only-right={sorted(right_nodes - left_nodes)}"
            )
        if left_edges != right_edges:
            problems.append(
                f"pair {left}/{right}: edges differ; "
                f"only-left={sorted(left_edges - right_edges)} only-right={sorted(right_edges - left_edges)}"
            )
        print(f"pair {left}/{right}: {len(left_nodes)} nodes, {len(left_edges)} edges")

    for width in (1500, 400):
        try:
            dom = dump_dom(page_path, width)
        except Exception as exc:  # noqa: BLE001 - report and keep the other width
            problems.append(f"{width}px: browser check failed: {exc}")
            continue
        rendered = len(re.findall(r'<pre class="mermaid"[^>]*data-ok="1"', dom))
        if rendered != BLOCK_COUNT:
            problems.append(f"{width}px: {rendered}/{BLOCK_COUNT} diagrams rendered")
        if 'data-mermaid-errors="0"' not in dom:
            problems.append(f"{width}px: mermaid reported errors")
        if 'data-elk="1"' not in dom:
            problems.append(f"{width}px: ELK did not load")
        if 'data-overflow="0"' not in dom:
            problems.append(f"{width}px: page scrolls horizontally")
        if "Syntax error" in dom:
            problems.append(f"{width}px: syntax error left in the DOM")
        if "NaN" in dom:
            problems.append(f"{width}px: NaN in generated SVG")
        print(f"{width}px: {rendered}/{BLOCK_COUNT} diagrams, "
              f"elk={'yes' if 'data-elk=\"1\"' in dom else 'no'}, "
              f"overflow={'no' if 'data-overflow=\"0\"' in dom else 'yes'}")

    if problems:
        print("\nFAIL")
        for problem in problems:
            print("  - " + problem)
        return 1
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
