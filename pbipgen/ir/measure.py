# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""A DAX measure.

Ported from an earlier prototype, with `access_modifier`, `display_folder`, and `synonyms`
added per the plan's IR additions.
"""

from __future__ import annotations

from dataclasses import dataclass

from pbipgen.ir.enums import AccessModifier
from pbipgen.ir.synonym import Synonym


@dataclass(frozen=True)
class Measure:
    """A DAX measure.

    `dax` is already-translated, already-validated DAX. Nothing downstream of the translator
    is allowed to synthesise or rewrite DAX text, so that the whitelist in `translate.dax`
    remains the single gate every emitted formula has passed through.

    `is_pass_through` marks the one exception, and marks it rather than hiding it: an OSSIE metric
    supplied in the `DAX` dialect never went through the translator, so the whitelist never applied
    to it. There is nothing to validate it against -- a 14-name whitelist built for this
    generator's own output would reject virtually any correct hand-written DAX -- so the honest
    thing is to record that the formula is unverified and let `PBIGEN073`/`PBIGEN084` say so.
    The flag is not serialized: TMDL has no notion of provenance, and the emitted `measure` block
    is identical either way.
    """

    name: str
    dax: str
    home_table: str
    format_string: str = ""
    description: str = ""
    source_sql: str = ""
    access_modifier: AccessModifier = AccessModifier.PUBLIC
    display_folder: str = ""
    synonyms: tuple[Synonym, ...] = ()
    is_pass_through: bool = False
    # The source metric's declared Snowflake type (`NUMBER(38,2)`), for `passes/formats.py`'s
    # type inference. Not serialized: TMDL measures carry no data type.
    data_type: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("Measure.name must not be empty")
        if not self.dax:
            raise ValueError(f"Measure {self.name!r} must have a DAX expression")

    @property
    def is_private(self) -> bool:
        return self.access_modifier is AccessModifier.PRIVATE
