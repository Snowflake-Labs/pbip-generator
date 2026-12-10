-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
-- Template: render and review it with `uv run scripts/setup.py grants ...` (see the README).
-- Run once by an admin after sql/install.sql.
-- {{ model_role }}    the role that may use the app and the procedures
-- {{ service_owner }} the role that owns the PBIP_STUDIO service
-- The model role needs USAGE on the database and schema before any grant below is usable.
GRANT USAGE ON DATABASE {{ database }} TO ROLE {{ model_role }};
GRANT USAGE ON SCHEMA {{ database }}.{{ schema }} TO ROLE {{ model_role }};
GRANT USAGE ON PROCEDURE {{ database }}.{{ schema }}.PREVIEW_PBIP_FROM_SEMANTIC_VIEW(VARCHAR, VARCHAR, VARIANT) TO ROLE {{ model_role }};
GRANT USAGE ON PROCEDURE {{ database }}.{{ schema }}.EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(VARCHAR, VARCHAR, NUMBER, VARIANT) TO ROLE {{ model_role }};
GRANT USAGE ON PROCEDURE {{ database }}.{{ schema }}.PLAN_FABRIC_PUBLISH(VARCHAR, VARCHAR, VARIANT, VARIANT, VARCHAR, VARCHAR, BOOLEAN, BOOLEAN, VARIANT) TO ROLE {{ model_role }};
GRANT USAGE ON PROCEDURE {{ database }}.{{ schema }}.REHASH_FABRIC_RECORD(VARIANT, VARIANT, VARCHAR) TO ROLE {{ model_role }};
GRANT READ, WRITE ON STAGE {{ database }}.{{ schema }}.PBIPGEN_EXPORTS TO ROLE {{ model_role }};
-- CALLER grants: the app acts as the viewer, but only with privileges the service owner role holds
-- as caller grants. Without them SHOW SEMANTIC VIEWS returns no rows ("No semantic views found").
-- The procedures and publish records live in {{ database }}.
GRANT CALLER USAGE ON DATABASE {{ database }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER USAGE ON ALL SCHEMAS IN DATABASE {{ database }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER USAGE ON ALL PROCEDURES IN DATABASE {{ database }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA {{ database }}.{{ schema }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER READ, WRITE ON ALL STAGES IN SCHEMA {{ database }}.{{ schema }} TO ROLE {{ service_owner }};
-- GET_PRESIGNED_URL under caller rights needs a direct (not inherited) caller grant on the stage.
GRANT CALLER READ, WRITE ON STAGE {{ database }}.{{ schema }}.PBIPGEN_EXPORTS TO ROLE {{ service_owner }};
-- begin per semantic view database (repeated for each --semantic-view-db)
GRANT CALLER USAGE ON DATABASE {{ semantic_db }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER USAGE ON ALL SCHEMAS IN DATABASE {{ semantic_db }} TO ROLE {{ service_owner }};
GRANT INHERITED CALLER SELECT ON ALL SEMANTIC VIEWS IN DATABASE {{ semantic_db }} TO ROLE {{ service_owner }};
-- end per semantic view database
-- begin refresh role (only with --refresh-role; needed for publish --refresh, see PBIGEN137)
GRANT USAGE ON DATABASE {{ semantic_db }} TO ROLE {{ refresh_role }};
GRANT USAGE ON ALL SCHEMAS IN DATABASE {{ semantic_db }} TO ROLE {{ refresh_role }};
GRANT SELECT ON ALL TABLES IN DATABASE {{ semantic_db }} TO ROLE {{ refresh_role }};
GRANT SELECT ON ALL VIEWS IN DATABASE {{ semantic_db }} TO ROLE {{ refresh_role }};
GRANT SELECT ON ALL SEMANTIC VIEWS IN DATABASE {{ semantic_db }} TO ROLE {{ refresh_role }};
-- end refresh role
