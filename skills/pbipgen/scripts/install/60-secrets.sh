#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 6: the app's secrets, read from the env file (owner role). Values are never printed.
# Secrets mount only when the service starts, so run 70-deploy.sh after changing one.
# Add --rotate to replace SESSION_KEY too (signs everyone out).
#
#   60-secrets.sh [--connection NAME] [--env-file FILE] [--rotate] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
banner "secrets"
run_stage secrets
