# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Server/warehouse resolution from a live Snowpark session.

`pbipgen.serialize.pbip.build_project_tree` needs a `server` hostname and a `warehouse`; every
local caller (`create_pbip`, the CLI) supplies both explicitly because there is no live session
behind them. Inside a stored procedure there is one, so resolve from it by default and let an
explicit argument still win -- the same "accept an override, else derive it" shape
`snowflake_host` already uses for an already-qualified host. See
`resolve_server_and_warehouse`'s docstring for why the server is resolved via
`CURRENT_ORGANIZATION_NAME()`/`CURRENT_ACCOUNT_NAME()` rather than `session.get_current_account()`.

`role` deliberately does **not** get this treatment -- see `resolve_role`'s docstring for why.

Takes `session: Any` rather than importing `snowflake.snowpark.Session`: this package's only
runtime dependencies are `sqlglot` and `pyyaml` (see `pyproject.toml`), and Snowpark is only
ever present inside the sandbox this module actually runs in, never in a plain
`pip install pbipgen`.
"""

from __future__ import annotations

from typing import Any

from pbipgen.connection import snowflake_host


def resolve_server_and_warehouse(
    session: Any, *, server: str = "", warehouse: str = ""
) -> tuple[str, str]:
    """`(server, warehouse)`, from explicit args first, else the live session's context.

    The server is deliberately derived from `CURRENT_ORGANIZATION_NAME()`/
    `CURRENT_ACCOUNT_NAME()`, not `session.get_current_account()`. `get_current_account()` reads
    the python connector's cached `account` attribute (the org-account alias, e.g.
    `<org>-<account>`) when set, and falls back to `SELECT CURRENT_ACCOUNT()` -- the account
    *locator*, e.g. `AB12345` -- only when that attribute is empty, which is always the case
    inside a running stored procedure. That made the very same `session` object resolve to two
    different (but both nominally "valid") hostnames depending on whether it was called
    client-side or from inside a deployed sproc -- and confirmed live, the locator form did not
    actually work for a downstream Fabric/Power BI refresh, only the org-alias form did. The two
    `CURRENT_...NAME()` SQL functions used here return the same org-alias-shaped values in both
    contexts, so this resolves consistently regardless of where it runs.
    """
    resolved_warehouse = (
        (warehouse or session.get_current_warehouse() or "").removeprefix('"').removesuffix('"')
    )
    if server:
        return server, resolved_warehouse
    org, account_name = session.sql(
        "SELECT CURRENT_ORGANIZATION_NAME(), CURRENT_ACCOUNT_NAME()"
    ).collect()[0]
    resolved_server = (
        snowflake_host(f"{org}-{account_name}".lower()) if org and account_name else ""
    )
    return resolved_server, resolved_warehouse


def resolve_role(*, role: str = "") -> str:
    """The role to embed in the emitted M query.

    Deliberately never falls back to the calling session's current role, unlike
    `resolve_server_and_warehouse` falling back for server/warehouse. `role` describes *who* is
    connecting, and the principal that runs a Fabric-published model's refreshes (a
    gateway/service-account credential) is essentially never the same principal who deployed or
    test-called the stored procedure -- silently baking in the caller's ambient role broke
    refresh for a different principal in practice (confirmed live: a session with
    `ACCOUNTADMIN` as its current role produced a model that failed to refresh under a
    least-privilege service-account role). An explicit `role` argument is still honored; omit it
    and Snowflake uses the connecting principal's own default role at query time, same as
    omitting `Role=` from `Snowflake.Databases(...)` natively.
    """
    return role


__all__ = ["resolve_role", "resolve_server_and_warehouse"]
