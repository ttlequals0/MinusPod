#!/usr/bin/env bash
# T25: community-pattern readiness check. preview-export reports which
# patterns are ready, ready with warnings, or rejected.
# /community-patterns/sync-status is the read endpoint reporting whether
# the in-repo manifest was fetched and how many patterns it carries.
# (/community-patterns/all is DELETE-only and destructive; not exercised.)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEST_NAME="T25-pattern-community" source "$SCRIPT_DIR/../lib/common.sh"

setup_authed_jar 25

SPONSOR="smoke-T25-$(date +%s)"
TEXT="Today's show is sponsored by ${SPONSOR}. Head over to ${SPONSOR}.com and use promo code SMOKE for a free trial. Cancel anytime."

pattern_id=$(import_test_pattern 25 "$SPONSOR" "$TEXT")
if [ -z "$pattern_id" ]; then
    fail_step 'could not locate imported test pattern'
    finish_test "T25-pattern-community"
    exit 1
fi
note "test pattern id=$pattern_id"

# preview-export returns the ready, warnings and rejected lists.
body=$(auth_json POST /api/v1/patterns/preview-export 25 "{\"ids\":[$pattern_id]}")
if printf '%s' "$body" | python3 -c '
import json, sys
d=json.load(sys.stdin)
for key in ("ready", "warnings", "rejected"):
    assert isinstance(d.get(key), list), "no " + key + " list"
' 2>/dev/null; then
    pass_step '/patterns/preview-export returns ready/warnings/rejected lists'
else
    fail_step "preview-export bad shape: $(printf '%s' "$body" | head -c 200)"
fi

# The removed bundle download route is gone.
code=$(auth_code POST /api/v1/patterns/submit-bundle 25 "{\"ids\":[$pattern_id]}")
assert_eq "$code" "404" 'POST /patterns/submit-bundle returns 404'

# /community-patterns/sync-status GET.
code=$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" \
    "$LOCAL_BASE/api/v1/community-patterns/sync-status")
assert_eq "$code" "200" 'GET /community-patterns/sync-status returns 200'

bulk_delete_pattern 25 "$pattern_id"
finish_test "T25-pattern-community"
