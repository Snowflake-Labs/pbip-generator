# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Ownership-aware republish into an existing PBIP project; see `merge.py`."""

from pbipgen.merge.diff import diff_projects, format_diff
from pbipgen.merge.merge import (
    MANIFEST_PATH,
    Manifest,
    MergeResult,
    apply_merge,
    manifest_for,
    merge_trees,
    read_project,
)

__all__ = [
    "MANIFEST_PATH",
    "Manifest",
    "MergeResult",
    "apply_merge",
    "diff_projects",
    "format_diff",
    "manifest_for",
    "merge_trees",
    "read_project",
]
