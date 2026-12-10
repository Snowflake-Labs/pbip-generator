# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The optional `pbipgen.yml` overlay: how a user steers generation without editing output.

    version: 1
    storage:                       # per-table storage mode over the model-wide --mode
      tables: {ORDERS: import}
      allow_limited_relationships: false   # accept Import <-> DirectQuery joins (PBIGEN085)
    display_folders:
      policy: by-kind              # or `none`
      measures: {"ORDERS.MARGIN*": Profitability}
      columns: {"*.SHIP_*": Shipping}
    hierarchies:
      - {table: GEOGRAPHY, name: Geography, levels: [REGION, STATE, CITY]}
    formats: {"*.REVENUE": "#,0.00"}
    currency: {code: GBP, tokens: [REVENUE, SALES]}
    merge: {keep_orphans: false, respect_edits: false}

An object pattern is `TABLE.NAME`, split at the first dot, or a bare `NAME` that matches in
any table; either half may use `fnmatch` globs, and matching ignores case. Where several
patterns match one object, the first listed wins, so the result never depends on dict order
the user did not write.

Two failure modes, both ERRORs, and neither produces output. A file that does not fit the
schema (an unknown key, a wrong type, an unsupported `version`) is PBIGEN120 and is raised as
`ConfigError` before anything is built. A file that fits but names a table, column or measure
the model does not have -- or a pattern that matches nothing -- is PBIGEN121, reported on the
built model by `check_references`, because only the built model knows what exists. A typo in
an overlay must never be a silent no-op.

`SCHEMA` is the single source of truth. `validate` interprets the subset of JSON Schema it
uses, because the package's two runtime dependencies (`pyproject.toml`) leave no room for
`jsonschema`, and `pbipgen/config.schema.json` -- for editors -- is `SCHEMA` written out, which
`tests/unit/test_config.py` pins (regenerate with `python -m pbipgen.config`). The same test
checks `validate` against `jsonschema` itself, so the interpreter cannot drift from the spec.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

import yaml

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.extraction import ExtractedMetric
from pbipgen.ir import Model, StorageMode

FOLDER_POLICIES = ("by-kind", "none")

_NAME: dict[str, Any] = {"type": "string", "minLength": 1}
_PATTERN_MAP_NOTE = (
    "Keys are object patterns: TABLE.NAME, or a bare NAME matching in any table; globs allowed, "
    "case-insensitive, first match wins."
)

SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "pbipgen overlay (pbipgen.yml)",
    "type": "object",
    "additionalProperties": False,
    "required": ["version"],
    "properties": {
        "version": {"description": "Overlay format version.", "const": 1},
        "storage": {
            "description": "Per-table storage mode, overriding the model-wide --mode.",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "tables": {
                    "description": "Table name or glob -> storage mode.",
                    "type": "object",
                    "additionalProperties": {"enum": [m.value for m in StorageMode]},
                },
                "allow_limited_relationships": {
                    "description": "Accept a relationship between an Import and a DirectQuery "
                    "table (a limited relationship): PBIGEN085 becomes a warning.",
                    "type": "boolean",
                },
            },
        },
        "display_folders": {
            "description": "Where measures and columns appear in the field list.",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "policy": {
                    "description": "by-kind (default) groups generated measures; none disables it.",
                    "enum": list(FOLDER_POLICIES),
                },
                "measures": {
                    "description": "Measure pattern -> folder. " + _PATTERN_MAP_NOTE,
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
                "columns": {
                    "description": "Column pattern -> folder. " + _PATTERN_MAP_NOTE,
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
            },
        },
        "hierarchies": {
            "description": "Explicit drill paths over columns on one table, top level first.",
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["table", "name", "levels"],
                "properties": {
                    "table": _NAME,
                    "name": _NAME,
                    "levels": {
                        "type": "array",
                        "items": _NAME,
                        "minItems": 2,
                        "uniqueItems": True,
                    },
                },
            },
        },
        "formats": {
            "description": "Measure or column pattern -> format string. " + _PATTERN_MAP_NOTE,
            "type": "object",
            "additionalProperties": _NAME,
        },
        "currency": {
            "description": "Currency format for measures whose name contains one of the tokens.",
            "type": "object",
            "additionalProperties": False,
            "required": ["code", "tokens"],
            "properties": {
                "code": {
                    "description": "ISO 4217 code.",
                    "type": "string",
                    "pattern": "^[A-Z]{3}$",
                },
                "tokens": {"type": "array", "items": _NAME, "minItems": 1},
            },
        },
        "role_playing": {
            "description": "Dimensions a fact table joins more than once.",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "duplicate": {
                    "description": "Table names or globs: give each further role of these "
                    "dimensions its own copy with an active relationship (PBIGEN044), instead "
                    "of one table with inactive relationships for USERELATIONSHIP (PBIGEN043).",
                    "type": "array",
                    "items": _NAME,
                    "uniqueItems": True,
                },
            },
        },
        "measures": {
            "description": "Per-measure placement, keyed by the metric's name (case-insensitive).",
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "home_table": {
                        "description": "Table the measure is placed on, overriding inference "
                        "(PBIGEN011).",
                        **_NAME,
                    },
                },
            },
        },
        "relationships": {
            "description": "Per-relationship choices, keyed by the source relationship name or "
            "FROM_TABLE_FROM_COLUMN_TO_TABLE (case-insensitive).",
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "active": {
                        "description": "true makes this the active path between its two tables "
                        "(the others become inactive, PBIGEN043); false deactivates it.",
                        "type": "boolean",
                    },
                    "cardinality": {
                        "description": "many makes the to-side many (a many-to-many "
                        "relationship); one keeps the inferred many-to-one.",
                        "enum": ["one", "many"],
                    },
                },
            },
        },
        "types": {
            "description": "TABLE.COLUMN -> Snowflake data type, for columns whose type the "
            "source did not report (PBIGEN049, PBIGEN101).",
            "type": "object",
            "additionalProperties": _NAME,
        },
        "tables": {
            "description": "Per-table facts the source did not declare, keyed by table name "
            "(case-insensitive).",
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "primary_key": {
                        "description": "The table's primary key columns (PBIGEN040).",
                        "type": "array",
                        "items": _NAME,
                        "minItems": 1,
                        "uniqueItems": True,
                    },
                },
            },
        },
        "merge": {
            "description": "Policy for regenerating into an existing project.",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "keep_orphans": {"type": "boolean"},
                "respect_edits": {"type": "boolean"},
            },
        },
    },
}


class ConfigError(ValueError):
    """The overlay does not fit `SCHEMA`; `diagnostics` holds one PBIGEN120 per problem."""

    def __init__(self, diagnostics: Sequence[Diagnostic]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("\n".join(d.format() for d in self.diagnostics))


@dataclass(frozen=True)
class HierarchySpec:
    table: str
    name: str
    levels: tuple[str, ...]


@dataclass(frozen=True)
class Overlay:
    """A validated overlay. Pattern maps are ordered pairs: the first match wins."""

    source: str = "pbipgen.yml"
    storage: tuple[tuple[str, StorageMode], ...] = ()
    allow_limited_relationships: bool = False
    folder_policy: str = "by-kind"
    measure_folders: tuple[tuple[str, str], ...] = ()
    column_folders: tuple[tuple[str, str], ...] = ()
    hierarchies: tuple[HierarchySpec, ...] = ()
    formats: tuple[tuple[str, str], ...] = ()
    currency_code: str | None = None
    currency_tokens: tuple[str, ...] = ()
    keep_orphans: bool = False
    respect_edits: bool = False
    duplicate_role_playing: tuple[str, ...] = ()
    home_tables: tuple[tuple[str, str], ...] = ()
    relationship_active: tuple[tuple[str, bool], ...] = ()
    relationship_cardinality: tuple[tuple[str, str], ...] = ()
    column_types: tuple[tuple[str, str], ...] = ()
    primary_keys: tuple[tuple[str, tuple[str, ...]], ...] = ()


# ---------------------------------------------------------------------------
# Schema interpretation
# ---------------------------------------------------------------------------

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "boolean": (bool,),
}


def _is_type(value: Any, name: str) -> bool:
    if isinstance(value, bool) and name != "boolean":
        return False
    return isinstance(value, _TYPES[name])


def _same(a: Any, b: Any) -> bool:
    # JSON Schema equality: a boolean is never equal to a number, unlike Python's `True == 1`.
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return bool(a == b)


def _where(path: str) -> str:
    return path or "the top level"


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    for name in _TYPES:
        if _is_type(value, name):
            return name
    return "number" if isinstance(value, float) else type(value).__name__


def _errors(value: Any, schema: Mapping[str, Any], path: str) -> Iterator[str]:
    if "const" in schema and not _same(value, schema["const"]):
        yield f"{_where(path)} must be {schema['const']!r}, got {value!r}"
        return
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        choices = ", ".join(repr(e) for e in schema["enum"])
        yield f"{_where(path)} must be one of {choices}, got {value!r}"
        return
    kind = schema.get("type")
    if kind is not None and not _is_type(value, kind):
        yield (
            f"{_where(path)} must be {'an' if kind[0] in 'aeiou' else 'a'} {kind}, "
            f"got {_type_name(value)}"
        )
        return
    if isinstance(value, dict):
        yield from _object_errors(value, schema, path)
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            yield f"{_where(path)} needs at least {schema['minItems']} item(s), got {len(value)}"
        if schema.get("uniqueItems"):
            seen: list[Any] = []
            for item in value:
                if any(_same(item, s) for s in seen):
                    yield f"{_where(path)} repeats {item!r}"
                seen.append(item)
        if "items" in schema:
            for index, item in enumerate(value):
                yield from _errors(item, schema["items"], f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            yield f"{_where(path)} must not be empty"
        if "pattern" in schema and not re.search(schema["pattern"], value):
            yield f"{_where(path)} must match {schema['pattern']}, got {value!r}"


def _object_errors(value: dict[Any, Any], schema: Mapping[str, Any], path: str) -> Iterator[str]:
    properties: Mapping[str, Any] = schema.get("properties", {})
    for key in schema.get("required", ()):
        if key not in value:
            yield f"{_where(path)} is missing the required key {key!r}"
    extra = schema.get("additionalProperties", True)
    for key, item in value.items():
        if not isinstance(key, str):
            yield f"{_where(path)} has a non-string key {key!r}; quote it"
        elif key in properties:
            yield from _errors(item, properties[key], f"{path}.{key}" if path else key)
        elif extra is False:
            close = difflib.get_close_matches(key, list(properties), n=1)
            hint = f"; did you mean {close[0]!r}?" if close else ""
            yield f"{_where(path)} has an unknown key {key!r}{hint}"
        elif isinstance(extra, Mapping):
            yield from _errors(item, extra, f"{path}[{key!r}]")


def validate(document: Any, *, source: str = "pbipgen.yml") -> list[Diagnostic]:
    """One PBIGEN120 per way `document` does not fit `SCHEMA` (empty when it does)."""
    return [
        Diagnostic(
            code=Code.CONFIG_INVALID,
            severity=Severity.ERROR,
            subject=source,
            message=problem,
            remedy="the overlay's schema is pbipgen/config.schema.json",
        )
        for problem in _errors(document, SCHEMA, "")
    ]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _pairs(mapping: Mapping[str, Any] | None) -> tuple[tuple[str, Any], ...]:
    return tuple((mapping or {}).items())


def _from_document(document: Mapping[str, Any], source: str) -> Overlay:
    storage = document.get("storage") or {}
    folders = document.get("display_folders") or {}
    merge = document.get("merge") or {}
    currency = document.get("currency")
    return Overlay(
        source=source,
        storage=tuple((p, StorageMode(m)) for p, m in _pairs(storage.get("tables"))),
        allow_limited_relationships=bool(storage.get("allow_limited_relationships", False)),
        folder_policy=folders.get("policy", "by-kind"),
        measure_folders=_pairs(folders.get("measures")),
        column_folders=_pairs(folders.get("columns")),
        hierarchies=tuple(
            HierarchySpec(h["table"], h["name"], tuple(h["levels"]))
            for h in document.get("hierarchies") or ()
        ),
        formats=_pairs(document.get("formats")),
        currency_code=currency["code"] if currency else None,
        currency_tokens=tuple(currency["tokens"]) if currency else (),
        keep_orphans=bool(merge.get("keep_orphans", False)),
        respect_edits=bool(merge.get("respect_edits", False)),
        duplicate_role_playing=tuple((document.get("role_playing") or {}).get("duplicate", ())),
        home_tables=tuple(
            (name, spec["home_table"])
            for name, spec in _pairs(document.get("measures"))
            if "home_table" in spec
        ),
        relationship_active=tuple(
            (name, spec["active"])
            for name, spec in _pairs(document.get("relationships"))
            if "active" in spec
        ),
        relationship_cardinality=tuple(
            (name, spec["cardinality"])
            for name, spec in _pairs(document.get("relationships"))
            if "cardinality" in spec
        ),
        column_types=_pairs(document.get("types")),
        primary_keys=tuple(
            (name, tuple(spec["primary_key"]))
            for name, spec in _pairs(document.get("tables"))
            if "primary_key" in spec
        ),
    )


def load_overlay(
    config: str | os.PathLike[str] | Mapping[str, Any] | None,
) -> Overlay | None:
    """Validate and load an overlay from a YAML/JSON file path or an already-parsed mapping.

    The mapping form is the stored procedure's `CONFIG VARIANT`. `None` means no overlay.
    Raises `ConfigError` (PBIGEN120) when the file cannot be read or does not fit `SCHEMA`.
    """
    if config is None:
        return None
    if isinstance(config, Mapping):
        source, document = "config", dict(config)
    else:
        path = Path(config)
        source = path.name
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            raise ConfigError(
                [
                    Diagnostic(
                        code=Code.CONFIG_INVALID,
                        severity=Severity.ERROR,
                        subject=source,
                        message=f"could not read the overlay: {error}",
                    )
                ]
            ) from error
    problems = validate(document, source=source)
    if problems:
        raise ConfigError(problems)
    return _from_document(document, source)


# ---------------------------------------------------------------------------
# Patterns, application and reference checks
# ---------------------------------------------------------------------------


def _glob(pattern: str, name: str) -> bool:
    return fnmatchcase(name.casefold(), pattern.casefold())


def matches(pattern: str, table: str, name: str) -> bool:
    """Whether the object pattern `TABLE.NAME` (or bare `NAME`) matches `table`.`name`."""
    table_pattern, dot, name_pattern = pattern.partition(".")
    if not dot:
        table_pattern, name_pattern = "*", pattern
    return _glob(table_pattern, table) and _glob(name_pattern, name)


def first_match(pairs: Sequence[tuple[str, Any]], table: str, name: str) -> Any | None:
    """The value of the first pattern in `pairs` matching `table`.`name`, or None."""
    return next((value for pattern, value in pairs if matches(pattern, table, name)), None)


def apply_storage(model: Model, overlay: Overlay) -> Model:
    """Override each table's storage mode with the first `storage.tables` pattern it matches."""
    if not overlay.storage:
        return model
    tables = []
    for table in model.tables:
        mode = next((m for p, m in overlay.storage if _glob(p, table.name)), None)
        tables.append(
            table if mode in (None, table.storage_mode) else replace(table, storage_mode=mode)
        )
    return model.with_tables(tables)


def _unknown(overlay: Overlay, where: str, message: str, remedy: str) -> Diagnostic:
    return Diagnostic(
        code=Code.CONFIG_UNKNOWN_REFERENCE,
        severity=Severity.ERROR,
        subject=f"{overlay.source}:{where}",
        message=message,
        remedy=remedy,
    )


def check_references(model: Model, overlay: Overlay) -> list[Diagnostic]:
    """One PBIGEN121 per overlay entry that names nothing in the built `model`."""
    tables = {t.name.casefold(): t for t in model.tables}
    measures = [(t.name, m.name) for t in model.tables for m in t.measures]
    columns = [(t.name, c.name) for t in model.tables for c in t.columns]
    table_list = ", ".join(t.name for t in model.tables)
    problems: list[Diagnostic] = []

    def unmatched(section: str, pairs: Sequence[tuple[str, Any]], objects: list[Any]) -> None:
        for pattern, _ in pairs:
            if not any(matches(pattern, t, n) for t, n in objects):
                problems.append(
                    _unknown(
                        overlay,
                        f"{section}[{pattern!r}]",
                        f"{pattern!r} matches nothing in the model",
                        "check the spelling, or write TABLE.NAME; refused objects are not emitted",
                    )
                )

    for pattern, _ in overlay.storage:
        if not any(_glob(pattern, t.name) for t in model.tables):
            problems.append(
                _unknown(
                    overlay,
                    f"storage.tables[{pattern!r}]",
                    f"{pattern!r} matches no table",
                    f"the model's tables are: {table_list}",
                )
            )
    for pattern in overlay.duplicate_role_playing:
        if not any(_glob(pattern, t.name) for t in model.tables):
            problems.append(
                _unknown(
                    overlay,
                    f"role_playing.duplicate[{pattern!r}]",
                    f"{pattern!r} matches no table",
                    f"the model's tables are: {table_list}",
                )
            )
    unmatched("display_folders.measures", overlay.measure_folders, measures)
    unmatched("display_folders.columns", overlay.column_folders, columns)
    unmatched("formats", overlay.formats, measures + columns)
    for index, spec in enumerate(overlay.hierarchies):
        where = f"hierarchies[{index}]"
        table = tables.get(spec.table.casefold())
        if table is None:
            problems.append(
                _unknown(
                    overlay,
                    where,
                    f"hierarchy {spec.name!r} names the unknown table {spec.table!r}",
                    f"the model's tables are: {table_list}",
                )
            )
            continue
        missing = [level for level in spec.levels if table.column(level) is None]
        if missing:
            problems.append(
                _unknown(
                    overlay,
                    where,
                    f"hierarchy {spec.name!r} names column(s) {table.name} does not have: "
                    + ", ".join(missing),
                    "a level must be a column emitted on the hierarchy's own table",
                )
            )
    return problems


def apply_home_tables(
    metrics: Sequence[ExtractedMetric], model: Model, overlay: Overlay
) -> tuple[list[ExtractedMetric], list[Diagnostic]]:
    """Place metrics on the tables the overlay names; PBIGEN121 for an unknown metric or table."""
    wanted = {name.casefold(): table for name, table in overlay.home_tables}
    known_tables = {t.name.casefold(): t.name for t in model.tables}
    table_list = ", ".join(t.name for t in model.tables)
    problems: list[Diagnostic] = []
    seen: set[str] = set()
    result: list[ExtractedMetric] = []
    for metric in metrics:
        key = metric.name.casefold()
        table = wanted.get(key)
        if table is None:
            result.append(metric)
            continue
        seen.add(key)
        actual = known_tables.get(table.casefold())
        if actual is None:
            problems.append(
                _unknown(
                    overlay,
                    f"measures[{metric.name!r}].home_table",
                    f"{table!r} is not a table in the model",
                    f"the model's tables are: {table_list}",
                )
            )
            result.append(metric)
            continue
        placed = copy.copy(metric)
        placed.table = actual
        result.append(placed)
    for name, _ in overlay.home_tables:
        if name.casefold() not in seen:
            problems.append(
                _unknown(
                    overlay,
                    f"measures[{name!r}]",
                    f"{name!r} matches no metric",
                    "check the spelling; a metric the source refused cannot be placed",
                )
            )
    return result, problems


def apply_model_hints(model: Model, overlay: Overlay) -> Model:
    """Apply `types` and `tables.<t>.primary_key` before relationships are refined.

    PBIGEN121 for a table or column the model does not have."""
    if not overlay.column_types and not overlay.primary_keys:
        return model
    tables = {t.name.casefold(): t for t in model.tables}
    problems: list[Diagnostic] = []
    known = ", ".join(t.name for t in model.tables)
    for key, data_type in overlay.column_types:
        table_name, _, column_name = key.rpartition(".")
        table = tables.get(table_name.casefold())
        column = (
            next((c for c in table.columns if c.name.casefold() == column_name.casefold()), None)
            if table
            else None
        )
        if table is None or column is None:
            problems.append(
                _unknown(
                    overlay,
                    f"types[{key!r}]",
                    f"{key!r} matches no column",
                    f"use TABLE.COLUMN; tables: {known}",
                )
            )
            continue
        tables[table.name.casefold()] = replace(
            table,
            columns=tuple(
                replace(c, data_type=data_type) if c is column else c for c in table.columns
            ),
        )
    for name, key_columns in overlay.primary_keys:
        table = tables.get(name.casefold())
        if table is None:
            problems.append(
                _unknown(
                    overlay,
                    f"tables[{name!r}]",
                    f"{name!r} matches no table",
                    f"known: {known}",
                )
            )
            continue
        names = {c.name.casefold(): c.name for c in table.columns}
        missing = [c for c in key_columns if c.casefold() not in names]
        if missing:
            problems.append(
                _unknown(
                    overlay,
                    f"tables[{name!r}].primary_key",
                    f"{', '.join(missing)} is not a column of {table.name}",
                    "columns: " + ", ".join(names.values()),
                )
            )
            continue
        tables[table.name.casefold()] = replace(
            table, primary_key=tuple(names[c.casefold()] for c in key_columns)
        )
    ordered = [tables[t.name.casefold()] for t in model.tables]
    return model.with_tables(ordered).add_diagnostics(problems)


def apply_relationship_activity(model: Model, overlay: Overlay) -> Model:
    """Apply the overlay's `relationships.<r>.active` and `.cardinality` choices.

    PBIGEN121 for an unknown name."""
    if not overlay.relationship_active and not overlay.relationship_cardinality:
        return model
    relationships = list(model.relationships)
    problems: list[Diagnostic] = []
    for name, cardinality in overlay.relationship_cardinality:
        wanted = name.casefold()
        hit = False
        for i, r in enumerate(relationships):
            if wanted in (r.source_name.casefold(), r.name.casefold()):
                relationships[i] = replace(r, to_cardinality=cardinality)
                hit = True
        if not hit:
            problems.append(
                _unknown(
                    overlay,
                    f"relationships[{name!r}]",
                    f"{name!r} matches no relationship",
                    "known: " + ", ".join(r.source_name or r.name for r in relationships),
                )
            )
    for name, active in overlay.relationship_active:
        wanted = name.casefold()
        indices = [
            i
            for i, r in enumerate(relationships)
            if wanted in (r.source_name.casefold(), r.name.casefold())
        ]
        if not indices:
            problems.append(
                _unknown(
                    overlay,
                    f"relationships[{name!r}]",
                    f"{name!r} matches no relationship",
                    "use the semantic view's relationship name, or "
                    "FROM_TABLE_FROM_COLUMN_TO_TABLE; known: "
                    + ", ".join(r.source_name or r.name for r in relationships),
                )
            )
            continue
        for i in indices:
            chosen = relationships[i]
            relationships[i] = replace(chosen, is_active=active)
            if active:
                pair = frozenset((chosen.from_table.casefold(), chosen.to_table.casefold()))
                for j, other in enumerate(relationships):
                    if (
                        j != i
                        and frozenset((other.from_table.casefold(), other.to_table.casefold()))
                        == pair
                    ):
                        relationships[j] = replace(other, is_active=False)
    return model.with_relationships(relationships).add_diagnostics(problems)


def is_config_error(diagnostic: Diagnostic) -> bool:
    """An overlay mistake that fails the run (CLI exit 1, procedure error); never a warning."""
    return diagnostic.severity is Severity.ERROR and diagnostic.code in (
        Code.CONFIG_INVALID,
        Code.CONFIG_UNKNOWN_REFERENCE,
        Code.HIERARCHY_NAME_COLLISION,
        Code.LIMITED_RELATIONSHIP,
    )


def schema_json() -> str:
    return json.dumps(SCHEMA, indent=2) + "\n"


__all__ = [
    "FOLDER_POLICIES",
    "SCHEMA",
    "ConfigError",
    "HierarchySpec",
    "Overlay",
    "apply_home_tables",
    "apply_model_hints",
    "apply_relationship_activity",
    "apply_storage",
    "check_references",
    "first_match",
    "is_config_error",
    "load_overlay",
    "matches",
    "schema_json",
    "validate",
]

if __name__ == "__main__":
    print(schema_json(), end="")
