#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Remove what the install created: the service, the database (and so the schema, procedures,
# stage, secrets, network rule, sync tables and sync scratch schema), and the roles, including the
# three PBIPGEN_SYNC_* roles. Print-only by default. --apply also needs
# --confirm DATABASE, typed by hand. The live PBIPGEN database is refused without --allow-live,
# and the shared PBIPGEN_FABRIC integration is dropped only with --drop-integration.
#
#   99-teardown.sh --env-file FILE --connection NAME --confirm DB [--drop-integration] [--allow-live] --apply
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
CONFIRM="" ALLOW_LIVE=0 DROP_INT=0
set -- ${REST[@]+"${REST[@]}"}
while [ $# -gt 0 ]; do
  case "$1" in
    --confirm) CONFIRM="${2:?}"; shift 2 ;;
    --allow-live) ALLOW_LIVE=1; shift ;;
    --drop-integration) DROP_INT=1; shift ;;
    *) die "unknown option $1" ;;
  esac
done

need_env_file
resolve_connection
db="$(env_get PBIPGEN_DATABASE PBIPGEN)"
schema="$(env_get PBIPGEN_SCHEMA EXPORTS)"
owner="$(owner_role)"
user_role="$(env_get PBIPGEN_USER_ROLE PBIPGEN_USER)"
refresh="$(env_get PBIPGEN_REFRESH_ROLE)"
admin="$(env_get PBIPGEN_ADMIN_ROLE ACCOUNTADMIN)"
for name in "$db" "$schema" "$owner" "$user_role" "$admin" ${refresh:+"$refresh"}; do
  case "$name" in
    [A-Za-z_]*) ;;
    *) die "not a plain identifier: $name" ;;
  esac
  case "$name" in
    *[!A-Za-z0-9_\$]*) die "not a plain identifier: $name" ;;
  esac
done
if [ "$db" = "PBIPGEN" ] && [ "$ALLOW_LIVE" -ne 1 ]; then
  die "database is PBIPGEN, the live name; pass --allow-live if you really mean it"
fi

sql="DROP SERVICE IF EXISTS $db.$schema.PBIP_STUDIO;
DROP DATABASE IF EXISTS $db;
DROP ROLE IF EXISTS PBIPGEN_SYNC_VIEWER;
DROP ROLE IF EXISTS PBIPGEN_SYNC_ADMIN;
DROP ROLE IF EXISTS PBIPGEN_SYNC_OWNER;
DROP ROLE IF EXISTS $owner;
DROP ROLE IF EXISTS $user_role;"
[ -n "$refresh" ] && sql="$sql
DROP ROLE IF EXISTS $refresh;"
[ "$DROP_INT" -eq 1 ] && sql="DROP EXTERNAL ACCESS INTEGRATION IF EXISTS PBIPGEN_FABRIC;
$sql"

banner "teardown as $admin"
say "$sql"
[ "$APPLY" -eq 1 ] || exit 0
[ "$CONFIRM" = "$db" ] || die "--confirm must be the database name ($db)"
printf '%s\n' "$sql" | snow sql -c "$CONNECTION" --role "$admin" --enable-templating NONE -i
