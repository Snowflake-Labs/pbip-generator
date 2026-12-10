# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Ownership-aware republish: regenerate what pbipgen wrote, keep what a person added.

A generated project rarely stays generated. Someone adds a measure in Desktop, a calculation group
in Tabular Editor, a role, a report page. `pbipgen generate --merge-into <dir>` regenerates the
model from the semantic view **without** destroying any of that, by deciding, object by object,
who owns it.

## Ownership: a sidecar manifest, not annotations

Every object pbipgen emitted is listed in `<project>/.pbipgen/manifest.json` with a hash of the
exact TMDL text it wrote (`{"objects": {file: {object key: hash}}}`). The obvious alternative --
an `annotation pbipgen_owned` on each object -- is not available: Fabric's AMO rejects custom
annotations on deployment (see `serialize/tmdl.py::render_model`), so ownership lives beside the
model rather than inside it. The manifest is sorted and timestamp-free, so it is as deterministic
as the TMDL, and it belongs in git next to it.

Without a manifest (a project generated before it existed) ownership falls back to identity:
an object is pbipgen's if its `lineageTag` is the uuid5 pbipgen would derive for it
(`GenerationContext.uuid_for`), and a relationship is pbipgen's if its name is a version-5 UUID
(Desktop and Tabular Editor mint version 4). Hand edits cannot be detected without the recorded
hash, so PBIGEN115 says drift checking is off for that one run.

## The rules

* owned, still generated: regenerated. If its text no longer matches the manifest it was edited
  by hand (PBIGEN114): overwritten, or with `respect_edits` kept and disowned.
* owned, no longer generated: removed (PBIGEN110), or kept with `keep_orphans` (PBIGEN111).
* not owned: kept byte-for-byte.
* not owned, refers to a removed object: PBIGEN112; the merge aborts and nothing is written.
* not owned, same name as a generated object: PBIGEN113; the merge aborts likewise.
* disowned by an earlier `respect_edits`: kept byte-for-byte; the generated version is
  suppressed.

Ownership is tracked per *object*, not per file: a user measure added to a generated table file
survives, and is re-inserted (before the partition) into the regenerated text. When there is
nothing of the user's to keep the merged file is exactly the generated file, which is what makes
`merge(generate(IR), IR) == generate(IR)` hold.

Non-TMDL files (`<name>.pbip`, `.platform`, `definition.pbism`, `.gitignore`) and the whole
`<name>.Report/` folder are create-only: written when missing, never touched when present. A
report is the user's the moment it exists. Files pbipgen never writes (`.pbi/`, `roles/`, ...)
are not in the manifest and are left alone.

A culture part (`definition/cultures/<culture>.tmdl`, the Q&A synonyms) is owned whole: it is one
`cultureInfo` object holding one JSON document, with no smaller unit to merge. pbipgen writes it
only when the model has synonyms. If the project already has one pbipgen did not write -- Desktop
authors this file as soon as someone edits Q&A -- it is kept byte-for-byte and the generated one
is not written (PBIGEN116). With no manifest, the file counts as pbipgen's only if it is exactly
what pbipgen renders (`culture.looks_generated`), since a culture part has no lineage tags.

`merge_trees` is pure -- trees in, a `MergeResult` out -- so `pbipgen publish` can apply the same
rules to a definition fetched from a Fabric workspace. `read_project` and `apply_merge` are the
on-disk half.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.genctx import GenerationContext
from pbipgen.merge.tmdl_reader import (
    Block,
    join_blocks,
    read_model_file,
    read_table_file,
    render_model_file,
    split_blocks,
)
from pbipgen.serialize import culture
from pbipgen.translate.dax import mask_literals

MANIFEST_PATH = ".pbipgen/manifest.json"
MANIFEST_VERSION = 1

# Object kinds that share one name space per table (measures additionally share one model-wide).
_NAMED_KINDS = frozenset({"column", "measure", "hierarchy"})
# Kinds whose removal is worth a diagnostic; a table's `ref` line and partition go with the table.
_REPORTED_KINDS = frozenset({"table", "column", "measure", "hierarchy", "relationship"})

_LINEAGE = re.compile(r"^\t*lineageTag:\s*(\S+)\s*$")
_UUID5 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_PROPERTY = re.compile(r"^\t*[A-Za-z]\w*\s*:")
_HIERARCHY_COLUMN = re.compile(r"^\t*column:\s*(.+?)\s*$")
_ENDPOINT = re.compile(r"^\t*(fromColumn|toColumn):\s*(.+?)\s*$")
_QUALIFIED = re.compile(r"'((?:[^']|'')*)'\[([^\]]+)\]")
_UNQUOTED_QUALIFIED = re.compile(r"(?<![\w'\]])([A-Za-z_]\w*)\[([^\]]+)\]")
_BARE = re.compile(r"(?<!\])\[([^\]]+)\]")
_TMDL_NAME = re.compile(r"'((?:[^']|'')*)'|([^.']+)")


def block_hash(text: str) -> str:
    """The manifest's fingerprint of one object's TMDL text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def normalize(text: str) -> str:
    """What a file read from disk is compared as: no BOM, `\\n` line endings."""
    return text.removeprefix("﻿").replace("\r\n", "\n")


# ---------------------------------------------------------------------------
# The manifest
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Manifest:
    """Which objects pbipgen owns, and the text it last wrote for each."""

    objects: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    disowned: Mapping[str, frozenset[str]] = field(default_factory=dict)

    def render(self) -> str:
        payload: dict[str, Any] = {
            "version": MANIFEST_VERSION,
            "objects": {p: dict(sorted(o.items())) for p, o in sorted(self.objects.items()) if o},
        }
        disowned = {p: sorted(keys) for p, keys in sorted(self.disowned.items()) if keys}
        if disowned:
            payload["disowned"] = disowned
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    @classmethod
    def parse(cls, text: str) -> Manifest:
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
            raise ValueError(f"{MANIFEST_PATH}: unsupported manifest version")
        objects = {
            str(p): {str(k): str(v) for k, v in o.items()}
            for p, o in data.get("objects", {}).items()
        }
        disowned = {
            str(p): frozenset(map(str, keys)) for p, keys in data.get("disowned", {}).items()
        }
        return cls(objects=objects, disowned=disowned)


def objects_of(path: str, text: str) -> list[Block]:
    """The ownable objects of one TMDL file, as `merge_trees` tracks them."""
    if "/definition/tables/" in path:
        table = read_table_file(text)
        if table is not None:
            return [table.header, *table.children]
    if path.endswith("/definition/model.tmdl"):
        model, rest = read_model_file(text)
        return [model, *rest]
    return split_blocks(text, 0)


def manifest_for(tree: Mapping[str, str]) -> Manifest:
    """The manifest of a freshly generated tree: pbipgen owns every TMDL object in it."""
    return Manifest(
        objects={
            path: {block.key: block_hash(block.text) for block in objects_of(path, text)}
            for path, text in tree.items()
            if path.endswith(".tmdl")
        }
    )


# ---------------------------------------------------------------------------
# The merge
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MergeResult:
    """What a merge would write. Nothing is to be applied when `aborted`."""

    files: dict[str, str]
    deletes: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    manifest: Manifest

    @property
    def aborted(self) -> bool:
        return any(d.severity is Severity.ERROR for d in self.diagnostics)


@dataclass
class _Removed:
    tables: set[str] = field(default_factory=set)
    columns: set[tuple[str, str]] = field(default_factory=set)
    measures: set[str] = field(default_factory=set)


def _fold(name: str) -> str:
    return name.casefold()


def _subject(table: str, block: Block) -> str:
    if block.keyword == "table" or not table:
        return block.name or block.key
    return f"{table}.{block.name}"


def _lineage_tag(block: Block) -> str:
    depth = len(block.text) - len(block.text.lstrip("\t"))
    for line in block.text.split("\n")[1:]:
        if len(line) - len(line.lstrip("\t")) == depth + 1:
            match = _LINEAGE.match(line)
            if match:
                return match.group(1)
    return ""


class _Merger:
    def __init__(
        self,
        new: Mapping[str, str],
        old: Mapping[str, str],
        manifest: Manifest | None,
        *,
        model_name: str,
        ctx: GenerationContext,
        keep_orphans: bool,
        respect_edits: bool,
    ) -> None:
        self.new = dict(new)  # `keep_hand_authored_cultures` withdraws generated files
        self.old = {path: normalize(text) for path, text in old.items()}
        self.manifest = manifest
        self.model_name = model_name
        self.ctx = ctx
        self.keep_orphans = keep_orphans
        self.respect_edits = respect_edits
        self.diagnostics: list[Diagnostic] = []
        self.objects: dict[str, dict[str, str]] = {}
        self.disowned: dict[str, set[str]] = {}
        self.removed = _Removed()
        # Objects that are not pbipgen's and survive the merge, with the table they live in.
        self.kept: list[tuple[str, Block]] = []
        self.files: dict[str, str] = {}
        self.deletes: list[str] = []
        definition = f"{model_name}.SemanticModel/definition/"
        self.tables_prefix = definition + "tables/"
        self.cultures_prefix = definition + "cultures/"
        self.model_path = definition + "model.tmdl"
        self.new_measures = {
            _fold(b.name): path
            for path, text in new.items()
            if path.startswith(self.tables_prefix)
            for b in objects_of(path, text)
            if b.keyword == "measure"
        }

    # -- ownership ----------------------------------------------------------------------------

    def _owned(self, path: str, table: str, block: Block) -> bool:
        if self.manifest is not None:
            return block.key in self.manifest.objects.get(path, {})
        if block.keyword == "table":
            return _lineage_tag(block) == self.ctx.uuid_for(f"model/table/{block.name}")
        if block.keyword in _NAMED_KINDS:
            expected = self.ctx.uuid_for(f"model/table/{table}/{block.keyword}/{block.name}")
            return _lineage_tag(block) == expected
        if block.keyword == "relationship":
            return bool(_UUID5.match(block.name))
        if block.keyword == "partition":
            return True  # a table's partition is as owned as the table it sits in
        if block.keyword == "ref table":
            return f"{self.tables_prefix}{block.name}.tmdl" in self.new or self._owned_table(
                f"{self.tables_prefix}{block.name}.tmdl"
            )
        return block.keyword in {"model", "database"}

    def _owned_table(self, path: str) -> bool:
        text = self.old.get(path)
        if text is None:
            return False
        table = read_table_file(text)
        return table is not None and self._owned(path, table.header.name, table.header)

    def _disowned(self, path: str, block: Block) -> bool:
        return self.manifest is not None and block.key in self.manifest.disowned.get(path, ())

    def _drifted(self, path: str, block: Block) -> bool:
        if self.manifest is None:
            return False
        recorded = self.manifest.objects.get(path, {}).get(block.key)
        return recorded is not None and recorded != block_hash(block.text)

    # -- bookkeeping --------------------------------------------------------------------------

    def _own(self, path: str, block: Block) -> None:
        self.objects.setdefault(path, {})[block.key] = block_hash(block.text)

    def _disown(self, path: str, block: Block) -> None:
        self.disowned.setdefault(path, set()).add(block.key)

    def _say(
        self,
        code: Code,
        severity: Severity,
        subject: str,
        message: str,
        detail: str = "",
        remedy: str = "",
    ) -> None:
        self.diagnostics.append(Diagnostic(code, severity, subject, message, detail, remedy))

    def _orphan(self, path: str, table: str, block: Block) -> bool:
        """An owned object the model no longer generates. True if it is kept."""
        reported = block.keyword in _REPORTED_KINDS
        if self.keep_orphans:
            self._own(path, block)
            if reported:
                self._say(
                    Code.MERGE_ORPHAN_KEPT,
                    Severity.WARNING,
                    _subject(table, block),
                    f"{block.keyword} is no longer generated but was kept (keep_orphans)",
                    remedy="delete it by hand, or merge without --keep-orphans",
                )
            return True
        if reported:
            self._say(
                Code.MERGE_OBJECT_REMOVED,
                Severity.INFO,
                _subject(table, block),
                f"{block.keyword} is no longer generated, so it was removed",
            )
        if block.keyword == "column":
            self.removed.columns.add((_fold(table), _fold(block.name)))
        elif block.keyword == "measure":
            self.removed.measures.add(_fold(block.name))
        return False

    def _collision(self, table: str, block: Block, against: str) -> None:
        self._say(
            Code.MERGE_NAME_COLLISION,
            Severity.ERROR,
            _subject(table, block),
            f"a {block.keyword} that pbipgen does not own has the name of a generated "
            f"{against}; Power BI cannot hold both",
            remedy="rename the hand-made object, then merge again",
        )

    # -- one list of sibling objects ------------------------------------------------------------

    def merge_blocks(
        self,
        path: str,
        table: str,
        new_blocks: list[Block],
        old_blocks: list[Block],
        *,
        insert_before: str = "",
    ) -> list[Block]:
        old_by_key = {block.key: block for block in old_blocks}
        new_keys = {block.key for block in new_blocks}
        out: list[Block] = []
        for block in new_blocks:
            previous = old_by_key.get(block.key)
            if previous is not None and self._disowned(path, previous):
                out.append(previous)
                self._disown(path, previous)
                continue
            if (
                previous is not None
                and self._owned(path, table, previous)
                and self._drifted(path, previous)
            ):
                kept = self.respect_edits
                self._say(
                    Code.MERGE_DRIFT,
                    Severity.WARNING,
                    _subject(table, previous),
                    f"{previous.keyword} was edited by hand since pbipgen wrote it; "
                    + (
                        "the edit was kept and the object is no longer pbipgen's"
                        if kept
                        else "the edit was overwritten"
                    ),
                    remedy="move the change into the semantic view or pbipgen.yml"
                    if kept
                    else "pass --respect-edits to keep hand edits",
                )
                if kept:
                    out.append(previous)
                    self._disown(path, previous)
                    continue
            out.append(block)
            self._own(path, block)

        extras: list[Block] = []
        for block in old_blocks:
            if self._disowned(path, block):
                if block.key not in new_keys:
                    extras.append(block)
                    self.kept.append((table, block))
                    self._disown(path, block)
                continue
            if self._owned(path, table, block):
                if block.key not in new_keys and self._orphan(path, table, block):
                    extras.append(block)
                continue
            if block.key in new_keys and block.keyword not in _NAMED_KINDS:
                continue  # an unowned twin of a generated line (fallback mode): one copy is enough
            extras.append(block)
            self.kept.append((table, block))

        index = next((i for i, b in enumerate(out) if b.keyword == insert_before), len(out))
        return [*out[:index], *extras, *out[index:]]

    # -- files ----------------------------------------------------------------------------------

    def merge_table(self, path: str) -> None:
        new_text, old_text = self.new.get(path), self.old.get(path)
        new_table = read_table_file(new_text) if new_text is not None else None
        old_table = read_table_file(old_text) if old_text is not None else None
        if old_table is None:
            if new_text is not None:
                self.files[path] = new_text
                if new_table is not None:
                    for block in (new_table.header, *new_table.children):
                        self._own(path, block)
            return
        name = old_table.header.name
        owned = self._owned(path, name, old_table.header)
        if not owned:
            if new_table is not None:
                self._collision(name, old_table.header, "table")
            for child in old_table.children:
                self.kept.append((name, child))
            return  # the user's own table: untouched
        if new_table is None:
            self.merge_removed_table(path, old_table.header, old_table.children)
            return
        header = self.merge_blocks(path, name, [new_table.header], [old_table.header])[0]
        children = self.merge_blocks(
            path,
            name,
            list(new_table.children),
            list(old_table.children),
            insert_before="partition",
        )
        names = {_fold(b.name): b.keyword for b in new_table.children if b.keyword in _NAMED_KINDS}
        for kept_table, block in self.kept:
            if kept_table == name and block in children and block.keyword in _NAMED_KINDS:
                if _fold(block.name) in names and not self._disowned(path, block):
                    self._collision(name, block, names[_fold(block.name)])
        self.files[path] = join_blocks([header.text, *(b.text for b in children)])

    def merge_removed_table(self, path: str, header: Block, children: tuple[Block, ...]) -> None:
        name = header.name
        mine = [c for c in children if not self._owned(path, name, c) or self._disowned(path, c)]
        if self._orphan(path, name, header):
            for child in children:
                if child not in mine:
                    self._own(path, child)
            return
        self.removed.tables.add(_fold(name))
        for child in children:
            if child not in mine and child.keyword == "measure":
                self.removed.measures.add(_fold(child.name))
        for child in mine:
            self._say(
                Code.MERGE_DANGLING_REFERENCE,
                Severity.ERROR,
                _subject(name, child),
                f"{child.keyword} was added by hand to table {name}, which is no longer "
                "generated; removing the table would lose it",
                remedy="move it to another table, or merge with --keep-orphans",
            )
        self.deletes.append(path)

    def merge_model(self) -> None:
        path = self.model_path
        new_model, new_rest = read_model_file(self.new[path])
        if path not in self.old:
            self.files[path] = self.new[path]
            for block in (new_model, *new_rest):
                self._own(path, block)
            return
        old_model, old_rest = read_model_file(self.old[path])
        model = self.merge_blocks(path, "", [new_model], [old_model])
        rest = self.merge_blocks(path, "", list(new_rest), list(old_rest))
        # A `ref table` for a table that is gone must go with it, whoever "owns" the line.
        rest = [
            b
            for b in rest
            if not (b.keyword == "ref table" and _fold(b.name) in self.removed.tables)
        ]
        self.files[path] = render_model_file(model[0], [*model[1:], *rest])

    def merge_flat(self, path: str) -> None:
        new_blocks = split_blocks(self.new.get(path, ""), 0)
        old_blocks = split_blocks(self.old.get(path, ""), 0)
        # The service stores `database` bare, the generator names it; same object, one identity.
        named = next((b.name for b in new_blocks if b.keyword == "database" and b.name), "")
        if named:
            old_blocks = [
                replace(b, name=named) if b.keyword == "database" and not b.name else b
                for b in old_blocks
            ]
        blocks = self.merge_blocks(path, "", new_blocks, old_blocks)
        if blocks:
            self.files[path] = join_blocks([b.text for b in blocks])
        elif path in self.old:
            self.deletes.append(path)

    def keep_hand_authored_cultures(self) -> None:
        for path in sorted(p for p in self.new if self.cultures_prefix in p):
            old = self.old.get(path)
            if old is None:
                continue
            if self.manifest is not None:
                owned = path in self.manifest.objects and not self.manifest.disowned.get(path)
            else:
                # No manifest and no lineage tags in a culture part: only pbipgen's exact output
                # is recognisably its own.
                owned = culture.looks_generated(old, path.rsplit("/", 1)[1].removesuffix(".tmdl"))
            if owned:
                continue
            self.files[path] = old
            del self.new[path]
            self._say(
                Code.MERGE_CULTURE_KEPT,
                Severity.WARNING,
                path,
                "the culture part was written by hand, so it was kept and the generated Q&A "
                "synonyms were not written into it",
                remedy="delete the file to let pbipgen regenerate it, or add the terms by hand",
            )

    # -- references -----------------------------------------------------------------------------

    def check_references(self) -> None:
        removed = self.removed
        measures = removed.measures - set(self.new_measures)
        if not (removed.tables or removed.columns or measures):
            return
        for table, block in self.kept:
            for problem in _dangling(table, block, removed.tables, removed.columns, measures):
                self._say(
                    Code.MERGE_DANGLING_REFERENCE,
                    Severity.ERROR,
                    _subject(table, block),
                    f"{block.keyword} refers to {problem}, which is no longer generated",
                    detail=block.text.split("\n")[0].strip(),
                    remedy="update or delete the hand-made object, or merge with --keep-orphans",
                )

    def check_measure_names(self) -> None:
        for table, block in self.kept:
            if block.keyword != "measure":
                continue
            home = self.new_measures.get(_fold(block.name))
            own_file = f"{self.tables_prefix}{table}.tmdl"
            if home is not None and home != own_file:
                self._collision(table, block, "measure (measure names are model-wide)")

    def run(self) -> MergeResult:
        if self.manifest is None and any(p.endswith(".tmdl") for p in self.old):
            self._say(
                Code.MERGE_NO_MANIFEST,
                Severity.INFO,
                self.model_name,
                f"no {MANIFEST_PATH}: ownership was decided from lineage tags, and hand "
                "edits to generated objects could not be detected",
                remedy="commit the manifest this merge writes",
            )
        table_paths = sorted(
            {
                p
                for p in (*self.new, *self.old)
                if p.startswith(self.tables_prefix) and p.endswith(".tmdl")
            }
        )
        for path in table_paths:
            self.merge_table(path)
        self.keep_hand_authored_cultures()
        self.merge_model()
        owned_files = set(self.manifest.objects) if self.manifest is not None else set()
        flat = sorted(
            {p for p in self.new if p.endswith(".tmdl")}
            | {p for p in self.old if p in owned_files}
            | {
                p
                for p in self.old
                if p.endswith("/definition/relationships.tmdl")
                or p.endswith("/definition/database.tmdl")
            }
        )
        for path in flat:
            if path not in self.files and path not in table_paths and path != self.model_path:
                self.merge_flat(path)
        self.check_measure_names()
        self.check_references()

        manifest = Manifest(
            objects={p: o for p, o in self.objects.items() if p not in self.deletes},
            disowned={p: frozenset(k) for p, k in self.disowned.items()},
        )
        if any(d.severity is Severity.ERROR for d in self.diagnostics):
            return MergeResult({}, (), tuple(self.diagnostics), manifest)
        # Blocks never end in a blank line, so a generated file that does (`database.tmdl`) gets
        # its own ending back: a merge must not differ from a fresh generation by a newline.
        files = {p: _with_ending(t, self.new.get(p)) for p, t in self.files.items()}
        report_exists = any(p.startswith(f"{self.model_name}.Report/") for p in self.old)
        for path, text in self.new.items():
            if path.endswith(".tmdl") or path in self.old:
                continue
            if path.startswith(f"{self.model_name}.Report/") and report_exists:
                continue
            files[path] = text
        files[MANIFEST_PATH] = manifest.render()
        return MergeResult(files, tuple(sorted(self.deletes)), tuple(self.diagnostics), manifest)


def _with_ending(text: str, generated: str | None) -> str:
    if generated is None or not text.endswith("\n"):
        return text
    tail = len(generated) - len(generated.rstrip("\n"))
    return text.rstrip("\n") + "\n" * max(tail, 1)


def _parse_endpoint(value: str) -> tuple[str, str] | None:
    parts = [
        m.group(1).replace("''", "'") if m.group(1) is not None else m.group(2)
        for m in _TMDL_NAME.finditer(value)
    ]
    return (parts[0], parts[1]) if len(parts) == 2 else None


def _dangling(
    table: str, block: Block, tables: set[str], columns: set[tuple[str, str]], measures: set[str]
) -> list[str]:
    """What in `block` names a removed table, column or measure.

    DAX is read from the declaration's expression and the expression lines under it; property
    lines (`formatString: ...`) and `///` descriptions are skipped, since a format string such as
    `[$€-x]` is not a reference. A hierarchy level's `column:` and a relationship's endpoints are
    read as the references they are.
    """
    problems: list[str] = []
    home = _fold(table)

    def column(t: str, c: str) -> None:
        if _fold(t) in tables:
            problems.append(f"table {t}")
        elif (_fold(t), _fold(c)) in columns:
            problems.append(f"column {t}[{c}]")
        elif _fold(c) in measures:
            problems.append(f"measure [{c}]")

    dax: list[str] = []
    for index, line in enumerate(block.text.split("\n")):
        stripped = line.strip()
        if stripped.startswith("///"):
            continue
        if block.keyword == "relationship" and (endpoint := _ENDPOINT.match(line)):
            parsed = _parse_endpoint(endpoint.group(2))
            if parsed:
                column(*parsed)
            continue
        if block.keyword == "hierarchy" and (level := _HIERARCHY_COLUMN.match(line)):
            column(table, level.group(1).strip("'").replace("''", "'"))
            continue
        if index == 0 or not _PROPERTY.match(line):
            dax.append(
                line.split("=", 1)[1] if index == 0 and "=" in line else "" if index == 0 else line
            )
    text = mask_literals("\n".join(dax), mask_table_names=False)

    def consume(pattern: re.Pattern[str], found: Callable[[re.Match[str]], None]) -> None:
        nonlocal text
        for match in pattern.finditer(text):
            found(match)
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)

    consume(_QUALIFIED, lambda m: column(m.group(1).replace("''", "'"), m.group(2)))
    consume(_UNQUOTED_QUALIFIED, lambda m: column(m.group(1), m.group(2)))

    def bare(match: re.Match[str]) -> None:
        name = match.group(1)
        if _fold(name) in measures:
            problems.append(f"measure [{name}]")
        elif (home, _fold(name)) in columns:
            problems.append(f"column {table}[{name}]")

    consume(_BARE, bare)
    return sorted(set(problems))


def merge_trees(
    new: Mapping[str, str],
    old: Mapping[str, str],
    manifest: Manifest | None,
    *,
    model_name: str,
    ctx: GenerationContext | None = None,
    keep_orphans: bool = False,
    respect_edits: bool = False,
) -> MergeResult:
    """Merge a freshly generated tree into an existing project's files.

    `new` is `build_project_tree`'s output; `old` maps every existing project-relative path to its
    text (only `.tmdl` texts are read; any other value is just evidence that the file exists).
    """
    return _Merger(
        new,
        old,
        manifest,
        model_name=model_name,
        ctx=ctx or GenerationContext(),
        keep_orphans=keep_orphans,
        respect_edits=respect_edits,
    ).run()


# ---------------------------------------------------------------------------
# On disk
# ---------------------------------------------------------------------------


def read_project(project_dir: Path) -> tuple[dict[str, str], Manifest | None]:
    """Every file under `project_dir` (TMDL as normalized text) and its manifest, if any."""
    old: dict[str, str] = {}
    manifest: Manifest | None = None
    if not project_dir.exists():
        return old, manifest
    for file in sorted(project_dir.rglob("*")):
        if not file.is_file() or ".git" in file.relative_to(project_dir).parts:
            continue
        relative = file.relative_to(project_dir).as_posix()
        if relative.endswith(".tmdl"):
            old[relative] = normalize(file.read_bytes().decode("utf-8"))
        elif relative == MANIFEST_PATH:
            manifest = Manifest.parse(normalize(file.read_text(encoding="utf-8")))
        else:
            old[relative] = ""
    return old, manifest


def apply_merge(project_dir: Path, model_name: str, result: MergeResult) -> list[Path]:
    """Write `result` into `project_dir` atomically: copy, change the copy, swap it in."""
    from pbipgen.serialize.pbip import _encode_for_disk

    if result.aborted:
        raise ValueError("a merge with errors cannot be applied")
    staging = project_dir.parent / f".{project_dir.name}.pbipgen-tmp"
    shutil.rmtree(staging, ignore_errors=True)
    written: list[Path] = []
    try:
        if project_dir.exists():
            shutil.copytree(project_dir, staging, symlinks=True)
        for relative in result.deletes:
            (staging / relative).unlink(missing_ok=True)
        for relative, text in sorted(result.files.items()):
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(_encode_for_disk(model_name, relative, text))
            written.append(project_dir / relative)
        shutil.rmtree(project_dir, ignore_errors=True)
        staging.replace(project_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return written


__all__ = [
    "MANIFEST_PATH",
    "Manifest",
    "MergeResult",
    "apply_merge",
    "block_hash",
    "manifest_for",
    "merge_trees",
    "normalize",
    "objects_of",
    "read_project",
]
