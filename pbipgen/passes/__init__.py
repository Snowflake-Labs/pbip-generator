# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Passes that rewrite a `Model` between extraction and serialization.

Each pass takes a `Model` and returns a new one -- see `pbipgen.ir`'s module docstring for why
that matters. `build()` in `pbipgen.passes.build` runs them in the one order that is correct.
"""

from __future__ import annotations

from pbipgen.passes.build import build

__all__ = ["build"]
