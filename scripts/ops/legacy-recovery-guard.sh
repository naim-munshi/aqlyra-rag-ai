# Source only from legacy backup/restore scripts after defining DC.
# Signed or staged RLS needs ownership/ACL-preserving recovery. Never
# silently allow the legacy --no-owner --no-privileges path.
require_legacy_database() {
  local result
  result="$("${DC[@]}" exec -T postgres sh -lc '
    exec psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"
  ' <<'SQL'
SELECT NOT (
    EXISTS (SELECT 1 FROM pg_namespace WHERE nspname IN (
        'aqlyra_identity','aqlyra_admin_metrics','aqlyra_worker_queue','aqlyra_quota'
    ))
    OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND (c.relrowsecurity OR c.relforcerowsecurity))
);
SQL
  )" || {
    echo "STOP: unable to verify legacy database recovery contract" >&2
    return 2
  }
  if [ "$result" != "t" ]; then
    echo "STOP: RLS database requires ownership/ACL-preserving recovery" >&2
    return 2
  fi
}

require_legacy_archive() {
  local toc
  toc="$("${DC[@]}" exec -T postgres pg_restore --list < "$1")" || {
    echo "STOP: unable to inspect archive recovery contract" >&2
    return 2
  }
  # pg_restore TOC includes schema/object names and POLICY/ROW SECURITY
  # entries, not table data. Conservative refusal is intentional.
  if grep -Eq '(^|[[:space:]])(aqlyra_identity|aqlyra_admin_metrics|aqlyra_worker_queue|aqlyra_quota|POLICY|ROW SECURITY)([[:space:]]|$)' <<<"$toc"; then
    echo "STOP: RLS archive requires ownership/ACL-preserving recovery" >&2
    return 2
  fi
}
