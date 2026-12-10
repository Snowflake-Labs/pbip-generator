# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Snowflake side of the field IR: the generator's model for the view, flattened."""

from __future__ import annotations

from dataclasses import dataclass

from pbipgen.genctx import GenerationContext
from pbipgen.ir import Model
from pbipgen.sync.fields import Attr, FieldKey, Fields, normalise_expression
from pbipgen.translate.typemap import get_format_string


@dataclass(frozen=True)
class SvFields:
    fields: Fields
    # lineageTag -> identity, so a Power BI object keeps its key when it is renamed there.
    tags: dict[str, str]


def _put(out: dict[FieldKey, str], kind: str, identity: str, attr: Attr, value: str) -> None:
    if value:
        out[FieldKey(kind, identity, attr.value)] = value


def fields_from_model(model: Model, ctx: GenerationContext) -> SvFields:
    """`{FieldKey: value}` for every table, column and measure; an empty value is simply absent."""
    out: dict[FieldKey, str] = {}
    tags: dict[str, str] = {}

    def add(kind: str, identity: str, name: str, **attrs: str) -> None:
        tags[ctx.uuid_for(identity)] = identity
        _put(out, kind, identity, Attr.EXISTS, "1")
        _put(out, kind, identity, Attr.NAME, name)
        for attr, value in attrs.items():
            _put(out, kind, identity, Attr(attr), value)

    for t in model.tables:
        base = f"model/table/{t.name}"
        add("table", base, t.name, description=t.comment)
        for c in t.columns:
            add(
                "column",
                f"{base}/column/{c.name}",
                c.name,
                expression=normalise_expression(c.dax_expression),
                description=c.comment,
                format_string=c.format_string or get_format_string(c.data_type) or "",
                display_folder=c.display_folder,
                hidden="1" if c.is_hidden else "",
            )
        for m in t.measures:
            add(
                "measure",
                f"{base}/measure/{m.name}",
                m.name,
                expression=normalise_expression(m.dax),
                description=m.description,
                format_string=m.format_string,
                display_folder=m.display_folder,
                hidden="1" if m.is_private else "",
            )
    return SvFields(out, tags)
