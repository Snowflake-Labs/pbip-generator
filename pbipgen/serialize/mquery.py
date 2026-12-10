# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Power Query (M) generation for the `.pbip`/TMDL serializer.

Every table gets one partition of the same shape: navigate to the database, then
`Value.NativeQuery` with an explicit SELECT list against the base object.

    let
        Source = Snowflake.Databases("host", "WH", [Implementation="2.0"]),
        Db = Source{[Name="MYDB"]}[Data],
        Query = Value.NativeQuery(Db, "SELECT ...", null, [EnableFolding=true])
    in
        Query

## Why a native query rather than table navigation

Table navigation (`Source{[Name=...]}[Data]{...}`) cannot express three things this generator
needs, all of which occur in the real corpus:

* a dimension defined by a SQL *expression* (`DATE_TRUNC('MONTH', ORDER_DT)`);
* a logical table defined by a `DEFINITION` query with no base table at all;
* a column the semantic view never declared -- synthesised composite keys, relationship keys
  that are not members, and metric-referenced base columns. Navigation returns whatever the
  table has and cannot add a computed column.

One uniform code path also means one golden shape to test, and the emitted SQL can be pasted
straight into Snowflake to reconcile a measure by hand.

`EnableFolding=true` is what keeps DirectQuery working: without it the native query is a black
box and Power BI cannot push filters into it. The literal `null` third argument is just as
load-bearing as the flag, and for a non-obvious reason: the Mashup engine's fold-enablement
check is a *conjunction*, not just "is the flag set" -- it also requires `parameters` to be
empty or null. A non-empty `parameters` record silently disables folding regardless of
`EnableFolding`, with no error and no diagnostic Desktop or Fabric surfaces anywhere. Concretely:
**never add parameterization to this call.** If a future change needs a parameterized native
query for some reason, it must not reuse this code path, or DirectQuery folding for that table
silently goes away with nothing to point at why.
"""

from __future__ import annotations

import re

from pbipgen.connection import ConnectionTarget
from pbipgen.ir import Column, Table
from pbipgen.translate.column_dax import resolve_bare_reference

# Identifiers needing no `#"..."` wrapper in M.
_M_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def escape_m_string(value: str) -> str:
    """Escape a string for use in an M string literal. M doubles embedded quotes."""
    return value.replace('"', '""')


def escape_m_identifier(name: str) -> str:
    """Escape an identifier for use as a variable name in M.

    M identifiers containing spaces or special characters, or starting with a digit, must be
    wrapped in `#"..."`.
    """
    if not name or not _M_SAFE_IDENTIFIER.match(name):
        return f'#"{name.replace(chr(34), chr(34) * 2)}"'
    return name


def quote_sql_identifier(name: str) -> str:
    """Double-quote a Snowflake identifier, escaping embedded quotes.

    Always quoted, never bare. Semantic-view members legitimately contain characters and
    reserved words that an unquoted identifier cannot carry, and quoting unconditionally avoids
    a per-name decision that would differ between the SELECT list and the relationship keys.
    """
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def projection_for(column: Column) -> str:
    """One SELECT-list item.

    A bare column is emitted quoted and aliased to itself, so that the alias Power BI binds to
    is identical whether or not the column is computed. Without the alias, Snowflake would
    return `DATE_TRUNC(...)` as the column name for a computed projection and the binding would
    break.
    """
    alias = quote_sql_identifier(column.name)
    if not column.is_computed:
        return f"{quote_sql_identifier(column.name)} AS {alias}"
    return f"{column.sql_expression} AS {alias}"


def table_alias(table: Table) -> str:
    """The FROM-clause alias, which must be the *logical* table name.

    This is load-bearing, and it was found by executing the generated SQL against Snowflake
    rather than by any test. `DESCRIBE SEMANTIC VIEW` reports a dimension's EXPRESSION
    qualified by the **logical** table name -- `orders.CATEGORY` -- while the FROM clause names
    the **base** object, `ORDERS_V`. Without the alias, every projection fails with
    `invalid identifier 'ORDERS.CATEGORY'`.

    The alias is **always quoted**, verbatim. Both halves of that are deliberate, and both were
    checked against Snowflake:

    * *Quoted*, because a logical table may legitimately be named `ORDER` or `GROUP`, and an
      unquoted reserved word is a syntax error (`unexpected 'ORDER'`) -- which would take the
      whole partition down rather than one column.
    * *Verbatim*, because Snowflake normalises an unquoted identifier to upper case before
      resolving it. So a quoted `"ORDERS"` alias still matches a lower-cased `orders.CATEGORY`
      qualifier, and a view whose table really is lower-case-quoted matches its own
      `"orders".CATEGORY`. Uppercasing the alias would break the second case for no gain.
    """
    return quote_sql_identifier(table.name)


def select_statement(table: Table) -> str:
    """The SQL a table's partition runs.

    A definition-backed table becomes an outer SELECT over the definition as a subquery, so
    that computed projections and synthesised keys apply to it exactly as they do to a base
    table -- one code path, not two.
    """
    alias = table_alias(table)

    if not table.columns:
        # Power BI rejects a table with no columns. Emitting a constant keeps the model
        # loadable; the caller has already warned about the empty logical table.
        return f"SELECT 1 AS {quote_sql_identifier('_PBI_EMPTY')} WHERE 1 = 0"

    projections = ",\n       ".join(projection_for(c) for c in table.columns)
    if table.base_name:
        source = table.base_fqn
    else:
        source = f"(\n{table.definition_sql}\n     )"
    return f"SELECT {projections}\nFROM {source} AS {alias}"


SHARED_SOURCE_NAME = "SnowflakeSource"


def source_expression(
    server: str, warehouse: str, *, implementation: str = "2.0", role: str = ""
) -> str:
    """The `Snowflake.Databases(...)` call, as a standalone M expression.

    Used as the body of the shared source expression, and inlined into each partition when no
    shared expression is emitted.

    See `docs/troubleshooting.md#we-cannot-convert-the-value-null-to-type-text` for a Desktop load
    failure that looks connector-related (`[Expression.Error] We cannot convert the value null
    to type Text.`) but live-isolated (2026-08-22) to a local key-pair-authentication bug in
    Desktop's own Snowflake connector -- reproducible even via Desktop's native "Get Data"
    dialog on a blank report, with no generated M involved at all. `implementation`/`Role=` were
    not the cause; an earlier version of this docstring claimed otherwise before that ladder
    ran to completion.
    """
    options: list[str] = []
    if implementation:
        options.append(f'Implementation="{escape_m_string(implementation)}"')
    if role:
        options.append(f'Role="{escape_m_string(role)}"')
    option_record = f", [{', '.join(options)}]" if options else ""
    return (
        f'Snowflake.Databases("{escape_m_string(server)}", '
        f'"{escape_m_string(warehouse)}"{option_record})'
    )


def escape_m_string_for_embedding(value: str) -> str:
    """Escape a string for an M string literal that must stay on one physical line.

    `escape_m_string` only doubles quotes; a multi-line SQL projection (built for readability
    by `select_statement`) still carries real `\\n` characters, which as raw bytes would break
    TMDL's tabs-only leading-whitespace rule for every downstream line. M's own escape sequence
    for an embedded line break is the literal text `#(lf)`, so encoding it that way keeps the
    whole `Query` assignment on one physical line without changing what Power Query evaluates.
    A bare `\\r` (a view defined with CRLF endings) ends a TMDL line too, so it is encoded as
    `#(cr)` -- `#(cr)#(lf)` is exactly what M reads for a CRLF.
    """
    return escape_m_string(value).replace("\r", "#(cr)").replace("\n", "#(lf)")


def _native_query_expression(
    sql: str,
    table: Table,
    server: str,
    warehouse: str,
    *,
    implementation: str = "2.0",
    role: str = "",
    shared_source: bool = False,
) -> str:
    """The `let`/`Value.NativeQuery(...)`/`in Query` tail shared by every partition shape.

    `partition_expression_text` and `navigation_expression_text` differ only in how `sql` is
    computed (DUP-1) -- this is that converged tail, tab-indented as a single string for TMDL.
    Every physical line is independent of the shared/inline connection choice, so TMDL's own
    `expression_block` indentation can add tabs in front without producing mixed leading
    whitespace.
    """
    if shared_source:
        # Reference a single shared expression rather than repeating the connection in every
        # partition, so a user changing account or warehouse edits one place.
        first_step = f'\tSource = #"{SHARED_SOURCE_NAME}",'
    else:
        first_step = (
            "\tSource = "
            + source_expression(server, warehouse, implementation=implementation, role=role)
            + ","
        )

    lines = ["let", first_step]

    target = "Source"
    if table.base_database:
        lines.append(f'\tDb = Source{{[Name="{escape_m_string(table.base_database)}"]}}[Data],')
        target = "Db"
    # else: a definition-backed table may not name a database. Snowflake.Databases needs a
    # navigation step regardless, so fall back to the connection's default database.

    lines.append(
        f'\tQuery = Value.NativeQuery({target}, "{escape_m_string_for_embedding(sql)}", null, '
        f"[EnableFolding=true])"
    )
    lines.append("in")
    lines.append("\tQuery")
    return "\n".join(lines)


def partition_expression_text(table: Table, target: ConnectionTarget) -> str:
    """The partition's M expression as a single string, tab-indented for TMDL."""
    sql = select_statement(table)
    return _native_query_expression(
        sql,
        table,
        target.server,
        target.warehouse,
        implementation=target.implementation,
        role=target.role,
        shared_source=target.shared_source,
    )


_RESERVED_WORDS = frozenset(
    "ALL AND ANY AS BETWEEN BY CASE CAST CHECK COLUMN CONNECT CONSTRAINT CREATE CROSS CURRENT "
    "DATABASE DELETE DISTINCT DROP ELSE EXISTS FALSE FOLLOWING FOR FROM FULL GRANT GROUP HAVING "
    "ILIKE IN INCREMENT INNER INSERT INTERSECT INTO IS ISSUE JOIN LATERAL LEFT LIKE MINUS NATURAL "
    "NOT NULL OF ON OR ORDER ORGANIZATION QUALIFY REGEXP REVOKE RIGHT RLIKE ROW ROWS SAMPLE "
    "SCHEMA SELECT SET SOME START TABLE TABLESAMPLE THEN TO TRIGGER TRUE TRY_CAST UNION UNIQUE "
    "UPDATE USING VALUES VIEW WHEN WHENEVER WHERE WITH".split()
)
_PLAIN_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def _source_reference(name: str) -> str:
    """`name` unquoted if it is a plain, non-reserved identifier, else quoted.

    A name that only parses because the view quoted it (`Straße`, `Kunden-ID`, `GROUP`) is not
    valid bare SQL, and its exact case is what the author wrote.
    """
    if _PLAIN_IDENTIFIER.fullmatch(name) and name.upper() not in _RESERVED_WORDS:
        return name
    return quote_sql_identifier(name)


def navigation_expression_text(table: Table, target: ConnectionTarget) -> str:
    """The partition's M expression for a table `passes/navigation.py` classified as navigable.

    Originally this navigated the catalog object-by-object (`Schema{[Name=...]}[Data]`,
    `Base{[Name=..., Kind="TABLE"]}[Data]`) to avoid the native-query permission prompt
    entirely. Live-confirmed on 2026-08-21 that multi-level `[Data]` catalog navigation returns
    an *empty* catalog table (`Expression.Error: The key didn't match any rows in the table`)
    through the Fabric `ShareableCloud` Snowflake connector, even though the exact
    same SQL succeeds when run as a plain query -- the bug is in the connector's catalog
    resolution, not in Snowflake or in the generated SQL. One-level navigation
    (`Db = Source{[Name=<database>]}[Data]`) does work, so this now builds the same
    `Value.NativeQuery(Db, ...)` shape `partition_expression_text` uses, projecting only the
    real base columns (a `dax_expression` calculated column is never selected here -- its value
    comes entirely from DAX row context, per `Column.is_calculated`). The permission-prompt
    avoidance this function was written for is not achievable against this connector; passing
    correctness takes priority.
    """
    alias = table_alias(table)
    projected = [c for c in table.columns if not c.is_calculated]
    if projected:
        source_names = []
        for c in projected:
            source_name = resolve_bare_reference(c.expression, c.name, home_table=table.name)
            # Internal invariant, not a validation of external input: `passes/navigation.py`
            # decides which tables get here at all, so a `None` here means that pass is broken.
            # Raises (rather than asserts) because `assert` is stripped under `python -O`, and a
            # `None` here would otherwise flow silently into the projection f-string below.
            if source_name is None:
                raise ValueError(
                    f"{table.name}.{c.name} was not classified as navigable; "
                    "passes/navigation.py must not have set uses_native_query=False for this table"
                )
            source_names.append(source_name)
        # `source_name` is lifted verbatim from the semantic view's EXPRESSION text (e.g.
        # `sales_rep`, exactly as someone typed it when creating the view), not from Snowflake's
        # catalog -- it carries no guarantee of matching the base column's actual stored case.
        # Left unquoted, Snowflake case-folds it to resolve against the real (typically
        # upper-case) column; quoting it would make the reference case-sensitive and it would
        # stop matching. Live-confirmed 2026-08-21: a quoted lower-case alias like `"sales_rep"`
        # fails with `invalid identifier` against the real `SALES_REP` column.
        projections = ",\n       ".join(
            f"{_source_reference(source_name)} AS {quote_sql_identifier(c.name)}"
            for c, source_name in zip(projected, source_names, strict=True)
        )
        sql = f"SELECT {projections}\nFROM {table.base_fqn} AS {alias}"
    else:
        sql = f"SELECT 1 AS {quote_sql_identifier('_PBI_EMPTY')} WHERE 1 = 0"

    return _native_query_expression(
        sql,
        table,
        target.server,
        target.warehouse,
        implementation=target.implementation,
        role=target.role,
        shared_source=target.shared_source,
    )


__all__ = [
    "SHARED_SOURCE_NAME",
    "escape_m_identifier",
    "escape_m_string",
    "escape_m_string_for_embedding",
    "navigation_expression_text",
    "partition_expression_text",
    "projection_for",
    "quote_sql_identifier",
    "select_statement",
    "source_expression",
    "table_alias",
]
