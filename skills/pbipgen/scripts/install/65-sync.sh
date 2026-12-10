#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 6b: bidirectional sync, from the stage 30-procedures uploaded to. As the admin role: the sync
# roles, the PBIPGEN_FABRIC_SP secret on the shared PBIPGEN_FABRIC integration and the sync grants;
# then the sync schema, tables and procedures as the owner role. Needs 60-secrets.sh first.
#
#   65-sync.sh [--connection NAME] [--env-file FILE] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,8p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
banner "sync"
run_stage sync-roles sync
