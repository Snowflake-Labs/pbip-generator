# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""The single source of every identifier and timestamp in a generated artifact.

This module is the *only* place in the package permitted to call `uuid.uuid4()`,
`datetime.now()`, `time.time()`, `date.today()`, or `random.*`.
`tests/unit/test_no_ambient_nondeterminism.py` greps for those everywhere else and fails the
build if they appear outside this file. That one grep kills an entire regression class: an
artifact that differs byte-for-byte between two runs of identical input is untestable by
golden file, and a golden diff full of churned UUIDs hides the one line that actually changed.

Everything downstream takes a `GenerationContext` and derives its ids from it, so:

  * two runs over the same input produce identical bytes, in-process and across processes;
  * adding a measure to table B leaves every lineageTag in table A untouched.

The second property is what makes golden files readable as review artifacts.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC

# Fixed namespace for uuid5 derivation, ported unchanged from the old effort
# (an earlier prototype). Changing this constant rotates every lineageTag in every artifact
# this tool has ever produced, which would make Power BI treat the objects as new and drop
# downstream report bindings. Do not change it.
DEFAULT_UUID_NAMESPACE = uuid.UUID("6f9b1a4e-1e5f-5c8a-9d3b-0f7c2e6a5b41")

# The Power BI Desktop build these artifacts were validated against. Emitted into model
# annotations; bump only alongside a manual re-validation -- it is a pin, not a "latest known
# good" tracker, so it does not move every time a newer build is merely confirmed compatible.
# `serialize/pbip.py`'s `render_pbip_project` docstring separately records a newer build
# (2.156.951.0) that a *different*, narrower check (the `.pbip` artifact-entry schema) was
# live-verified against; that is not a re-validation of everything this constant covers, so the
# two are allowed to disagree without one being stale.
DEFAULT_PBI_DESKTOP_VERSION = "2.149.178.0"

# Default timestamp for reproducible builds. A real wall-clock time is only used when a caller
# explicitly asks for one via `GenerationContext.now()`.
DEFAULT_TIMESTAMP = "2026-01-01T00:00:00.000+00:00"


@dataclass(frozen=True)
class GenerationContext:
    """Deterministic id/timestamp provider threaded through every serializer.

    Inject this; never patch the clock or the uuid module in tests. Patching proves the patch
    works, not that the code is deterministic.
    """

    uuid_ns: uuid.UUID = DEFAULT_UUID_NAMESPACE
    timestamp: str = DEFAULT_TIMESTAMP
    pbi_desktop_version: str = DEFAULT_PBI_DESKTOP_VERSION

    @classmethod
    def now(cls) -> GenerationContext:
        """A context stamped with the current UTC time.

        Only for interactive/CLI runs where a real timestamp is wanted in the artifact. Never
        use this in tests or golden generation.
        """
        from datetime import datetime

        stamp = datetime.now(UTC).isoformat(timespec="milliseconds")
        return cls(timestamp=stamp)

    def uuid_for(self, path: str) -> str:
        """Derive a stable UUID from a slash-delimited logical path.

        The path is the object's identity in the model, e.g.
        `model/table/Orders/column/Amount`. Because the uuid is a pure function of that path,
        unrelated edits elsewhere in the model cannot perturb it.
        """
        return str(uuid.uuid5(self.uuid_ns, path))

    def logical_id(self, path: str) -> str:
        """Derive a `.platform` `config.logicalId` GUID for a report or semantic-model item."""
        return str(uuid.uuid5(self.uuid_ns, path))

    def page_id(self, path: str) -> str:
        """Derive a report page id (Power BI wants 20 hex characters, not a full UUID)."""
        return uuid.uuid5(self.uuid_ns, path).hex[:20]
