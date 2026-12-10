-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
-- Template: render and review it with `uv run scripts/setup.py bootstrap ...` (see the README).
-- Run once by an admin (ACCOUNTADMIN, or a role with CREATE ROLE, CREATE DATABASE and
-- MANAGE GRANTS) before sql/install.sql. Everything after this runs as {{ service_owner }}.
-- {{ service_owner }} owns the database, schema, procedures, secrets and the PBIP_STUDIO service
-- {{ model_role }}    may use the app and the procedures
CREATE ROLE IF NOT EXISTS {{ service_owner }};
CREATE ROLE IF NOT EXISTS {{ model_role }};
-- Create the schema before handing the database over: once {{ service_owner }} owns the database,
-- the admin role can no longer create schemas in it.
CREATE DATABASE IF NOT EXISTS {{ database }};
CREATE SCHEMA IF NOT EXISTS {{ database }}.{{ schema }};
GRANT OWNERSHIP ON SCHEMA {{ database }}.{{ schema }} TO ROLE {{ service_owner }} COPY CURRENT GRANTS;
GRANT OWNERSHIP ON DATABASE {{ database }} TO ROLE {{ service_owner }} COPY CURRENT GRANTS;
GRANT USAGE ON WAREHOUSE {{ warehouse }} TO ROLE {{ service_owner }};
GRANT USAGE ON WAREHOUSE {{ warehouse }} TO ROLE {{ model_role }};
-- begin refresh role (only with --refresh-role; needed for publish --refresh, see PBIGEN137)
CREATE ROLE IF NOT EXISTS {{ refresh_role }};
GRANT USAGE ON WAREHOUSE {{ warehouse }} TO ROLE {{ refresh_role }};
-- end refresh role
-- begin per user (repeated for each --grant-to-user)
GRANT ROLE {{ service_owner }} TO USER {{ user }};
GRANT ROLE {{ model_role }} TO USER {{ user }};
-- end per user
