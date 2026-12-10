#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Run steps 00, 20 to 80 in order; stops at the first failure. 10-env.sh is separate because it
# needs your choices. Print-only unless --apply. --skip takes a step number, e.g. --skip 40;
# --no-sync is --skip 65 (bidirectional sync is installed by default).
#
#   install.sh --env-file FILE --connection NAME [--skip 40 --skip 60 ...] [--no-sync] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
SKIP=" "
set -- ${REST[@]+"${REST[@]}"}
while [ $# -gt 0 ]; do
  case "$1" in
    --skip) SKIP="$SKIP${2:?} "; shift 2 ;;
    --no-sync) SKIP="${SKIP}65 "; shift ;;
    *) die "unknown option $1" ;;
  esac
done

need_env_file
resolve_connection
common=(--env-file "$ENV_FILE" --connection "$CONNECTION")
[ "$APPLY" -eq 1 ] && common+=(--apply)
for step in 00-preflight 20-bootstrap 30-procedures 40-egress 50-grants 60-secrets 65-sync 70-deploy 80-verify; do
  case "$SKIP" in *" ${step%%-*} "*) say "-- skipping $step"; continue ;; esac
  "$INSTALL_DIR/$step.sh" "${common[@]}"
done
