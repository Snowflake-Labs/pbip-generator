#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 4: the Fabric network rule (owner) and external access integration (admin). Only needed to
# publish to Fabric. Put regional redirect hosts in PBIPGEN_EXTRA_HOSTS (80-verify.sh finds them).
#
#   40-egress.sh [--connection NAME] [--env-file FILE] [--apply]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,7p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"
banner "egress"
run_stage network-rule integration
