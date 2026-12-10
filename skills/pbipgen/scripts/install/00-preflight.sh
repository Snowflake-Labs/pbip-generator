#!/usr/bin/env bash
# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
# Step 0: check the local tools and that the connection works. Read-only, so --apply is a no-op.
#
#   00-preflight.sh [--connection NAME] [--env-file FILE]
# shellcheck source=lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '5,6p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
parse_common "$@"

banner "preflight"
fail=0
check() { # name, ok
  if [ "$2" -eq 0 ]; then say "PASS $1"; else say "FAIL $1"; fail=1; fi
}

for tool in python3 uv node snow; do
  command -v "$tool" >/dev/null 2>&1
  check "$tool on PATH" $?
done

if command -v snow >/dev/null 2>&1; then
  version="$(snow --version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+' | head -n 1 | tr '.' ' ')"
  major="${version%% *}"
  minor="${version##* }"
  ok=1
  if [ -n "$version" ] && { [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 34 ]; }; }; then ok=0; fi
  check "snow 3.34 or newer (found ${version:-unknown}); check 'which -a snow'" "$ok"
fi

resolve_connection
if command -v snow >/dev/null 2>&1; then
  snow sql -c "$CONNECTION" -q "select current_user(), current_role()" >/dev/null 2>&1
  check "connection '$CONNECTION' signs in (snow sql)" $?
fi

say "-- local app checks"
python3 "$DIAGNOSE_PY" --path app || fail=1
exit "$fail"
