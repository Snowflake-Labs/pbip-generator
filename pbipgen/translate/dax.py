# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Bounded SQL -> DAX translator.

The contract: this module matches a closed whitelist of expression shapes and **raises** on
everything else, naming the construct and quoting the offending text. It never emits a
best-effort guess. The only failure mode this project cannot have is a silently wrong number,
and a translator that approximates an unfamiliar expression produces exactly that -- a model
that loads, refreshes, and reports the wrong figure with no indication anything went wrong.

Correctness rules that are not obvious and each have a named test:

* `COUNT(DISTINCT x)` -> `DISTINCTCOUNTNOBLANK`, never `DISTINCTCOUNT`. DAX `DISTINCTCOUNT`
  counts BLANK as a distinct value; SQL `COUNT(DISTINCT x)` ignores NULL. On any nullable
  column the two answers differ by one.
* `CASE` filters -> `CALCULATE(..., KEEPFILTERS(...))`. A bare `CALCULATE` *replaces* the
  filter on that column, so a user slicing to another value silently sees the hard-coded one.
  Only a single-branch `CASE` whose ELSE is absent/NULL (or 0 under SUM) is a filter; any other
  `CASE`/`IFF` inside an aggregate is row-level and becomes `AGGX(T, IF(...))` or
  `AGGX(T, SWITCH(TRUE(), ...))`, because the ELSE rows contribute to the result.
* Predicates are a closed grammar: comparisons of a column with a literal or another column,
  `IN`, `BETWEEN`, `IS [NOT] NULL`, `LIKE`/`ILIKE` with only a trailing `%`, boolean columns,
  and `AND`/`OR`/`NOT` over those. DAX coerces BLANK in a comparison (`BLANK < 10` is TRUE)
  where SQL yields NULL, so every atom that BLANK would satisfy gets an explicit
  `NOT ISBLANK(...)` guard; `test_predicate_truth_table.py` checks this against SQL
  three-valued logic. A top-level `AND` is split into one `KEEPFILTERS` per conjunct, which is
  what lets a conjunction span related tables; an `OR` across tables is refused (PBIGEN018).
* Division always becomes `DIVIDE`, never `/`. `NULLIF`-guarded division means "blank on
  zero", which is `DIVIDE`'s default. `DIV0` and `DIV0NULL` both mean "0 on zero", but
  `DIVIDE` also takes its alternate on a BLANK denominator, and the alternate must be a constant,
  so a NULL operand is guarded with `IF(ISBLANK(..), BLANK(), DIVIDE(a, b, 0))` (`DIV0` is NULL
  when either side is, `DIV0NULL` only when the numerator is).
* Measure references are legal only at the top level of scalar arithmetic. Inside an
  aggregate, DAX introduces a hidden `CALCULATE` context transition and evaluates the measure
  per row, which is a different computation.
* An unqualified reference resolves against the metric's own table.

## Why DIV0/DIV0NULL/ZEROIFNULL are rewritten before parsing

sqlglot desugars them into `If` trees, so matching them would mean matching that desugaring.
That is fragile across sqlglot versions, and recovering the source function from its
desugaring is guesswork. So these three names are rewritten to private sentinels that sqlglot
leaves as opaque function calls, and handled explicitly.
"""

from __future__ import annotations

import calendar
import operator
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, NamedTuple, TypeVar, cast

import sqlglot
from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity, TranslationError

_T = TypeVar("_T")

# ---------------------------------------------------------------------------
# Pre-parse rewriting
# ---------------------------------------------------------------------------

_SENTINEL_PREFIX = "PBIGEN_"

# Snowflake functions sqlglot desugars, mapped to sentinels it will leave alone.
_PRESERVE_AS_SENTINEL = ("DIV0NULL", "DIV0", "ZEROIFNULL", "IFNULL", "NVL")

_SENTINEL_PATTERNS = [
    (name, re.compile(rf"(?<![A-Za-z0-9_]){name}\s*\(", re.IGNORECASE))
    for name in _PRESERVE_AS_SENTINEL
]


# `PARTITION BY EXCLUDING d, ...` is semantic-view window syntax that no general SQL parser
# accepts. Rewritten into a sentinel call, `PARTITION BY PBIGEN_EXCLUDING(d, ...)`, it parses as
# an ordinary partition expression and `_window` reads the excluded dimensions back out of it.
# The list ends where the next window clause (ORDER BY, a ROWS / RANGE frame) or the OVER's own
# closing parenthesis begins.
_EXCLUDING = re.compile(
    r"(?<![A-Za-z0-9_])PARTITION\s+BY\s+EXCLUDING\s+(.*?)"
    r"(?=\s+ORDER\s+BY|\s+ROWS\b|\s+RANGE\b|\s*\))",
    re.IGNORECASE | re.DOTALL,
)


def _apply_sentinels(sql: str) -> str:
    out = sql
    for name, pattern in _SENTINEL_PATTERNS:
        out = pattern.sub(f"{_SENTINEL_PREFIX}{name}(", out)
    return _EXCLUDING.sub(rf"PARTITION BY {_SENTINEL_PREFIX}EXCLUDING(\1)", out)


_EXCLUDING_SENTINEL = re.compile(
    rf"{_SENTINEL_PREFIX}EXCLUDING\((.*?)\)(?=\s+ORDER\s+BY|\s+ROWS\b|\s+RANGE\b|\s*\))"
)


def _remove_sentinels(sql: str) -> str:
    """Undo `_apply_sentinels` in rendered SQL, so a diagnostic quotes what the user wrote."""
    out = _EXCLUDING_SENTINEL.sub(r"EXCLUDING \1", sql)
    return out.replace(_SENTINEL_PREFIX, "")


def parse_snowflake(sql: str) -> exp.Expr:
    """`sql` parsed the way the translator parses it, semantic-view extensions included."""
    return sqlglot.parse_one(_apply_sentinels(sql), read="snowflake")


def render_snowflake(node: exp.Expr) -> str:
    """`node` rendered the way a translator diagnostic's `detail` quotes it."""
    return _remove_sentinels(node.sql(dialect="snowflake"))


# Constructs classified *before* parsing, because sqlglot cannot parse them and so cannot
# classify them. Naming the construct is the entire value of the diagnostic: left to the parser
# these would all be reported as "could not be parsed", which tells the owner of the semantic
# view nothing about *why*.
#
# Order matters: a QUALIFY clause also contains a window function, and the QUALIFY is the more
# useful thing to name. Window functions themselves are parsed and classified by `_window`.
_PREPARSE_REFUSALS: list[tuple[re.Pattern[str], Code, str, str]] = [
    (
        re.compile(r"(?<![A-Za-z0-9_])QUALIFY(?![A-Za-z0-9_])", re.IGNORECASE),
        Code.UNSUPPORTED_QUALIFY,
        "QUALIFY has no DAX equivalent; it filters on a window function result",
        "materialise the filtered result as a view and expose it as a logical table",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_])(?:LATERAL|FLATTEN)(?![A-Za-z0-9_])", re.IGNORECASE),
        Code.UNSUPPORTED_LATERAL,
        "LATERAL / FLATTEN expands semi-structured data, which a DAX measure cannot do",
        "flatten the structure in a view and expose the result as a logical table",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9_])(?:SELECT|FROM)(?![A-Za-z0-9_])", re.IGNORECASE),
        Code.UNSUPPORTED_SUBQUERY,
        "expression contains a subquery or full SELECT statement, not a scalar expression",
        "materialise the query as a view and expose it as a logical table",
    ),
]


# ---------------------------------------------------------------------------
# Emission precedence
# ---------------------------------------------------------------------------

_PREC_ATOM = 4
_PREC_MUL = 3
_PREC_ADD = 2

# DAX functions this module is allowed to emit. The linter checks generated text against this,
# so a typo becomes a named failure instead of an "invalid model" dialog with no error text.
EMITTED_DAX_FUNCTIONS = frozenset(
    {
        "SUM",
        "AVERAGE",
        "MIN",
        "MAX",
        "COUNTA",
        "COUNTROWS",
        "DISTINCTCOUNTNOBLANK",
        "DIVIDE",
        "CALCULATE",
        "KEEPFILTERS",
        "SUMX",
        "AVERAGEX",
        "MINX",
        "MAXX",
        # A metric's USING (...) -- see `passes/measures.py::_apply_using`.
        "USERELATIONSHIP",
        # Statistical aggregates, and the IF/COUNTX guard the sample forms need -- see
        # `_STATISTICS`.
        "MEDIAN",
        "MEDIANX",
        "STDEV.S",
        "STDEVX.S",
        "STDEV.P",
        "STDEVX.P",
        "VAR.S",
        "VARX.S",
        "VAR.P",
        "VARX.P",
        "IF",
        "COUNTX",
        # Predicates and row-level CASE -- see `_bool` and `_case_aggregate`.
        "ISBLANK",
        "NOT",
        "TRUE",
        "FALSE",
        "DATE",
        "EXACT",
        "LEFT",
        "SWITCH",
        # Window metrics -- see `_window`.
        "ISINSCOPE",
        "ALLSELECTED",
        "CALCULATETABLE",
        "SUMMARIZE",
        "TOPN",
        "EDATE",
        "RANK",
        "ROWNUMBER",
        "INDEX",
        "WINDOW",
        "ORDERBY",
        # Percentiles -- see `_within_group` and `_percentile_disc`.
        "PERCENTILE.INC",
        "PERCENTILEX.INC",
        "VALUES",
        "EARLIER",
        # Row-level scalar functions -- see `_SCALAR_FUNCTIONS`, `_scalar_digits`,
        # `_scalar_substring` and `_datediff`.
        "ABS",
        "SIGN",
        "SQRT",
        "EXP",
        "LN",
        "POWER",
        "UPPER",
        "LOWER",
        "LEN",
        "RIGHT",
        "ROUND",
        "TRUNC",
        "YEAR",
        "MONTH",
        "DAY",
        "QUARTER",
        "DATEDIFF",
        # COALESCE/IFNULL/NVL, multi-column distinct counts, LIKE/ILIKE and TIMESTAMP literals.
        "COALESCE",
        "FILTER",
        "CONTAINSSTRING",
        "CONTAINSSTRINGEXACT",
        "TIME",
        # A related table's column in a row context -- see `_resolved_column`.
        "RELATED",
        # A metric's NON ADDITIVE BY -- see `passes/measures.py::_apply_non_additive`.
        "ALL",
        "ISEMPTY",
    }
)

# DAX's SUM/AVERAGE/MIN/MAX (and, by the same restriction, COUNTA) accept only a bare column
# reference as their single argument -- verified live via `te validate`'s DAX0002 ("The SUM
# function only accepts a column reference"), triggered by a real semantic-view metric shape
# (`SUM(price * (1 - discount))`). An arithmetic expression must use the row-context iterator
# form instead. COUNTA has no `COUNTAX`; a COUNT over an expression becomes COUNTX -- see
# `_render_aggregate_call`.
# The aggregates whose X-iterator over a finer-grain metric is Snowflake's nested aggregation.
_NESTED_AGGREGATES = frozenset({"SUM", "AVERAGE", "MIN", "MAX"})
# What a finer metric may sit under inside a nested aggregate: each treats BLANK as SQL treats
# NULL once translated (comparisons get `NOT ISBLANK` guards).
_BLANK_PRESERVING = (
    exp.Paren,
    exp.Case,
    exp.If,
    exp.Coalesce,
    exp.Predicate,
    exp.Connector,
    exp.Not,
)
_AGGREGATE_TO_ITERATOR = {
    "SUM": "SUMX",
    "AVERAGE": "AVERAGEX",
    "MIN": "MINX",
    "MAX": "MAXX",
    "MEDIAN": "MEDIANX",
    "STDEV.S": "STDEVX.S",
    "STDEV.P": "STDEVX.P",
    "VAR.S": "VARX.S",
    "VAR.P": "VARX.P",
    "PERCENTILE.INC": "PERCENTILEX.INC",
}

# Snowflake statistical aggregate -> (DAX function, minimum non-NULL count for a value).
#
# Checked live against Snowflake: STDDEV/VARIANCE (the sample forms) return NULL for a single
# non-NULL input and STDDEV_POP/VAR_POP return 0; all four return NULL over no input, and all
# ignore NULLs. DAX's sample functions raise an error on a single value rather than returning
# BLANK, so they are guarded by a count of non-blank values and fall through to IF's BLANK --
# the DAX spelling of NULL. The population forms are guarded at zero so an empty filter context
# is BLANK by construction rather than by whatever the engine does with an empty set. MEDIAN
# over no rows is already BLANK in DAX and needs no guard.
_STATISTICS: dict[type, tuple[str, int]] = {
    exp.Median: ("MEDIAN", 0),
    exp.Stddev: ("STDEV.S", 2),
    exp.StddevSamp: ("STDEV.S", 2),
    exp.StddevPop: ("STDEV.P", 1),
    exp.Variance: ("VAR.S", 2),
    exp.VariancePop: ("VAR.P", 1),
}

# Snowflake scalar function -> the DAX function that computes the same value for every non-NULL
# argument. Only exact pairs: the case maps of UPPER/LOWER, LENGTH and LEN both counting
# characters, the calendar parts of a date. Each is wrapped in a BLANK guard by `_scalar`, since
# DAX reads a BLANK argument as zero or "" where Snowflake returns NULL. Functions whose text or
# NULL semantics differ -- TRIM, SUBSTR with negative positions, REPLACE, CONCAT of a number --
# are not here.
_SCALAR_FUNCTIONS: dict[type, str] = {
    exp.Abs: "ABS",
    exp.Sign: "SIGN",
    exp.Sqrt: "SQRT",
    exp.Exp: "EXP",
    exp.Ln: "LN",
    exp.Pow: "POWER",
    exp.Upper: "UPPER",
    exp.Lower: "LOWER",
    exp.Length: "LEN",
    exp.Year: "YEAR",
    exp.Month: "MONTH",
    exp.Day: "DAY",
    exp.DayOfMonth: "DAY",
    exp.Quarter: "QUARTER",
}

# DATEDIFF units both engines count as boundaries crossed. WEEK is absent: the week start
# differs (Snowflake's WEEK_START parameter, DAX's Sunday).
_DATEDIFF_UNITS = frozenset({"YEAR", "QUARTER", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"})

# Bare COUNT is deliberately absent above. DAX COUNT rejects Boolean columns, so emitting it
# risks a refresh-time failure on a column whose type the translator never sees. The linter
# treats it as an error for the same reason DISTINCTCOUNT is treated as one.
BANNED_DAX_FUNCTIONS = frozenset({"COUNT", "DISTINCTCOUNT"})


@dataclass
class TranslationContext:
    """What names mean, for one translation.

    `columns_by_table` and `measures` are keyed case-insensitively because semantic-view
    expressions reference `orders.total_sales` while the objects are `ORDERS` / `TOTAL_SALES`.
    Values preserve the canonical casing that must appear in the emitted DAX.
    """

    # casefolded table name -> (canonical table name, {casefolded column: canonical column})
    columns_by_table: Mapping[str, tuple[str, Mapping[str, str]]] = field(default_factory=dict)
    measures: Mapping[str, str] = field(default_factory=dict)
    home_table: str = ""
    is_derived: bool = False
    # A qualified reference names a column, never a measure (OSSIE 0.3; see
    # `ExtractedMetric.fields_qualified`).
    fields_qualified: bool = False
    # Emit APPROX_PERCENTILE / APPROX_COUNT_DISTINCT as their exact DAX counterparts rather than
    # refusing them (`--allow-approximate`). The results differ by design; see `_approximate`.
    allow_approximate: bool = False
    # Casefolded names of the tables a row of `home_table` reaches through active many-to-one
    # relationships, transitively: exactly the tables `RELATED` can read from its row context.
    related_tables: frozenset[str] = frozenset()
    # Casefolded names of the metrics at a finer grain than `home_table`: homed on a table whose
    # rows reach `home_table` through active many-to-one relationships. Aggregating one is
    # Snowflake's nested aggregation -- the metric per row of the coarser table, then the outer
    # aggregate -- which is what an X-iterator over `home_table` computes (see `_measure_ref`).
    finer_measures: frozenset[str] = frozenset()
    # The subset of `finer_measures` that is a single SUM/AVG/MIN/MAX over columns, and so is
    # NULL (BLANK) over no rows in both languages. A COUNT is 0 in SQL but BLANK in DAX there,
    # which only SUM is indifferent to.
    blank_safe_measures: frozenset[str] = frozenset()

    @classmethod
    def build(
        cls,
        tables: Mapping[str, Sequence[str]],
        measures: Sequence[str] = (),
        *,
        home_table: str = "",
        is_derived: bool = False,
        fields_qualified: bool = False,
        allow_approximate: bool = False,
        related_tables: Iterable[str] = (),
        finer_measures: Iterable[str] = (),
        blank_safe_measures: Iterable[str] = (),
    ) -> TranslationContext:
        """Construct from plain `{table: [column, ...]}` and measure-name data, casefolding the
        lookup keys this class needs internally so callers can pass names in their own casing.
        """
        return cls(
            columns_by_table={
                t.casefold(): (t, {c.casefold(): c for c in cols}) for t, cols in tables.items()
            },
            measures={m.casefold(): m for m in measures},
            home_table=home_table,
            is_derived=is_derived,
            fields_qualified=fields_qualified,
            allow_approximate=allow_approximate,
            related_tables=frozenset(t.casefold() for t in related_tables),
            finer_measures=frozenset(m.casefold() for m in finer_measures),
            blank_safe_measures=frozenset(m.casefold() for m in blank_safe_measures),
        )

    def is_related(self, table: str) -> bool:
        """Whether `RELATED` can read `table` from a row of the home table."""
        return table.casefold() in self.related_tables

    def is_finer(self, measure: str) -> bool:
        """Whether `measure` is at a finer grain than the home table (see `finer_measures`)."""
        return measure.casefold() in self.finer_measures

    def canonical_table(self, name: str) -> str | None:
        """The object's real casing for a table name, resolved case-insensitively, or `None`."""
        entry = self.columns_by_table.get(name.casefold())
        return None if entry is None else entry[0]

    def resolve_column(self, table: str, column: str) -> tuple[str, str] | None:
        """Resolve to (canonical table, canonical column), or None.

        Both halves must come back in the *object's* casing, not the reference's. Semantic-view
        expressions are written `orders.sales_amount` while the objects are `ORDERS` and
        `SALES_AMOUNT`, and DAX resolves `'orders'[X]` against a table literally named `orders`
        -- so echoing the reference's casing produces a model that fails to load.
        """
        entry = self.columns_by_table.get(table.casefold())
        if entry is None:
            return None
        canonical_table, cols = entry
        canonical_column = cols.get(column.casefold())
        if canonical_column is None:
            return None
        return canonical_table, canonical_column

    def resolve_measure(self, name: str) -> str | None:
        """The object's real casing for a measure name, resolved case-insensitively, or `None`."""
        return self.measures.get(name.casefold())


@dataclass
class _Emitted:
    text: str
    precedence: int


@dataclass(frozen=True)
class _Pred:
    """A translated predicate: an atom, or a flattened AND / OR of parts.

    Kept as a tree rather than text so a top-level AND can be split into separate CALCULATE
    filter arguments, and so the tables each part reads are known (one per argument at most).
    """

    op: str  # "atom" | "and" | "or"
    text: str = ""
    parts: tuple[_Pred, ...] = ()
    tables: frozenset[str] = frozenset()

    @staticmethod
    def atom(text: str, tables: frozenset[str]) -> _Pred:
        return _Pred("atom", text=text, tables=tables)

    @staticmethod
    def guard(column: str, tables: frozenset[str]) -> _Pred:
        """`NOT ISBLANK(c)`: excludes the rows where SQL's comparison would be NULL."""
        return _Pred.atom(f"NOT ISBLANK({column})", tables)

    @staticmethod
    def combine(op: str, parts: Sequence[_Pred]) -> _Pred:
        flat: list[_Pred] = []
        seen: set[str] = set()
        for part in parts:
            for leaf in part.parts if part.op == op else (part,):
                key = leaf.render()
                if key not in seen:
                    seen.add(key)
                    flat.append(leaf)
        if len(flat) == 1:
            return flat[0]
        tables = frozenset().union(*(p.tables for p in flat))
        return _Pred(op, parts=tuple(flat), tables=tables)

    def render(self) -> str:
        if self.op == "atom":
            return self.text
        joiner = " && " if self.op == "and" else " || "
        return joiner.join(
            f"({p.render()})" if p.op not in ("atom", self.op) else p.render() for p in self.parts
        )


@dataclass(frozen=True)
class _Literal:
    """A literal's DAX text, and `(kind, value)` for deciding whether BLANK satisfies a test."""

    text: str
    blank_order: tuple[int, object]


_COMPARISONS: dict[type, str] = {
    exp.EQ: "=",
    exp.NEQ: "<>",
    exp.GT: ">",
    exp.GTE: ">=",
    exp.LT: "<",
    exp.LTE: "<=",
}
_NEGATED_OPERATOR = {"=": "<>", "<>": "=", ">": "<=", "<=": ">", ">=": "<", "<": ">="}
_MIRRORED_OPERATOR = {"=": "=", "<>": "<>", ">": "<", "<": ">", ">=": "<=", "<=": ">="}
_OPERATOR_FUNCTIONS: dict[str, Callable[[Any, Any], Any]] = {
    "=": operator.eq,
    "<>": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}
# What a BLANK compares as, per literal kind (boolean, text, number, date). DAX's own rule.
# Dates are `(year, month, day)` tuples: ordered the same way, and no clock module needed.
_BLANK_AS: dict[int, object] = {0: False, 1: "", 2: 0.0, 3: (1899, 12, 30)}


def _blank_satisfies(op: str, blank_order: tuple[int, object]) -> bool:
    kind, value = blank_order
    return bool(_OPERATOR_FUNCTIONS[op](_BLANK_AS[kind], value))


def _text_test(subject: str, op: str, literal: _Literal, *, case_sensitive: bool = True) -> str:
    """`subject op literal`, as `EXACT` for a case-sensitive text (in)equality.

    Ordering operators stay as they are: DAX has no case-sensitive `<` on text.
    """
    if case_sensitive and literal.blank_order[0] == 1 and op in ("=", "<>"):
        test = f"EXACT({subject}, {literal.text})"
        return test if op == "=" else f"NOT {test}"
    return f"{subject} {op} {literal.text}"


_FILTERABLE_AGGREGATES: tuple[type, ...] = (
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Count,
    exp.Median,
    exp.Stddev,
    exp.StddevSamp,
    exp.StddevPop,
    exp.Variance,
    exp.VariancePop,
)


class _Translator:
    """One translation. Not reusable; construct per expression."""

    def __init__(self, name: str, sql: str, ctx: TranslationContext, subject: str) -> None:
        self.name = name
        self.sql = sql
        self.ctx = ctx
        self.subject = subject
        # Depth of enclosing aggregate/iterator functions. Non-zero means a measure reference
        # here would be a context transition rather than a value substitution.
        self._aggregate_depth = 0
        self.referenced_measures: set[str] = set()
        self.referenced_tables: set[str] = set()
        # Numbers each window's DAX variables, so two windows in one expression cannot collide.
        self._window_count = 0
        self._percentile_fraction = ""
        # True while emitting the arguments of a scalar function whose guard already covers
        # every column they read, so nested scalar functions emit no guard of their own.
        self._guarding = False
        # True while emitting an expression evaluated per row of the home table (an X-iterator's
        # argument, a row-level CASE, a FILTER over the home table), where a column of a related
        # table is read through `RELATED` rather than directly.
        self._row_context = False
        # The DAX aggregate whose argument is being emitted, for `_measure_ref`.
        self._outer_aggregate = ""

    # --- failure ---

    def fail(
        self,
        code: Code,
        message: str,
        node: exp.Expression | None = None,
        remedy: str = "",
    ) -> TranslationError:
        """Build a `TranslationError` for this translation, with `node`'s own rendered SQL (or
        the whole expression's, if `node` is omitted) as the diagnostic's `detail`.

        Returned, not raised -- callers raise it themselves (`raise self.fail(...)`), which
        keeps this a plain expression usable in a `raise ... from exc` clause.
        """
        detail = self.sql.strip()
        if node is not None:
            try:
                detail = _remove_sentinels(node.sql(dialect="snowflake"))
            except Exception:
                detail = self.sql.strip()
        return TranslationError(
            Diagnostic(
                code=code,
                severity=Severity.ERROR,
                subject=self.subject,
                message=message,
                detail=detail,
                remedy=remedy,
            )
        )

    # --- entry point ---

    def translate(self) -> str:
        if not self.sql or not self.sql.strip():
            raise self.fail(Code.PARSE_ERROR, "expression is empty")

        # Classify unparseable-but-recognisable constructs before handing anything to sqlglot,
        # so the diagnostic names the construct rather than reporting a parse failure.
        # Over the SQL with every quoted span blanked: `"ORDER"."SELECT"` is a pair of quoted
        # identifiers, not a subquery, and `'... from ...'` is a string. SQL doubles a quote to
        # escape it inside both, which is the rule `mask_literals` already applies.
        scanned = mask_literals(self.sql)
        for pattern, code, message, remedy in _PREPARSE_REFUSALS:
            match = pattern.search(scanned)
            if match:
                raise TranslationError(
                    Diagnostic(
                        code=code,
                        severity=Severity.ERROR,
                        subject=self.subject,
                        message=message,
                        detail=" ".join(self.sql.split()),
                        remedy=remedy,
                    )
                )

        rewritten = _apply_sentinels(self.sql)
        try:
            tree = sqlglot.parse_one(rewritten, read="snowflake")
        except Exception as exc:
            raise self.fail(
                Code.PARSE_ERROR,
                f"could not be parsed as a Snowflake expression ({type(exc).__name__})",
            ) from exc

        if tree is None:
            raise self.fail(Code.PARSE_ERROR, "could not be parsed as a Snowflake expression")

        # A metric expression is a scalar expression. A full statement means the semantic view
        # is doing something Power BI cannot fold, so refuse before trying to interpret it.
        if isinstance(tree, (exp.Select, exp.Subquery, exp.Union)):
            raise self.fail(
                Code.UNSUPPORTED_SUBQUERY,
                "expression is a subquery or full SELECT statement, not a scalar expression",
                tree,
                remedy="materialise the query as a view and expose it as a logical table",
            )

        if not isinstance(tree, exp.Expression):  # pragma: no cover - defensive
            raise self.fail(Code.PARSE_ERROR, "parsed to an unexpected node type")

        emitted = self._emit(tree, needed=0)
        return emitted.text

    # --- dispatch ---

    def _emit(self, node: exp.Expression, needed: int) -> _Emitted:
        handler = self._handler_for(node)
        if handler is None:
            raise self._unsupported(node)
        result = handler(node)
        if result.precedence < needed:
            return _Emitted(f"({result.text})", _PREC_ATOM)
        return result

    def _handler_for(self, node: exp.Expression) -> Callable[[exp.Expression], _Emitted] | None:
        # An explicit table keyed on concrete node type. A closed dict is the whitelist:
        # anything absent raises, and `test_whitelist_is_closed` asserts that property.
        table: dict[type, Callable[[exp.Expression], _Emitted]] = {
            exp.Paren: self._paren,
            exp.Column: self._column,
            exp.Literal: self._literal,
            exp.Neg: self._neg,
            exp.Add: self._add,
            exp.Sub: self._sub,
            exp.Mul: self._mul,
            exp.Div: self._div,
            exp.Sum: self._sum,
            exp.Avg: self._avg,
            exp.Min: self._min,
            exp.Max: self._max,
            exp.Count: self._count,
            exp.CountIf: self._count_if,
            exp.Median: self._statistic,
            exp.Stddev: self._statistic,
            exp.StddevSamp: self._statistic,
            exp.StddevPop: self._statistic,
            exp.Variance: self._statistic,
            exp.VariancePop: self._statistic,
            **{node_type: self._scalar for node_type in _SCALAR_FUNCTIONS},
            exp.Round: self._scalar_digits,
            exp.Trunc: self._scalar_digits,
            exp.Left: self._scalar_substring,
            exp.Right: self._scalar_substring,
            exp.DateDiff: self._datediff,
            exp.Nullif: self._nullif_bare,
            exp.Coalesce: self._coalesce,
            exp.Cast: self._cast,
            exp.Anonymous: self._anonymous,
            exp.Window: self._window,
            exp.Case: self._bare_case,
            exp.Filter: self._filter_clause,
            exp.WithinGroup: self._within_group,
            exp.PercentileCont: self._bare_percentile,
            exp.PercentileDisc: self._bare_percentile,
            exp.ApproxQuantile: self._approximate,
            exp.ApproxDistinct: self._approximate,
            exp.Hll: self._approximate,
            exp.Mode: self._mode,
            exp.Star: self._star,
        }
        return table.get(type(node))

    def _unsupported(self, node: exp.Expression) -> TranslationError:
        if isinstance(node, (exp.Select, exp.Subquery, exp.Union)):
            return self.fail(
                Code.UNSUPPORTED_SUBQUERY,
                "subqueries cannot be expressed as a DAX measure",
                node,
                remedy="materialise the subquery upstream in a view",
            )
        # Report what the user wrote, not sqlglot's internal node name: a diagnostic naming
        # `GroupConcat` when the user wrote `LISTAGG` sends them looking for the wrong thing.
        try:
            rendered = node.sql(dialect="snowflake")
        except Exception:
            rendered = str(node)
        func_name = self._function_name(node)
        if func_name:
            return self.fail(
                Code.UNSUPPORTED_FUNCTION,
                f"{func_name} has no DAX equivalent this translator will emit",
                node,
                remedy=(
                    f"replace {func_name} in the semantic view with an expression built from "
                    "SUM/AVG/MIN/MAX/COUNT, or supply hand-written DAX via overrides"
                ),
            )
        return self.fail(
            Code.UNSUPPORTED_EXPRESSION,
            f"unsupported expression of type {type(node).__name__} ({rendered})",
            node,
        )

    @staticmethod
    def _function_name(node: exp.Expression) -> str:
        """The name the user wrote, recovered from regenerated SQL."""
        if isinstance(node, exp.Anonymous):
            return str(node.this).upper()
        if isinstance(node, exp.Func):
            try:
                rendered = node.sql(dialect="snowflake")
            except Exception:
                return type(node).__name__.upper()
            match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(", rendered)
            if match:
                return match.group(1).upper()
            return type(node).__name__.upper()
        return ""

    # --- leaves ---

    def _paren(self, node: exp.Expression) -> _Emitted:
        # Source parentheses carry no information: grouping is re-derived from precedence on
        # the way out, which also normalises `(DIVIDE(a,b)) * 100` to `DIVIDE(a,b) * 100` and
        # keeps golden output stable against cosmetic edits to the semantic view.
        return self._emit(node.this, needed=0)

    def _literal(self, node: exp.Expression) -> _Emitted:
        literal = cast(exp.Literal, node)
        if literal.is_string:
            escaped = str(literal.this).replace('"', '""')
            return _Emitted(f'"{escaped}"', _PREC_ATOM)
        return _Emitted(str(literal.this), _PREC_ATOM)

    def _star(self, node: exp.Expression) -> _Emitted:
        # Only reachable via COUNT(*), which handles it directly.
        raise self._unsupported(node)

    def _column(self, node: exp.Expression) -> _Emitted:
        column = cast(exp.Column, node)
        qualifier = column.table or ""
        name = column.name

        # A bare NULL parses as a column named "null" in some positions.
        if not qualifier and name.upper() == "NULL":
            return _Emitted("BLANK()", _PREC_ATOM)

        if self.ctx.is_derived:
            resolved = self._resolve_as_measure_first(qualifier, name, column)
        else:
            resolved = self._resolve_as_column_first(qualifier, name, column)
        return resolved

    def _resolve_as_column_first(self, qualifier: str, name: str, node: exp.Column) -> _Emitted:
        table = qualifier or self.ctx.home_table
        if qualifier and self.ctx.canonical_table(qualifier) is None:
            # Before blaming the table, check whether this is a measure reference that merely
            # happens to be qualified by its home table.
            measure = self.ctx.resolve_measure(name)
            if measure is not None:
                return self._measure_ref(measure, node)
            raise self.fail(
                Code.UNRESOLVED_REFERENCE,
                f"{qualifier.upper()} is not a logical table in this semantic view",
                node,
            )

        hit = self.ctx.resolve_column(table, name)
        if hit is not None:
            return self._resolved_column(*hit)

        measure = self.ctx.resolve_measure(name)
        if measure is not None:
            return self._measure_ref(measure, node)

        raise self.fail(
            Code.UNRESOLVED_REFERENCE,
            f"{name.upper()} is not a column of {table.upper()} nor a metric in this view",
            node,
            remedy="check the reference spelling in the semantic view definition",
        )

    def _resolve_as_measure_first(self, qualifier: str, name: str, node: exp.Column) -> _Emitted:
        if qualifier and self.ctx.fields_qualified:
            hit = self.ctx.resolve_column(qualifier, name)
            if hit is not None:
                return self._resolved_column(*hit)
            raise self.fail(
                Code.UNRESOLVED_REFERENCE,
                f"{qualifier.upper()}.{name.upper()} is not a field of a dataset in this model",
                node,
                remedy="reference a declared field, or AGG(dataset.metric) for a metric",
            )
        measure = self.ctx.resolve_measure(name)
        if measure is not None:
            return self._measure_ref(measure, node)

        table = qualifier or self.ctx.home_table
        hit = self.ctx.resolve_column(table, name)
        if hit is not None:
            return self._resolved_column(*hit)

        raise self.fail(
            Code.UNRESOLVED_REFERENCE,
            f"{name.upper()} is not a metric in this view nor a column of {table.upper()}",
            node,
            remedy="check the reference spelling in the semantic view definition",
        )

    def _resolved_column(self, table: str, column: str) -> _Emitted:
        """A resolved column reference, through `RELATED` when a row context needs it.

        In a row context over the home table, a bare reference to another table's column is a
        DAX error; `RELATED` follows the active many-to-one path to the single row the SQL join
        reaches, so it reads the same value. Recorded as reading the home table, because that is
        the only table the row context needs: the caller's single-table checks then hold.
        """
        reference = _column_ref(table, column)
        home = self.ctx.home_table
        if self._row_context and home and table != home and self.ctx.is_related(table):
            self.referenced_tables.add(home)
            return _Emitted(f"RELATED({reference})", _PREC_ATOM)
        self.referenced_tables.add(table)
        return _Emitted(reference, _PREC_ATOM)

    def _in_row_context(self, emit: Callable[[], _T]) -> _T:
        saved, self._row_context = self._row_context, True
        try:
            return emit()
        finally:
            self._row_context = saved

    def _measure_ref(self, measure: str, node: exp.Expression) -> _Emitted:
        if self._aggregate_depth > 0 and not self._nested_aggregation(measure, node):
            raise self.fail(
                Code.MEASURE_REF_IN_ITERATOR,
                (
                    f"metric {measure} is referenced inside an aggregate. In DAX an aggregate "
                    "over a measure triggers a context transition and evaluates the measure "
                    "once per row, which is a different computation from the SQL unless the "
                    "metric is at a finer grain than the table it is aggregated over"
                ),
                node,
                remedy=(
                    f"reference the underlying column instead of the metric {measure}, define "
                    "the aggregation directly, or home the outer metric on a table that "
                    f"{measure}'s table relates to many-to-one (nested aggregation)"
                ),
            )
        self.referenced_measures.add(measure)
        return _Emitted(f"[{measure}]", _PREC_ATOM)

    def _nested_aggregation(self, measure: str, node: exp.Expression) -> bool:
        """Whether `AGG(measure)` here is Snowflake's nested aggregation, which DAX has exactly.

        A metric at a finer grain than the home table (`TranslationContext.finer_measures`) is
        evaluated per row of the home table and then aggregated: `AVG(orders.total)` homed on
        REGION is the average over regions of each region's total. `AVERAGEX('REGION', [TOTAL])`
        is the same computation, its context transition being the per-row evaluation. Only in
        the row context of one SUM/AVG/MIN/MAX, and only under SUM for a metric whose empty
        value differs between the languages (a COUNT: 0 in SQL, BLANK in DAX).

        The metric is BLANK for a home row with no finer rows, where SQL has NULL. Comparisons
        are guarded for that and CASE/COALESCE agree, but arithmetic does not (`BLANK() + 1`
        is 1, `NULL + 1` is NULL), so the metric may sit only under those on its way up.
        """
        if not (self._row_context and self.ctx.home_table and self.ctx.is_finer(measure)):
            return False
        parent = node.parent
        while parent is not None and not isinstance(parent, exp.AggFunc):
            if not isinstance(parent, _BLANK_PRESERVING):
                return False
            parent = parent.parent
        if self._aggregate_depth != 1 or self._outer_aggregate not in _NESTED_AGGREGATES:
            return False
        return self._outer_aggregate == "SUM" or measure.casefold() in self.ctx.blank_safe_measures

    def _names_finer_measure(self, node: exp.Expression) -> bool:
        """Whether `node` reads a metric at a finer grain than the home table."""
        for column in node.find_all(exp.Column):
            measure = self.ctx.resolve_measure(column.name)
            if measure is None or not self.ctx.is_finer(measure):
                continue
            if self.ctx.is_derived:
                return True
            table = column.table or self.ctx.home_table
            if self.ctx.resolve_column(table, column.name) is None:
                return True
        return False

    # --- arithmetic ---

    def _neg(self, node: exp.Expression) -> _Emitted:
        inner = self._emit(node.this, needed=_PREC_MUL)
        return _Emitted(f"-{inner.text}", _PREC_MUL)

    def _binary(self, node: exp.Expression, op: str, prec: int, right_prec: int) -> _Emitted:
        left = self._emit(node.this, needed=prec)
        right = self._emit(node.expression, needed=right_prec)
        return _Emitted(f"{left.text} {op} {right.text}", prec)

    def _commutative(self, node: exp.Expression, op: str, prec: int) -> _Emitted:
        """`+`/`*` with operands canonicalized to a fixed, deterministic order.

        Confirmed live (docs/known-limitations.md#multiplication-operand-order-2019) that
        Fabric's DirectQuery SQL fold can silently miscompile a multiplication depending on
        which operand is on the left vs. right of `*` -- a defect in the fold layer, not in this
        translator or in DAX itself. Sorting operands into the same order regardless of the
        source SQL's order is the original 1.2.0 workaround: it can't guarantee
        dodging the underlying engine defect for every column pair, but it makes pbipgen's
        output order-stable and testable.

        This is not the actual fix for a DirectQuery `Mul` inside an aggregate argument --
        `passes/directquery_pushdown.py` removes the DAX-level `*` for that shape entirely by
        pushing it into native SQL before this translator ever sees it, which is why
        `_render_aggregate_call` sees a bare column for those metrics and this function never
        even runs for them. This canonicalization stays in place as the mitigation for
        everything that pass does not touch: `+` (not known to be affected) and any `*` that
        survives on an Import-mode table (harmless there, since Import is proven unaffected).
        """
        left = self._emit(node.this, needed=prec)
        right = self._emit(node.expression, needed=prec)
        if right.text < left.text:
            left, right = right, left
        return _Emitted(f"{left.text} {op} {right.text}", prec)

    def _add(self, node: exp.Expression) -> _Emitted:
        return self._commutative(node, "+", _PREC_ADD)

    def _sub(self, node: exp.Expression) -> _Emitted:
        # Subtraction is not associative, so the right operand needs grouping at equal
        # precedence: `a - (b - c)` must not flatten to `a - b - c`.
        return self._binary(node, "-", _PREC_ADD, _PREC_ADD + 1)

    def _mul(self, node: exp.Expression) -> _Emitted:
        return self._commutative(node, "*", _PREC_MUL)

    def _div(self, node: exp.Expression) -> _Emitted:
        """`a / b` -> `DIVIDE(a, b)`, collapsing a `NULLIF(b, 0)` guard.

        Never emit DAX `/`: SQL raises on a zero denominator, DAX `/` yields Infinity, and an
        Infinity propagates silently through every aggregate above it. DIVIDE yields BLANK.
        """
        numerator = self._emit(node.this, needed=0)
        denominator_node = node.expression

        # `x / NULLIF(y, 0)` is the idiomatic SQL guard and is precisely DIVIDE's behaviour, so
        # the NULLIF is absorbed rather than emitted.
        if isinstance(denominator_node, exp.Nullif) and _is_zero_literal(
            denominator_node.expression
        ):
            denominator_node = denominator_node.this

        denominator = self._emit(denominator_node, needed=0)
        return _Emitted(f"DIVIDE({numerator.text}, {denominator.text})", _PREC_ATOM)

    def _nullif_bare(self, node: exp.Expression) -> _Emitted:
        """`NULLIF(a, literal)` outside a divisor -> `IF(a = literal, BLANK(), a)`.

        Exact without a BLANK guard: when `a` is BLANK both branches are BLANK, so DAX reading
        BLANK as 0 in the comparison cannot change the value. Text compares with EXACT, since
        Snowflake's `=` is case-sensitive. A non-literal second operand is refused: `a = b` with a
        BLANK `b` is TRUE for a zero `a` in DAX, and text columns would need a type to choose
        EXACT.
        """
        other = _strip_parens(node.expression)
        literal = _strip_parens(other.this) if isinstance(other, exp.Neg) else other
        if not isinstance(literal, exp.Literal):
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                (
                    "NULLIF is translatable as a divide-by-zero guard (`x / NULLIF(y, 0)`) or "
                    "with a literal second argument; a column or expression there has no exact "
                    "DAX comparison"
                ),
                node,
                remedy="compare against a literal, or handle the NULL in the base view",
            )
        value = self._emit(node.this, needed=_PREC_ATOM)
        test = self._emit(other, needed=0)
        if literal.is_string:
            condition = f"EXACT({value.text}, {test.text})"
        else:
            condition = f"{value.text} = {test.text}"
        return _Emitted(f"IF({condition}, BLANK(), {value.text})", _PREC_ATOM)

    def _coalesce(self, node: exp.Expression) -> _Emitted:
        return self._coalesce_arguments([node.this, *list(node.expressions or [])])

    def _coalesce_arguments(self, args: list[exp.Expression]) -> _Emitted:
        if len(args) == 2 and _is_zero_literal(args[1]):
            inner = self._emit(args[0], needed=_PREC_ADD)
            # DAX aggregates return BLANK over an empty filter context, and BLANK + 0 is 0.
            # Emitted rather than dropped: dropping it would change the value at any grain that
            # selects no rows, which is exactly where this idiom earns its keep.
            return _Emitted(f"{inner.text} + 0", _PREC_ADD)
        # DAX COALESCE returns its first non-BLANK argument, which is Snowflake's first
        # non-NULL one.
        emitted = ", ".join(self._emit(a, needed=0).text for a in args)
        return _Emitted(f"COALESCE({emitted})", _PREC_ATOM)

    # --- scalar functions ---

    def _guarded(
        self, function: str, arguments: list[exp.Expression], suffix: str = ""
    ) -> _Emitted:
        """`function(arguments...suffix)`, BLANK whenever a non-literal argument is BLANK.

        Snowflake returns NULL for a NULL argument; DAX reads BLANK as 0 or "" (`LEN(BLANK())`
        is 0, `ABS(BLANK())` is 0), so without the guard the value would change wherever the
        column is NULL. A literal is never NULL and needs no guard.
        """
        # Inside a guard on every column the arguments read, a nested scalar needs no guard of
        # its own, so `LENGTH(UPPER(c))` is one IF rather than two.
        outer = self._guarding
        columns = [_column_leaves(a) for a in arguments]
        self._guarding = all(c is not None for c in columns)
        try:
            emitted = [self._emit(a, needed=0).text for a in arguments]
        finally:
            self._guarding = outer
        call = f"{function}({', '.join(emitted)}{suffix})"
        if outer:
            return _Emitted(call, _PREC_ATOM)
        guards: list[str] = []
        for text, leaves in zip(emitted, columns, strict=True):
            if leaves is None:
                guards.append(f"NOT ISBLANK({text})")
                continue
            for leaf in leaves:
                guard = f"NOT ISBLANK({self._emit(leaf, needed=0).text})"
                if guard not in guards:
                    guards.append(guard)
        if not guards:
            return _Emitted(call, _PREC_ATOM)
        return _Emitted(f"IF({' && '.join(guards)}, {call})", _PREC_ATOM)

    def _scalar(self, node: exp.Expression) -> _Emitted:
        arguments = [node.this]
        if node.args.get("expression") is not None:
            arguments.append(node.expression)
        return self._guarded(_SCALAR_FUNCTIONS[type(node)], arguments)

    def _integer_literal(
        self, node: exp.Expression | None, what: str, owner: exp.Expression
    ) -> int:
        value = _strip_parens(node) if node is not None else None
        negative = isinstance(value, exp.Neg)
        if isinstance(value, exp.Neg):
            value = _strip_parens(value.this)
        if not isinstance(value, exp.Literal) or value.is_string or not str(value.this).isdigit():
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                f"{self._function_name(owner)}'s {what} must be an integer literal",
                owner,
                remedy=f"write the {what} as an integer literal",
            )
        return -int(value.this) if negative else int(value.this)

    def _scalar_digits(self, node: exp.Expression) -> _Emitted:
        """ROUND / TRUNC(x[, n]): both round half away from zero, and both truncate toward zero."""
        decimals = node.args.get("decimals")
        digits = 0 if decimals is None else self._integer_literal(decimals, "scale", node)
        function = "ROUND" if isinstance(node, exp.Round) else "TRUNC"
        return self._guarded(function, [node.this], f", {digits}")

    def _scalar_substring(self, node: exp.Expression) -> _Emitted:
        count = self._integer_literal(node.expression, "length", node)
        if count < 0:
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                f"{self._function_name(node)} with a negative length differs between engines",
                node,
            )
        function = "LEFT" if isinstance(node, exp.Left) else "RIGHT"
        return self._guarded(function, [node.this], f", {count}")

    def _datediff(self, node: exp.Expression) -> _Emitted:
        """`DATEDIFF(unit, a, b)` -> `DATEDIFF(a, b, UNIT)`: both count unit boundaries crossed."""
        unit = node.args.get("unit")
        name = str(unit.this).upper() if isinstance(unit, exp.Var) else "DAY"
        if name not in _DATEDIFF_UNITS:
            raise self.fail(
                Code.UNSUPPORTED_FUNCTION,
                f"DATEDIFF in {name} units differs between Snowflake and DAX",
                node,
                remedy="use DAY, MONTH, QUARTER or YEAR",
            )
        return self._guarded("DATEDIFF", [node.expression, node.this], f", {name}")

    def _cast(self, node: exp.Expression) -> _Emitted:
        # A cast is a storage concern that the column's dataType already records. DAX has no
        # equivalent that would not also change the aggregation semantics. A `'yyyy-mm-dd'::DATE`
        # literal is the exception: it is a value, so it becomes `DATE(y, m, d)`.
        day = _cast_date_literal(node)
        if day is not None:
            return _Emitted(f"DATE({day[0]}, {day[1]}, {day[2]})", _PREC_ATOM)
        return self._emit(node.this, needed=0)

    # --- aggregates ---

    def _aggregate(self, node: exp.Expression, dax_function: str) -> _Emitted:
        self._aggregate_depth += 1
        saved, self._outer_aggregate = self._outer_aggregate, dax_function
        try:
            argument = node.this
            case = _as_case(argument)
            if case is not None:
                return self._case_aggregate(node, case, dax_function)
            bare = isinstance(_strip_parens(argument), exp.Column)
            if (bare and not self._names_finer_measure(argument)) or not self.ctx.home_table:
                inner = self._emit(argument, needed=0)
            else:
                inner = self._iterated(argument, node)
        finally:
            self._aggregate_depth -= 1
            self._outer_aggregate = saved
        text = self._render_aggregate_call(dax_function, argument, inner, node)
        return _Emitted(text, _PREC_ATOM)

    def _iterated(self, argument: exp.Expression, node: exp.Expression) -> _Emitted:
        """An X-iterator's argument, emitted per row of the home table.

        A related table's column is read through `RELATED`; any other table's cannot be read
        from that row context at all, so it is refused here rather than emitted as DAX that
        fails to load.
        """
        home = self.ctx.home_table
        emitted, tables = self._capture_tables(
            lambda: self._in_row_context(lambda: self._emit(argument, needed=0))
        )
        foreign = sorted(t for t in tables if t != home)
        if foreign:
            raise self._spans_tables(home, foreign, node, "an aggregate over an expression")
        return emitted

    def _spans_tables(
        self, home: str, foreign: Sequence[str], node: exp.Expression, what: str
    ) -> TranslationError:
        return self.fail(
            Code.PREDICATE_SPANS_TABLES,
            (
                f"{what} is evaluated row by row over {home}, but it reads "
                f"{', '.join(foreign)}, which no active many-to-one relationship from {home} "
                "reaches; DAX row context reads another table only through RELATED, and "
                "RELATED needs such a path"
            ),
            node,
            remedy=(
                f"relate {', '.join(foreign)} to {home} (many-to-one, from {home}), use a "
                "single-branch CASE (a filter, which follows relationships in either "
                "direction), or move the column onto the metric's table"
            ),
        )

    def _render_aggregate_call(
        self, dax_function: str, argument: exp.Expression, value: _Emitted, node: exp.Expression
    ) -> str:
        """`dax_function(value)`, upgraded to the X-iterator form when `argument` is not a bare
        column reference.

        Found live: `SUM(l_extendedprice * (1 - l_discount))` -- a genuine, common metric shape
        (revenue net of discount) -- translated naively to `SUM('T'[A] * (1 - 'T'[B]))`, which
        `te validate` rejects with DAX0002 ("The SUM function only accepts a column reference").
        DAX's SUM/AVERAGE/MIN/MAX (and, by the same restriction, COUNTA) all require a bare
        column as their single argument; an arithmetic expression needs the row-context
        iterator form instead: `SUMX(<table>, <expression>)`.
        """
        # PERCENTILE.INC takes the fraction as its last argument; `_within_group` sets it.
        extra = f", {self._percentile_fraction}" if dax_function == "PERCENTILE.INC" else ""
        # A finer-grain metric is a bare reference too, but `[m]`, which only an iterator takes.
        if isinstance(_strip_parens(argument), exp.Column) and not value.text.startswith("["):
            call = f"{dax_function}({value.text}{extra})"
            counted = f"COUNTA({value.text})"
            return self._guard_statistic(dax_function, call, counted)

        # COUNTA has no iterator spelling, but COUNTX is one: it counts the rows where the
        # expression is non-blank, which is SQL COUNT(expr) -- a count of non-NULL values.
        x_form = "COUNTX" if dax_function == "COUNTA" else _AGGREGATE_TO_ITERATOR.get(dax_function)
        if x_form is None:
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                (
                    f"{dax_function} over a non-column expression has no DAX per-row "
                    "equivalent this translator will emit"
                ),
                node,
                remedy="aggregate a bare column, or materialise the expression as a column",
            )
        # The expression's own columns already resolved against the home table (or a qualified
        # table) during emission, so the home table is always the correct iteration context for
        # a single-table expression -- the only shape this translator's whitelist admits.
        table = _table_ref(self.ctx.home_table)
        call = f"{x_form}({table}, {value.text}{extra})"
        return self._guard_statistic(dax_function, call, f"COUNTX({table}, {value.text})")

    @staticmethod
    def _guard_statistic(dax_function: str, call: str, counted: str) -> str:
        """Wrap a sample/population statistic so it is BLANK where Snowflake returns NULL."""
        minimum = next((n for f, n in _STATISTICS.values() if f == dax_function), 0)
        if dax_function == "PERCENTILE.INC":
            # DAX raises an error over no values where Snowflake returns NULL.
            minimum = 1
        if minimum == 0:
            return call
        # `> 1` / `> 0` rather than `>= 2` / `>= 1`: it reads as the condition Snowflake states.
        return f"IF({counted} > {minimum - 1}, {call})"

    def _statistic(self, node: exp.Expression) -> _Emitted:
        return self._aggregate(node, _STATISTICS[type(node)][0])

    def _bare_percentile(self, node: exp.Expression) -> _Emitted:
        name = "PERCENTILE_DISC" if isinstance(node, exp.PercentileDisc) else "PERCENTILE_CONT"
        raise self.fail(
            Code.PERCENTILE_UNSUPPORTED,
            f"{name} without WITHIN GROUP (ORDER BY ...) is not translatable",
            node,
            remedy=f"write {name}(p) WITHIN GROUP (ORDER BY x)",
        )

    def _within_group(self, node: exp.Expression) -> _Emitted:
        """`PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY x)` -> `PERCENTILE.INC(x, p)`.

        Both interpolate linearly between the closest ranks over the non-NULL values, which is
        the "inclusive" definition, so the two agree exactly. An expression `x` takes the
        `PERCENTILEX.INC(T, x, p)` iterator form, as every other aggregate does. `ORDER BY x DESC`
        is the mirror image: the p-th value descending is the (1 - p)-th ascending, so only the
        fraction changes. The fraction must be a literal in [0, 1] -- a DAX measure has no
        per-query constant to bind a computed one to. `PERCENTILE_DISC` -- see
        `_percentile_disc`.
        """
        function = node.this
        if not isinstance(function, exp.PercentileCont | exp.PercentileDisc):
            raise self._unsupported(node)
        name = "PERCENTILE_DISC" if isinstance(function, exp.PercentileDisc) else "PERCENTILE_CONT"
        if function.args.get("expression") is not None:
            raise self.fail(
                Code.PERCENTILE_UNSUPPORTED,
                f"{name} is translatable only as {name}(p) WITHIN GROUP (ORDER BY x)",
                node,
            )
        fraction = _strip_parens(function.this)
        try:
            if not isinstance(fraction, exp.Literal) or fraction.is_string:
                raise ValueError
            value = Decimal(str(fraction.this))
        except (ValueError, ArithmeticError):
            raise self.fail(
                Code.PERCENTILE_UNSUPPORTED,
                f"{name}'s fraction must be a numeric literal",
                node,
                remedy="write the fraction as a literal between 0 and 1, e.g. 0.9",
            ) from None
        if not Decimal(0) <= value <= Decimal(1):
            raise self.fail(
                Code.PERCENTILE_UNSUPPORTED,
                f"{name}'s fraction {fraction.this} is outside [0, 1]",
                node,
            )
        order = node.expression
        keys = list(order.expressions or []) if isinstance(order, exp.Order) else []
        if len(keys) != 1 or not isinstance(keys[0], exp.Ordered):
            raise self.fail(
                Code.PERCENTILE_UNSUPPORTED,
                f"{name} ... WITHIN GROUP is translatable with exactly one ORDER BY key",
                node,
            )
        key = keys[0]
        if isinstance(function, exp.PercentileDisc):
            descending = bool(key.args.get("desc"))
            return self._percentile_disc(node, key.this, value, descending=descending)
        if key.args.get("desc"):
            value = Decimal(1) - value
        previous = self._percentile_fraction
        self._percentile_fraction = format(value.normalize(), "f")
        try:
            return self._aggregate(exp.Median(this=key.this.copy()), "PERCENTILE.INC")
        finally:
            self._percentile_fraction = previous

    def _percentile_disc(
        self, node: exp.Expression, key: exp.Expression, fraction: Decimal, *, descending: bool
    ) -> _Emitted:
        """`PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY x)`: the smallest non-NULL `x` whose
        cumulative distribution -- the share of non-NULL values `<= x` -- is at least `p`.

        DAX has no discrete percentile, so it is written out from that definition:
        `MINX(FILTER(VALUES(x), NOT ISBLANK(x) && <count of values <= x> * b >= a * COUNTA(x)), x)`
        where `p = a / b` exactly, so no floating-point product decides a tie. The inner count is
        `COUNTROWS(FILTER(T, ...))` with `EARLIER(x)` naming the candidate: FILTER does no context
        transition, so it counts the rows of the measure's own filter context, as does the
        COUNTA. `DESC` reverses the order, so it is the largest `x` with enough values `>= x`.
        Over no values MINX gives BLANK, which is Snowflake's NULL. Only a bare column has a
        VALUES table and an EARLIER, so an expression is refused.
        """
        column = _strip_parens(key)
        if not isinstance(column, exp.Column):
            raise self.fail(
                Code.PERCENTILE_UNSUPPORTED,
                "PERCENTILE_DISC is translatable only over a bare column",
                node,
                remedy="order by a column, or expose the expression as a fact",
            )
        self._aggregate_depth += 1
        try:
            x = self._emit(column, needed=0).text
        finally:
            self._aggregate_depth -= 1
        table = _table_ref(self.ctx.home_table)
        numerator, denominator = fraction.as_integer_ratio()
        comparison, extreme = (">=", "MAXX") if descending else ("<=", "MINX")
        count = f"COUNTROWS(FILTER({table}, NOT ISBLANK({x}) && {x} {comparison} EARLIER({x})))"
        scaled = count if denominator == 1 else f"{count} * {denominator}"
        total = f"{numerator} * COUNTA({x})" if numerator != 1 else f"COUNTA({x})"
        candidates = f"FILTER(VALUES({x}), NOT ISBLANK({x}) && {scaled} >= {total})"
        return _Emitted(f"{extreme}({candidates}, {x})", _PREC_ATOM)

    def _approximate(self, node: exp.Expression) -> _Emitted:
        """APPROX_PERCENTILE / APPROX_COUNT_DISTINCT / HLL: refused unless explicitly allowed.

        DAX has no sketch-based aggregates. With `allow_approximate` the exact counterpart is
        emitted -- `PERCENTILE.INC` and `DISTINCTCOUNTNOBLANK` -- which can differ from
        Snowflake's estimate by design; `passes/measures.py` reports every such measure with
        a WARNING so the difference is never silent.
        """
        name = self._function_name(node) or type(node).__name__.upper()
        if not self.ctx.allow_approximate:
            raise self.fail(
                Code.APPROXIMATE_AGGREGATE_REFUSED,
                (
                    f"{name} is an approximate aggregate; DAX can only compute the exact value, "
                    "which differs from Snowflake's estimate"
                ),
                node,
                remedy=(
                    "pass --allow-approximate to emit the exact DAX aggregate instead, or use "
                    "the exact function (PERCENTILE_CONT, COUNT(DISTINCT ...)) in the view"
                ),
            )
        if isinstance(node, exp.ApproxQuantile):
            extra = [k for k in ("accuracy", "weight") if node.args.get(k) is not None]
            if extra:
                raise self.fail(
                    Code.PERCENTILE_UNSUPPORTED,
                    f"{name} is translatable only with a value and a fraction",
                    node,
                )
            within = exp.WithinGroup(
                this=exp.PercentileCont(this=node.args["quantile"].copy()),
                expression=exp.Order(expressions=[exp.Ordered(this=node.this.copy())]),
            )
            return self._within_group(within)
        argument = node.this
        if isinstance(argument, exp.Distinct):
            targets = list(argument.expressions or [])
        else:
            targets = [argument, *(node.expressions or [])] if argument is not None else []
        if node.args.get("accuracy") is not None or len(targets) != 1:
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                f"{name} over multiple columns has no DAX equivalent; DAX distinct counts "
                "operate on a single column",
                node,
            )
        return self._count(exp.Count(this=exp.Distinct(expressions=[targets[0].copy()])))

    def _mode(self, node: exp.Expression) -> _Emitted:
        """`MODE(col)`: the most frequent value; refused unless `allow_approximate`.

        Snowflake returns an arbitrary one of several equally frequent values; DAX cannot
        reproduce that, so the tie is broken deterministically (the largest value) and every such
        measure is reported with a WARNING. Only a bare column is supported.
        """
        argument = _strip_parens(node.this)
        if not self.ctx.allow_approximate or not isinstance(argument, exp.Column):
            raise self.fail(
                Code.APPROXIMATE_AGGREGATE_REFUSED
                if isinstance(argument, exp.Column)
                else Code.UNSUPPORTED_EXPRESSION,
                "MODE is not exact in DAX: ties are broken arbitrarily in Snowflake"
                if isinstance(argument, exp.Column)
                else "MODE is translatable only over a column",
                node,
                remedy="pass --allow-approximate to emit it with a deterministic tie-break",
            )
        column = self._emit(argument, needed=0).text
        table = column.rsplit("[", 1)[0]
        return _Emitted(
            f"MAXX(TOPN(1, FILTER(VALUES({column}), NOT ISBLANK({column})), "
            f"CALCULATE(COUNTROWS({table})), DESC), {column})",
            _PREC_ATOM,
        )

    def _count_if(self, node: exp.Expression) -> _Emitted:
        """`COUNT_IF(p)` -> `CALCULATE(COUNTROWS(T), KEEPFILTERS(p))`: a filtered row count."""
        table = self.ctx.home_table
        if not table:
            raise self.fail(
                Code.UNRESOLVED_REFERENCE, "COUNT_IF needs a home table to count the rows of", node
            )
        filters = ", ".join(f"KEEPFILTERS({a})" for a in self._filter_arguments(node.this))
        return _Emitted(f"CALCULATE(COUNTROWS({_table_ref(table)}), {filters})", _PREC_ATOM)

    def _sum(self, node: exp.Expression) -> _Emitted:
        return self._aggregate(node, "SUM")

    def _avg(self, node: exp.Expression) -> _Emitted:
        # DAX spells it AVERAGE.
        return self._aggregate(node, "AVERAGE")

    def _min(self, node: exp.Expression) -> _Emitted:
        return self._aggregate(node, "MIN")

    def _max(self, node: exp.Expression) -> _Emitted:
        return self._aggregate(node, "MAX")

    def _count(self, node: exp.Expression) -> _Emitted:
        argument = node.this

        if isinstance(argument, exp.Star):
            table = self.ctx.home_table
            if not table:
                raise self.fail(
                    Code.UNRESOLVED_REFERENCE,
                    "COUNT(*) needs a home table to count the rows of",
                    node,
                )
            # COUNT(*) is a row count, which in DAX is COUNTROWS. COUNTA counts non-blank
            # values of a column, so it is not the same function.
            return _Emitted(f"COUNTROWS({_table_ref(table)})", _PREC_ATOM)

        if isinstance(argument, exp.Distinct):
            targets = list(argument.expressions or [])
            if len(targets) > 1:
                return self._distinct_tuple(node, targets)
            case = _as_case(targets[0])
            if case is not None:
                return self._distinct_case(node, case)
            if not isinstance(_strip_parens(targets[0]), exp.Column):
                raise self.fail(
                    Code.UNSUPPORTED_EXPRESSION,
                    "COUNT(DISTINCT x) is translatable over a column only: DAX "
                    "DISTINCTCOUNTNOBLANK takes a column, not an expression",
                    node,
                    remedy="expose the computed value as a column, then count it distinctly",
                )
            self._aggregate_depth += 1
            try:
                inner = self._emit(targets[0], needed=0)
            finally:
                self._aggregate_depth -= 1
            # DISTINCTCOUNTNOBLANK, never DISTINCTCOUNT: DAX DISTINCTCOUNT counts BLANK as a
            # distinct value while SQL COUNT(DISTINCT x) ignores NULL, so on any nullable
            # column the two differ by exactly one.
            return _Emitted(f"DISTINCTCOUNTNOBLANK({inner.text})", _PREC_ATOM)

        # COUNTA, never COUNT. Found in Power BI Desktop, not by any test:
        #   "Calculation error in measure 'RETURNS'[RETURN_COUNT]: The function COUNT cannot
        #    work with values of type Boolean."
        #
        # DAX COUNT accepts only numbers, dates and strings; COUNTA counts non-blank cells of
        # ANY type, which is exactly what SQL COUNT(col) means (non-NULL). It is therefore the
        # more faithful translation for every type, not merely a Boolean workaround.
        #
        # This has to be unconditional rather than type-dependent, because the translator has
        # no type information -- TranslationContext carries column names only. Emitting the
        # universally-correct function is the only safe option, and picking the type-dependent
        # one would fail at refresh time on a column whose type we never saw.
        return self._aggregate(node, "COUNTA")

    def _distinct_tuple(self, node: exp.Expression, targets: list[exp.Expression]) -> _Emitted:
        """`COUNT(DISTINCT a, b)` -> the rows of `SUMMARIZE(T, a, b)` with no BLANK in them.

        Snowflake counts the distinct tuples with no NULL member; SUMMARIZE groups the visible
        rows by the same columns, and the filter drops every group with a BLANK member.
        """
        if any(not isinstance(_strip_parens(t), exp.Column) for t in targets):
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                "COUNT(DISTINCT a, b, ...) is translatable over bare columns only",
                node,
                remedy="expose each computed value as a column, then count them distinctly",
            )
        self._aggregate_depth += 1
        try:
            columns = [self._emit(t, needed=0).text for t in targets]
        finally:
            self._aggregate_depth -= 1
        home = _table_ref(self.ctx.home_table)
        if any(not c.startswith(f"{home}[") for c in columns):
            raise self.fail(
                Code.PREDICATE_SPANS_TABLES,
                "COUNT(DISTINCT a, b, ...) must count columns of the metric's own table",
                node,
            )
        groups = f"SUMMARIZE({home}, {', '.join(columns)})"
        present = " && ".join(f"NOT ISBLANK({c})" for c in columns)
        return _Emitted(f"COUNTROWS(FILTER({groups}, {present}))", _PREC_ATOM)

    def _distinct_case(self, node: exp.Expression, case: exp.Case) -> _Emitted:
        """`COUNT(DISTINCT CASE WHEN p THEN col END)` -> a filtered DISTINCTCOUNTNOBLANK.

        Only the filter shape: there is no DISTINCTCOUNTX, so a computed or multi-branch value
        has no exact DAX form.
        """
        branches = self._case_branches(case)
        value = _strip_parens(branches[0][1]) if len(branches) == 1 else None
        if (
            not isinstance(value, exp.Column)
            or _is_null(value)
            or not _is_null(case.args.get("default"))
        ):
            raise self.fail(
                Code.UNSUPPORTED_EXPRESSION,
                (
                    "COUNT(DISTINCT CASE ...) is translatable only as one WHEN with a bare column "
                    "and no ELSE; DAX has no per-row distinct-count iterator"
                ),
                node,
                remedy="expose the computed value as a column, then count it distinctly",
            )
        arguments = self._filter_arguments(branches[0][0])
        self._aggregate_depth += 1
        try:
            inner = self._emit(value, needed=0)
        finally:
            self._aggregate_depth -= 1
        filters = ", ".join(f"KEEPFILTERS({a})" for a in arguments)
        return _Emitted(f"CALCULATE(DISTINCTCOUNTNOBLANK({inner.text}), {filters})", _PREC_ATOM)

    # --- CASE ---

    def _bare_case(self, node: exp.Expression) -> _Emitted:
        raise self.fail(
            Code.UNSUPPORTED_EXPRESSION,
            (
                "a CASE expression is only translatable inside an aggregate, as a filtered "
                "aggregation; on its own it would become a row-level calculated column"
            ),
            node,
            remedy="wrap it in the aggregate it is meant to filter, or expose it as a dimension",
        )

    def _case_aggregate(
        self, agg_node: exp.Expression, case: exp.Case, dax_function: str
    ) -> _Emitted:
        """An aggregate over a `CASE` (or `IFF`, normalised to one before this is called).

        Two translations, chosen by shape, never by guesswork:

        * **Filter** -- one `WHEN`, and an `ELSE` that contributes nothing (absent/NULL, or `0`
          under SUM only): `CALCULATE(AGG(v), KEEPFILTERS(p1), KEEPFILTERS(p2), ...)`. This is
          the form that folds best under DirectQuery. KEEPFILTERS is load-bearing: a bare
          `CALCULATE(SUM(x), 'T'[C] = "v")` *replaces* any filter on `C`, so a user slicing to
          another value of `C` would silently see the hard-coded one.
        * **Row-level** -- everything else: `AGGX('home', IF(p, v, e))`, or `SWITCH(TRUE(), ...)`
          for several branches. `ELSE 0` is a filter only for SUM; under AVG/COUNT/MIN/MAX and
          the statistics the zeros are values, so those take this path and keep them.
        """
        branches = self._case_branches(case)
        default = case.args.get("default")
        else_is_nothing = _is_null(default) or (dax_function == "SUM" and _is_zero_literal(default))

        # A finer-grain metric is a value per row of the home table, not a column to filter by.
        if len(branches) == 1 and else_is_nothing and not self._names_finer_measure(case):
            predicate, value = branches[0]
            if _is_null(value):
                raise self.fail(
                    Code.UNSUPPORTED_EXPRESSION,
                    "a filtered aggregate's THEN value is NULL, so it aggregates nothing",
                    case,
                )
            arguments = self._filter_arguments(predicate)
            if dax_function == "COUNTA" and self.ctx.home_table and _is_non_null_literal(value):
                # `COUNT(CASE WHEN p THEN 1 END)` counts the rows where p holds: COUNT_IF(p).
                call_text = f"COUNTROWS({_table_ref(self.ctx.home_table)})"
            else:
                value_emitted = self._emit(value, needed=0)
                call_text = self._render_aggregate_call(dax_function, value, value_emitted, case)
            filters = ", ".join(f"KEEPFILTERS({a})" for a in arguments)
            return _Emitted(f"CALCULATE({call_text}, {filters})", _PREC_ATOM)

        home = self.ctx.home_table
        if not home:
            raise self.fail(
                Code.UNRESOLVED_REFERENCE,
                "a row-level CASE needs a home table to iterate the rows of",
                case,
            )
        expression, tables = self._capture_tables(
            lambda: self._in_row_context(lambda: self._row_level_case(branches, default))
        )
        foreign = sorted(t for t in tables if t != home)
        if foreign:
            raise self._spans_tables(home, foreign, case, "a row-level CASE")
        if dax_function == "COUNTA":
            # COUNTX counts non-blank values, as SQL COUNT counts non-NULL ones.
            return _Emitted(f"COUNTX({_table_ref(home)}, {expression})", _PREC_ATOM)
        text = self._render_aggregate_call(
            dax_function, case, _Emitted(expression, _PREC_ATOM), agg_node
        )
        return _Emitted(text, _PREC_ATOM)

    def _case_branches(self, case: exp.Case) -> list[tuple[exp.Expression, exp.Expression]]:
        """`(predicate, value)` per WHEN, with a simple `CASE x WHEN v` rewritten to `x = v`."""
        subject = case.args.get("this")
        branches = []
        for branch in case.args.get("ifs") or []:
            value = branch.args.get("true")
            if value is None:
                raise self.fail(Code.UNSUPPORTED_EXPRESSION, "CASE branch has no THEN value", case)
            predicate = branch.this
            if subject is not None:
                predicate = exp.EQ(this=subject.copy(), expression=predicate.copy())
            branches.append((predicate, value))
        if not branches:  # pragma: no cover - sqlglot does not parse a CASE with no WHEN
            raise self.fail(Code.UNSUPPORTED_EXPRESSION, "CASE has no WHEN branch", case)
        return branches

    def _row_level_case(
        self,
        branches: Sequence[tuple[exp.Expression, exp.Expression]],
        default: exp.Expression | None,
    ) -> str:
        pieces = []
        for predicate, value in branches:
            pieces.append(self._bool(predicate, negated=False).render())
            pieces.append(self._case_value(value))
        if default is not None and not _is_null(default):
            pieces.append(self._case_value(default))
        if len(branches) == 1:
            return f"IF({', '.join(pieces)})"
        return f"SWITCH(TRUE(), {', '.join(pieces)})"

    def _case_value(self, node: exp.Expression) -> str:
        if _is_null(node):
            return "BLANK()"
        # Emitted at the enclosing aggregate depth, so a metric here is refused (008).
        return self._emit(node, needed=0).text

    def _capture_tables(self, emit: Callable[[], _T]) -> tuple[_T, frozenset[str]]:
        """Run `emit`, returning its result and the tables it alone referenced."""
        saved, self.referenced_tables = self.referenced_tables, set()
        try:
            text = emit()
            tables = frozenset(self.referenced_tables)
        finally:
            self.referenced_tables = saved | self.referenced_tables
        return text, tables

    # --- predicates ---

    def _filter_arguments(self, node: exp.Expression) -> list[str]:
        """A predicate as CALCULATE filter arguments: one per top-level conjunct.

        Separate arguments, not one `&&` chain, because CALCULATE requires each boolean filter
        to read a single table -- and separate KEEPFILTERS arguments intersect, which is AND.
        """
        predicate = self._bool(node, negated=False)
        parts = predicate.parts if predicate.op == "and" else (predicate,)
        for part in parts:
            if len(part.tables) > 1:
                row_filter = self._row_filter(node, part.tables)
                if row_filter is not None:
                    return [row_filter]
                raise self.fail(
                    Code.PREDICATE_SPANS_TABLES,
                    (
                        f"the filter `{part.render()}` reads more than one table "
                        f"({', '.join(sorted(part.tables))}); a DAX CALCULATE filter may read "
                        "only one"
                    ),
                    node,
                    remedy=(
                        "split it into conditions that each read one table, joined by AND, or "
                        "relate the tables to the metric's table (many-to-one, from it)"
                    ),
                )
        return [part.render() for part in parts]

    def _row_filter(self, node: exp.Expression, tables: frozenset[str]) -> str | None:
        """`FILTER('home', p)` for a predicate over the home table and tables related to it.

        Exact: the rows kept are the home-table rows whose own and `RELATED` values satisfy
        `p`, which is the SQL's join over the same many-to-one paths. `None` when a table is
        not reachable that way, leaving the refusal to the caller.
        """
        home = self.ctx.home_table
        if not home or any(t != home and not self.ctx.is_related(t) for t in tables):
            return None
        predicate, read = self._capture_tables(
            lambda: self._in_row_context(lambda: self._bool(node, negated=False))
        )
        if read - {home}:
            return None
        return f"FILTER({_table_ref(home)}, {predicate.render()})"

    def _bool(self, node: exp.Expression, negated: bool) -> _Pred:
        """Translate a SQL predicate to DAX, preserving SQL's three-valued logic.

        SQL drops a row whose predicate is NULL; DAX has no NULL, only BLANK, which compares as
        0 / "" / FALSE / 1899-12-30. So wherever BLANK would *satisfy* the DAX comparison while
        NULL fails the SQL one, a `NOT ISBLANK(c)` guard is added -- and only there, so the
        common `c = "West"` stays unguarded. `NOT` is pushed down to the leaves (De Morgan,
        flipped operators) rather than emitted, because `NOT (c = 1)` is TRUE in DAX for a
        BLANK `c` and NULL in SQL. Every shape outside this grammar is refused (016).
        """
        if isinstance(node, exp.Paren):
            return self._bool(node.this, negated)
        if isinstance(node, exp.Not):
            return self._bool(node.this, not negated)
        if isinstance(node, (exp.And, exp.Or)):
            conjunction = isinstance(node, exp.And) != negated
            parts = [self._bool(node.this, negated), self._bool(node.expression, negated)]
            return _Pred.combine("and" if conjunction else "or", parts)
        comparison = _COMPARISONS.get(type(node))
        if comparison is not None:
            return self._comparison(node, comparison, node.this, node.expression, negated)
        if isinstance(node, exp.Is):
            return self._is(node, negated)
        if isinstance(node, exp.In):
            return self._in(node, negated)
        if isinstance(node, exp.Between):
            return self._between(node, negated)
        if isinstance(node, (exp.Like, exp.ILike)):
            return self._like(node, negated)
        if isinstance(node, exp.Exists) or isinstance(node, (exp.Subquery, exp.Select)):
            raise self.fail(
                Code.UNSUPPORTED_SUBQUERY,
                "a subquery in a filter predicate cannot be expressed as a DAX filter",
                node,
                remedy="materialise the subquery upstream in a view",
            )
        if isinstance(node, exp.Column) and not _is_null(node):
            # A bare boolean column. `c = FALSE()` is TRUE for a BLANK `c`, hence the guard.
            column, tables = self._filter_column(node)
            if negated:
                return _Pred.combine(
                    "and", [_Pred.guard(column, tables), _Pred.atom(f"{column} = FALSE()", tables)]
                )
            return _Pred.atom(f"{column} = TRUE()", tables)
        raise self._unsupported_predicate(node, _predicate_name(node))

    def _unsupported_predicate(self, node: exp.Expression, what: str) -> TranslationError:
        return self.fail(
            Code.UNSUPPORTED_PREDICATE_PATTERN,
            (
                f"{what} has no exact DAX filter equivalent. Translatable predicates are "
                "column-to-literal or column-to-column comparisons, IN lists, BETWEEN, "
                "IS [NOT] NULL, LIKE 'abc%' / '%abc' / '%abc%', and AND / OR / NOT over them"
            ),
            node,
            remedy="rewrite the condition in that grammar, or expose it as a dimension",
        )

    def _comparison(
        self,
        node: exp.Expression,
        operator: str,
        left: exp.Expression,
        right: exp.Expression,
        negated: bool,
        *,
        case_sensitive: bool = True,
    ) -> _Pred:
        """`column op literal` or `column op column`.

        Snowflake compares text case-sensitively (its default collation is binary) and DAX `=`
        does not, so a text equality is `EXACT(c, "x")` unless the SQL was itself
        case-insensitive (`ILIKE`, via `case_sensitive=False`).
        """
        if negated:
            operator = _NEGATED_OPERATOR[operator]
        left, right = _strip_parens(left), _strip_parens(right)
        if _is_null(left) or _is_null(right):
            # `c = NULL` is NULL for every row, so the row is dropped whatever `c` holds -- under
            # NOT too. Exact, but almost certainly a mistake: `null_comparisons` lets the caller
            # say so with a WARNING. A DAX filter must name a column ("the True/False expression
            # does not specify a column" otherwise), so the never-true test is bound to it.
            subject = right if _is_null(left) else left
            if not isinstance(subject, exp.Column) or _is_null(subject):
                raise self._unsupported_predicate(
                    node, "a comparison with NULL over a non-column (never true; use IS NULL)"
                )
            column, tables = self._filter_column(subject)
            never = _Pred.atom(f"ISBLANK({column})", tables)
            return _Pred.combine("and", [never, _Pred.guard(column, tables)])
        if not isinstance(left, exp.Column) and isinstance(right, exp.Column):
            left, right = right, left
            operator = _MIRRORED_OPERATOR[operator]
        if not isinstance(left, exp.Column):
            raise self._unsupported_predicate(
                node,
                (
                    "a comparison whose operands are not a bare column and a literal (or two "
                    "columns), e.g. arithmetic on a column"
                ),
            )
        column, tables = self._filter_column(left)
        if isinstance(right, exp.Column):
            # Column to column on the same row: either side BLANK makes the SQL NULL.
            other, other_tables = self._filter_column(right)
            both = tables | other_tables
            return _Pred.combine(
                "and",
                [
                    _Pred.guard(column, tables),
                    _Pred.guard(other, other_tables),
                    _Pred.atom(f"{column} {operator} {other}", both),
                ],
            )
        literal = self._filter_literal(right, node)
        comparison = _Pred.atom(
            _text_test(column, operator, literal, case_sensitive=case_sensitive), tables
        )
        if _blank_satisfies(operator, literal.blank_order):
            return _Pred.combine("and", [_Pred.guard(column, tables), comparison])
        return comparison

    def _is(self, node: exp.Expression, negated: bool) -> _Pred:
        if not isinstance(node.expression, exp.Null):
            raise self._unsupported_predicate(node, "IS TRUE / IS FALSE")
        subject = _strip_parens(node.this)
        if not isinstance(subject, exp.Column) or _is_null(subject):
            raise self._unsupported_predicate(node, "IS NULL over a non-column expression")
        column, tables = self._filter_column(subject)
        return _Pred.atom(f"NOT ISBLANK({column})" if negated else f"ISBLANK({column})", tables)

    def _in(self, node: exp.Expression, negated: bool) -> _Pred:
        if node.args.get("query") is not None or node.args.get("unnest") is not None:
            raise self.fail(
                Code.UNSUPPORTED_SUBQUERY,
                "IN over a subquery cannot be expressed as a DAX filter",
                node,
                remedy="materialise the subquery upstream in a view",
            )
        subject = _strip_parens(node.this)
        if not isinstance(subject, exp.Column) or _is_null(subject):
            raise self._unsupported_predicate(node, "IN over a non-column expression")
        values = list(node.expressions or [])
        if any(_is_null(v) for v in values):
            raise self._unsupported_predicate(
                node, "an IN list containing NULL (NULL never matches, and NOT IN is then empty)"
            )
        column, tables = self._filter_column(subject)
        literals = [self._filter_literal(v, node) for v in values]
        if any(lit.blank_order[0] == 1 for lit in literals):
            # Text compares case-sensitively in Snowflake but not in DAX `IN`, so a list with a
            # text value becomes one `EXACT` test per value. `EXACT(BLANK(), "")` is TRUE where
            # SQL's NULL IN ('') is not, hence the guard when the list holds an empty string.
            tests = [_Pred.atom(_text_test(column, "=", lit), tables) for lit in literals]
            if negated:
                negations = [_Pred.atom(_text_test(column, "<>", lit), tables) for lit in literals]
                return _Pred.combine("and", [_Pred.guard(column, tables), *negations])
            matched = _Pred.combine("or", tests)
            if any(lit.blank_order == (1, "") for lit in literals):
                return _Pred.combine("and", [_Pred.guard(column, tables), matched])
            return matched
        listed = "{" + ", ".join(lit.text for lit in literals) + "}"
        # DAX IN compares strictly (BLANK does not match 0 or ""), so a positive IN needs no
        # guard; `NOT (BLANK IN {...})` is TRUE, so the negation always does.
        if negated:
            return _Pred.combine(
                "and",
                [_Pred.guard(column, tables), _Pred.atom(f"NOT ({column} IN {listed})", tables)],
            )
        return _Pred.atom(f"{column} IN {listed}", tables)

    def _between(self, node: exp.Expression, negated: bool) -> _Pred:
        if node.args.get("symmetric"):
            raise self._unsupported_predicate(node, "BETWEEN SYMMETRIC")
        low, high = node.args["low"], node.args["high"]
        if negated:
            return _Pred.combine(
                "or",
                [
                    self._comparison(node, "<", node.this, low, negated=False),
                    self._comparison(node, ">", node.this, high, negated=False),
                ],
            )
        return _Pred.combine(
            "and",
            [
                self._comparison(node, ">=", node.this, low, negated=False),
                self._comparison(node, "<=", node.this, high, negated=False),
            ],
        )

    def _like(self, node: exp.Expression, negated: bool) -> _Pred:
        keyword = "ILIKE" if isinstance(node, exp.ILike) else "LIKE"
        pattern = node.expression
        if isinstance(pattern, exp.Any) or isinstance(pattern, exp.All):
            raise self._unsupported_predicate(node, f"{keyword} ANY / ALL")
        if not (isinstance(pattern, exp.Literal) and pattern.is_string):
            raise self._unsupported_predicate(node, f"{keyword} with a non-literal pattern")
        text = str(pattern.this)
        if not any(ch in text for ch in "%_\\"):
            # No wildcard: equality, case-sensitive for LIKE and not for ILIKE.
            return self._comparison(
                node, "=", node.this, pattern, negated, case_sensitive=keyword == "LIKE"
            )
        leading, trailing = text.startswith("%"), text.endswith("%")
        core = text[1 if leading else 0 : len(text) - 1 if trailing and len(text) > 1 else None]
        if not core or any(ch in core for ch in "%_\\"):
            raise self._unsupported_predicate(
                node,
                (f"{keyword} '{text}' (only 'abc%', '%abc' and '%abc%' patterns are translatable)"),
            )
        case_sensitive = keyword == "LIKE"
        if leading and trailing and not case_sensitive and any(ch in core for ch in "*?~"):
            # CONTAINSSTRING reads `*`, `?` and `~` as its own wildcards; CONTAINSSTRINGEXACT
            # does not.
            raise self._unsupported_predicate(
                node, f"ILIKE '{text}' (its text holds a DAX wildcard: * ? or ~)"
            )
        subject = _strip_parens(node.this)
        if not isinstance(subject, exp.Column) or _is_null(subject):
            raise self._unsupported_predicate(node, f"{keyword} over a non-column expression")
        column, tables = self._filter_column(subject)
        literal = _Literal(_dax_string(core), (1, core.casefold()))
        if leading and trailing:
            function = "CONTAINSSTRINGEXACT" if case_sensitive else "CONTAINSSTRING"
            # Either is FALSE for a BLANK `c` (the text is non-empty), as SQL's NULL LIKE is.
            test = f"{function}({column}, {literal.text})"
            if negated:
                return _Pred.combine(
                    "and", [_Pred.guard(column, tables), _Pred.atom(f"NOT {test}", tables)]
                )
            return _Pred.atom(test, tables)
        head = f"{'RIGHT' if leading else 'LEFT'}({column}, {len(core)})"
        if negated:
            test = _text_test(head, "<>", literal, case_sensitive=case_sensitive)
            return _Pred.combine("and", [_Pred.guard(column, tables), _Pred.atom(test, tables)])
        return _Pred.atom(_text_test(head, "=", literal, case_sensitive=case_sensitive), tables)

    def _filter_column(self, node: exp.Expression) -> tuple[str, frozenset[str]]:
        """Emit a predicate's column, outside any aggregate depth: it is a filter, not a value."""
        saved, self._aggregate_depth = self._aggregate_depth, 0
        try:
            text, tables = self._capture_tables(lambda: self._emit(node, needed=0).text)
        finally:
            self._aggregate_depth = saved
        if text.startswith("[") and not (
            # In a row-level CASE over the home table a finer-grain metric is a per-row value
            # (`_nested_aggregation`), so `IF([m] > 100, ...)` tests it exactly.
            # Only a blank-safe one: BLANK < 100 is true in DAX where NULL < 100 is not, and the
            # guard that fixes that would turn a COUNT's SQL 0 into a failed test.
            self._row_context
            and self.ctx.is_finer(text[1:-1])
            and text[1:-1].casefold() in self.ctx.blank_safe_measures
        ):
            raise self.fail(
                Code.PREDICATE_ON_MEASURE,
                (
                    f"the filter condition tests the metric {text}; a DAX filter argument "
                    "selects rows by column values and cannot test a measure"
                ),
                node,
                remedy=(
                    "test the underlying column, define the condition as a dimension, or home "
                    "the metric on a table the tested metric's table relates to many-to-one, "
                    "where the test is per row"
                ),
            )
        return text, tables

    def _filter_literal(self, node: exp.Expression, predicate: exp.Expression) -> _Literal:
        node = _strip_parens(node)
        if isinstance(node, exp.Boolean):
            value = bool(node.this)
            return _Literal("TRUE()" if value else "FALSE()", (0, value))
        if isinstance(node, exp.Literal):
            if node.is_string:
                text = str(node.this)
                return _Literal(_dax_string(text), (1, text.casefold()))
            return _Literal(str(node.this), (2, float(str(node.this))))
        if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
            if not node.this.is_string:
                return _Literal(f"-{node.this.this}", (2, -float(str(node.this.this))))
        if isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal):
            to = node.args.get("to")
            if isinstance(to, exp.DataType) and to.is_type(exp.DataType.Type.DATE):
                day = _iso_date(str(node.this.this))
                if day is None:
                    raise self._unsupported_predicate(
                        predicate, f"the date literal '{node.this.this}'"
                    )
                return _Literal(f"DATE({day[0]}, {day[1]}, {day[2]})", (3, day))
            if isinstance(to, exp.DataType) and to.is_type(
                exp.DataType.Type.TIMESTAMP,
                exp.DataType.Type.TIMESTAMPNTZ,
                exp.DataType.Type.DATETIME,
            ):
                moment = _iso_timestamp(str(node.this.this))
                if moment is None:
                    raise self._unsupported_predicate(
                        predicate,
                        (
                            f"the timestamp literal '{node.this.this}' (whole seconds, no time "
                            "zone, are translatable)"
                        ),
                    )
                y, mo, d, h, mi, sec = moment
                text = f"(DATE({y}, {mo}, {d}) + TIME({h}, {mi}, {sec}))"
                return _Literal(text, (3, moment))
            raise self._unsupported_predicate(
                predicate, "a comparison with a cast literal other than DATE or TIMESTAMP"
            )
        raise self._unsupported_predicate(
            predicate, "a comparison with an expression rather than a column or literal"
        )

    def _filter_clause(self, node: exp.Expression) -> _Emitted:
        """`AGG(x) FILTER (WHERE p)` -> the same translation as `AGG(CASE WHEN p THEN x END)`.

        Snowflake has no FILTER clause, but OSSIE metric views in other SQL dialects use it, and
        sqlglot parses it; mapping it onto the CASE path keeps a single implementation.
        """
        aggregate = node.this
        where = node.expression
        predicate = where.this if isinstance(where, exp.Where) else where
        if isinstance(aggregate, exp.Count):
            argument = aggregate.this
            if isinstance(argument, exp.Star):
                return self._count_if(exp.CountIf(this=predicate.copy()))
            if isinstance(argument, exp.Distinct):
                targets = list(argument.expressions or [])
                if len(targets) == 1:
                    case = _single_branch_case(predicate, targets[0])
                    return self._count(exp.Count(this=exp.Distinct(expressions=[case])))
        if type(aggregate) in _FILTERABLE_AGGREGATES and not isinstance(
            aggregate.this, (exp.Star, exp.Distinct)
        ):
            rewritten = aggregate.copy()
            rewritten.set("this", _single_branch_case(predicate, aggregate.this))
            return self._emit(rewritten, needed=0)
        raise self.fail(
            Code.UNSUPPORTED_EXPRESSION,
            "a FILTER (WHERE ...) clause is translatable only on a single-argument aggregate",
            node,
        )

    # --- window metrics ---
    #
    # `AGG(metric) OVER (PARTITION BY EXCLUDING e... ORDER BY o [frame])` keeps every filter of
    # the query except those on the excluded dimensions E, which is DAX's ordinary filter
    # context with ALLSELECTED on E. So one template covers the family: iterate the E
    # combinations visible in the visual, restricted to the frame on o, and aggregate the base
    # measure over them -- AGGX over rows, never CALCULATE of the measure, so that an AVG over a
    # window is the average of the per-row values the SQL averages. No marked date table is
    # needed, and o can be any orderable column.
    #
    # Snowflake rejects a query that omits a window metric's E dimensions; the ISINSCOPE guard
    # is the DAX analogue, returning BLANK instead (an INFO diagnostic says so, see
    # `passes/measures.py`).

    def _window(self, node: exp.Expression) -> _Emitted:
        window = cast(exp.Window, node)
        function = window.this
        if self._aggregate_depth > 0:
            raise self.fail(
                Code.UNSUPPORTED_WINDOW_FUNCTION,
                "a window function nested inside an aggregate has no DAX equivalent",
                node,
            )
        kind = _window_kind(function)
        if kind is None:
            name = _function_name(function)
            raise self.fail(
                Code.UNSUPPORTED_WINDOW_FUNCTION,
                (
                    f"window function {name} has no DAX translation; window metrics support "
                    "SUM, AVG, MIN, MAX, COUNT, LAG, LEAD, RATIO_TO_REPORT, RANK, DENSE_RANK, "
                    "ROW_NUMBER, PERCENT_RANK, CUME_DIST, FIRST_VALUE and LAST_VALUE"
                ),
                node,
                remedy=f"materialise {name} as a column in the base table",
            )

        # A ranking function ranks the rows themselves; it has no metric to iterate.
        measure = "" if kind in _RANKING_KINDS else self._window_metric(function, kind, node)
        if self.ctx.allow_approximate and _is_plain_total_window(window, kind):
            return self._window_plain_total(window, measure)
        excluded = self._window_excluded(window)
        keys = self._window_order_keys(window, excluded)
        order = _single_dimension_order(keys)
        home = self.ctx.canonical_table(self.ctx.home_table) or self.ctx.home_table
        self._window_count += 1
        suffix = self._window_count
        cur = f"__cur{suffix}"
        refs = [_column_ref(t, c) for t, c in excluded]
        guard = " && ".join(f"ISINSCOPE({r})" for r in refs)
        table = _window_table(home, refs, None)

        if kind in ("LAG", "LEAD"):
            return self._window_offset(window, kind, measure, excluded, order, home, suffix)

        spec = window.args.get("spec")
        if kind == "RATIO_TO_REPORT":
            if keys is not None or spec is not None:
                raise self.fail(
                    Code.WINDOW_ORDER_UNSUPPORTED,
                    "RATIO_TO_REPORT takes no ORDER BY or frame",
                    node,
                    remedy=_WINDOW_ORDER_REMEDY,
                )
            total = f"SUMX({table}, {measure})"
            return _Emitted(f"IF({guard}, DIVIDE({measure}, {total}))", 0)

        if kind in _RANKING_KINDS or kind in _VALUE_KINDS:
            return self._window_ranking(window, kind, measure, keys, excluded, table, guard, suffix)

        iterator = _WINDOW_ITERATORS[kind]
        if keys is None:
            if spec is not None and _frame(spec) != (_UNBOUNDED, _UNBOUNDED):
                raise self.fail(
                    Code.WINDOW_FRAME_UNSUPPORTED,
                    "a bounded frame needs an ORDER BY",
                    node,
                    remedy=_WINDOW_FRAME_REMEDY,
                )
            return _Emitted(f"IF({guard}, {iterator}({table}, {measure}))", 0)

        rows = spec is not None and str(spec.args.get("kind") or "").upper() == "ROWS"
        start, end = _frame(spec) if spec is not None else (_UNBOUNDED, _CURRENT)
        if (start, end) == (_UNBOUNDED, _UNBOUNDED):
            return _Emitted(f"IF({guard}, {iterator}({table}, {measure}))", 0)
        if order is not None:
            o, descending = order
            offset = _is_offset(start) or _is_offset(end)
            if rows and offset:
                if not descending and end == _CURRENT and excluded == [o]:
                    assert isinstance(start, exp.Expression)  # noqa: S101 - an n PRECEDING
                    return self._window_rows(
                        window, start, iterator, measure, excluded, o, home, cur
                    )
            elif not rows or excluded == [o] or (start, end) in _VALUE_FRAMES:
                # A frame on the value of o: RANGE always is one, and so is a ROWS frame
                # bounded only by UNBOUNDED and CURRENT ROW when each row is one value of o.
                # The running totals in _VALUE_FRAMES are kept as a value condition over any
                # excluded set, as they have always been.
                o_ref = _column_ref(*o)
                conditions = [
                    self._range_condition(bound, is_start, descending, o_ref, cur, node)
                    for bound, is_start in ((start, True), (end, False))
                    if bound != _UNBOUNDED
                ]
                frame = " && ".join(conditions)
                body = f"{iterator}({_window_table(home, refs, frame)}, {measure})"
                if kind == "COUNT" and _may_exclude_current(start, end):
                    body += " + 0"
                return _Emitted(f"VAR {cur} = MAX({o_ref}) RETURN IF({guard}, {body})", 0)
        return self._window_frame(
            window, kind, iterator, measure, keys, excluded, table, guard, (start, end), rows
        )

    def _window_ranking(
        self,
        window: exp.Window,
        kind: str,
        measure: str,
        keys: list[_OrderKey] | None,
        excluded: list[tuple[str, str]],
        table: str,
        guard: str,
        suffix: int,
    ) -> _Emitted:
        """RANK, DENSE_RANK, ROW_NUMBER, PERCENT_RANK, CUME_DIST, FIRST_VALUE and LAST_VALUE.

        Each orders the E combinations of `table` by the ORDER BY keys, as DAX's RANK,
        ROWNUMBER and INDEX do natively. A function that picks a single row -- ROW_NUMBER,
        FIRST_VALUE and LAST_VALUE -- needs an order with no ties: Snowflake breaks a tie
        arbitrarily and DAX by appending columns of its own, so the two could pick different
        rows."""
        if keys is None:
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                f"{kind} needs an ORDER BY",
                window,
                remedy=_WINDOW_ORDER_REMEDY,
            )
        spec = window.args.get("spec")
        if kind in _RANKING_KINDS and spec is not None:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                f"{kind} takes no frame",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        if kind in _PICKING_KINDS and not _unique_order(keys, excluded):
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                f"{kind} is translatable only when {_UNIQUE_ORDER_RULE}",
                window,
                remedy=_WINDOW_ORDER_REMEDY,
            )
        blanks = self._window_blanks(keys, window)
        orderby = _orderby(keys, reverse=False)
        if kind in ("RANK", "DENSE_RANK"):
            ties = "SKIP" if kind == "RANK" else "DENSE"
            return _Emitted(f"IF({guard}, RANK({ties}, {table}, {orderby}, {blanks}))", 0)
        if kind == "ROW_NUMBER":
            return _Emitted(f"IF({guard}, ROWNUMBER({table}, {orderby}, {blanks}))", 0)
        count = f"__n{suffix}"
        if kind == "PERCENT_RANK":
            # (rank - 1) / (rows - 1), and 0 for a partition of one row.
            rank = f"RANK(SKIP, {table}, {orderby}, {blanks})"
            return _Emitted(
                f"VAR {count} = COUNTROWS({table}) "
                f"RETURN IF({guard}, IF({count} = 1, 0, DIVIDE({rank} - 1, {count} - 1)))",
                0,
            )
        if kind == "CUME_DIST":
            # The rows up to the current one and its peers, over all rows. The rows after them
            # number one less than the current row's rank in the reversed order.
            reverse = "LAST" if blanks == "FIRST" else "FIRST"
            rank = f"RANK(SKIP, {table}, {_orderby(keys, reverse=True)}, {reverse})"
            return _Emitted(
                f"VAR {count} = COUNTROWS({table}) "
                f"RETURN IF({guard}, DIVIDE({count} - {rank} + 1, {count}))",
                0,
            )
        # FIRST_VALUE and LAST_VALUE default to the whole partition; any frame that still
        # reaches the partition's first (last) row picks the same row.
        start, end = _frame(spec) if spec is not None else (_UNBOUNDED, _UNBOUNDED)
        first = kind == "FIRST_VALUE"
        if first:
            reaches = start == _UNBOUNDED and (end in (_UNBOUNDED, _CURRENT) or _follows(end))
        else:
            reaches = end == _UNBOUNDED and (start in (_UNBOUNDED, _CURRENT) or _precedes(start))
        if not reaches:
            edge = "starting at UNBOUNDED PRECEDING" if first else "ending at UNBOUNDED FOLLOWING"
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                f"{kind} is translatable only over a frame {edge} that includes the current row",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        position = 1 if first else -1
        return _Emitted(
            f"IF({guard}, SUMX(INDEX({position}, {table}, {orderby}, {blanks}), {measure}))", 0
        )

    def _window_frame(
        self,
        window: exp.Window,
        kind: str,
        iterator: str,
        measure: str,
        keys: list[_OrderKey],
        excluded: list[tuple[str, str]],
        table: str,
        guard: str,
        frame: tuple[object, object],
        rows: bool,
    ) -> _Emitted:
        """A frame counted in rows of the ORDER BY, through DAX's WINDOW.

        WINDOW positions rows rather than comparing values, so it is exact only over an order
        with no ties, where a RANGE frame bounded by UNBOUNDED or CURRENT ROW selects the same
        rows as the ROWS frame. A RANGE offset compares values of a single key, which `_window`
        handles itself when that key is a dimension."""
        start, end = frame
        if not rows and (_is_offset(start) or _is_offset(end)):
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                "a RANGE offset is translatable only with a single dimension ORDER BY key",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        if not _unique_order(keys, excluded):
            subject = "a ROWS frame" if rows else "a window over a metric or several ORDER BY keys"
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                f"{subject} is translatable only when {_UNIQUE_ORDER_RULE}",
                window,
                remedy=_WINDOW_ORDER_REMEDY,
            )
        lower = self._window_position(start, "1, ABS", window)
        upper = self._window_position(end, "-1, ABS", window)
        blanks = self._window_blanks(keys, window)
        orderby = _orderby(keys, reverse=False)
        body = f"{iterator}(WINDOW({lower}, {upper}, {table}, {orderby}, {blanks}), {measure})"
        if kind == "COUNT" and _may_exclude_current(start, end):
            body += " + 0"
        return _Emitted(f"IF({guard}, {body})", 0)

    def _window_position(self, bound: object, unbounded: str, window: exp.Window) -> str:
        """A frame bound as WINDOW's `position, ABS|REL` pair."""
        if bound == _UNBOUNDED:
            return unbounded
        if bound == _CURRENT:
            return "0, REL"
        following = isinstance(bound, tuple)
        count = _positive_int(bound[1] if isinstance(bound, tuple) else bound)
        if count is None:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                "a ROWS frame offset must be a positive integer literal",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        return f"{count}, REL" if following else f"-{count}, REL"

    def _window_blanks(self, keys: list[_OrderKey], window: exp.Window) -> str:
        """DAX's single `blanks` argument, which places BLANK the same way for every key."""
        placements = {key.nulls_first for key in keys}
        if len(placements) > 1:
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                (
                    "the ORDER BY keys place NULLs differently (ASC defaults to NULLS LAST and "
                    "DESC to NULLS FIRST), and DAX places BLANK the same way for every key"
                ),
                window,
                remedy="give every ORDER BY key the same NULLS FIRST or NULLS LAST",
            )
        return "FIRST" if placements.pop() else "LAST"

    def _range_condition(
        self,
        bound: object,
        is_start: bool,
        descending: bool,
        o_ref: str,
        cur: str,
        node: exp.Expression,
    ) -> str:
        """One side of a frame on the value of o, as a filter on o relative to `cur`."""
        # The frame's start is its low end in ascending order and its high end in descending.
        operator = ">=" if is_start != descending else "<="
        if bound == _CURRENT:
            return f"{o_ref} {operator} {cur}"
        if isinstance(bound, tuple):
            value, later = bound[1], True
        else:
            value, later = bound, False
        assert isinstance(value, exp.Expression)  # noqa: S101 - _frame keeps offsets as nodes
        # PRECEDING moves to lower values in ascending order; FOLLOWING, or descending order,
        # the other way.
        return f"{o_ref} {operator} {self._range_shift(value, later != descending, cur, node)}"

    def _window_metric(self, function: exp.Expression, kind: str, node: exp.Expression) -> str:
        """The DAX the window iterates per group: a measure reference, or the aggregate itself.

        A SUM, MIN or MAX over a column reads the same over raw rows as over per-group
        aggregates, so it is evaluated per group under CALCULATE, which is what a measure
        reference does implicitly. Any other aggregate, and a ROWS frame, would differ."""
        argument = (
            (function.expressions or [None])[0] if kind == "RATIO_TO_REPORT" else function.this
        )
        if isinstance(argument, exp.Column):
            measure = self.ctx.resolve_measure(argument.name)
            if measure is not None:
                # Added directly, not through `_measure_ref`: the window iterates the measure on
                # purpose, which is the context transition `_measure_ref` refuses elsewhere.
                self.referenced_measures.add(measure)
                return f"[{measure}]"
        spec = node.args.get("spec")
        rows = spec is not None and str(spec.args.get("kind") or "").upper() == "ROWS"
        if kind in ("SUM", "MIN", "MAX") and argument is not None and not rows:
            return f"CALCULATE({self._emit(function, 0).text})"
        rendered = argument.sql(dialect="snowflake") if argument is not None else "*"
        why = (
            "a ROWS frame counts result rows, which differ from source rows"
            if rows
            else f"{kind} over source rows differs from {kind} over the per-group results"
        )
        raise self.fail(
            Code.WINDOW_ARGUMENT_NOT_METRIC,
            (
                f"a window metric's argument must be another metric, not {rendered}: "
                f"only SUM, MIN or MAX of an expression translates directly, and {why}"
            ),
            node,
            remedy="define the inner aggregate as its own metric and window over that",
        )

    def _window_plain_total(self, window: exp.Window, measure: str) -> _Emitted:
        """`SUM(m) OVER ()` / `SUM(m) OVER (PARTITION BY p)`, emitted under `allow_approximate`.

        Snowflake discards the query's filters on every other dimension; DAX keeps the
        visual's filters, so the value agrees only when nothing else filters the visual.
        """
        partition = list(window.args.get("partition_by") or [])
        columns: list[tuple[str, str]] = []
        for item in partition:
            hit = (
                self.ctx.resolve_column(item.table or self.ctx.home_table, item.name)
                if isinstance(item, exp.Column)
                else None
            )
            if hit is None:
                raise self.fail(
                    Code.WINDOW_PARTITION_NOT_EXCLUDING,
                    "PARTITION BY must list dimension columns of this semantic view",
                    item,
                    remedy=_WINDOW_PARTITION_REMEDY,
                )
            self.referenced_tables.add(hit[0])
            columns.append(hit)
        if not columns:
            return _Emitted(f"CALCULATE({measure}, ALLSELECTED())", 0)
        home = self.ctx.canonical_table(self.ctx.home_table) or self.ctx.home_table
        keep = ", ".join(_column_ref(t, c) for t, c in columns)
        return _Emitted(
            f"CALCULATE({measure}, ALLEXCEPT({_table_ref(home)}, {keep}), ALLSELECTED())", 0
        )

    def _window_excluded(self, window: exp.Window) -> list[tuple[str, str]]:
        partition = list(window.args.get("partition_by") or [])
        sentinel = f"{_SENTINEL_PREFIX}EXCLUDING"
        if (
            len(partition) != 1
            or not isinstance(partition[0], exp.Anonymous)
            or str(partition[0].this).upper() != sentinel
        ):
            raise self.fail(
                Code.WINDOW_PARTITION_NOT_EXCLUDING,
                (
                    "only PARTITION BY EXCLUDING is translatable: a plain PARTITION BY, or none, "
                    "would also discard the query's filters on every other dimension"
                ),
                window,
                remedy="write the partition as PARTITION BY EXCLUDING <dimensions>",
            )
        excluded: list[tuple[str, str]] = []
        for item in partition[0].expressions or []:
            if not isinstance(item, exp.Column):
                raise self.fail(
                    Code.WINDOW_PARTITION_NOT_EXCLUDING,
                    "PARTITION BY EXCLUDING must list dimension columns",
                    item,
                    remedy=_WINDOW_PARTITION_REMEDY,
                )
            hit = self.ctx.resolve_column(item.table or self.ctx.home_table, item.name)
            if hit is None:
                raise self.fail(
                    Code.UNRESOLVED_REFERENCE,
                    f"{item.name.upper()} is not a dimension of this semantic view",
                    item,
                )
            self.referenced_tables.add(hit[0])
            if hit not in excluded:
                excluded.append(hit)
        return excluded

    def _window_order_keys(
        self, window: exp.Window, excluded: list[tuple[str, str]]
    ) -> list[_OrderKey] | None:
        """The ORDER BY keys: excluded dimensions, which the window's rows carry, and metrics,
        which are evaluated per row by context transition."""
        order = window.args.get("order")
        if order is None:
            return None
        keys: list[_OrderKey] = []
        for key in order.expressions or []:
            item = key.this if isinstance(key, exp.Ordered) else key
            descending = bool(isinstance(key, exp.Ordered) and key.args.get("desc"))
            nulls_first = key.args.get("nulls_first") if isinstance(key, exp.Ordered) else None
            # Snowflake's default: NULLS LAST ascending, NULLS FIRST descending.
            first = descending if nulls_first is None else bool(nulls_first)
            hit = None
            if isinstance(item, exp.Column):
                hit = self.ctx.resolve_column(item.table or self.ctx.home_table, item.name)
                if hit is None:
                    measure = self.ctx.resolve_measure(item.name)
                    if measure is not None:
                        self.referenced_measures.add(measure)
                        keys.append(_OrderKey(f"[{measure}]", None, descending, first))
                        continue
            if hit is None or hit not in excluded:
                raise self.fail(
                    Code.WINDOW_ORDER_UNSUPPORTED,
                    (
                        "the ORDER BY key must be one of the PARTITION BY EXCLUDING dimensions "
                        "or a metric"
                    ),
                    window,
                    remedy=_WINDOW_ORDER_REMEDY,
                )
            keys.append(_OrderKey(_column_ref(*hit), hit, descending, first))
        return keys

    def _window_rows(
        self,
        window: exp.Window,
        start: exp.Expression,
        iterator: str,
        measure: str,
        excluded: list[tuple[str, str]],
        o: tuple[str, str],
        home: str,
        cur: str,
    ) -> _Emitted:
        # ROWS counts result rows, which are the E combinations; with E = {o} each row is one
        # value of o, so "the last n+1 values of o up to the current one" is the frame.
        if excluded != [o]:
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                "a ROWS frame is translatable only when the ORDER BY key is the sole excluded "
                "dimension",
                window,
                remedy=_WINDOW_ORDER_REMEDY,
            )
        count = _positive_int(start)
        if count is None:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                "a ROWS frame offset must be a positive integer literal",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        o_ref = _column_ref(*o)
        table = _window_table(home, [o_ref], f"{o_ref} <= {cur}")
        body = f"{iterator}(TOPN({count + 1}, {table}, {o_ref}, DESC), {measure})"
        return _Emitted(f"VAR {cur} = MAX({o_ref}) RETURN IF(ISINSCOPE({o_ref}), {body})", 0)

    def _window_offset(
        self,
        window: exp.Window,
        kind: str,
        measure: str,
        excluded: list[tuple[str, str]],
        order: tuple[tuple[str, str], bool] | None,
        home: str,
        suffix: int,
    ) -> _Emitted:
        function = window.this
        if order is None or excluded != [order[0]]:
            raise self.fail(
                Code.WINDOW_ORDER_UNSUPPORTED,
                f"{kind} is translatable only ordered by the sole excluded dimension",
                window,
                remedy=_WINDOW_ORDER_REMEDY,
            )
        if order[1]:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                f"{kind} is translatable only over an ascending ORDER BY",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        if function.args.get("default") is not None:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                f"{kind} with a default value is not translatable",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        offset = function.args.get("offset")
        count = 1 if offset is None else _positive_int(offset)
        if count is None:
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                f"the {kind} offset must be a positive integer literal",
                window,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        o_ref = _column_ref(*order[0])
        cur, others = f"__cur{suffix}", f"__rows{suffix}"
        before = kind == "LAG"
        table = _window_table(home, [o_ref], f"{o_ref} {'<' if before else '>'} {cur}")
        nearest, pick = ("DESC", "ASC") if before else ("ASC", "DESC")
        return _Emitted(
            f"VAR {cur} = MAX({o_ref}) "
            f"VAR {others} = TOPN({count}, {table}, {o_ref}, {nearest}) "
            f"RETURN IF(ISINSCOPE({o_ref}) && COUNTROWS({others}) = {count}, "
            f"SUMX(TOPN(1, {others}, {o_ref}, {pick}), {measure}))",
            0,
        )

    def _range_shift(self, value: exp.Expression, up: bool, cur: str, node: exp.Expression) -> str:
        """`cur` moved by a RANGE offset: up (to later values) or down."""
        sign = "+" if up else "-"
        if isinstance(value, exp.Interval):
            parsed = _interval(value)
            if parsed is not None:
                amount, unit = parsed
                if unit == "DAY":
                    return f"{cur} {sign} {amount}"
                if unit == "WEEK":
                    return f"{cur} {sign} {7 * amount}"
                months = amount if unit == "MONTH" else 12 * amount
                return f"EDATE({cur}, {'' if up else '-'}{months})"
            raise self.fail(
                Code.WINDOW_FRAME_UNSUPPORTED,
                "a RANGE interval must be a whole number of DAYS, WEEKS, MONTHS or YEARS",
                node,
                remedy=_WINDOW_FRAME_REMEDY,
            )
        if isinstance(value, exp.Literal) and not value.is_string:
            return f"{cur} {sign} {value.this}"
        raise self.fail(
            Code.WINDOW_FRAME_UNSUPPORTED,
            "a RANGE offset must be a numeric literal or an INTERVAL",
            node,
            remedy=_WINDOW_FRAME_REMEDY,
        )

    # --- sentinel functions ---

    def _anonymous(self, node: exp.Expression) -> _Emitted:
        anonymous = cast(exp.Anonymous, node)
        raw_name = str(anonymous.this).upper()
        args = list(anonymous.expressions or [])

        if not raw_name.startswith(_SENTINEL_PREFIX):
            raise self._unsupported(node)

        name = raw_name[len(_SENTINEL_PREFIX) :]

        if name in ("DIV0", "DIV0NULL"):
            if len(args) != 2:
                raise self.fail(
                    Code.UNSUPPORTED_FUNCTION,
                    f"{name} expects 2 arguments, found {len(args)}",
                    node,
                )
            numerator = self._emit(args[0], needed=0)
            denominator = self._emit(args[1], needed=0)
            # Both yield 0 on a zero denominator and NULL on a NULL numerator; they differ on a
            # NULL denominator: DIV0 yields NULL, DIV0NULL yields 0 (verified live). DIVIDE takes
            # its alternate on a zero *or* BLANK denominator, and the engine only accepts a
            # constant alternate (verified live: `0 * [m]` is rejected), so the operands that
            # must keep a BLANK result are guarded explicitly. A numeric literal is never NULL,
            # so it drops out.
            nullable = [args[0], args[1]] if name == "DIV0" else [args[0]]
            guards = [
                f"ISBLANK({self._emit(arg, needed=0).text})"
                for arg in nullable
                if not (isinstance(arg, exp.Literal) and not arg.is_string)
            ]
            divide = f"DIVIDE({numerator.text}, {denominator.text}, 0)"
            if not guards:
                return _Emitted(divide, _PREC_ATOM)
            return _Emitted(f"IF({' || '.join(guards)}, BLANK(), {divide})", _PREC_ATOM)

        if name in ("ZEROIFNULL", "IFNULL", "NVL"):
            if name == "ZEROIFNULL":
                if len(args) != 1:
                    raise self.fail(
                        Code.UNSUPPORTED_FUNCTION,
                        f"ZEROIFNULL expects 1 argument, found {len(args)}",
                        node,
                    )
                inner = self._emit(args[0], needed=_PREC_ADD)
                return _Emitted(f"{inner.text} + 0", _PREC_ADD)
            if len(args) != 2:
                raise self.fail(
                    Code.UNSUPPORTED_FUNCTION,
                    f"{name} expects 2 arguments, found {len(args)}",
                    node,
                )
            return self._coalesce_arguments(args)

        raise self._unsupported(node)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# A DAX table reference needs single quotes unless it is a simple identifier; always quoting is
# uniform, valid, and avoids a per-name branch that would have to encode DAX's rules.
def _table_ref(table: str) -> str:
    escaped = table.replace("'", "''")
    return f"'{escaped}'"


def _column_ref(table: str, column: str) -> str:
    return f"{_table_ref(table)}[{column}]"


def _strip_parens(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


# --- window metric helpers ---

_WINDOW_ORDER_REMEDY = (
    "order by PARTITION BY EXCLUDING dimensions or metrics; for ROW_NUMBER, FIRST_VALUE, "
    "LAST_VALUE or a ROWS frame, include every excluded dimension among the ORDER BY keys; "
    "for LAG/LEAD, exclude only the ORDER BY dimension"
)
_WINDOW_FRAME_REMEDY = (
    "use ROWS frames with literal offsets, a RANGE of whole days, weeks, months or years over "
    "a single dimension key, or LAG/LEAD by a literal offset with no default"
)
_WINDOW_PARTITION_REMEDY = "list dimension columns after PARTITION BY EXCLUDING"
_UNIQUE_ORDER_RULE = (
    "the ORDER BY keys include every PARTITION BY EXCLUDING dimension, so that the order has "
    "no ties"
)

_WINDOW_ITERATORS = {
    "SUM": "SUMX",
    "AVG": "AVERAGEX",
    "MIN": "MINX",
    "MAX": "MAXX",
    "COUNT": "COUNTX",
}
_WINDOW_KINDS: dict[type, str] = {
    exp.Sum: "SUM",
    exp.Avg: "AVG",
    exp.Min: "MIN",
    exp.Max: "MAX",
    exp.Count: "COUNT",
    exp.Lag: "LAG",
    exp.Lead: "LEAD",
    exp.Rank: "RANK",
    exp.DenseRank: "DENSE_RANK",
    exp.RowNumber: "ROW_NUMBER",
    exp.PercentRank: "PERCENT_RANK",
    exp.CumeDist: "CUME_DIST",
    exp.FirstValue: "FIRST_VALUE",
    exp.LastValue: "LAST_VALUE",
}
# Functions of the order alone, with no metric argument.
_RANKING_KINDS = frozenset({"RANK", "DENSE_RANK", "ROW_NUMBER", "PERCENT_RANK", "CUME_DIST"})
# Functions returning the metric at one row of the order.
_VALUE_KINDS = frozenset({"FIRST_VALUE", "LAST_VALUE"})
# Functions that pick a single row, and so need an order with no ties.
_PICKING_KINDS = frozenset({"ROW_NUMBER", "FIRST_VALUE", "LAST_VALUE"})

# Frame bounds, normalised: these two markers, the offset expression itself (n PRECEDING), or
# ("FOLLOWING", offset).
_UNBOUNDED = "UNBOUNDED"
_CURRENT = "CURRENT ROW"
# Running totals, translated as a condition on the ORDER BY value whatever the frame's kind.
_VALUE_FRAMES = frozenset({(_UNBOUNDED, _CURRENT), (_CURRENT, _UNBOUNDED)})


class _OrderKey(NamedTuple):
    """A window ORDER BY key: its DAX, the dimension it is (None for a metric), and order."""

    text: str
    column: tuple[str, str] | None
    descending: bool
    nulls_first: bool


def _single_dimension_order(
    keys: list[_OrderKey] | None,
) -> tuple[tuple[str, str], bool] | None:
    """`(dimension, descending)` when the ORDER BY is one dimension, the value-based shape."""
    if keys is None or len(keys) != 1 or keys[0].column is None:
        return None
    return keys[0].column, keys[0].descending


def _unique_order(keys: list[_OrderKey], excluded: list[tuple[str, str]]) -> bool:
    """Whether the keys order the window's rows -- the excluded combinations -- with no ties."""
    columns = {key.column for key in keys if key.column is not None}
    return all(dimension in columns for dimension in excluded)


def _orderby(keys: list[_OrderKey], *, reverse: bool) -> str:
    def direction(key: _OrderKey) -> str:
        return "ASC" if key.descending == reverse else "DESC"

    return f"ORDERBY({', '.join(f'{key.text} {direction(key)}' for key in keys)})"


def _is_offset(bound: object) -> bool:
    return bound not in (_UNBOUNDED, _CURRENT)


def _follows(bound: object) -> bool:
    return isinstance(bound, tuple)


def _precedes(bound: object) -> bool:
    return _is_offset(bound) and not isinstance(bound, tuple)


def _may_exclude_current(start: object, end: object) -> bool:
    """Whether a frame can be empty: SQL's COUNT over no rows is 0, DAX's COUNTX is BLANK."""
    return _follows(start) or _precedes(end)


def _is_plain_total_window(window: exp.Window, kind: str) -> bool:
    """A SUM with no ORDER BY, no frame and no PARTITION BY EXCLUDING."""
    if kind != "SUM" or window.args.get("order") is not None or window.args.get("spec"):
        return False
    partition = list(window.args.get("partition_by") or [])
    return not any(isinstance(p, exp.Anonymous) for p in partition)


def _window_kind(function: exp.Expression) -> str | None:
    if isinstance(function, exp.Anonymous) and str(function.this).upper() == "RATIO_TO_REPORT":
        return "RATIO_TO_REPORT"
    return _WINDOW_KINDS.get(type(function))


def _function_name(function: exp.Expression) -> str:
    if isinstance(function, exp.Anonymous):
        return str(function.this).upper()
    try:
        return function.sql(dialect="snowflake").split("(", 1)[0].upper()
    except Exception:  # pragma: no cover - defensive
        return type(function).__name__.upper()


def _frame(spec: exp.Expression) -> tuple[object, object]:
    """`(start, end)` of a window frame; an absent end is CURRENT ROW."""

    def bound(value: object, side: object) -> object:
        if isinstance(value, str):
            text = value.upper()
            if text == _UNBOUNDED:
                return _UNBOUNDED
            if text == _CURRENT:
                return _CURRENT
        if str(side or "").upper() == "FOLLOWING" and value != _UNBOUNDED:
            return ("FOLLOWING", value)
        return value

    start = bound(spec.args.get("start"), spec.args.get("start_side"))
    end_value = spec.args.get("end")
    end = _CURRENT if end_value is None else bound(end_value, spec.args.get("end_side"))
    return start, end


def _window_table(home: str, refs: list[str], frame: str | None) -> str:
    """The rows a window iterates: the E combinations the visual allows, within the frame."""
    columns = ", ".join(refs)
    allselected = ", ".join(f"ALLSELECTED({r})" for r in refs)
    keep = f", KEEPFILTERS({frame})" if frame else ""
    return f"CALCULATETABLE(SUMMARIZE({_table_ref(home)}, {columns}), {allselected}{keep})"


def _positive_int(node: object) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            value = int(str(node.this))
        except ValueError:
            return None
        return value if value > 0 else None
    return None


_INTERVAL_TEXT = re.compile(r"\s*(\d+)\s*([A-Za-z]+)\s*")


def _interval(node: exp.Interval) -> tuple[int, str] | None:
    """`INTERVAL '3 months'` / `INTERVAL '3' MONTH` -> `(3, "MONTH")`, else None."""
    amount_text = str(node.this.this) if isinstance(node.this, exp.Literal) else ""
    unit = node.args.get("unit")
    if unit is None:
        match = _INTERVAL_TEXT.fullmatch(amount_text)
        if match is None:
            return None
        amount_text, unit_text = match.groups()
    else:
        unit_text = unit.name if isinstance(unit, exp.Expression) else str(unit)
    if not amount_text.strip().isdigit():
        return None
    amount = int(amount_text)
    normalised = unit_text.upper().removesuffix("S")
    if amount <= 0 or normalised not in ("DAY", "WEEK", "MONTH", "YEAR"):
        return None
    return amount, normalised


def _is_non_null_literal(node: exp.Expression) -> bool:
    return isinstance(_strip_parens(node), exp.Literal)


def _cast_date_literal(node: exp.Expression) -> tuple[int, int, int] | None:
    """`'yyyy-mm-dd'::DATE` as `(year, month, day)`, else None."""
    node = _strip_parens(node)
    if not (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal)):
        return None
    to = node.args.get("to")
    if not (isinstance(to, exp.DataType) and to.is_type(exp.DataType.Type.DATE)):
        return None
    return _iso_date(str(node.this.this)) if node.this.is_string else None


# Operators that are BLANK exactly when an operand is, in SQL (NULL in, NULL out); division is
# left out because DIVIDE also gives BLANK for a zero divisor.
_STRICT_OPERATORS = (exp.Add, exp.Sub, exp.Mul, exp.Neg, exp.Paren)


def _column_leaves(node: exp.Expression) -> list[exp.Column] | None:
    """The distinct columns of a strict row expression, so one guard on them covers it all.

    None when the expression holds anything that is not a column, a literal, a strict operator
    or a translatable scalar function; such an argument is guarded as a whole.
    """
    leaves: list[exp.Column] = []
    seen: set[str] = set()
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, exp.Column):
            key = current.sql()
            if key not in seen:
                seen.add(key)
                leaves.append(current)
        elif isinstance(current, exp.Literal) or _cast_date_literal(current) is not None:
            continue
        elif isinstance(current, _STRICT_OPERATORS) or type(current) in _SCALAR_FUNCTIONS:
            stack.extend(reversed(list(current.iter_expressions())))
        else:
            return None
    return leaves


_ISO_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _iso_date(text: str) -> tuple[int, int, int] | None:
    """`'YYYY-MM-DD'` as a validated `(year, month, day)`, else None."""
    match = _ISO_DATE.fullmatch(text.strip())
    if match is None:
        return None
    year, month, day = (int(g) for g in match.groups())
    if not 1 <= month <= 12 or not 1 <= day <= calendar.monthrange(year, month)[1]:
        return None
    return (year, month, day)


def _is_null(node: exp.Expression | None) -> bool:
    """Absent, `NULL`, or the bare `null` that sqlglot parses as a column in some positions."""
    if node is None:
        return True
    node = _strip_parens(node)
    if isinstance(node, exp.Null):
        return True
    return isinstance(node, exp.Column) and not node.table and node.name.upper() == "NULL"


def _as_case(node: exp.Expression) -> exp.Case | None:
    """A CASE, or an `IFF(p, a, b)` rewritten as the equivalent `CASE WHEN p THEN a ELSE b`."""
    node = _strip_parens(node)
    if isinstance(node, exp.Case):
        return node
    if isinstance(node, exp.If):
        return exp.Case(
            ifs=[exp.If(this=node.this.copy(), true=node.args["true"].copy())],
            default=node.args["false"].copy() if node.args.get("false") is not None else None,
        )
    return None


def _single_branch_case(predicate: exp.Expression, value: exp.Expression) -> exp.Case:
    return exp.Case(ifs=[exp.If(this=predicate.copy(), true=value.copy())])


_ISO_TIMESTAMP = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")


def _iso_timestamp(text: str) -> tuple[int, int, int, int, int, int] | None:
    """`'YYYY-MM-DD[ HH:MM[:SS]]'` as a validated tuple; None for fractions, zones or else."""
    match = _ISO_TIMESTAMP.fullmatch(text.strip())
    if match is None:
        return None
    day = _iso_date(match.group(1))
    hour, minute, second = (int(g) if g else 0 for g in match.groups()[1:])
    if day is None or hour > 23 or minute > 59 or second > 59:
        return None
    return (*day, hour, minute, second)


def _dax_string(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _predicate_name(node: exp.Expression) -> str:
    if isinstance(node, exp.RegexpLike):
        return "a regular-expression match (RLIKE / REGEXP_LIKE)"
    try:
        rendered = node.sql(dialect="snowflake")
    except Exception:
        rendered = type(node).__name__
    return f"the predicate `{rendered}`"


def _is_zero_literal(node: exp.Expression | None) -> bool:
    if node is None:
        return False
    if isinstance(node, exp.Paren):
        return _is_zero_literal(node.this)
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return float(str(node.this)) == 0.0
        except ValueError:
            return False
    return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def extract_references(sql: str) -> list[tuple[str, str]]:
    """Best-effort list of `(qualifier, name)` references in an expression.

    Used to infer a derived metric's home table *before* translating it, since
    `DESCRIBE SEMANTIC VIEW` gives a DERIVED_METRIC no TABLE property, so its home table has to
    be inferred from whatever it references.

    Deliberately tolerant: input this cannot parse returns `[]` rather than raising, because
    the authoritative refusal belongs to `translate`. A second place that can fail on the same
    input would produce two different diagnostics for one cause.
    """
    if not sql or not sql.strip():
        return []
    try:
        tree = sqlglot.parse_one(_apply_sentinels(sql), read="snowflake")
    except Exception:
        return []
    if not isinstance(tree, exp.Expression):
        return []
    return [(node.table or "", node.name) for node in tree.find_all(exp.Column)]


def translate(sql: str, ctx: TranslationContext, *, subject: str = "", name: str = "") -> str:
    """Translate one Snowflake metric expression to DAX, or raise `TranslationError`.

    Raises rather than returning a diagnostic so that no caller can accidentally use a
    half-translated result. Callers that need to keep going over a batch catch it and collect
    `error.diagnostic`.
    """
    return _Translator(name=name, sql=sql, ctx=ctx, subject=subject or name).translate()


def approximate_aggregates(sql: str) -> list[str]:
    """The approximate aggregates (`APPROX_PERCENTILE`, `APPROX_COUNT_DISTINCT`, `HLL`) in `sql`.

    Asked after a successful `translate` under `allow_approximate`, so the caller can report
    each measure whose DAX computes the exact value where Snowflake estimates. Tolerant in the
    same way as `extract_references`: input this cannot parse returns `[]`.
    """
    if not sql or not sql.strip():
        return []
    try:
        tree = sqlglot.parse_one(_apply_sentinels(sql), read="snowflake")
    except Exception:
        return []
    if not isinstance(tree, exp.Expression):
        return []
    found = tree.find_all(exp.ApproxQuantile, exp.ApproxDistinct, exp.Hll, exp.Mode)
    names = {
        "MODE" if isinstance(node, exp.Mode) else _function_name(cast(exp.Expression, node))
        for node in found
    }
    for window in tree.find_all(exp.Window):
        kind = _window_kind(window.this)
        if kind is not None and _is_plain_total_window(window, kind):
            names.add("SUM(...) OVER without PARTITION BY EXCLUDING")
    return sorted(names)


def null_comparisons(sql: str) -> list[str]:
    """Each comparison with a NULL operand (`c = NULL`, `c <> NULL`, ...) in `sql`, as SQL text.

    Such a comparison is never true, so `translate` emits a never-true test; asked after a
    successful translation so the caller can warn that the filter keeps no rows. Tolerant in the
    same way as `approximate_aggregates`.
    """
    if not sql or not sql.strip():
        return []
    try:
        tree = sqlglot.parse_one(_apply_sentinels(sql), read="snowflake")
    except Exception:
        return []
    if not isinstance(tree, exp.Expression):
        return []
    comparisons: tuple[type[exp.Expression], ...] = tuple(_COMPARISONS)
    found = [
        node
        for node in tree.find_all(*comparisons)
        if _is_null(_strip_parens(node.this)) or _is_null(_strip_parens(node.expression))
    ]
    return [_remove_sentinels(node.sql(dialect="snowflake")) for node in found]


# ---------------------------------------------------------------------------
# DAX linter
# ---------------------------------------------------------------------------

# Shared with `passes/storage.py`'s DirectQuery-legality gates and, together with
# `mask_literals` below, with `passes/references.py` (DUP-2). One regex and one masker, three
# callers: the alternative is three drifting copies of the same question.
#
# The `.` in the character class matches dotted names: the statistical functions this translator
# emits (`STDEV.S(`, `VARX.P(`) as well as qualified calls (e.g. `Table.Function(`). Without it
# `STDEV.S(` would be read as a call to `S` and the DirectQuery gate would misreport it.
DAX_FUNCTION_CALL = re.compile(r"(?<![A-Za-z0-9_\]])([A-Z][A-Z0-9_.]*)\s*\(")


def mask_literals(dax: str, *, mask_table_names: bool = True) -> str:
    """Blank the *interior* of every string literal, preserving length and offsets.

    The bug this exists to fix. `lint_dax` and both gates in `passes/storage.py` used to scan raw
    DAX, so a translated `CASE` carrying a literal like `"COUNT(*)"` or `"TOTAL (EU)"` made
    `DAX_FUNCTION_CALL` and the `COUNT` probe fire *inside the literal* -- and the outcome is a
    `Severity.ERROR` that drops a measure which was perfectly correct.

    Interior characters become spaces rather than being removed, so every offset and the total
    length still line up with the raw string. That is what lets a caller mask once and then run
    several independent probes over the result. The delimiters themselves are kept, which is what
    lets `lint_dax` count brackets and table quotes over string-masked text.

    `""` is DAX's escape for a quote inside a double-quoted literal, so both characters are
    interior and both are blanked -- the same rule `lint_dax`'s own scanner already applies.

    `mask_table_names` covers `'...'` table references. The linter wants them masked: a table
    genuinely named `TOTAL (EU)` is not a function call. `passes/references.py` wants them kept,
    because the table name is exactly what it is trying to resolve -- masking it would turn
    `'Sales'[Amount]` into a reference to a table of spaces.
    """
    chars = list(dax)
    length = len(chars)
    index = 0
    while index < length:
        char = chars[index]
        if char == '"':
            index += 1
            while index < length:
                if chars[index] == '"':
                    if index + 1 < length and chars[index + 1] == '"':
                        chars[index] = chars[index + 1] = " "
                        index += 2
                        continue
                    break
                chars[index] = " "
                index += 1
            index += 1
        elif char == "'" and mask_table_names:
            index += 1
            while index < length and chars[index] != "'":
                chars[index] = " "
                index += 1
            index += 1
        else:
            index += 1
    return "".join(chars)


def lint_dax(dax: str) -> list[str]:
    """Cheap structural checks on emitted DAX.

    Milliseconds of work, and it is the difference between "the model is invalid and Power BI
    shows no error text" and a named failure pointing at a measure. This is not a DAX parser;
    it catches the mistakes a template-based emitter actually makes.
    """
    problems: list[str] = []

    if not dax.strip():
        return ["expression is empty"]

    depth = 0
    in_string = False
    index = 0
    while index < len(dax):
        char = dax[index]
        if in_string:
            if char == '"':
                if index + 1 < len(dax) and dax[index + 1] == '"':
                    index += 2
                    continue
                in_string = False
        elif char == '"':
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                problems.append("unbalanced parentheses: closed more than opened")
                break
        index += 1

    if in_string:
        problems.append("unterminated string literal")
    if depth > 0:
        problems.append(f"unbalanced parentheses: {depth} unclosed")

    # Brackets and table quotes are counted outside string literals: `"it's"` and `"a]b"` are data,
    # and counting them dropped a correct measure. Table names stay unmasked -- their quotes are
    # the delimiters being counted.
    code = mask_literals(dax, mask_table_names=False)
    if code.count("[") != code.count("]"):
        problems.append("unbalanced square brackets")
    if code.count("'") % 2 != 0:
        problems.append("unbalanced single quotes around a table reference")

    # Everything from here on asks about *code*, so it reads the masked text: a `CASE` literal
    # like "COUNT(*)" is data, and flagging it dropped a correct measure.
    masked = mask_literals(dax)

    for match in DAX_FUNCTION_CALL.finditer(masked):
        function = match.group(1)
        if function not in EMITTED_DAX_FUNCTIONS and function != "BLANK":
            problems.append(f"unknown DAX function {function!r}")

    # The mistakes that produce a wrong number, or a refresh-time failure, rather than an
    # immediate error.
    if re.search(r"(?<![A-Z_])DISTINCTCOUNT\s*\(", masked):
        problems.append("uses DISTINCTCOUNT, which counts BLANK; use DISTINCTCOUNTNOBLANK")
    if re.search(r"(?<![A-Z_])COUNT\s*\(", masked):
        problems.append("uses COUNT, which cannot work with Boolean columns; use COUNTA")
    for match in re.finditer(r"CALCULATE\s*\(", masked):
        tail = masked[match.start() :]
        # A filter-less CALCULATE is a context transition only and overrides nothing.
        if "KEEPFILTERS" not in tail and _has_filter_arguments(masked, match.end()):
            problems.append("CALCULATE without KEEPFILTERS silently overrides user slicers")
            break

    return problems


def _has_filter_arguments(code: str, start: int) -> bool:
    """Whether the call whose arguments begin at `start` has more than one argument."""
    depth = 0
    for char in code[start:]:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                return False
            depth -= 1
        elif char == "," and depth == 0:
            return True
    return False
