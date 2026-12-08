#!/usr/bin/env bash
# C8: size -> full + keep-tables dump -> sha256 -> isolated restore drill (counts + FK).
# Read-only on source DB. Restore goes to a throwaway DB `drill_<ts>`, dropped at end.
# Usage: OUT=/path/to/dir scripts/db_backup_drill.sh
# Needs: docker compose with `postgres` service up (compose.yaml). Run on the host owning the DB ONLY with owner approval.
# ponytail: no encryption / off-host copy; add `age -r <key>` + rsync per policy before shipping off-host.
set -euo pipefail
OUT=${OUT:?set OUT dir}; mkdir -p "$OUT"; TS=$(date -u +%Y%m%dT%H%M%SZ)
DC=${DC:-docker compose}
PG() { ${PGEXEC:-$DC exec -T postgres} "$@"; }  # PGEXEC="docker exec -i drill-pg" for a bare container
U=${POSTGRES_USER:-trading}; DB=${POSTGRES_DB:-trading}; DRILL=drill_$(echo "$TS" | tr A-Z a-z)
KEEP="market_candles workspace_candles workspace_feed_state workspaces futures_open_interest paper_funding forex_instrument_state forex_observations forex_gap_audits paper_wallet paper_trades paper_pending_orders paper_commands paper_notifications auto_paper_state forex_paper_accounts forex_paper_trades exness_execution_state exness_execution_trades exness_deals exness_entry_intents"
SQ() { PG psql -U "$U" -d "${2:-$DB}" -XAtq -c "$1"; }

echo "== size (before backup) =="
{ SQ "select pg_size_pretty(pg_database_size('$DB'))"
  SQ "select relname, pg_size_pretty(pg_total_relation_size(oid)) from pg_class where relkind='r' and relnamespace='public'::regnamespace order by pg_total_relation_size(oid) desc limit 25"
  PG df -h /var/lib/postgresql/data; df -h "$OUT"; } | tee "$OUT/size_$TS.txt"

# keep-tables that exist / missing
EXIST=""; for t in $KEEP; do [ "$(SQ "select to_regclass('public.$t') is not null")" = t ] && EXIST="$EXIST $t" || echo "MISSING keep table: $t" | tee -a "$OUT/missing_$TS.txt"; done
# FK dependencies of kept tables not themselves kept (dump does NOT include them)
SQ "select distinct c.confrelid::regclass from pg_constraint c where c.contype='f' and c.conrelid::regclass::text in ($(printf "'%s'," $EXIST | sed 's/,$//')) " | sort -u | grep -vxF -f <(printf '%s\n' $EXIST) | tee "$OUT/fk_extra_$TS.txt" || true
ARGS=(); for t in $EXIST $(cat "$OUT/fk_extra_$TS.txt"); do ARGS+=(--table="$t"); done

PG pg_dump -U "$U" -d "$DB" -Fc --serializable-deferrable >"$OUT/full_$TS.dump"
PG pg_dump -U "$U" -d "$DB" -Fc --serializable-deferrable "${ARGS[@]}" >"$OUT/keep_$TS.dump"
PG pg_dumpall -U "$U" --roles-only >"$OUT/roles_$TS.sql"
SQ "select version_num from alembic_version" >"$OUT/alembic_$TS.txt"
(cd "$OUT" && shasum -a 256 full_$TS.dump keep_$TS.dump roles_$TS.sql >SHA256SUMS_$TS && shasum -a 256 -c SHA256SUMS_$TS)

echo "== restore drill -> $DRILL =="
trap 'SQ "drop database if exists $DRILL" postgres >/dev/null || true' EXIT
SQ "create database $DRILL" postgres
PG pg_restore -U "$U" -d "$DRILL" --exit-on-error <"$OUT/full_$TS.dump"
cnt() { for t in $EXIST; do echo "$t $(SQ "select count(*) from public.$t" "$1")"; done; }
cnt "$DB" >"$OUT/counts_src_$TS.txt"; cnt "$DRILL" >"$OUT/counts_drill_$TS.txt"
if diff "$OUT/counts_src_$TS.txt" "$OUT/counts_drill_$TS.txt"; then echo "row counts match" | tee "$OUT/RESULT_$TS.txt"; else echo "ROW COUNTS DIFFER (live drift? pause writers, rerun)" | tee "$OUT/RESULT_$TS.txt"; fi
FK='select count(*) from pg_constraint where contype=$$f$$ and convalidated'
echo "FK src=$(SQ "$FK") drill=$(SQ "$FK" "$DRILL")" | tee -a "$OUT/RESULT_$TS.txt"
echo "unvalidated FK drill=$(SQ 'select count(*) from pg_constraint where contype=$$f$$ and not convalidated' "$DRILL")" | tee -a "$OUT/RESULT_$TS.txt"
echo "alembic drill=$(SQ 'select version_num from alembic_version' "$DRILL") src=$(cat "$OUT/alembic_$TS.txt")" | tee -a "$OUT/RESULT_$TS.txt"
# keep-dump must also restore
K="${DRILL}_k"; SQ "create database $K" postgres
PG pg_restore -U "$U" -d "$K" <"$OUT/keep_$TS.dump" && echo "keep dump restores OK (FK-extra included)" | tee -a "$OUT/RESULT_$TS.txt"
SQ "drop database $K" postgres
