-- Copyright 2026 Snowflake Inc.
-- SPDX-License-Identifier: Apache-2.0
--
-- Installs pbipgen's export, preview and publish-planning procedures into one schema. A Jinja
-- template, run with EXECUTE IMMEDIATE FROM. It cannot create the Git repository it is read from, so bootstrap
-- that first (the API integration needs ACCOUNTADMIN, or a role with CREATE INTEGRATION):
--
--   CREATE API INTEGRATION IF NOT EXISTS PBIPGEN_GIT
--     API_PROVIDER = git_https_api
--     API_ALLOWED_PREFIXES = ('https://github.com/Snowflake-Labs/')
--     ENABLED = TRUE;
--   CREATE GIT REPOSITORY IF NOT EXISTS MY_DB.MY_SCHEMA.PBIPGEN_REPO
--     API_INTEGRATION = PBIPGEN_GIT
--     ORIGIN = 'https://github.com/Snowflake-Labs/pbip-generator.git';
--   EXECUTE IMMEDIATE FROM @MY_DB.MY_SCHEMA.PBIPGEN_REPO/tags/v2.0.0/sql/install.sql
--     USING (database_name => 'MY_DB', schema_name => 'MY_SCHEMA', source => 'git',
--            repo => 'MY_DB.MY_SCHEMA.PBIPGEN_REPO', ref => 'tags/v2.0.0');
--
-- Variables:
--   database_name, schema_name  where the stages and procedures go (required)
--   source                      where the procedures import pbipgen from:
--                                 git    the repository's pbipgen/ folder at `ref` (default)
--                                 pypi   the PyPI release `version`, through Snowflake's shared
--                                        PyPI repository (needs the SNOWFLAKE.PYPI_REPOSITORY_USER
--                                        database role)
--                                 stage  @<schema>.PBIPGEN_STAGE/pbipgen.zip, which
--                                        tools/deploy_sproc.py uploads from a checkout
--   repo, ref                   with source => 'git': the Git repository object and a ref such
--                               as tags/v2.0.0 or branches/main
--   version                     with source => 'pypi': the release, e.g. 2.0.0
--
-- Every procedure runs EXECUTE AS CALLER, so DESCRIBE SEMANTIC VIEW sees exactly what the
-- calling role can see; grant USAGE on the procedures (and READ on the exports stage, for the
-- zip URL kinds) to the roles that should export.
--
-- For example, with your own database, schema and role names:
--   GRANT USAGE ON ALL PROCEDURES IN SCHEMA MY_DB.MY_SCHEMA TO ROLE ANALYST;
--   GRANT READ ON STAGE MY_DB.MY_SCHEMA.PBIPGEN_EXPORTS TO ROLE ANALYST;
--
-- Keep to the template subset tools/deploy_sproc.py also renders: variable substitution, and
-- if / elif / else / endif blocks that compare one variable with a quoted string. Jinja reads
-- comments too, so no comment may contain a delimiter.

CREATE STAGE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_STAGE;

-- The zip URL kinds upload here and hand back a presigned URL. Server-side encryption is what
-- GET_PRESIGNED_URL needs for a URL a browser can open.
CREATE STAGE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_EXPORTS
  ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE');

-- The publish ownership record: what `pbipgen publish` keeps in published.json, shared by the
-- procedures and the app. VERSION is bumped by every write so a concurrent publish is detected.
CREATE TABLE IF NOT EXISTS {{ database_name }}.{{ schema_name }}.PBIPGEN_PUBLISH_RECORDS (
    WORKSPACE VARCHAR NOT NULL,
    ITEM_NAME VARCHAR NOT NULL,
    ITEM_TYPE VARCHAR NOT NULL,
    MANIFEST VARIANT,
    VERSION NUMBER NOT NULL DEFAULT 1,
    PUBLISHED_AT TIMESTAMP_LTZ,
    PUBLISHED_BY VARCHAR,
    PRIMARY KEY (WORKSPACE, ITEM_NAME, ITEM_TYPE));

-- pbipgen:procedure tmdl
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.EXPORT_TMDL_FROM_SEMANTIC_VIEW(
    VIEW_FQN VARCHAR, MODE VARCHAR DEFAULT 'directQuery', CONFIG VARIANT DEFAULT NULL)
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
COMMENT = 'pbipgen: a semantic view as Power BI TMDL files (path -> text)'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import generate_tmdl_from_semantic_view


def run(session, view_fqn, mode, config):
    return generate_tmdl_from_semantic_view(session, view_fqn, mode=mode, config=config)
$$;

-- pbipgen:procedure pbip
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.EXPORT_PBIP_FROM_SEMANTIC_VIEW(
    VIEW_FQN VARCHAR, MODE VARCHAR DEFAULT 'directQuery', CONFIG VARIANT DEFAULT NULL)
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
COMMENT = 'pbipgen: a semantic view as a full PBIP project (path -> text)'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import generate_pbip_from_semantic_view


def run(session, view_fqn, mode, config):
    return generate_pbip_from_semantic_view(session, view_fqn, mode=mode, config=config)
$$;

-- pbipgen:procedure tmdl-zip-url
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW(
    VIEW_FQN VARCHAR, MODE VARCHAR DEFAULT 'directQuery', EXPIRATION_SECONDS NUMBER DEFAULT 3600,
    CONFIG VARIANT DEFAULT NULL)
RETURNS VARCHAR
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
COMMENT = 'pbipgen: a semantic view as a TMDL zip, returned as a presigned download URL'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import generate_tmdl_zip_url_from_semantic_view

STAGE = '{{ database_name }}.{{ schema_name }}.PBIPGEN_EXPORTS'


def run(session, view_fqn, mode, expiration_seconds, config):
    return generate_tmdl_zip_url_from_semantic_view(
        session, view_fqn, stage_fqn=STAGE, expiration_seconds=int(expiration_seconds),
        mode=mode, config=config,
    )
$$;

-- pbipgen:procedure pbip-zip-url
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(
    VIEW_FQN VARCHAR, MODE VARCHAR DEFAULT 'directQuery', EXPIRATION_SECONDS NUMBER DEFAULT 3600,
    CONFIG VARIANT DEFAULT NULL)
RETURNS VARCHAR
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
COMMENT = 'pbipgen: a semantic view as a PBIP zip, returned as a presigned download URL'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import generate_pbip_zip_url_from_semantic_view

STAGE = '{{ database_name }}.{{ schema_name }}.PBIPGEN_EXPORTS'


def run(session, view_fqn, mode, expiration_seconds, config):
    return generate_pbip_zip_url_from_semantic_view(
        session, view_fqn, stage_fqn=STAGE, expiration_seconds=int(expiration_seconds),
        mode=mode, config=config,
    )
$$;

-- pbipgen:procedure preview
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.PREVIEW_PBIP_FROM_SEMANTIC_VIEW(
    VIEW_FQN VARCHAR, MODE VARCHAR DEFAULT 'directQuery', CONFIG VARIANT DEFAULT NULL)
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
COMMENT = 'pbipgen: a dry run of the PBIP export: file list, diagnostics and connection partitions'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import preview_pbip_from_semantic_view


def run(session, view_fqn, mode, config):
    return preview_pbip_from_semantic_view(session, view_fqn, mode=mode, config=config)
$$;

-- pbipgen:procedure plan
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.PLAN_FABRIC_PUBLISH(
    VIEW_FQN VARCHAR, WORKSPACE VARCHAR, SERVICE_DEFINITION VARIANT DEFAULT NULL,
    RECORD VARIANT DEFAULT NULL, MODEL_NAME VARCHAR DEFAULT NULL,
    MODE VARCHAR DEFAULT 'directQuery', KEEP_ORPHANS BOOLEAN DEFAULT FALSE,
    RESPECT_EDITS BOOLEAN DEFAULT FALSE, CONFIG VARIANT DEFAULT NULL)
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
COMMENT = 'pbipgen: the merge-aware Fabric publish plan, computed with no egress'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import plan_fabric_publish


def run(session, view_fqn, workspace, service_definition, record, model_name, mode,
        keep_orphans, respect_edits, config):
    return plan_fabric_publish(
        session, view_fqn, workspace=workspace, service_definition=service_definition,
        record=record, model_name=model_name or '', mode=mode,
        keep_orphans=bool(keep_orphans), respect_edits=bool(respect_edits), config=config,
    )
$$;

-- pbipgen:procedure rehash
CREATE OR REPLACE PROCEDURE {{ database_name }}.{{ schema_name }}.REHASH_FABRIC_RECORD(
    MANIFEST VARIANT, PUBLISHED_DEFINITION VARIANT, MODEL_NAME VARCHAR)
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
COMMENT = 'pbipgen: the ownership record to store after a Fabric publish, computed with no egress'
EXECUTE AS CALLER
AS
$$
from pbipgen.sproc.handler import rehash_fabric_record


def run(session, manifest, published_definition, model_name):
    return rehash_fabric_record(manifest, published_definition, model_name=model_name)
$$;
