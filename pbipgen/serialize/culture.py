# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""IR synonyms -> `definition/cultures/<culture>.tmdl`, the Q&A linguistic-metadata part.

Synonyms have nowhere else to live in TMDL: a `cultureInfo` object carries one
`linguisticMetadata` property, a JSON document in Power BI's linguistic schema, and Q&A reads
its terms from there. Each synonym-bearing table, column and measure becomes one entity in
that document, bound to the model object it names:

* a table binds `ConceptualEntity` only;
* a column or measure binds `ConceptualEntity` (its table) and `ConceptualProperty` (itself).

The object's own name is not listed as a term -- Q&A already knows it -- so an object without
synonyms has no entity, and a model without any synonyms has no culture file at all (and no
`ref cultureInfo` line in `model.tmdl`). That keeps every model that never had synonyms
byte-identical to what pbipgen emitted before this part existed.

Terms are `"State": "Authored"` rather than Desktop's `"Generated"`: they came from the semantic
model's author, and Q&A treats generated terms as its own to revise. A weight below 1 is kept as
`Weight`. Entity keys are the lower-cased names (`orders`, `orders.amount`), with whitespace
turned to `_`, and a numeric suffix if two objects fold to the same key; the binding, not the key,
is what decides which object a term belongs to.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pbipgen.ir import Column, Measure, Model, Synonym
from pbipgen.serialize.tmdl import expression_block, property_line, quote_name

LINGUISTIC_SCHEMA_VERSION = "1.0.0"

_WHITESPACE = re.compile(r"\s+")


def culture_path(model: Model) -> str:
    """Where the part lives, relative to the `.SemanticModel/` root."""
    return f"definition/cultures/{model.culture}.tmdl"


def has_linguistic_metadata(model: Model) -> bool:
    """Whether `model` has any synonym to write -- the one condition for emitting the part."""
    return any(
        t.synonyms or any(c.synonyms for c in t.columns) or any(m.synonyms for m in t.measures)
        for t in model.tables
    )


def _terms(synonyms: tuple[Synonym, ...]) -> list[dict[str, Any]]:
    terms: list[dict[str, Any]] = []
    seen: set[str] = set()
    for synonym in synonyms:
        folded = synonym.term.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        state: dict[str, Any] = {"State": "Authored"}
        if synonym.weight < 1.0:
            state["Weight"] = synonym.weight
        terms.append({synonym.term: state})
    return terms


def _key(name: str) -> str:
    return _WHITESPACE.sub("_", name.strip()).casefold()


def linguistic_metadata(model: Model) -> dict[str, Any]:
    """The linguistic-schema document for `model`, in table then column then measure order."""
    entities: dict[str, Any] = {}

    def add(key: str, binding: dict[str, str], synonyms: tuple[Synonym, ...]) -> None:
        unique, n = key, 2
        while unique in entities:
            unique, n = f"{key}_{n}", n + 1
        entities[unique] = {
            "Definition": {"Binding": binding},
            "State": "Authored",
            "Terms": _terms(synonyms),
        }

    for table in model.tables:
        if table.synonyms:
            add(_key(table.name), {"ConceptualEntity": table.name}, table.synonyms)
        items: tuple[Column | Measure, ...] = (*table.columns, *table.measures)
        for item in items:
            if item.synonyms:
                add(
                    f"{_key(table.name)}.{_key(item.name)}",
                    {"ConceptualEntity": table.name, "ConceptualProperty": item.name},
                    item.synonyms,
                )
    return {
        "Version": LINGUISTIC_SCHEMA_VERSION,
        "Language": model.culture,
        "Entities": entities,
    }


def _render(culture_name: str, document: dict[str, Any]) -> str:
    body = json.dumps(document, indent=2, ensure_ascii=False)
    lines = [
        f"cultureInfo {quote_name(culture_name)}",
        "",
        "\tlinguisticMetadata " + expression_block(body, 3),
        "\t\t" + property_line("contentType", "json"),
    ]
    return "\n".join(lines) + "\n"


def render_culture(model: Model) -> str:
    """The `cultureInfo` file, or `""` when the model has no synonyms."""
    if not has_linguistic_metadata(model):
        return ""
    return _render(model.culture, linguistic_metadata(model))


def looks_generated(text: str, culture_name: str) -> bool:
    """Whether `text` is byte-for-byte what `render_culture` writes for some model.

    A culture part has no lineage tags, so a merge with no manifest has nothing else to tell
    pbipgen's own file from one edited in Desktop. Desktop rewrites the document with its own
    keys and `"Generated"` terms, so only an untouched pbipgen file survives the round trip.
    """
    _, sep, rest = text.partition("linguisticMetadata =\n")
    body, sep2, _ = rest.partition("\n\t\tcontentType:")
    if not sep or not sep2:
        return False
    lines = body.split("\n")
    if not all(line.startswith("\t\t\t") for line in lines):
        return False
    try:
        document = json.loads("\n".join(line[3:] for line in lines))
    except ValueError:
        return False
    if not isinstance(document, dict) or set(document) != {"Version", "Language", "Entities"}:
        return False
    if document["Version"] != LINGUISTIC_SCHEMA_VERSION:
        return False
    entities = document["Entities"]
    if not isinstance(entities, dict) or not entities:
        return False
    for entity in entities.values():
        if not isinstance(entity, dict) or set(entity) != {"Definition", "State", "Terms"}:
            return False
        if entity["State"] != "Authored":
            return False
    return _render(culture_name, document) == text


__all__ = [
    "LINGUISTIC_SCHEMA_VERSION",
    "culture_path",
    "has_linguistic_metadata",
    "linguistic_metadata",
    "looks_generated",
    "render_culture",
]
