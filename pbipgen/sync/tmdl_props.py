# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Read and edit the individual properties of one TMDL object block.

A block is the text of a table header, column or measure as cut by `merge.tmdl_reader`. Only the
properties sync cares about are interpreted; every other line is carried through verbatim, so a
patch never disturbs partitions, summarizeBy, annotations or anything Power BI added itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pbipgen.merge.tmdl_reader import parse_declaration
from pbipgen.serialize.tmdl import description_block, expression_block, property_line

FLAGS = frozenset({"isHidden"})


@dataclass
class Prop:
    key: str
    lines: list[str]


@dataclass
class ParsedBlock:
    desc: list[str]
    decl: list[str]
    props: list[Prop] = field(default_factory=list)
    depth: int = 0

    @property
    def keyword(self) -> str:
        return parse_declaration(self.decl[0])[0]

    @property
    def name(self) -> str:
        return parse_declaration(self.decl[0])[1]

    def render(self) -> str:
        return "\n".join([*self.desc, *self.decl, *(ln for p in self.props for ln in p.lines)])


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip("\t"))


def _prop_key(stripped: str) -> str:
    word = stripped.split(" ", 1)[0]
    for sep in (":", "="):
        word = word.split(sep, 1)[0]
    return word


def parse_block(text: str) -> ParsedBlock:
    lines = text.split("\n")
    desc: list[str] = []
    i = 0
    while i < len(lines) and lines[i].strip().startswith("///"):
        desc.append(lines[i])
        i += 1
    if i >= len(lines):
        raise ValueError("block has no declaration line")
    depth = _indent(lines[i])
    block = ParsedBlock(desc=desc, decl=[lines[i]], depth=depth)
    for line in lines[i + 1 :]:
        if line.strip() and _indent(line) == depth + 1 and not line.lstrip("\t").startswith("```"):
            block.props.append(Prop(_prop_key(line.strip()), [line]))
        elif block.props:
            block.props[-1].lines.append(line)
        else:
            block.decl.append(line)
    return block


def _body(first_rest: str, following: list[str], base_depth: int) -> str:
    """The expression text: inline after `=`, or the indented / fenced lines under it."""
    if first_rest.strip():
        return first_rest.strip()
    body = [ln for ln in following]
    while body and not body[-1].strip():
        body.pop()
    if body and body[0].strip() == "```":
        body = body[1:]
        if body and body[-1].strip() == "```":
            body = body[:-1]
    strip = base_depth
    return "\n".join(ln[strip:] if ln[:strip].strip("\t") == "" else ln.lstrip("\t") for ln in body)


def description(block: ParsedBlock) -> str:
    return "\n".join(
        ln.strip()[3:][1:] if ln.strip()[3:].startswith(" ") else ln.strip()[3:]
        for ln in block.desc
    )


def expression(block: ParsedBlock) -> str | None:
    """The block's DAX: a measure's own expression, or a calculated column's `expression`."""
    decl = block.decl[0]
    if block.keyword == "measure" and "=" in decl:
        rest = decl.split("=", 1)[1]
        return _body(rest, block.decl[1:], block.depth + 2)
    for p in block.props:
        if p.key == "expression":
            first = p.lines[0].strip()
            rest = first.split("=", 1)[1] if "=" in first else ""
            return _body(rest, p.lines[1:], block.depth + 2)
    return None


def prop(block: ParsedBlock, key: str) -> str | None:
    for p in block.props:
        if p.key == key:
            text = p.lines[0].strip()
            if ":" not in text:
                return "" if key in FLAGS else None
            val = text.split(":", 1)[1].strip()
            if len(val) >= 2 and val[0] == val[-1] == '"':
                val = val[1:-1].replace('""', '"')
            return val
    return None


def has_flag(block: ParsedBlock, key: str) -> bool:
    return (
        any(p.key == key and ":" not in p.lines[0] for p in block.props)
        or prop(block, key) == "true"
    )


def set_description(block: ParsedBlock, value: str | None) -> None:
    block.desc = (
        [] if not value else [_tab(block, ln) for ln in description_block(value).split("\n")]
    )


def _tab(block: ParsedBlock, line: str) -> str:
    return "\t" * block.depth + line


def _insert_at(block: ParsedBlock) -> int:
    for i, p in enumerate(block.props):
        if p.key == "lineageTag":
            return i + 1
    return 0


def set_prop(block: ParsedBlock, key: str, value: str | None) -> None:
    """Set, replace or (with `None`) remove a `key: value` property."""
    new = None if value in (None, "") else [_tab(block, "\t" + property_line(key, str(value)))]
    for i, p in enumerate(block.props):
        if p.key == key:
            if new is None:
                del block.props[i]
            else:
                block.props[i] = Prop(key, new)
            return
    if new is not None:
        block.props.insert(_insert_at(block), Prop(key, new))


def set_flag(block: ParsedBlock, key: str, on: bool) -> None:
    for i, p in enumerate(block.props):
        if p.key == key:
            if not on:
                del block.props[i]
            else:
                block.props[i] = Prop(key, [_tab(block, "\t" + key)])
            return
    if on:
        block.props.insert(_insert_at(block), Prop(key, [_tab(block, "\t" + key)]))


def set_expression(block: ParsedBlock, dax: str) -> None:
    """Replace a measure's or calculated column's DAX, leaving the rest of the block alone."""
    if block.keyword == "measure":
        head = block.decl[0].split("=", 1)[0].rstrip()
        rendered = f"{head} {expression_block(dax, block.depth + 2)}".split("\n")
        # `expression_block` indents continuation lines relative to depth 0; re-anchor them.
        block.decl = rendered
        return
    for i, p in enumerate(block.props):
        if p.key == "expression":
            text = _tab(
                block,
                "\t"
                + f"expression {expression_block(dax, 2)}".replace("\n", "\n" + _tab(block, "")),
            )
            block.props[i] = Prop("expression", text.split("\n"))
            return
    raise ValueError(f"{block.keyword} {block.name!r} has no expression to set")
