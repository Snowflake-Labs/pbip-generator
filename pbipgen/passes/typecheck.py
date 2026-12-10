# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Report a Snowflake type the typemap does not recognize.

`translate/typemap.snowflake_to_pbi_type` silently falls back to `DEFAULT_PBI_TYPE` ("string")
for any base type outside `SNOWFLAKE_TO_PBI_TYPE` -- deliberately, so a type introduced by a
future Snowflake release does not crash generation. But a silent fallback is exactly the kind
of guess this project otherwise always reports, so this pass walks the final column list and
raises `Code.UNKNOWN_DATA_TYPE` for anything the typemap would have to guess at, without
changing what gets emitted.
"""

from __future__ import annotations

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Model
from pbipgen.translate.typemap import SNOWFLAKE_TO_PBI_TYPE, base_type


def report_unknown_data_types(model: Model) -> Model:
    """Warn for every column whose `data_type` falls outside the typemap's known vocabulary."""
    diagnostics: list[Diagnostic] = []
    for table in model.tables:
        for column in table.columns:
            if not column.data_type:
                continue
            if base_type(column.data_type) in SNOWFLAKE_TO_PBI_TYPE:
                continue
            diagnostics.append(
                Diagnostic(
                    code=Code.UNKNOWN_DATA_TYPE,
                    severity=Severity.WARNING,
                    subject=f"{table.name}.{column.name}",
                    message=(
                        f"data type {column.data_type!r} is not in the typemap's known "
                        "vocabulary, so it falls back to string rather than a guessed native type"
                    ),
                    remedy=(
                        "if this is a real Snowflake type, add it to "
                        "translate/typemap.SNOWFLAKE_TO_PBI_TYPE"
                    ),
                )
            )
    return model.add_diagnostics(diagnostics)


__all__ = ["report_unknown_data_types"]
