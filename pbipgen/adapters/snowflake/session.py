# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Session, row-casing, and query helpers for talking to a live Snowflake account.

Deliberately does not import `snowflake.snowpark` at module scope: everything with an
`.as_dict()` method, or a plain mapping, is accepted by `row_to_mapping`, so this module is
importable and unit-testable without the Snowpark package installed. `open_session` is the
only function that actually needs the package, and it imports it lazily.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

_DESCRIBE_ROW_KEYS = ("object_kind", "object_name", "parent_entity", "property", "property_value")

# `query_agg`'s `where` fragment is not identifier-quoted like `dimensions`/`metrics` and is not
# validated by `extract()` -- this is a coarse allowlist (no statement separators, no comment
# openers) meant to keep it a latent risk rather than an exploitable one, not a general SQL
# sanitizer. It must never be built from end-user input regardless.
_SAFE_WHERE = re.compile(r'[A-Za-z0-9_."\'\s=<>!()%,+-]+')


def row_to_mapping(row: Any) -> dict[str, object]:
    """One `DESCRIBE SEMANTIC VIEW` result row, with keys normalized to lower-case.

    A live `Row.as_dict()` from an *unquoted* `DESCRIBE SEMANTIC VIEW` returns whatever case
    the server labelled the columns with -- for an unquoted identifier that is upper-case.
    Feeding such a row straight into `adapters.snowflake.describe.extract()` without
    normalizing produces no exception at all: every `row.get("object_kind")` returns `None`,
    the row's kind is empty, and `extract()`'s own tolerant-of-the-unfamiliar design quietly
    drops it as an unrecognised row. The result is an empty model with no diagnostic pointing
    at the real cause. This function exists to make that failure impossible rather than to
    catch it after the fact.
    """
    raw = row.as_dict() if hasattr(row, "as_dict") else dict(row)
    lowered = {str(key).lower(): value for key, value in raw.items()}
    return {key: lowered.get(key) for key in _DESCRIBE_ROW_KEYS}


def rows_to_mappings(rows: Iterable[Any]) -> Iterator[dict[str, object]]:
    """Adapt a whole result set for `adapters.snowflake.describe.extract()`."""
    for row in rows:
        yield row_to_mapping(row)


def open_session(connection_name: str = "default") -> Any:
    """Open a Snowpark session from a `snow` CLI connection profile.

    Raises whatever `snowflake.snowpark` raises on failure (missing profile, network error,
    expired token); callers in tests are expected to catch this and skip, not to treat it as a
    test failure -- a live tier that cannot reach Snowflake is an environment fact, not a bug.
    """
    from snowflake.snowpark import Session

    return Session.builder.config("connection_name", connection_name).create()


def describe_semantic_view(session: Any, view_fqn: str) -> list[dict[str, object]]:
    """Run `DESCRIBE SEMANTIC VIEW` and return normalized, mapping-shaped rows."""
    rows = session.sql("DESCRIBE SEMANTIC VIEW IDENTIFIER(?)", params=[view_fqn]).collect()
    return list(rows_to_mappings(rows))


def show_semantic_views_in_account(session: Any) -> list[dict[str, object]]:
    """`SHOW SEMANTIC VIEWS IN ACCOUNT`, rows normalized like `describe_semantic_view`."""
    rows = session.sql("SHOW SEMANTIC VIEWS IN ACCOUNT").collect()
    return [
        {str(k).lower(): v for k, v in (r.as_dict() if hasattr(r, "as_dict") else dict(r)).items()}
        for r in rows
    ]


def get_ddl(session: Any, view_fqn: str) -> str:
    """`GET_DDL('SEMANTIC VIEW', <fqn>)` -- used for fixture provenance, never for parsing."""
    row = session.sql("SELECT GET_DDL('SEMANTIC VIEW', ?)", params=[view_fqn]).collect()[0]
    value = row[0]
    return "" if value is None else str(value)


def query_agg(
    session: Any,
    view_fqn: str,
    *,
    dimensions: Iterable[str],
    metrics: Iterable[str],
    where: str = "",
) -> list[dict[str, object]]:
    """Query the semantic view's own `AGG()` surface at a given grain.

    This is the AGG() reconciliation oracle: it delegates every metric's
    computation back to Snowflake through the one SQL shape a semantic view actually accepts
    (`SELECT dim, AGG(metric) FROM <sv> GROUP BY dim`), so the numbers it returns are
    independent of anything this package's own DAX translator does.

    `dimensions=()` queries the grand total (no GROUP BY). `dimensions`/`metrics`/`view_fqn` are
    trusted call-site-controlled strings (column/metric names already validated by `extract()`),
    not end-user input, so straightforward interpolation is used rather than parameter binding,
    which Snowflake does not support for identifiers or SQL keywords in this position.

    `where` is the one exception to that trust claim: it is a raw SQL fragment, NOT validated by
    `extract()`, and exists only for the reconciliation oracle's own test-authored filters (e.g.
    `live_view.zero_row_filter`). It must never be built from end-user input. `_SAFE_WHERE`
    rejects statement separators and comment openers as a defence against accidents, not a
    general SQL sanitizer.
    """
    if where and (not _SAFE_WHERE.fullmatch(where) or "--" in where):
        raise ValueError(f"unsafe WHERE fragment: {where!r}")
    dims = list(dimensions)
    select_dims = [f'"{d}"' for d in dims]
    select_metrics = [f'AGG("{m}") AS "{m}"' for m in metrics]
    select_clause = ", ".join(select_dims + select_metrics)
    sql = f"SELECT {select_clause} FROM {view_fqn}"  # noqa: S608 - see docstring
    if where:
        sql += f" WHERE {where}"
    if dims:
        sql += " GROUP BY " + ", ".join(str(i + 1) for i in range(len(dims)))
    rows = session.sql(sql).collect()
    return [r.as_dict() if hasattr(r, "as_dict") else dict(r) for r in rows]


__all__ = [
    "describe_semantic_view",
    "get_ddl",
    "open_session",
    "query_agg",
    "row_to_mapping",
    "rows_to_mappings",
    "show_semantic_views_in_account",
]
