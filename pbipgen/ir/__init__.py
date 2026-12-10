# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The intermediate representation every stage agrees on.

Adapters produce a `Model`; passes rewrite it; serializers consume it. Nothing here knows
about Power BI file formats, and nothing here knows about SQL parsing -- that separation is
what lets a second input format (Apache OSSIE YAML) reuse the whole downstream pipeline.

Everything here is frozen. A stage that wants to change the model returns a new one. This is
not stylistic: relationship rewriting, role-playing-dimension duplication, and measure
resolution all run in sequence over the same object graph, and in-place mutation would make
the order of those passes load-bearing and invisible.

The one behavioural rule encoded as an invariant rather than a convention is that **a ratio
must never be exposed as a summable column** -- see `Column.__post_init__`.
"""

from __future__ import annotations

from pbipgen.ir.column import DAX_FORBIDDEN_NAME_CHARS, Column
from pbipgen.ir.enums import AccessModifier, ColumnRole, StorageMode, SummarizeBy
from pbipgen.ir.hierarchy import Hierarchy
from pbipgen.ir.measure import Measure
from pbipgen.ir.model import Model
from pbipgen.ir.relationship import Relationship
from pbipgen.ir.role import Role, RoleTableFilter
from pbipgen.ir.synonym import Synonym
from pbipgen.ir.table import Table

__all__ = [
    "DAX_FORBIDDEN_NAME_CHARS",
    "AccessModifier",
    "Column",
    "ColumnRole",
    "Hierarchy",
    "Measure",
    "Model",
    "Relationship",
    "Role",
    "RoleTableFilter",
    "StorageMode",
    "SummarizeBy",
    "Synonym",
    "Table",
]
