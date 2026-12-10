# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Small closed vocabularies shared across the IR dataclasses."""

from __future__ import annotations

from enum import Enum


class ColumnRole(str, Enum):
    DIMENSION = "dimension"
    FACT = "fact"
    KEY = "key"  # synthesised surrogate for a composite relationship key


class SummarizeBy(str, Enum):
    NONE = "none"
    SUM = "sum"
    COUNT = "count"


class AccessModifier(str, Enum):
    """Mirrors the semantic view's `ACCESS_MODIFIER` property.

    A PRIVATE member is excluded from the emitted model rather than emitted-but-hidden -- a
    hidden PBIGEN061 member would still show up to anyone who turns on "show hidden fields" in
    Desktop, which is not what PRIVATE means in the semantic view. There is no flag to change
    this; PRIVATE members are always excluded.
    """

    PUBLIC = "public"
    PRIVATE = "private"


class StorageMode(str, Enum):
    """Per-table storage mode. `--mode` on the CLI sets it for every table, or, as `composite`,
    per table from the relationship graph (dimensions Dual, facts DirectQuery); the overlay's
    `storage.tables` then overrides individual tables. See `passes/storage.py`.
    """

    IMPORT = "import"
    DIRECT_QUERY = "directQuery"
    DUAL = "dual"
