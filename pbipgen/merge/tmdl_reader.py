# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A block-level TMDL reader: enough structure to merge, not a TMDL parser.

TMDL is indentation-structured. An object is a declaration line (`measure 'Total' = ...`), any
`///` description lines immediately above it, and every following line indented deeper than the
declaration. That is all `merge.py` needs: it never interprets a property, it only has to know
where one object ends and the next begins, so that an object the user wrote can be carried across
a regeneration byte-for-byte.

`split_blocks(text, depth)` cuts a run of lines into the objects declared at `depth` tabs. A table
file is read at two depths -- the `table` declaration and its own properties at depth 0, and its
columns, measures, hierarchies and partitions at depth 1 -- because those children are the unit
of ownership: a user's measure in a generated table survives, the generated columns around it do
not need to.

Whitespace-only lines inside a block stay in it (a hierarchy's blank line between levels, a
multi-line expression's empty line); trailing ones belong to the separator and are dropped, so a
block's text never ends in a blank line. The renderers in `serialize/tmdl.py` separate sibling
objects with exactly one empty line, which is why `join_blocks` can rebuild a generated file
exactly -- `tests/unit/test_merge.py` asserts that round trip over every corpus view.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A depth-1 line that declares a child object, rather than setting a property of its parent.
CHILD_KEYWORDS = frozenset(
    {
        "annotation",
        "calculationGroup",
        "calculationItem",
        "changedProperty",
        "column",
        "extendedProperty",
        "hierarchy",
        "level",
        "measure",
        "partition",
    }
)

_QUOTED = re.compile(r"'((?:[^']|'')*)'")


@dataclass(frozen=True)
class Block:
    """One TMDL object: its `///` description, its declaration line, and everything below it."""

    keyword: str
    name: str
    text: str

    @property
    def key(self) -> str:
        """`keyword name` -- the object's identity among its siblings, e.g. `measure Total`."""
        return f"{self.keyword} {self.name}" if self.name else self.keyword


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip("\t"))


def _blank(line: str) -> bool:
    return not line.strip()


def parse_declaration(line: str) -> tuple[str, str]:
    """`(keyword, unquoted name)` for a declaration line; the name is `""` if it has none.

    `measure 'Net ''A'' Sales' = SUM(...)` -> `("measure", "Net 'A' Sales")`;
    `ref table ORDERS` -> `("ref table", "ORDERS")`; `model Model` -> `("model", "Model")`.
    """
    stripped = line.strip()
    keyword, _, rest = stripped.partition(" ")
    if keyword == "ref":
        kind, _, rest = rest.partition(" ")
        keyword = f"ref {kind}"
    rest = rest.lstrip()
    quoted = _QUOTED.match(rest)
    if quoted:
        return keyword, quoted.group(1).replace("''", "'")
    name = re.split(r"\s*[=:]|\s", rest, maxsplit=1)[0] if rest else ""
    return keyword, name


def split_blocks(text: str, depth: int = 0) -> list[Block]:
    """The objects declared at exactly `depth` tabs in `text`, in order.

    A line at `depth` that is not a `///` description starts a new object; the object then takes
    every line until the next non-blank line at `depth` or shallower. Lines at `depth` before the
    first declaration (there are none in anything `serialize/tmdl.py` writes) become a keyword-less
    block so nothing is silently lost.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    blocks: list[Block] = []
    current: list[str] = []
    pending_description: list[str] = []
    declaration = ""

    def flush() -> None:
        nonlocal current, declaration
        while current and _blank(current[-1]):
            current.pop()
        if current:
            keyword, name = parse_declaration(declaration) if declaration else ("", "")
            blocks.append(Block(keyword=keyword, name=name, text="\n".join(current)))
        current, declaration = [], ""

    for line in lines:
        if _blank(line):
            if current:
                current.append(line)
            continue
        level = _indent(line)
        if level > depth and current:
            current.append(line)
            continue
        if level < depth:
            continue  # the parent's own lines, which a caller reads at its own depth
        if line.strip().startswith("///"):
            if current:
                flush()
            pending_description.append(line)
            continue
        flush()
        current = [*pending_description, line]
        pending_description = []
        declaration = line
    flush()
    if pending_description:
        blocks.append(Block(keyword="", name="", text="\n".join(pending_description)))
    return blocks


def join_blocks(blocks: list[str]) -> str:
    """Sibling objects, one empty line apart, with the trailing newline every TMDL file ends in."""
    return "\n\n".join(blocks) + "\n" if blocks else ""


@dataclass(frozen=True)
class TableFile:
    """A `tables/<name>.tmdl` file: the table's own block, then its child objects."""

    header: Block
    children: tuple[Block, ...]

    def render(self) -> str:
        return join_blocks([self.header.text, *(child.text for child in self.children)])


def read_table_file(text: str) -> TableFile | None:
    """Split a table file into its header and children, or `None` if it declares no table."""
    tops = [b for b in split_blocks(text, 0) if b.keyword]
    if len(tops) != 1 or tops[0].keyword != "table":
        return None
    top = tops[0]
    header_lines: list[str] = []
    for line in top.text.split("\n"):
        if _indent(line) == 1 and not _blank(line):
            word = line.strip().split(" ", 1)[0]
            if word in CHILD_KEYWORDS or line.strip().startswith("///"):
                break
        header_lines.append(line)
    while header_lines and _blank(header_lines[-1]):
        header_lines.pop()
    header = Block(keyword=top.keyword, name=top.name, text="\n".join(header_lines))
    body = "\n".join(top.text.split("\n")[len(header_lines) :])
    return TableFile(header=header, children=tuple(split_blocks(body, 1)))


def read_model_file(text: str) -> tuple[Block, tuple[Block, ...]]:
    """`model.tmdl`: the `model` block, then its `ref ...` lines and anything else top-level."""
    blocks = split_blocks(text, 0)
    model = next((b for b in blocks if b.keyword == "model"), Block("model", "", ""))
    return model, tuple(b for b in blocks if b is not model)


def render_model_file(model: Block, rest: list[Block]) -> str:
    """The inverse of `read_model_file`: `ref` lines sit together, other blocks one line apart.

    Matches `serialize/tmdl.py::render_model`, which writes the `model` block, one empty line,
    then consecutive `ref table` lines.
    """
    parts = [model.text]
    refs = [b.text for b in rest if b.keyword.startswith("ref ")]
    others = [b.text for b in rest if not b.keyword.startswith("ref ")]
    if refs:
        parts.append("\n".join(refs))
    parts.extend(others)
    return join_blocks(parts)


__all__ = [
    "CHILD_KEYWORDS",
    "Block",
    "TableFile",
    "join_blocks",
    "parse_declaration",
    "read_model_file",
    "read_table_file",
    "render_model_file",
    "split_blocks",
]
