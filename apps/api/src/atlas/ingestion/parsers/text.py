"""Plain text, Markdown, source files, JSON and CSV."""

import csv
import io
import json
import re
from collections.abc import Iterator

from atlas.ingestion.parsers.base import (
    SECTION_BUDGET,
    ParseError,
    Section,
    cell_text,
    decode_text,
    table_sections,
)

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
MAX_JSON_DEPTH = 30
MAX_JSON_LEAVES = 200_000


def parse_markdown(data: bytes) -> list[Section]:
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            sections.append(Section("\n".join(buf), " > ".join(h for _, h in stack) or None))
            buf.clear()

    in_fence = False
    for line in decode_text(data).splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line)
        if m:
            flush()
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
        else:
            buf.append(line)
    flush()
    return sections


def parse_plain(data: bytes, filename: str | None = None) -> list[Section]:
    return [Section(decode_text(data), filename)]


def csv_rows(data: bytes) -> Iterator[list[str]]:
    text = decode_text(data, allow_cp1252=True)
    sample = text[:8192]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, ",;\t|")
    except csv.Error:
        dialect = csv.excel
    return ([cell_text(c) for c in row] for row in csv.reader(io.StringIO(text), dialect))


def parse_csv(data: bytes) -> list[Section]:
    try:
        return list(table_sections("Table", csv_rows(data)))
    except csv.Error as exc:
        raise ParseError("corrupt_file", "The CSV file could not be read.") from exc


def _leaves(value: object, path: str, out: list[str]) -> None:
    """Flatten JSON to "path: value" lines, without recursion."""
    stack: list[tuple[object, str, int]] = [(value, path, 0)]
    while stack:
        node, p, depth = stack.pop()
        if len(out) > MAX_JSON_LEAVES:
            raise ParseError("too_much_text", "The JSON file has too many values.")
        if isinstance(node, dict) and depth < MAX_JSON_DEPTH:
            for k, v in reversed(list(node.items())):
                stack.append((v, f"{p}.{k}" if p else str(k), depth + 1))
        elif isinstance(node, list) and depth < MAX_JSON_DEPTH:
            for i, v in reversed(list(enumerate(node))):
                stack.append((v, f"{p}[{i}]", depth + 1))
        elif isinstance(node, dict | list):
            out.append(f"{p}: (deeply nested data not shown)")
        elif node is not None and node != "":
            out.append(f"{p}: {cell_text(node) if not isinstance(node, str) else node}")


def parse_json(data: bytes) -> list[Section]:
    try:
        doc = json.loads(decode_text(data))
    except (ValueError, RecursionError) as exc:
        raise ParseError("corrupt_file", "The JSON file could not be read.") from exc
    groups: list[tuple[str | None, object, str]]
    if isinstance(doc, dict):
        groups = [(str(k), v, str(k)) for k, v in doc.items()]
    elif isinstance(doc, list):
        groups = [(f"item {i}", v, f"[{i}]") for i, v in enumerate(doc)]
    else:
        groups = [(None, doc, "value")]
    sections: list[Section] = []
    for heading, value, path in groups:
        lines: list[str] = []
        _leaves(value, path, lines)
        batch: list[str] = []
        size = 0
        for line in lines:
            if batch and size + len(line) > SECTION_BUDGET:
                sections.append(Section("\n".join(batch), heading))
                batch, size = [], 0
            batch.append(line)
            size += len(line) + 1
        if batch:
            sections.append(Section("\n".join(batch), heading))
    return sections
