# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Format strings: chosen from what the generator knows, never from what a name suggests.

For a measure the first of these that gives a format wins:

1. the overlay's `formats` (the first matching pattern);
2. the metric COMMENT's `[pbipgen:format=...]` directive, already lifted onto the measure by
   `passes/measures.py` (and stripped from its description);
3. the *shape* of the DAX the translator emitted -- a single top-level `DIVIDE` of a measure
   by the same measure under fewer filters (a share of a total), or the RATIO_TO_REPORT
   template, is a fraction (`0.0%`); a single top-level count is a whole number (`#,0`);
4. currency, only when the overlay sets `currency` *and* the measure's name contains one of
   the overlay's own tokens -- there is no built-in token list. It sits above type inference
   because every currency candidate also has a numeric type, so below it currency would never
   apply;
5. the metric's declared Snowflake type: scale 0 or an integer type is `#,0`, scale `s` is
   `#,0.` and `min(s, 2)` zeros, the temporal types keep `typemap.get_format_string`. An
   unscaled `NUMBER` or a `FLOAT` gets nothing; Power BI's default is the honest answer.

Shape inference is strict by design. `100 * DIVIDE(a, b)` is already scaled, and a `DIVIDE`
of two different measures (sales per order) has a unit nobody declared, so neither is a
percent. A column gets the overlay's format or, as before, its temporal one.

Every format chosen in steps 3-5 is reported, one INFO PBIGEN122 per table naming each choice
and its source, so an inferred format is auditable and easy to override; steps 1-2 are the
user's own and are not.
"""

from __future__ import annotations

import re
from dataclasses import replace

from pbipgen.config import Overlay, first_match
from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, Measure, Model, Table
from pbipgen.translate.dax import mask_literals
from pbipgen.translate.typemap import base_type, get_format_string, snowflake_to_pbi_type

PERCENT = "0.0%"
WHOLE = "#,0"

_COUNTS = frozenset(
    {
        "COUNT",
        "COUNTA",
        "COUNTROWS",
        "DISTINCTCOUNT",
        "DISTINCTCOUNTNOBLANK",
        "COUNTX",
        "COUNTAX",
    }
)
_FILTER_WRAPPERS = frozenset({"CALCULATE"})
_CALL = re.compile(r"([A-Z][A-Z0-9_.]*)\s*\(")
_SCALE = re.compile(r"\(\s*\d+\s*,\s*(\d+)\s*\)")
# Symbol and decimals per ISO code; any other code is written as the code itself.
_CURRENCIES: dict[str, tuple[str, int]] = {
    "USD": ("$", 2),
    "GBP": ("£", 2),
    "EUR": ("€", 2),
    "JPY": ("¥", 0),
}


def _call(dax: str) -> tuple[str, list[str]] | None:
    """`(function, arguments)` when all of `dax` is one call `F(a, b, ...)`, else None.

    Expects literals already masked, so a comma or parenthesis inside a string is not one.
    """
    text = dax.strip()
    found = _CALL.match(text)
    if found is None or not text.endswith(")"):
        return None
    args: list[str] = []
    depth, start = 0, found.end()
    for index in range(found.end() - 1, len(text)):
        char = text[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0 and index != len(text) - 1:
                return None  # the call closes before the end: `F(a) + 1`
        elif char == "," and depth == 1:
            args.append(text[start:index].strip())
            start = index + 1
    args.append(text[start:-1].strip())
    return found.group(1), args


def _core(dax: str) -> str:
    """`dax` with any `CALCULATE(e, filters...)` wrappers removed: the thing being measured."""
    while (call := _call(dax)) is not None and call[0] in _FILTER_WRAPPERS and call[1]:
        dax = call[1][0]
    return " ".join(dax.split())


def _is_fraction(dax: str) -> bool:
    call = _call(dax)
    if call is not None and call[0] == "IF" and len(call[1]) == 2:
        call = _call(call[1][1])  # the RATIO_TO_REPORT template: IF(guard, DIVIDE(...))
        if call is not None and call[0] == "DIVIDE" and len(call[1]) == 2:
            numerator, total = call[1]
            return total.startswith("SUMX(") and total.endswith(f", {numerator})")
        return False
    if call is None or call[0] != "DIVIDE" or len(call[1]) not in (2, 3):
        return False
    numerator, denominator = call[1][0], call[1][1]
    return numerator != denominator and _core(numerator) == _core(denominator)


def _is_count(dax: str) -> bool:
    call = _call(dax)
    if call is not None and call[0] in _FILTER_WRAPPERS and call[1]:
        call = _call(call[1][0])
    return call is not None and call[0] in _COUNTS


def shape_format(measure: Measure) -> str | None:
    """A format implied by the emitted DAX's shape, or None."""
    dax = mask_literals(measure.dax)
    if _is_fraction(dax):
        return PERCENT
    if _is_count(dax):
        return WHOLE
    return None


def type_format(data_type: str) -> str | None:
    """A format implied by a declared Snowflake type, or None."""
    temporal = get_format_string(data_type)
    if temporal is not None:
        return temporal
    if snowflake_to_pbi_type(data_type) == "int64":
        return WHOLE
    found = _SCALE.search(data_type)
    if base_type(data_type) in ("NUMBER", "DECIMAL", "NUMERIC") and found is not None:
        return "#,0." + "0" * min(int(found.group(1)), 2)
    return None


def currency_format(code: str) -> str:
    """`\\$#,0.00;-\\$#,0.00;\\$#,0.00`: the symbol escaped, an unknown code quoted."""
    known = _CURRENCIES.get(code)
    symbol, decimals = known if known else (code, 2)
    prefix = f"\\{symbol}" if known else f'"{code} "'
    number = "#,0" + ("." + "0" * decimals if decimals else "")
    return f"{prefix}{number};-{prefix}{number};{prefix}{number}"


def _currency(overlay: Overlay | None, measure: Measure) -> str | None:
    if overlay is None or overlay.currency_code is None:
        return None
    name = measure.name.casefold()
    if any(token.casefold() in name for token in overlay.currency_tokens):
        return currency_format(overlay.currency_code)
    return None


def _measure_format(measure: Measure, overlay: Overlay | None) -> tuple[str, str] | None:
    """`(format, source)` for an inferred format; None when explicit or when nothing applies."""
    for found, source in (
        (shape_format(measure), "shape"),
        (_currency(overlay, measure), "currency"),
        (type_format(measure.data_type), "type"),
    ):
        if found:
            return found, source
    return None


def _table(table: Table, overlay: Overlay | None) -> tuple[Table, list[str]]:
    pairs = overlay.formats if overlay else ()
    inferred: list[str] = []
    measures: list[Measure] = []
    for measure in table.measures:
        fmt = first_match(pairs, table.name, measure.name) or measure.format_string
        if not fmt:
            found = _measure_format(measure, overlay)
            if found is not None:
                fmt = found[0]
                inferred.append(f"{measure.name}: {found[0]} ({found[1]})")
        measures.append(
            measure if fmt == measure.format_string else replace(measure, format_string=fmt)
        )
    columns: list[Column] = []
    for column in table.columns:
        fmt = first_match(pairs, table.name, column.name)
        columns.append(column if fmt is None else replace(column, format_string=fmt))
    return replace(table, measures=tuple(measures), columns=tuple(columns)), inferred


def apply_formats(model: Model, overlay: Overlay | None = None) -> Model:
    """Set every measure's format string, and overlay formats on columns; report inferences."""
    tables: list[Table] = []
    diagnostics: list[Diagnostic] = []
    for table in model.tables:
        table, inferred = _table(table, overlay)
        tables.append(table)
        if inferred:
            diagnostics.append(
                Diagnostic(
                    code=Code.FORMAT_INFERRED,
                    severity=Severity.INFO,
                    subject=table.name,
                    message=f"{len(inferred)} measure format(s) inferred from DAX shape, "
                    "currency tokens or declared type",
                    detail="; ".join(inferred),
                    remedy="override with the overlay's formats, or a [pbipgen:format=...] "
                    "directive in the metric's COMMENT",
                )
            )
    return model.with_tables(tables).add_diagnostics(diagnostics)


__all__ = ["PERCENT", "WHOLE", "apply_formats", "currency_format", "shape_format", "type_format"]
