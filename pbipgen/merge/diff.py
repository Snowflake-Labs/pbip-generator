# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`pbipgen diff <old> <new>`: what changed between two PBIP projects, object by object.

Written for a pull-request comment: one line per added (`+`), removed (`-`) or changed (`~`)
TMDL object, then one per drifted object (`!`, a generated object the *old* project's manifest
says was edited by hand), then a one-line summary. Lines are sorted, so the same two projects
always give the same text. Non-TMDL files are compared whole.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pbipgen.merge.merge import (
    MANIFEST_PATH,
    Manifest,
    block_hash,
    normalize,
    objects_of,
)


@dataclass(frozen=True)
class Diff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]
    drifted: tuple[str, ...]

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


def _read(root: Path) -> tuple[dict[str, str], Manifest | None]:
    files: dict[str, str] = {}
    manifest: Manifest | None = None
    for file in sorted(root.rglob("*")):
        if not file.is_file() or ".git" in file.relative_to(root).parts:
            continue
        relative = file.relative_to(root).as_posix()
        text = normalize(file.read_bytes().decode("utf-8", errors="replace"))
        if relative == MANIFEST_PATH:
            manifest = Manifest.parse(text)
        else:
            files[relative] = text
    return files, manifest


def _objects(path: str, text: str) -> dict[str, str]:
    if not path.endswith(".tmdl"):
        return {"": text}
    return {block.key: block.text for block in objects_of(path, text)}


def _label(path: str, key: str) -> str:
    return f"{path} :: {key}" if key else path


def diff_projects(old_root: Path, new_root: Path) -> Diff:
    old, manifest = _read(old_root)
    new, _ = _read(new_root)
    added: list[str] = []
    removed: list[str] = []
    changed: list[str] = []
    drifted: list[str] = []
    for path in sorted(set(old) | set(new)):
        before = _objects(path, old[path]) if path in old else {}
        after = _objects(path, new[path]) if path in new else {}
        for key in sorted(set(before) | set(after)):
            label = _label(path, key)
            if key not in before:
                added.append(label)
            elif key not in after:
                removed.append(label)
            elif before[key] != after[key]:
                changed.append(label)
        if manifest is not None:
            recorded = manifest.objects.get(path, {})
            for key, text in sorted(before.items()):
                if key in recorded and recorded[key] != block_hash(text):
                    drifted.append(_label(path, key))
    return Diff(tuple(added), tuple(removed), tuple(changed), tuple(drifted))


def format_diff(diff: Diff) -> str:
    lines = [
        *(f"+ {item}" for item in diff.added),
        *(f"- {item}" for item in diff.removed),
        *(f"~ {item}" for item in diff.changed),
        *(f"! drift {item}" for item in diff.drifted),
    ]
    summary = (
        f"{len(diff.added)} added, {len(diff.removed)} removed, "
        f"{len(diff.changed)} changed, {len(diff.drifted)} drifted"
    )
    return "\n".join([*lines, summary]) + "\n"


__all__ = ["Diff", "diff_projects", "format_diff"]
