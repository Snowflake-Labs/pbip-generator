#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 3: upload this checkout and create the stored procedures (runs as the owner role).
#
#   30-procedures.sh [--connection NAME] [--env-file FILE] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
banner "procedures"
run_stage procedures
