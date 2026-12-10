-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
--
-- Installs pbipgen's scheduled, versioned, bidirectional sync between Snowflake semantic views
-- and Power BI semantic models. Run after install.sql (it extends PBIPGEN_PUBLISH_RECORDS), with
-- the same variables:
--
--   EXECUTE IMMEDIATE FROM @MY_DB.MY_SCHEMA.PBIPGEN_REPO/tags/v2.0.0/sql/sync.sql
--     USING (database_name => 'MY_DB', schema_name => 'MY_SCHEMA', source => 'git',
--            repo => 'MY_DB.MY_SCHEMA.PBIPGEN_REPO', ref => 'tags/v2.0.0');
--
-- Before the first job, an administrator creates what a template cannot hold a value for. With
-- PBIP Studio, `setup.py all` does this in its secrets and sync-roles stages (install step 65),
-- reusing the app's network rule PBIPGEN_FABRIC_EGRESS and integration PBIPGEN_FABRIC:
--
--   CREATE SECRET MY_DB.MY_SCHEMA.PBIPGEN_FABRIC_SP TYPE = GENERIC_STRING
--     SECRET_STRING = '{"tenant_id": "...", "client_id": "...", "client_secret": "..."}';
--   CREATE NETWORK RULE MY_DB.MY_SCHEMA.PBIPGEN_FABRIC_EGRESS MODE = EGRESS TYPE = HOST_PORT
--     VALUE_LIST = ('login.microsoftonline.com', 'api.fabric.microsoft.com');
--   CREATE EXTERNAL ACCESS INTEGRATION PBIPGEN_FABRIC
--     ALLOWED_NETWORK_RULES = (MY_DB.MY_SCHEMA.PBIPGEN_FABRIC_EGRESS)
--     ALLOWED_AUTHENTICATION_SECRETS = (MY_DB.MY_SCHEMA.PBIPGEN_FABRIC_SP) ENABLED = TRUE;
--   GRANT READ ON SECRET MY_DB.MY_SCHEMA.PBIPGEN_FABRIC_SP TO ROLE PBIPGEN_SYNC_OWNER;
--   GRANT USAGE ON INTEGRATION PBIPGEN_FABRIC TO ROLE PBIPGEN_SYNC_OWNER;
--   GRANT EXECUTE TASK ON ACCOUNT TO ROLE PBIPGEN_SYNC_OWNER;
--   GRANT USAGE ON WAREHOUSE MY_WH TO ROLE PBIPGEN_SYNC_OWNER;
--
-- If the integration already exists (PBIP Studio's egress step), ALTER it to add the secret with
-- SET ALLOWED_AUTHENTICATION_SECRETS rather than creating a second one.
--
-- The secret and the integration are named here, so they must exist before this file runs.
-- A scheduled run acts as the owner of the job's task, which SAVE_SYNC_JOB creates as the
-- deploying role; to run as PBIPGEN_SYNC_OWNER, transfer the task to it. That role needs SELECT on
-- every synced semantic view (and the privileges to alter it, for a writer job). Everything interactive runs as the
-- caller; the owner's-rights procedures check the caller's role before they do anything.
-- RUN_SYNC_JOB is the exception among the sync procedures: it runs as the caller because Snowflake
-- refuses SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML inside an owner's-rights procedure, so the role
-- that calls it (the task owner, for a scheduled run) needs READ on the secret, USAGE on the
-- integration, the table privileges PBIPGEN_SYNC_OWNER has, and the privileges to alter a written view.
--
-- Keep to the template subset tools/deploy_sproc.py renders. Jinja reads comments too, so no
-- comment may contain a delimiter.

CREATE ROLE IF NOT EXISTS PBIPGEN_SYNC_VIEWER;
CREATE ROLE IF NOT EXISTS PBIPGEN_SYNC_ADMIN;
CREATE ROLE IF NOT EXISTS PBIPGEN_SYNC_OWNER;
GRANT ROLE PBIPGEN_SYNC_VIEWER TO ROLE PBIPGEN_SYNC_ADMIN;

CREATE SCHEMA IF NOT EXISTS {{ database_name }}.PBIPGEN_SYNC_SCRATCH;
GRANT OWNERSHIP ON SCHEMA {{ database_name }}.PBIPGEN_SYNC_SCRATCH
  TO ROLE PBIPGEN_SYNC_OWNER COPY CURRENT GRANTS;

-- One row. GLOBAL_PAUSED is the kill switch every procedure checks first. The NOTIFY_ columns
-- name notification integrations an administrator created (WEBHOOK for Slack or Teams, EMAIL);
-- NOTIFY_EMAIL_TO lists the recipients. Each channel is optional.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS (
    GLOBAL_PAUSED BOOLEAN NOT NULL DEFAULT FALSE,
    DEFAULT_POLICY VARIANT,
    NOTIFY_WEBHOOK_INTEGRATION VARCHAR,
    NOTIFY_EMAIL_INTEGRATION VARCHAR,
    NOTIFY_EMAIL_TO VARCHAR
);
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS
  ADD COLUMN IF NOT EXISTS NOTIFY_WEBHOOK_INTEGRATION VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS
  ADD COLUMN IF NOT EXISTS NOTIFY_EMAIL_INTEGRATION VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS
  ADD COLUMN IF NOT EXISTS NOTIFY_EMAIL_TO VARCHAR;
INSERT INTO {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS (GLOBAL_PAUSED)
  SELECT FALSE WHERE NOT EXISTS (
    SELECT 1 FROM {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SETTINGS);

-- Keyed by Fabric ids, not names, so a renamed workspace or model keeps its job.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS (
    JOB_ID VARCHAR NOT NULL PRIMARY KEY,
    VIEW_FQN VARCHAR NOT NULL,
    WORKSPACE_ID VARCHAR NOT NULL,
    MODEL_ID VARCHAR NOT NULL,
    ENVIRONMENT VARCHAR,
    IS_WRITER BOOLEAN NOT NULL DEFAULT FALSE,
    POLICY VARIANT,
    SCHEDULE VARCHAR NOT NULL,
    WAREHOUSE VARCHAR,
    STATUS VARCHAR NOT NULL DEFAULT 'ACTIVE',
    STATUS_DETAIL VARCHAR,
    CONSECUTIVE_FAILURES NUMBER NOT NULL DEFAULT 0,
    LOCK_RUN_ID VARCHAR,
    LOCK_EXPIRES_AT TIMESTAMP_LTZ,
    MANIFEST VARIANT,
    CREATED_AT TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    CREATED_BY VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    UNIQUE (WORKSPACE_ID, MODEL_ID)
);

ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS
  ADD COLUMN IF NOT EXISTS WAREHOUSE VARCHAR;

-- Full per-side snapshots, versioned. SIDE is SV, PBI or BASE; an unchanged side is not re-stored.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_SNAPSHOTS (
    JOB_ID VARCHAR NOT NULL,
    SIDE VARCHAR NOT NULL,
    VERSION NUMBER NOT NULL,
    CONTENT_HASH VARCHAR NOT NULL,
    FIELDS VARIANT NOT NULL,
    CREATED_AT TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    PRIMARY KEY (JOB_ID, SIDE, VERSION)
);

CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_RUNS (
    RUN_ID VARCHAR NOT NULL PRIMARY KEY,
    JOB_ID VARCHAR NOT NULL,
    MODE VARCHAR NOT NULL,
    STATUS VARCHAR NOT NULL,
    PLAN VARIANT,
    TRIGGERED_BY VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    STARTED_AT TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP()
);

-- The latest run, denormalised onto the job so listing jobs does not scan RUNS. Written with each RUNS row.
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS
  ADD COLUMN IF NOT EXISTS LAST_RUN_ID VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS
  ADD COLUMN IF NOT EXISTS LAST_RUN_MODE VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS
  ADD COLUMN IF NOT EXISTS LAST_RUN_STATUS VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS
  ADD COLUMN IF NOT EXISTS LAST_RUN_AT TIMESTAMP_LTZ;
-- One-off backfill for jobs that ran before these columns existed; a no-op once they are set.
UPDATE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_JOBS j
  SET LAST_RUN_ID = r.RUN_ID, LAST_RUN_MODE = r.MODE, LAST_RUN_STATUS = r.STATUS, LAST_RUN_AT = r.STARTED_AT
  FROM (SELECT JOB_ID, RUN_ID, MODE, STATUS, STARTED_AT FROM {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_RUNS
        QUALIFY ROW_NUMBER() OVER (PARTITION BY JOB_ID ORDER BY STARTED_AT DESC) = 1) r
  WHERE j.JOB_ID = r.JOB_ID AND j.LAST_RUN_ID IS NULL;

-- The approval queue. KIND is CONFLICT, UNTRANSLATABLE, DESTRUCTIVE, RENAME or APPROVAL; STATE is
-- OPEN, APPROVED, REJECTED, APPLIED or SUPERSEDED. BASE_HASH binds an approval to the state it saw.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_REVIEW (
    ITEM_ID NUMBER AUTOINCREMENT PRIMARY KEY,
    JOB_ID VARCHAR NOT NULL,
    RUN_ID VARCHAR,
    KIND VARCHAR NOT NULL,
    FIELD_KIND VARCHAR NOT NULL,
    FIELD_IDENTITY VARCHAR NOT NULL,
    FIELD_ATTR VARCHAR NOT NULL,
    BASE_VALUE VARCHAR,
    SV_VALUE VARCHAR,
    PBI_VALUE VARCHAR,
    PROPOSED VARCHAR,
    TAKE VARCHAR,
    BASE_HASH VARCHAR,
    REASON VARCHAR,
    STATE VARCHAR NOT NULL DEFAULT 'OPEN',
    CREATED_AT TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP(),
    DECIDED_BY VARCHAR,
    DECIDED_AT TIMESTAMP_LTZ,
    DECISION_NOTE VARCHAR
);

-- Append only: no role is granted UPDATE or DELETE on it.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_AUDIT (
    AUDIT_ID NUMBER AUTOINCREMENT PRIMARY KEY,
    JOB_ID VARCHAR NOT NULL,
    RUN_ID VARCHAR,
    EVENT VARCHAR NOT NULL,
    DETAIL VARIANT,
    ACTOR VARCHAR NOT NULL DEFAULT CURRENT_USER(),
    ACTOR_ROLE VARCHAR NOT NULL DEFAULT CURRENT_ROLE(),
    AT TIMESTAMP_LTZ NOT NULL DEFAULT CURRENT_TIMESTAMP()
);

ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_PUBLISH_RECORDS
  ADD COLUMN IF NOT EXISTS WORKSPACE_ID VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_PUBLISH_RECORDS
  ADD COLUMN IF NOT EXISTS ITEM_ID VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_PUBLISH_RECORDS
  ADD COLUMN IF NOT EXISTS VIEW_FQN VARCHAR;
ALTER TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_PUBLISH_RECORDS
  ADD COLUMN IF NOT EXISTS JOB_ID VARCHAR;

-- Each procedure is preceded by a marker line naming it; the deploy tool and the tests split on it.

-- pbipgen:sync-procedure run
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.RUN_SYNC_JOB(
    JOB_ID VARCHAR, MODE VARCHAR DEFAULT 'RUN')
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
EXTERNAL_ACCESS_INTEGRATIONS = (PBIPGEN_FABRIC)
SECRETS = ('fabric_sp' = {{ database_name }}.{{ schema_name }}.PBIPGEN_FABRIC_SP)
HANDLER = 'run'
COMMENT = 'pbipgen: run one sync job as the calling role (the scheduled task runs it as the task owner)'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.sync_handler import require_role, run_job


def run(session, job_id, mode):
    if mode.upper() == 'ADOPT':
        require_role(session, 'PBIPGEN_SYNC_ADMIN')
    return run_job(session, '{{ database_name }}.{{ schema_name }}', job_id, mode)
$$;

-- pbipgen:sync-procedure plan
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.PLAN_SYNC_JOB(JOB_ID VARCHAR)
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
EXTERNAL_ACCESS_INTEGRATIONS = (PBIPGEN_FABRIC)
SECRETS = ('fabric_sp' = {{ database_name }}.{{ schema_name }}.PBIPGEN_FABRIC_SP)
HANDLER = 'run'
COMMENT = 'pbipgen: what would this sync job do (a dry run that writes nothing to either side)'
EXECUTE AS OWNER
AS
$$
from pbipgen.sproc.sync_handler import require_role, run_job


def run(session, job_id):
    require_role(session, 'PBIPGEN_SYNC_VIEWER')
    return run_job(session, '{{ database_name }}.{{ schema_name }}', job_id, 'DRY_RUN')
$$;

-- pbipgen:sync-procedure save
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.SAVE_SYNC_JOB(JOB VARIANT)
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
HANDLER = 'run'
COMMENT = 'pbipgen: create or change a sync job and its task'
EXECUTE AS OWNER
AS
$$
import json

from pbipgen.sproc.sync_handler import require_role, save_job


def run(session, job):
    require_role(session, 'PBIPGEN_SYNC_ADMIN')
    spec = json.loads(job) if isinstance(job, str) else job
    return save_job(session, '{{ database_name }}.{{ schema_name }}', spec)
$$;

-- pbipgen:sync-procedure state
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.SET_SYNC_STATE(
    ACTION VARCHAR, JOB_ID VARCHAR DEFAULT '')
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
HANDLER = 'run'
COMMENT = 'pbipgen: pause, resume or unlock one sync job, or pause or resume all of them'
EXECUTE AS OWNER
AS
$$
from pbipgen.sproc.sync_handler import require_role, set_state


def run(session, action, job_id):
    require_role(session, 'PBIPGEN_SYNC_ADMIN')
    return set_state(session, '{{ database_name }}.{{ schema_name }}', action, job_id)
$$;

-- pbipgen:sync-procedure migrate
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.MIGRATE_PUBLISH_RECORDS(VIEWS VARIANT)
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
EXTERNAL_ACCESS_INTEGRATIONS = (PBIPGEN_FABRIC)
SECRETS = ('fabric_sp' = {{ database_name }}.{{ schema_name }}.PBIPGEN_FABRIC_SP)
HANDLER = 'run'
COMMENT = 'pbipgen: key existing publish records by Fabric ids and link them to semantic views'
EXECUTE AS OWNER
AS
$$
import json

from pbipgen.sproc.sync_handler import migrate_publish_records, require_role


def run(session, views):
    require_role(session, 'PBIPGEN_SYNC_ADMIN')
    mapping = json.loads(views) if isinstance(views, str) else views
    return migrate_publish_records(session, '{{ database_name }}.{{ schema_name }}', mapping)
$$;

-- pbipgen:sync-procedure rollback
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.ROLLBACK_SYNC_JOB(
    JOB_ID VARCHAR, VERSION NUMBER)
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
HANDLER = 'run'
COMMENT = 'pbipgen: make an earlier base snapshot current so the next run re-plans from it'
EXECUTE AS OWNER
AS
$$
from pbipgen.sproc.sync_handler import require_role, rollback_job


def run(session, job_id, version):
    require_role(session, 'PBIPGEN_SYNC_ADMIN')
    return rollback_job(session, '{{ database_name }}.{{ schema_name }}', job_id, int(version))
$$;

-- pbipgen:sync-procedure review
DROP PROCEDURE IF EXISTS {{ database_name }}.{{ schema_name }}.APPLY_SV_REVIEW(ARRAY, VARCHAR, VARCHAR);
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.APPLY_SV_REVIEW(
    ITEM_IDS ARRAY, DECISION VARCHAR, REASON VARCHAR DEFAULT '', TAKE VARCHAR DEFAULT NULL)
RETURNS OBJECT
LANGUAGE PYTHON
RUNTIME_VERSION = '3.11'
{% if source == 'pypi' %}
ARTIFACT_REPOSITORY = snowflake.snowpark.pypi_shared_repository
PACKAGES = ('snowflake-snowpark-python', 'pbipgen=={{ version }}')
{% elif source == 'stage' %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE/pbipgen.zip')
{% else %}
PACKAGES = ('snowflake-snowpark-python', 'sqlglot', 'pyyaml')
IMPORTS = ('@{{ repo }}/{{ ref }}/pbipgen/')
{% endif %}
HANDLER = 'run'
COMMENT = 'pbipgen: approve or reject review items as the calling role'
EXECUTE AS CALLER
AS
$$
import json

from pbipgen.sproc.sync_handler import decide_review


def run(session, item_ids, decision, reason, take=None):
    ids = json.loads(item_ids) if isinstance(item_ids, str) else item_ids
    return decide_review(
        session, '{{ database_name }}.{{ schema_name }}', [int(i) for i in ids], decision, reason, take
    )
$$;

GRANT USAGE ON SCHEMA {{ database_name }}.{{ schema_name }} TO ROLE PBIPGEN_SYNC_VIEWER;
GRANT USAGE ON SCHEMA {{ database_name }}.{{ schema_name }} TO ROLE PBIPGEN_SYNC_OWNER;
GRANT SELECT ON ALL TABLES IN SCHEMA {{ database_name }}.{{ schema_name }}
  TO ROLE PBIPGEN_SYNC_VIEWER;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {{ database_name }}.{{ schema_name }}
  TO ROLE PBIPGEN_SYNC_OWNER;
REVOKE UPDATE, DELETE ON TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_AUDIT
  FROM ROLE PBIPGEN_SYNC_OWNER;
GRANT UPDATE ON TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_REVIEW
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT INSERT ON TABLE {{ database_name }}.{{ schema_name }}.PBIPGEN_SYNC_AUDIT
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.PLAN_SYNC_JOB(VARCHAR)
  TO ROLE PBIPGEN_SYNC_VIEWER;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.RUN_SYNC_JOB(VARCHAR, VARCHAR)
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.SAVE_SYNC_JOB(VARIANT)
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.SET_SYNC_STATE(VARCHAR, VARCHAR)
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.ROLLBACK_SYNC_JOB(VARCHAR, NUMBER)
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.MIGRATE_PUBLISH_RECORDS(VARIANT)
  TO ROLE PBIPGEN_SYNC_ADMIN;
GRANT USAGE ON PROCEDURE {{ database_name }}.{{ schema_name }}.APPLY_SV_REVIEW(
    ARRAY, VARCHAR, VARCHAR, VARCHAR) TO ROLE PBIPGEN_SYNC_ADMIN;
