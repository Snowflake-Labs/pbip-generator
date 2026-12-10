# Stored procedures

Install and call reference: [As a Snowflake stored procedure](../../../docs/usage.md#as-a-snowflake-stored-procedure);
the walkthrough of a download link is the quickstart's
[Getting a one-click download link](../../../docs/quickstart/pbip-from-snowflake-semantic-view.md#getting-a-one-click-download-link).

## Inputs to collect

Connection, target database and schema (PBIP Studio defaults to `PBIPGEN` / `EXPORTS`), which
roles should export, and how to install: from Snowflake alone (Git repository object and
`EXECUTE IMMEDIATE`) or from a checkout (`tools/deploy_sproc.py`).

## Install (gated)

1. Read-only first: `SHOW PROCEDURES IN SCHEMA <db>.<schema>` (or
   `diagnose.py --path sproc --connection <name> --database <db> --schema <schema>`) to see what
   is already there.
2. Say exactly what will be created: two stages (`PBIPGEN_STAGE`, `PBIPGEN_EXPORTS`), the table
   `PBIPGEN_PUBLISH_RECORDS`, and the procedures for the chosen `--kind`. `CREATE OR REPLACE`
   overwrites a procedure of the same name.
3. Use `--kind all` when PBIP Studio will use them. The default `--kind tmdl` installs one.
   `tools/deploy_sproc.py` runs through `snow sql` on the user's connection; add `--role <owner>`
   to install as the role that owns the schema (PBIP Studio: `setup.py all --stage procedures`).
4. From Snowflake alone, the API integration needs a role with `CREATE INTEGRATION`; show the
   three statements and wait for a yes.
5. After installing, re-run the `SHOW` and confirm the procedures are present.

## Grants (gated)

The procedures run as the caller, so the caller's role must see the semantic view. Render, show
and then run: `USAGE` on the procedures to each exporting role, and `READ` on the
`PBIPGEN_EXPORTS` stage for the zip URL kinds.

## Use

Run freely once installed (read-only for the account, writes only to the exports stage):
`CALL EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW('<view>', 'directQuery', 3600);` and the other
kinds in [The procedures](../../../docs/usage.md#the-procedures). Hand the URL to the user; it
expires. An unknown storage mode raises `ValueError`.

## Failures

- Procedure not found, or found by an admin but not a user: missing `USAGE`, or installed in a
  different schema. [Procedures missing](../../../docs/troubleshooting.md#procedures-missing).
- `DESCRIBE SEMANTIC VIEW` fails inside the call: the caller's role cannot see the view.
