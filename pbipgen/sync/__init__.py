# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Bidirectional sync between a Snowflake semantic view and the Power BI models published from it.

Everything in this package except `runtime.py` is pure: it takes already-read states and returns
a plan. `runtime.py` is the only module that touches Snowflake or Fabric.
"""

from __future__ import annotations
