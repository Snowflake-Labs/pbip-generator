# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""IR -> `<name>.Report/` PBIR (enhanced report format).

PBIR and PBIR-Legacy share the name "report.json" but are not the same format. PBIR-Legacy
stores the whole report as one opaque `Report/report.json`, and that file is on Microsoft's
unsupported-for-external-editing list. PBIR (this module's target) stores the report as a
`Report/definition/` folder where every file has a published JSON schema, and the docs state it
"supports modifications from non-Power BI applications."

Follows the `tmdl.py` / `mquery.py` precedent: this module owns the PBIR content; `pbip.py`
owns overall folder layout and the per-file encoding decisions. Every payload here is
`json.dumps(..., indent=2)` with no trailing newline in the returned string -- `pbip.py`'s
per-file CRLF/LF and no-trailing-newline rules apply the rest.

## Why the emitted page has no visuals

A visual requires a `query` binding naming an Entity and Property that must match the TMDL
exactly. The translator legitimately refuses some measures (window-function metrics) --
shipping a plausible-but-wrong binding for one of those would fail inside Desktop with no file
or line at all, the exact failure class this project exists to avoid. One blank page, named
like Desktop's own default, is the largest report this module can emit without guessing at
bindings it cannot verify offline.

## Pins

Every schema URL, version pin, and the base theme's exact content below is taken verbatim from
`te init --serialization pbip`'s captured output (`tests/data/canonical/te_init_pbip_1702/`, see
`tests/data/canonical/PINS.md`) -- not from documentation, and not from a hand-authored guess. The
earlier prototype guessed at these (`report/3.3.0`, `pagesMetadata/1.1.0`, theme name
`CY25SU11`, an `objects.section` override that the real captured `report.json` does not
contain); all of that has been replaced with what `te` actually produces.

`PAGE_SCHEMA` was the one field `te init` could never capture (an empty project has zero pages,
so no page file was ever emitted by that tool) and was carried as an educated guess pending
confirmation. It is now confirmed exactly: Power BI Desktop itself ships the full Fabric
report-definition JSON Schema family in its own installed frontend assets, and that family
contains a `page` schema whose `$id` is precisely `.../page/2.1.0/schema.json`. The same schema
also confirms, independently of any live Desktop open, that `FitToPage` is a real member of the
`PageDisplayOption` enum and that `height`/`width` are meant to be present (the schema's own
field descriptions state they are "optional only for 'DeprecatedDynamic'", the one display
option this module does not use) -- so `PAGE_DISPLAY_OPTION`, `PAGE_HEIGHT` and `PAGE_WIDTH`
below are confirmed the same way, not merely unpinned by the absence of a contradiction.
"""

from __future__ import annotations

import json

from pbipgen.genctx import GenerationContext

_FABRIC_SCHEMA_ROOT = "https://developer.microsoft.com/json-schemas/fabric"

# Verified against tests/data/canonical/te_init_pbip_1702/canon.Report/.
PBIR_SCHEMA = f"{_FABRIC_SCHEMA_ROOT}/item/report/definitionProperties/2.0.0/schema.json"
PBIR_VERSION = "4.0"
VERSION_SCHEMA = f"{_FABRIC_SCHEMA_ROOT}/item/report/definition/versionMetadata/1.0.0/schema.json"
DEFINITION_VERSION = "2.0.0"
REPORT_SCHEMA = f"{_FABRIC_SCHEMA_ROOT}/item/report/definition/report/3.0.0/schema.json"
PAGES_SCHEMA = f"{_FABRIC_SCHEMA_ROOT}/item/report/definition/pagesMetadata/1.0.0/schema.json"
BASE_THEME_NAME = "CY24SU10"
BASE_THEME_TYPE = "SharedResources"  # enum: SharedResources | RegisteredResources -- confirmed
# exactly against Desktop's own theme-resource-package-type schema; no third value exists.
# Confirmed exactly against Desktop's own theme-version schema: exactly these three keys,
# no others permitted, each a dotted three-part version.
REPORT_VERSION_AT_IMPORT = {"visual": "2.4.0", "report": "3.0.0", "page": "2.0.0"}

# Confirmed exactly against the page schema Desktop itself ships -- see module docstring.
PAGE_SCHEMA = f"{_FABRIC_SCHEMA_ROOT}/item/report/definition/page/2.1.0/schema.json"
PAGE_DISPLAY_NAME = "Page 1"
PAGE_DISPLAY_OPTION = "FitToPage"
PAGE_HEIGHT = 720
PAGE_WIDTH = 1280


def render_definition_pbir(model_name: str) -> str:
    """`definition.pbir`.

    `te init`'s empty-project capture points `datasetReference.byPath.path` at `""` because
    the Report and SemanticModel share one project at that stage (`te` never emits a *page* --
    the capture's `.Report/` folder is otherwise complete); a real two-item PBIP needs the
    sibling folder's relative path instead. That relative-path shape is live-confirmed, not
    just plausible: see `tests/data/canonical/PINS.md`'s `datasetReference` section for the
    real generated-PBIP Desktop open-test that rendered visuals bound to the semantic model
    through this exact `"../<name>.SemanticModel"` path.
    """
    return json.dumps(
        {
            "$schema": PBIR_SCHEMA,
            "version": PBIR_VERSION,
            "datasetReference": {"byPath": {"path": f"../{model_name}.SemanticModel"}},
        },
        indent=2,
    )


def render_definition_pbir_by_connection(model_id: str) -> str:
    """`definition.pbir` for a report published to the service: it references the semantic model
    item by ID (`byConnection`) instead of the sibling folder the local PBIP uses. Same schema and
    version as `render_definition_pbir`. The shape follows Microsoft's published Fabric report
    definition; confirm it live before relying on it."""
    return json.dumps(
        {
            "$schema": PBIR_SCHEMA,
            "version": PBIR_VERSION,
            "datasetReference": {
                "byConnection": {
                    "connectionString": None,
                    "pbiServiceModelId": None,
                    "pbiModelVirtualServerName": "sobe_wowvirtualserver",
                    "pbiModelDatabaseName": model_id,
                    "name": "EntityDataSource",
                    "connectionType": "pbiServiceXmlaStyleLive",
                }
            },
        },
        indent=2,
    )


def render_version() -> str:
    return json.dumps({"$schema": VERSION_SCHEMA, "version": DEFINITION_VERSION}, indent=2)


def render_report() -> str:
    return json.dumps(
        {
            "$schema": REPORT_SCHEMA,
            "themeCollection": {
                "baseTheme": {
                    "name": BASE_THEME_NAME,
                    "reportVersionAtImport": REPORT_VERSION_AT_IMPORT,
                    "type": BASE_THEME_TYPE,
                }
            },
            "settings": {
                "useStylableVisualContainerHeader": True,
                "defaultDrillFilterOtherVisuals": True,
            },
            "resourcePackages": [
                {
                    "name": BASE_THEME_TYPE,
                    "type": BASE_THEME_TYPE,
                    "items": [
                        {
                            "name": BASE_THEME_NAME,
                            "path": f"BaseThemes/{BASE_THEME_NAME}.json",
                            "type": "BaseTheme",
                        }
                    ],
                }
            ],
        },
        indent=2,
    )


def render_pages(page_id: str) -> str:
    return json.dumps(
        {"$schema": PAGES_SCHEMA, "pageOrder": [page_id], "activePageName": page_id}, indent=2
    )


def render_page(page_id: str) -> str:
    return json.dumps(
        {
            "$schema": PAGE_SCHEMA,
            "name": page_id,
            "displayName": PAGE_DISPLAY_NAME,
            "displayOption": PAGE_DISPLAY_OPTION,
            "height": PAGE_HEIGHT,
            "width": PAGE_WIDTH,
        },
        indent=2,
    )


def render_base_theme() -> str:
    """Byte-for-byte the theme file `te init` writes for an empty project."""
    return json.dumps(
        {
            "name": BASE_THEME_NAME,
            "dataColors": [
                "#118DFF",
                "#12239E",
                "#E66C37",
                "#6B007B",
                "#E044A7",
                "#744EC2",
                "#D9B300",
                "#D64550",
            ],
            "foreground": "#252423",
            "background": "#FFFFFF",
            "backgroundLight": "#F3F2F1",
            "tableAccent": "#118DFF",
        },
        indent=2,
    )


def build_report_files(model_name: str, ctx: GenerationContext) -> dict[str, str]:
    """Every text file in `<name>.Report/`, keyed by path relative to that folder.

    Excludes `.platform`, which `pbip.render_platform` owns for both item types.
    """
    page_id = ctx.page_id(f"report/{model_name}/page/0")
    return {
        "definition.pbir": render_definition_pbir(model_name),
        "definition/version.json": render_version(),
        "definition/report.json": render_report(),
        "definition/pages/pages.json": render_pages(page_id),
        f"definition/pages/{page_id}/page.json": render_page(page_id),
        f"StaticResources/SharedResources/BaseThemes/{BASE_THEME_NAME}.json": render_base_theme(),
    }


__all__ = [
    "BASE_THEME_NAME",
    "BASE_THEME_TYPE",
    "DEFINITION_VERSION",
    "PAGES_SCHEMA",
    "PAGE_DISPLAY_NAME",
    "PAGE_DISPLAY_OPTION",
    "PAGE_HEIGHT",
    "PAGE_SCHEMA",
    "PAGE_WIDTH",
    "PBIR_SCHEMA",
    "PBIR_VERSION",
    "REPORT_SCHEMA",
    "REPORT_VERSION_AT_IMPORT",
    "VERSION_SCHEMA",
    "build_report_files",
    "render_base_theme",
    "render_definition_pbir",
    "render_definition_pbir_by_connection",
    "render_page",
    "render_pages",
    "render_report",
    "render_version",
]
