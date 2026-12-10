#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 1: create the git-ignored env file the later steps read. Values are never printed.
#
#   10-env.sh --connection NAME [--warehouse WH] [--database DB] [--schema S]
#             [--grant-to-user USER] [--semantic-view-dbs A,B | --discover-dbs]
#             [--from-env FILE --map SRC=DST ...] [--set KEY=VALUE ...] [--force] [--apply]
#
# --from-env copies Fabric credentials out of another env file. SRC=DST renames a key, so a file
# that holds PBISV_PBI_TENANT_ID can feed FABRIC_TENANT_ID:
#   --from-env ../other/.env --map PBISV_PBI_TENANT_ID=FABRIC_TENANT_ID \
#       --map PBISV_PBI_CLIENT_ID=FABRIC_CLIENT_ID --map PBISV_PBI_CLIENT_SECRET=FABRIC_SP
# --discover-dbs lists every database with a semantic view (read-only SHOW) for the grants step.
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"

FROM_ENV="" FORCE="" DISCOVER=0 WAREHOUSE="" DATABASE="" SCHEMA="" GRANT_TO="" DBS=""
MAPS=() SETS=()
set -- ${REST[@]+"${REST[@]}"}
while [ $# -gt 0 ]; do
  case "$1" in
    --from-env) FROM_ENV="${2:?}"; shift 2 ;;
    --map) MAPS+=("${2:?}"); shift 2 ;;
    --set) SETS+=("${2:?}"); shift 2 ;;
    --warehouse) WAREHOUSE="${2:?}"; shift 2 ;;
    --database) DATABASE="${2:?}"; shift 2 ;;
    --schema) SCHEMA="${2:?}"; shift 2 ;;
    --grant-to-user) GRANT_TO="${2:?}"; shift 2 ;;
    --semantic-view-dbs) DBS="${2:?}"; shift 2 ;;
    --discover-dbs) DISCOVER=1; shift ;;
    --force) FORCE="--force"; shift ;;
    *) die "unknown option $1" ;;
  esac
done

resolve_connection
banner "env file $ENV_FILE"

if [ "$DISCOVER" -eq 1 ]; then
  rows="$(snow sql -c "$CONNECTION" --format json -q "SHOW SEMANTIC VIEWS IN ACCOUNT")" \
    || die "SHOW SEMANTIC VIEWS failed; use a role that can see them, or pass --semantic-view-dbs"
  DBS="$(printf '%s' "$rows" | python3 "$ENVTOOL" discover-dbs)"
  say "discovered semantic view databases: ${DBS:-none}"
fi

if [ "$APPLY" -ne 1 ]; then
  say "would write $ENV_FILE (mode 600) from: connection${WAREHOUSE:+, warehouse}${DBS:+, semantic view dbs}${FROM_ENV:+, keys from $FROM_ENV}"
  [ -f "$ENV_FILE" ] && say "note: $ENV_FILE exists; --force is needed to replace it"
  exit 0
fi

# Without --from-env the source is an empty scratch file, so only the settings are written.
SRC="$FROM_ENV"
if [ -z "$SRC" ]; then
  SRC="$(mktemp)"
  trap 'rm -f "$SRC"' EXIT
fi
args=(map --src "$SRC" --dst "$ENV_FILE" --set "PBIPGEN_CONNECTION=$CONNECTION")
[ -n "$WAREHOUSE" ] && args+=(--set "PBIPGEN_WAREHOUSE=$WAREHOUSE")
[ -n "$DATABASE" ] && args+=(--set "PBIPGEN_DATABASE=$DATABASE")
[ -n "$SCHEMA" ] && args+=(--set "PBIPGEN_SCHEMA=$SCHEMA")
[ -n "$GRANT_TO" ] && args+=(--set "PBIPGEN_GRANT_TO_USERS=$GRANT_TO")
[ -n "$DBS" ] && args+=(--set "PBIPGEN_SEMANTIC_VIEW_DBS=$DBS")
for item in ${SETS[@]+"${SETS[@]}"}; do args+=(--set "$item"); done
[ -n "$FORCE" ] && args+=("$FORCE")
for pair in ${MAPS[@]+"${MAPS[@]}"}; do args+=("$pair"); done
python3 "$ENVTOOL" "${args[@]}"
