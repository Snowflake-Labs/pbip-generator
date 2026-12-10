# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Type mappings between Snowflake / Apache OSSIE and Power BI.

Ported from an earlier prototype unchanged: the mapping table and the
`NUMBER(N,0) -> int64` rule were carried over from an earlier customer-delivery pipeline, and
the DATE/TIME -> `dateTime` collapse was learned from a real Power BI Desktop load failure
("Cannot convert value 'date' to required type 'DataType'") rather than from documentation --
TOM's `DataType` enum has no distinct Date or Time member.

`get_format_string` is the other half of the Date/Time story: since `snowflake_to_pbi_type`
collapses DATE/TIME/TIMESTAMP* to the same `dataType`, `formatString` is what actually
distinguishes them in the emitted model.
"""

from __future__ import annotations

import re

# Snowflake type to Power BI TMDL dataType mapping.
SNOWFLAKE_TO_PBI_TYPE = {
    # String types
    "VARCHAR": "string",
    "CHAR": "string",
    "CHARACTER": "string",
    "STRING": "string",
    "TEXT": "string",
    "BINARY": "string",
    "VARBINARY": "string",
    # Numeric types
    # Integer types -> int64 (TMDL has no int32, all map to int64)
    "INT": "int64",
    "INTEGER": "int64",
    "BIGINT": "int64",
    "SMALLINT": "int64",
    "TINYINT": "int64",
    "BYTEINT": "int64",
    # Decimal types -> decimal (for NUMBER, DECIMAL, NUMERIC without precision or with
    # non-zero scale; NUMBER(N,0) is handled separately in the function below)
    "NUMBER": "decimal",
    "DECIMAL": "decimal",
    "NUMERIC": "decimal",
    "FIXED": "decimal",  # internal Snowflake fixed-point type
    # Float types -> double
    "FLOAT": "double",
    "FLOAT4": "double",
    "FLOAT8": "double",
    "DOUBLE": "double",
    "DOUBLE PRECISION": "double",
    "REAL": "double",
    # Boolean
    "BOOLEAN": "boolean",
    # Date/Time types -- the Tabular Object Model's DataType enum has no distinct Date or Time
    # member, only DateTime. DATE and TIME must map to "dateTime" too; get_format_string() is
    # what actually gives DATE/TIME columns their date-only/time-only display format.
    "DATE": "dateTime",
    "DATETIME": "dateTime",
    "TIME": "dateTime",
    "TIMESTAMP": "dateTime",
    "TIMESTAMP_LTZ": "dateTime",
    "TIMESTAMP_NTZ": "dateTime",
    "TIMESTAMP_TZ": "dateTime",
    # Semi-structured types (stored as string in Power BI)
    "VARIANT": "string",
    "OBJECT": "string",
    "ARRAY": "string",
    # Geospatial types (stored as string -- GeoJSON/WKT representation)
    "GEOGRAPHY": "string",
    "GEOMETRY": "string",
    # Vector/AI types (stored as string)
    "VECTOR": "string",
    # Time interval types (stored as string)
    "INTERVAL": "string",
}

# Default type for unknown Snowflake types.
DEFAULT_PBI_TYPE = "string"

# Every dataType value TOM will accept. Asserted against by tests, so that a typo in the table
# above becomes a test failure rather than a Desktop load failure with no error text.
VALID_PBI_TYPES = frozenset({"string", "int64", "decimal", "double", "boolean", "dateTime"})

_SCALE = re.compile(r"\((\d+),(\d+)\)")


def base_type(snowflake_type: str) -> str:
    """Strip precision/scale and normalise case: `NUMBER(10,2)` -> `NUMBER`."""
    if not snowflake_type:
        return ""
    return snowflake_type.upper().strip().split("(")[0].strip()


def snowflake_to_pbi_type(snowflake_type: str) -> str:
    """Convert a Snowflake data type to a Power BI TMDL dataType.

    Args:
        snowflake_type: The Snowflake data type (e.g. "VARCHAR", "NUMBER(10,2)")

    Returns:
        The corresponding Power BI TMDL dataType (e.g. "string", "decimal")
    """
    if not snowflake_type:
        return DEFAULT_PBI_TYPE

    upper_type = snowflake_type.upper().strip()
    base = base_type(upper_type)

    # NUMBER/DECIMAL/NUMERIC with explicit scale=0 are whole numbers -> int64, e.g.
    # NUMBER(38,0) -> int64, NUMBER(18,2) -> decimal, NUMBER -> decimal.
    if base in ("NUMBER", "DECIMAL", "NUMERIC"):
        m = _SCALE.search(upper_type)
        if m and int(m.group(2)) == 0:
            return "int64"

    return SNOWFLAKE_TO_PBI_TYPE.get(base, DEFAULT_PBI_TYPE)


def get_format_string(snowflake_type: str) -> str | None:
    """Get the Power BI format string for a given Snowflake type.

    Returns None if no special formatting is needed. This carries the entire distinction
    between a DATE, a TIME, and a TIMESTAMP in the emitted model, because
    `snowflake_to_pbi_type` collapses all three to `dateTime`.
    """
    base = base_type(snowflake_type)

    if base == "DATE":
        return "yyyy-MM-dd"
    elif base in ("DATETIME", "TIMESTAMP", "TIMESTAMP_LTZ", "TIMESTAMP_NTZ", "TIMESTAMP_TZ"):
        return "yyyy-MM-dd HH:mm:ss"
    elif base == "TIME":
        return "HH:mm:ss"

    return None


def is_numeric(snowflake_type: str) -> bool:
    """Whether a type is summable, used to decide a fact column's default aggregation."""
    return snowflake_to_pbi_type(snowflake_type) in ("int64", "decimal", "double")


# Apache OSSIE's `DataType` enum, verified against the vendored schema
# (`core-spec/ossie-schema.json` in github.com/apache/ossie, commit-pinned in
# `pbipgen/adapters/ossie/schema/`): exactly
# String | Integer | Decimal | Float | Boolean | Date | Time | DateTime | DateTimeTz | Opaque.
# `Time` here has no timezone or offset; `DateTimeTz` identifies an instant using an
# offset/timezone but does not guarantee preserving a *named* timezone, so it still collapses
# to Power BI's single `dateTime` type same as everything else temporal. `Opaque` has no Power
# BI representation at all -- it is refused by name (Code.UNSUPPORTED_OPAQUE_DATATYPE) rather
# than silently downgraded to string, per the plan's "refuse loudly, never guess" decision; the
# schema's own docs say to use `Opaque` for "a known type outside the portable vocabulary",
# which is exactly the case this generator must not guess at.
OSSIE_TO_PBI_TYPE = {
    "String": "string",
    "Integer": "int64",
    "Decimal": "decimal",
    "Float": "double",
    "Boolean": "boolean",
    "Date": "dateTime",
    "Time": "dateTime",
    "DateTime": "dateTime",
    "DateTimeTz": "dateTime",
}

# OSSIE datatypes with no Power BI representation. Never present in OSSIE_TO_PBI_TYPE and never
# silently mapped to a fallback -- see Code.UNSUPPORTED_OPAQUE_DATATYPE.
OSSIE_OPAQUE_DATATYPES = frozenset({"Opaque"})


def ossie_to_pbi_type(ossie_type: str) -> str | None:
    """Convert an OSSIE field `DataType` to a Power BI TMDL dataType.

    OSSIE's enum is a fixed, case-sensitive vocabulary (`String`, `Integer`, ... `Opaque`), not
    a free-form SQL type string like Snowflake's, so this does no case-folding or precision
    stripping -- an unrecognised spelling is exactly as much a refusal as `Opaque` itself.
    Returns `None` for `Opaque` and for anything not in the vendored schema's enum; callers
    must treat `None` as a hard refusal, not as "fall back to string".
    """
    if not ossie_type:
        return None
    if ossie_type in OSSIE_OPAQUE_DATATYPES:
        return None
    return OSSIE_TO_PBI_TYPE.get(ossie_type)
