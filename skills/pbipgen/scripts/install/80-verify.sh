#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 8: read-only checks as the owner role (app, and sync unless PBIPGEN_SYNC=0), then scan the service logs for Fabric egress
# failures (PBIGEN132 / ENOTFOUND). If a regional redirect host is blocked, --apply adds it to
# PBIPGEN_EXTRA_HOSTS, re-runs 40-egress.sh and 70-deploy.sh; without --apply it only reports.
#
#   80-verify.sh [--connection NAME] [--env-file FILE] [--since 30m] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
SINCE="30m"
set -- ${REST[@]+"${REST[@]}"}
while [ $# -gt 0 ]; do
  case "$1" in
    --since) SINCE="${2:?}"; shift 2 ;;
    *) die "unknown option $1" ;;
  esac
done

need_env_file
resolve_connection
banner "verify"
owner="$(owner_role)"
status=0
python3 "$DIAGNOSE_PY" --path app --connection "$CONNECTION" --role "$owner" \
  --database "$(env_get PBIPGEN_DATABASE PBIPGEN)" --schema "$(env_get PBIPGEN_SCHEMA EXPORTS)" \
  || status=1
if [ "$(env_get PBIPGEN_SYNC 1)" != "0" ]; then
  python3 "$DIAGNOSE_PY" --path sync --connection "$CONNECTION" --role "$owner" \
    --database "$(env_get PBIPGEN_DATABASE PBIPGEN)" --schema "$(env_get PBIPGEN_SCHEMA EXPORTS)" \
    || status=1
fi

say "-- scanning service logs (last $SINCE) for Fabric egress failures"
logs="$(uv run "$DEPLOY_PY" logs --connection "$CONNECTION" --role "$owner" --since "$SINCE" 2>&1 || true)"
if printf '%s' "$logs" | grep -Eq 'PBIGEN132|ENOTFOUND'; then
  say "FAIL egress: the service could not reach a host (PBIGEN132)"
  status=1
  hosts="$(printf '%s' "$logs" | python3 "$ENVTOOL" find-hosts)"
  if [ -z "$hosts" ]; then
    say "      no wabi-*-redirect host in the logs; see docs/troubleshooting.md#pbigen132"
  fi
  for host in $hosts; do
    say "      blocked host: $host:443"
    if [ "$APPLY" -eq 1 ]; then
      python3 "$ENVTOOL" set "$ENV_FILE" PBIPGEN_EXTRA_HOSTS "$host:443" --append
      added=1
    else
      say "      re-run with --apply to add it to PBIPGEN_EXTRA_HOSTS and redeploy"
    fi
  done
  if [ "${added:-0}" -eq 1 ]; then
    "$INSTALL_DIR/40-egress.sh" --env-file "$ENV_FILE" --connection "$CONNECTION" --apply
    "$INSTALL_DIR/70-deploy.sh" --env-file "$ENV_FILE" --connection "$CONNECTION" --apply
  fi
else
  say "PASS egress: no PBIGEN132 or ENOTFOUND in the recent logs"
fi
exit "$status"
