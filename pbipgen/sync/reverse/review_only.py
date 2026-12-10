# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Default adapter: every expression change becomes a review item for a person to answer."""

from __future__ import annotations

from collections.abc import Sequence

from pbipgen.sync.fields import FieldKey
from pbipgen.sync.reverse.base import (
    Proposal,
    ReverseContext,
    Untranslatable,
    register,
)

HANDOFF = (
    (
        "Semantic View Autopilot",
        "Export the model as a .pbit from Power BI Desktop and import it in the Snowsight "
        "Semantic View Autopilot wizard to get a first-pass metric.",
    ),
    (
        "Cortex Code",
        "Ask Cortex Code to rewrite this DAX measure as a semantic view metric, then paste the "
        "SQL into the review item.",
    ),
)


class ReviewOnly:
    name = "review_only"

    def translate(
        self, keys: Sequence[FieldKey], context: ReverseContext
    ) -> list[Proposal | Untranslatable]:
        return [
            Untranslatable(
                key=k,
                dax=context.pbi.get(k, ""),
                reason="Expression edited in Power BI; enter the equivalent SQL to approve.",
                handoff=HANDOFF,
            )
            for k in keys
        ]


register(ReviewOnly.name, ReviewOnly)
