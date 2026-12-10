# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Small connection-parameter helpers shared across layers, not owned by any one of them.

`snowflake_host` used to live in `serialize/mquery.py`, but it has no M-generation behaviour at
all -- it is pure hostname assembly, needed by both `serialize/pbip.py` (resolving a CLI-supplied
account into a connector hostname) and `sproc/context.py` (a connection concern, not a
serializer) (ARCH-3). This module exists so a helper like this has a neutral home instead of
being reached into wherever it happens to sit.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ConnectionTarget:
    """The connection parameters threaded through `serialize/`'s TMDL/M-generation chain.

    Replaces five loosely-coupled `server`/`warehouse`/`implementation`/`role`/`shared_source`
    parameters passed individually through `build_project_tree -> build_files ->
    tmdl.render_tables -> mquery.partition_expression_text` / `navigation_expression_text`
    (ARCH-5). `create_pbip` remains the public entry point and keeps its own loose
    `server`/`warehouse`/`account`/`region`/`role`/`implementation` arguments -- it builds one
    `ConnectionTarget` after resolving the hostname and passes that down instead.
    """

    server: str
    warehouse: str
    role: str = ""
    implementation: str = "2.0"
    shared_source: bool = False


def snowflake_host(account: str, region: str = "", cloud: str = "") -> str:
    """Build the connector hostname from account identifier parts.

    Accepts an already-qualified host unchanged, so a caller who knows the exact string (from
    `--server`, or from a privatelink or custom-domain deployment) is never second-guessed.
    """
    host = account.strip()
    if not host:
        return ""
    if host.endswith(".snowflakecomputing.com"):
        return host
    suffix = ".".join(p for p in (region, cloud) if p)
    if suffix:
        host = f"{host}.{suffix}"
    return f"{host}.snowflakecomputing.com"


__all__ = ["ConnectionTarget", "snowflake_host"]
