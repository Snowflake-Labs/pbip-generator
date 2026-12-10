#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 2: roles, database, schema, warehouse grants (runs as the admin role, ACCOUNTADMIN).
#
#   20-bootstrap.sh [--connection NAME] [--env-file FILE] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
banner "bootstrap"

# Once the service owner owns the database, the admin role can no longer run CREATE SCHEMA in it,
# so a second --apply would fail. Skip when the database is already handed over.
if [ "$APPLY" -eq 1 ]; then
  need_env_file
  resolve_connection
  db="$(env_get PBIPGEN_DATABASE PBIPGEN)"
  owner="$(owner_role)"
  current="$(snow sql -c "$CONNECTION" --format json -q "SHOW DATABASES LIKE '$db'" 2>/dev/null |
    python3 -c 'import json,sys
rows = json.load(sys.stdin)
print(next((str(v) for r in rows for k, v in r.items() if k.lower() == "owner"), ""))' 2>/dev/null || true)"
  if [ -n "$current" ] && [ "$(printf '%s' "$current" | tr '[:lower:]' '[:upper:]')" = "$(printf '%s' "$owner" | tr '[:lower:]' '[:upper:]')" ]; then
    say "-- $db is already owned by $owner: bootstrap was applied before, nothing to do."
    exit 0
  fi
fi
run_stage bootstrap
