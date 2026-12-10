-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
-- Template: render and review it with `uv run scripts/setup.py egress ...` (see the README).
-- Egress for the app, shared by the sync procedures (install step 65 lets the integration use
-- their PBIPGEN_FABRIC_SP secret). Only needed for Fabric publishing and sync.
-- The network rule lives in {{ database }}.{{ schema }}, so the role that owns that schema creates it.
CREATE NETWORK RULE IF NOT EXISTS {{ database }}.{{ schema }}.PBIPGEN_FABRIC_EGRESS
  MODE = EGRESS TYPE = HOST_PORT
  VALUE_LIST = ({{ hosts }});
-- CREATE ... IF NOT EXISTS leaves an existing rule alone, so set the host list explicitly.
ALTER NETWORK RULE {{ database }}.{{ schema }}.PBIPGEN_FABRIC_EGRESS SET VALUE_LIST = ({{ hosts }});
-- The three hosts above are enough: the app polls Fabric long-running operations by their
-- operation id on api.fabric.microsoft.com. Only when Fabric answers without an operation id does
-- the app follow its Location, a regional host such as wabi-<region>-redirect.analysis.windows.net
-- (your Cluster URI in Power BI > Help > About). Pass that with --extra-host
-- (PBIPGEN_EXTRA_HOSTS) only if a PBIGEN132 error names it; the app only follows
-- *.analysis.windows.net.
-- begin integration (an admin runs this part: integrations are account objects)
CREATE EXTERNAL ACCESS INTEGRATION IF NOT EXISTS PBIPGEN_FABRIC
  ALLOWED_NETWORK_RULES = ({{ database }}.{{ schema }}.PBIPGEN_FABRIC_EGRESS) ENABLED = TRUE;
-- end integration
-- begin service owner (only with --service-owner; the service owner must use the integration)
GRANT USAGE ON INTEGRATION PBIPGEN_FABRIC TO ROLE {{ service_owner }};
-- end service owner

-- Secrets mounted into the app (values are never stored in app.yml or printed). Create them
-- from a local env file with `uv run scripts/setup.py secrets --env-file <file>`, or in the
-- Snowsight UI, never by pasting a value into a shared terminal or a ticket.
-- Secrets mount only when the service starts: after changing one, redeploy.
