#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 7: deploy PBIP Studio (snow app deploy as the owner role), then the read-only checks.
# Refuses to run if web/app.yml names a different database, schema or warehouse than the env file.
#
#   70-deploy.sh [--connection NAME] [--env-file FILE] [--app-yml FILE] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
set -- ${REST[@]+"${REST[@]}"}
while [ $# -gt 0 ]; do
  case "$1" in
    --app-yml) APP_YML="${2:?}"; shift 2 ;;
    *) die "unknown option $1" ;;
  esac
done

need_env_file
resolve_connection
banner "deploy"
if ! notes="$(python3 "$ENVTOOL" check-appyml --env "$ENV_FILE" --app-yml "$APP_YML")"; then
  say "$notes"
  die "edit $APP_YML to match $ENV_FILE before deploying"
fi
owner="$(owner_role)"
say "-- would run: uv run $DEPLOY_PY deploy --connection $CONNECTION --role $owner"
[ "$APPLY" -eq 1 ] || exit 0
uv run "$DEPLOY_PY" deploy --connection "$CONNECTION" --role "$owner" --no-diagnose
