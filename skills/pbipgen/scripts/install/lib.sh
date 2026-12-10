#!/usr/bin/env bash
# shellcheck disable=SC2034  # variables are used by the scripts that source this file
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Shared helpers for the install scripts. Source it; do not run it.
#
# Every script takes --env-file FILE (default .env.deploy), --connection NAME (default
# PBIPGEN_CONNECTION from the env file) and --apply. Without --apply a script only prints what it
# would do. Nothing here prints a secret value or writes a connection file.

set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$INSTALL_DIR/../../../.." && pwd)"
SETUP_PY="$REPO_ROOT/apps/snowsight-pbip/scripts/setup.py"
DEPLOY_PY="$REPO_ROOT/apps/snowsight-pbip/scripts/deploy.py"
DIAGNOSE_PY="$REPO_ROOT/skills/pbipgen/scripts/diagnose.py"
APP_YML="$REPO_ROOT/apps/snowsight-pbip/web/app.yml"
ENVTOOL="$INSTALL_DIR/envtool.py"

ENV_FILE="${PBIPGEN_ENV_FILE:-$REPO_ROOT/.env.deploy}"
CONNECTION=""
APPLY=0
REST=()

# parse_common "$@": fills ENV_FILE, CONNECTION, APPLY and REST (the arguments it did not take).
# The calling script defines `usage` first.
parse_common() {
  REST=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --env-file) ENV_FILE="${2:?--env-file needs a path}"; shift 2 ;;
      --connection) CONNECTION="${2:?--connection needs a name}"; shift 2 ;;
      --apply) APPLY=1; shift ;;
      -h | --help) usage; exit 0 ;;
      *) REST+=("$1"); shift ;;
    esac
  done
}

say() { printf '%s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

banner() {
  if [ "$APPLY" -eq 1 ]; then
    say "== $1 (APPLY) =="
  else
    say "== $1 (print only; add --apply to run) =="
  fi
}

need_env_file() {
  [ -f "$ENV_FILE" ] || die "$ENV_FILE not found; run 10-env.sh first (see docs/install.md)"
}

# env_get KEY [DEFAULT]: a non-secret PBIPGEN_* setting from the env file.
env_get() {
  local value
  value="$(python3 "$ENVTOOL" get "$ENV_FILE" "$1" 2>/dev/null || true)"
  printf '%s' "${value:-${2:-}}"
}

resolve_connection() {
  if [ -z "$CONNECTION" ] && [ -f "$ENV_FILE" ]; then
    CONNECTION="$(env_get PBIPGEN_CONNECTION)"
  fi
  [ -n "$CONNECTION" ] || die "no connection: pass --connection NAME or set PBIPGEN_CONNECTION"
}

# run_stage STAGE...: one or more setup.py stages, each as the role it needs.
run_stage() {
  need_env_file
  resolve_connection
  local args=(all --env-file "$ENV_FILE" --connection "$CONNECTION")
  local stage
  for stage in "$@"; do args+=(--stage "$stage"); done
  [ "$APPLY" -eq 1 ] && args+=(--apply)
  if [ "${#REST[@]}" -gt 0 ]; then args+=("${REST[@]}"); fi
  uv run "$SETUP_PY" "${args[@]}"
}

owner_role() { env_get PBIPGEN_SERVICE_OWNER_ROLE PBIPGEN_OWNER; }
