# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Power BI side of the field IR, read from the model's TMDL table parts."""

from __future__ import annotations

from collections.abc import Mapping

from pbipgen.merge.tmdl_reader import read_table_file
from pbipgen.sync import tmdl_props as tp
from pbipgen.sync.fields import Attr, FieldKey, Fields, normalise_expression

TABLE_PREFIX = "definition/tables/"


def table_parts(parts: Mapping[str, str]) -> dict[str, str]:
    return {
        p: t for p, t in sorted(parts.items()) if p.startswith(TABLE_PREFIX) and p.endswith(".tmdl")
    }


def identity_for(tag: str | None, tags: Mapping[str, str], fallback: str) -> str:
    """The logical path for a lineage tag; a tag we never generated is a hand-made object."""
    if tag and tag in tags:
        return tags[tag]
    return f"pbi/{tag}" if tag else fallback


def _emit(out: dict[FieldKey, str], kind: str, identity: str, block: tp.ParsedBlock) -> None:
    def put(attr: Attr, value: str | None) -> None:
        if value:
            out[FieldKey(kind, identity, attr.value)] = value

    put(Attr.EXISTS, "1")
    put(Attr.NAME, block.name)
    dax = tp.expression(block)
    put(Attr.EXPRESSION, normalise_expression(dax) if dax else None)
    put(Attr.DESCRIPTION, tp.description(block))
    put(Attr.FORMAT_STRING, tp.prop(block, "formatString"))
    put(Attr.DISPLAY_FOLDER, tp.prop(block, "displayFolder"))
    put(Attr.HIDDEN, "1" if tp.has_flag(block, "isHidden") else None)


def fields_from_parts(parts: Mapping[str, str], tags: Mapping[str, str]) -> Fields:
    """Flatten every table file. `tags` is `SvFields.tags`."""
    out: dict[FieldKey, str] = {}
    for text in table_parts(parts).values():
        tf = read_table_file(text)
        if tf is None:
            continue
        header = tp.parse_block(tf.header.text)
        table_path = identity_for(tp.prop(header, "lineageTag"), tags, f"model/table/{header.name}")
        _emit(out, "table", table_path, header)
        for child in tf.children:
            if child.keyword not in ("column", "measure"):
                continue
            blk = tp.parse_block(child.text)
            fallback = f"{table_path}/{child.keyword}/{blk.name}"
            _emit(out, child.keyword, identity_for(tp.prop(blk, "lineageTag"), tags, fallback), blk)
    return out
