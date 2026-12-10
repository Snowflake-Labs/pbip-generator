# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Apply planned changes to a Power BI model's TMDL table parts.

Only the touched property of the touched object is rewritten; every other line, part and
object is carried through unchanged (so roles, partitions and hand-made objects survive).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.merge.tmdl_reader import Block, TableFile, join_blocks, read_table_file
from pbipgen.serialize.tmdl import quote_name, render_column, render_measure
from pbipgen.sync import tmdl_props as tp
from pbipgen.sync.fields import Attr
from pbipgen.sync.from_tmdl import identity_for, table_parts
from pbipgen.sync.merge3 import Change


@dataclass(frozen=True)
class Applied:
    parts: dict[str, str]
    applied: tuple[Change, ...]
    skipped: tuple[tuple[Change, str], ...]


def _tabbed(text: str) -> str:
    return "\t" + text.replace("\n", "\n\t")


def _lookup_new(model: Model, ctx: GenerationContext, identity: str) -> tuple[str, str, str] | None:
    """`(table, keyword, rendered block)` for an object the model has but the part lacks."""
    for t in model.tables:
        for m in t.measures:
            if identity == f"model/table/{t.name}/measure/{m.name}":
                return t.name, "measure", render_measure(ctx, t, m)
        for c in t.columns:
            if identity == f"model/table/{t.name}/column/{c.name}":
                return t.name, "column", render_column(ctx, t, c)
    return None


def _edit(block: tp.ParsedBlock, attr: str, value: str | None) -> str | None:
    """Apply one attribute to a parsed block; return a reason if it cannot be applied."""
    if attr == Attr.DESCRIPTION.value:
        tp.set_description(block, value)
    elif attr == Attr.FORMAT_STRING.value:
        tp.set_prop(block, "formatString", value)
    elif attr == Attr.DISPLAY_FOLDER.value:
        tp.set_prop(block, "displayFolder", value)
    elif attr == Attr.HIDDEN.value:
        tp.set_flag(block, "isHidden", bool(value))
        if block.keyword == "column":
            tp.set_prop(block, "isAvailableInMDX", None if not value else "false")
    elif attr == Attr.EXPRESSION.value:
        if value is None:
            return "cannot remove an expression"
        try:
            tp.set_expression(block, value)
        except ValueError as exc:
            return str(exc)
    elif attr == Attr.NAME.value:
        if block.keyword != "measure" or not value:
            return f"renaming a {block.keyword} in place is not supported"
        head, sep, rest = block.decl[0].partition(f"measure {quote_name(block.name)}")
        if not sep:
            return "cannot find the measure's name to rename"
        block.decl[0] = f"{head}measure {quote_name(value)}{rest}"
    else:
        return f"unsupported attribute {attr}"
    return None


def apply_changes(
    parts: Mapping[str, str],
    changes: Iterable[Change],
    *,
    model: Model,
    ctx: GenerationContext,
    tags: Mapping[str, str],
) -> Applied:
    out = dict(parts)
    done: list[Change] = []
    skipped: list[tuple[Change, str]] = []
    by_identity: dict[str, list[Change]] = {}
    for ch in sorted(changes, key=lambda c: c.key):
        by_identity.setdefault(ch.key.identity, []).append(ch)

    files: dict[str, TableFile] = {}
    for path, text in table_parts(parts).items():
        tf = read_table_file(text)
        if tf is not None:
            files[path] = tf

    where: dict[str, tuple[str, int]] = {}  # identity -> (part, child index)
    headers: dict[str, str] = {}
    for path, tf in files.items():
        h = tp.parse_block(tf.header.text)
        tpath = identity_for(tp.prop(h, "lineageTag"), tags, f"model/table/{h.name}")
        headers[tpath] = path
        for i, child in enumerate(tf.children):
            if child.keyword in ("column", "measure"):
                blk = tp.parse_block(child.text)
                ident = identity_for(
                    tp.prop(blk, "lineageTag"), tags, f"{tpath}/{child.keyword}/{blk.name}"
                )
                where[ident] = (path, i)

    children = {p: list(tf.children) for p, tf in files.items()}
    new_headers = {p: tf.header for p, tf in files.items()}
    removed: set[tuple[str, int]] = set()
    added: dict[str, list[Block]] = {}

    for identity, chs in by_identity.items():
        exists = next((c for c in chs if c.key.attr == Attr.EXISTS.value), None)
        is_table = chs[0].key.kind == "table"
        if is_table:
            _apply_table(chs, headers, files, new_headers, done, skipped)
            continue
        loc = where.get(identity)
        if exists is not None and exists.value is None:
            if loc is None:
                skipped.append((exists, "already absent"))
            else:
                removed.add(loc)
                done.append(exists)
            continue
        if loc is None:
            made = _lookup_new(model, ctx, identity)
            table_path = next(
                (p for t, p in headers.items() if made and t.endswith(f"/{made[0]}")), None
            )
            if made is None or table_path is None or exists is None:
                skipped.extend((c, "object not found in the part or model") for c in chs)
                continue
            added.setdefault(table_path, []).append(
                Block(keyword=made[1], name="", text=_tabbed(made[2]))
            )
            done.extend(chs)
            continue
        path, idx = loc
        blk = tp.parse_block(children[path][idx].text)
        for ch in chs:
            if ch.key.attr == Attr.EXISTS.value:
                done.append(ch)
                continue
            why = _edit(blk, ch.key.attr, ch.value)
            (skipped.append((ch, why)) if why else done.append(ch))
        old = children[path][idx]
        children[path][idx] = Block(old.keyword, old.name, blk.render())

    for path in files:
        kept = [c for i, c in enumerate(children[path]) if (path, i) not in removed]
        kept.extend(added.get(path, []))
        out[path] = join_blocks([new_headers[path].text, *(c.text for c in kept)])
    return Applied(out, tuple(done), tuple(skipped))


def _apply_table(
    chs: list[Change],
    headers: dict[str, str],
    files: dict[str, TableFile],
    new_headers: dict[str, Block],
    done: list[Change],
    skipped: list[tuple[Change, str]],
) -> None:
    path = headers.get(chs[0].key.identity)
    for ch in chs:
        if path is None or ch.key.attr != Attr.DESCRIPTION.value:
            skipped.append((ch, "only a table description can be changed in place"))
            continue
        blk = tp.parse_block(new_headers[path].text)
        tp.set_description(blk, ch.value)
        old = new_headers[path]
        new_headers[path] = Block(old.keyword, old.name, blk.render())
        done.append(ch)


__all__ = ["Applied", "apply_changes"]
