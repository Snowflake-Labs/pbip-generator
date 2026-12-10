# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Bounded SQL -> DAX translation for row-context *column* expressions.

This is deliberately a separate closed whitelist from `translate/dax.py`, not an extension of
its dispatch table. `translate/dax.py` translates a metric's SQL into a DAX *measure*, which
runs in aggregate/filter context (`CALCULATE`, `SUMX`, `[Measure]` references). This module
translates a semantic-view dimension expression, or a `pbipgen`-synthesised surrogate key, into
a DAX *calculated column*, which runs in row context and can only ever reference bare columns of
its own table. Conflating the two contracts in one dispatch table would make "is this a legal
reference here" depend on which caller is asking, which is exactly the kind of silent-wrongness
this project refuses to ship (see `translate/dax.py`'s own module docstring).

The whitelist here is intentionally tiny: `YEAR`/`MONTH` over a bare column (the only date-part
shapes seen in the real corpus), and the two surrogate-key shapes `passes/relationships.py`
itself emits (`TO_VARCHAR`, `CONCAT_WS`). Everything else returns `None` rather than raising --
unlike `translate/dax.py`, this module never has the final say on a column, so the caller
(`passes/navigation.py`) tries other whitelisted shapes and falls the whole table back to a
native query rather than guess, without needing to distinguish "refused" from "did not match"
via exception type.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

# DAX functions this module is allowed to emit. Cross-checked against Microsoft's DirectQuery
# calculated-column guidance by `passes/storage.py::DIRECTQUERY_SAFE_CALCULATED_COLUMN_FUNCTIONS`
# -- kept as a separate constant there, not imported, so a change to either without the other is
# a diffable, reviewable event rather than a silent assumption.
EMITTED_COLUMN_DAX_FUNCTIONS = frozenset({"YEAR", "MONTH", "COMBINEVALUES"})


def _column_ref(table: str, column: str) -> str:
    escaped_table = table.replace("'", "''")
    return f"'{escaped_table}'[{column}]"


def _bare_column_name(node: exp.Expression) -> str | None:
    """The column name, if `node` is nothing but a bare (optionally qualified) column reference."""
    if isinstance(node, exp.Column):
        return node.name
    return None


def translate_date_part(sql: str, *, home_table: str, subject: str = "") -> tuple[str, str] | None:
    """`YEAR(col)` / `MONTH(col)` -> `("COL", "YEAR('table'[COL])")`, or `None` if not this shape.

    Returns the base column's own name (so the caller can ensure it is projected) alongside the
    DAX text, rather than raising, because "not this shape" is not a failure -- the caller tries
    other whitelisted shapes, or falls back to native query, without needing to distinguish
    "refused" from "did not match" via exception type.
    """
    if not sql or not sql.strip():
        return None
    try:
        tree = sqlglot.parse_one(sql, read="snowflake")
    except Exception:
        return None
    if not isinstance(tree, (exp.Year, exp.Month)):
        return None

    argument = tree.this
    column_name = _bare_column_name(argument)
    if column_name is None:
        return None

    dax_function = "YEAR" if isinstance(tree, exp.Year) else "MONTH"
    dax = f"{dax_function}({_column_ref(home_table, column_name)})"
    return column_name, dax


def translate_surrogate_key(columns: list[str], *, home_table: str) -> str:
    """The DAX equivalent of `passes/relationships.py::_concat_expression`'s SQL.

    `TO_VARCHAR(x)` has no DAX cast; concatenation already coerces any scalar to text, so a
    single column becomes `[x] & ""`. Multiple columns become `COMBINEVALUES`, DAX's own
    delimiter-joining function, which is the direct counterpart of `CONCAT_WS` -- both need a
    literal delimiter that cannot occur in real data, but they cannot use the same one. SQL's
    surrogate (discarded; see `passes/relationships.py`) uses `CHAR(31)`, the ASCII unit
    separator. DAX's `COMBINEVALUES` requires its delimiter to be a literal string constant, not
    merely an expression that evaluates to one, which already rules out a `UNICHAR(31)` call --
    but the character itself is also unusable: Analysis Services refuses to persist a calculated
    column's value if it contains an XML-invalid character (control characters below U+0020,
    tab/CR/LF excepted, are invalid in XML 1.0), so `COMBINEVALUES("\x1f", ...)` fails to deploy
    at all, and a live engine still rejects `UNICHAR` outright for producing one ("Function
    'UNICHAR' does not return invalid XML characters."). `U+E000`, the first Private Use Area
    codepoint, is both a literal constant and valid XML, and -- being reserved for private use
    -- is just as safe a stand-in for "cannot occur in real data" as a control character.
    Confirmed live against Fabric: deploys, evaluates, and joins (including blank-matches-blank)
    correctly.
    """
    if not columns:
        raise ValueError("translate_surrogate_key requires at least one column")
    if len(columns) == 1:
        return f'{_column_ref(home_table, columns[0])} & ""'
    refs = ", ".join(_column_ref(home_table, c) for c in columns)
    return f'COMBINEVALUES("{chr(0xE000)}", {refs})'


def resolve_bare_reference(expression: str, column_name: str, *, home_table: str) -> str | None:
    """The base column name, if `expression` is nothing but a bare reference to it.

    Covers the three shapes `Column.expression` takes for a passthrough: empty (defaults to
    `column_name`), exactly `column_name`, or a reference qualified by the table's own logical
    name (e.g. `orders.CATEGORY`) -- `DESCRIBE SEMANTIC VIEW` reports a dimension's EXPRESSION
    that way even when it is nothing but a rename. Returns `None` for anything else (a function
    call, an operator, a reference qualified by some *other* table), so the caller can try other
    whitelisted shapes or fall back to native query.
    """
    if not expression or expression == column_name:
        return column_name
    try:
        tree = sqlglot.parse_one(expression, read="snowflake")
    except Exception:
        return None
    if not isinstance(tree, exp.Column):
        return None
    if tree.table and tree.table.casefold() != home_table.casefold():
        return None
    return tree.name


__all__ = [
    "EMITTED_COLUMN_DAX_FUNCTIONS",
    "resolve_bare_reference",
    "translate_date_part",
    "translate_surrogate_key",
]
