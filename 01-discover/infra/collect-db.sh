#!/usr/bin/env bash
# Collect database server configuration and runtime statistics.
# Usage:  collect-db.sh [ssh-target] [db-type] [db-host] [db-port] [db-name] [db-user] [db-password]
#   Supported db-type: postgresql | oracle | db2 | mysql
# Output: JSON to stdout

set -euo pipefail
TARGET="${1:-local}"
DB_TYPE="${2:-postgresql}"
DB_HOST="${3:-localhost}"
DB_PORT="${4:-5432}"
DB_NAME="${5:-insurance}"
DB_USER="${6:-specj}"
DB_PASS="${7:-${DB_PASSWORD:-specjpass}}"

run() {
    if [ "$TARGET" = "local" ]; then
        bash -c "$1" 2>/dev/null || true
    else
        ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 "$TARGET" "$1" 2>/dev/null || true
    fi
}

pg_query() {
    PGPASSWORD="$DB_PASS" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
        -t -A -c "$1" 2>/dev/null | head -1 || echo ""
}

pg_json_query() {
    PGPASSWORD="$DB_PASS" psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" \
        -t -A -c "$1" 2>/dev/null || echo ""
}

# ── PostgreSQL ──────────────────────────────────────────────────────────────
if [ "$DB_TYPE" = "postgresql" ]; then
    PG_VERSION=$(pg_query "SELECT version();" | sed 's/,.*//;s/ (.*)//')
    MAX_CONN=$(pg_query "SHOW max_connections;")
    SHARED_BUFFERS=$(pg_query "SHOW shared_buffers;")
    WORK_MEM=$(pg_query "SHOW work_mem;")
    MAINT_WORK_MEM=$(pg_query "SHOW maintenance_work_mem;")
    EFF_CACHE=$(pg_query "SHOW effective_cache_size;")
    WAL_LEVEL=$(pg_query "SHOW wal_level;")
    CHECKPOINT_COMPL=$(pg_query "SHOW checkpoint_completion_target;")
    LOG_SLOW=$(pg_query "SHOW log_min_duration_statement;")
    AUTOVACUUM=$(pg_query "SHOW autovacuum;")
    RANDOM_PAGE_COST=$(pg_query "SHOW random_page_cost;")
    MAX_WAL_SIZE=$(pg_query "SHOW max_wal_size;" 2>/dev/null || echo "n/a")

    ACTIVE_CONN=$(pg_query "SELECT count(*) FROM pg_stat_activity WHERE state = 'active';")
    IDLE_CONN=$(pg_query "SELECT count(*) FROM pg_stat_activity WHERE state = 'idle';")
    LOCK_WAITS=$(pg_query "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock';")

    # Buffer cache hit rate (overall)
    CACHE_HIT=$(pg_query "SELECT round(100.0 * sum(blks_hit) / nullif(sum(blks_hit + blks_read), 0), 2) FROM pg_stat_database;")

    # Top 5 largest tables by size
    LARGE_TABLES=$(pg_json_query "
SELECT json_agg(t) FROM (
  SELECT
    schemaname || '.' || relname AS table_name,
    pg_size_pretty(pg_total_relation_size(relid)) AS total_size,
    n_live_tup AS row_estimate
  FROM pg_stat_user_tables
  ORDER BY pg_total_relation_size(relid) DESC
  LIMIT 5
) t;" | tr -d '\n')

    [ -z "$LARGE_TABLES" ] && LARGE_TABLES="[]"

    cat <<EOF
{
  "type": "postgresql",
  "version": "$(echo $PG_VERSION | sed 's/"/\\"/g')",
  "connection": {
    "host": "$DB_HOST",
    "port": $DB_PORT,
    "database": "$DB_NAME"
  },
  "config": {
    "max_connections": "$(echo $MAX_CONN | xargs)",
    "shared_buffers": "$(echo $SHARED_BUFFERS | xargs)",
    "work_mem": "$(echo $WORK_MEM | xargs)",
    "maintenance_work_mem": "$(echo $MAINT_WORK_MEM | xargs)",
    "effective_cache_size": "$(echo $EFF_CACHE | xargs)",
    "wal_level": "$(echo $WAL_LEVEL | xargs)",
    "checkpoint_completion_target": "$(echo $CHECKPOINT_COMPL | xargs)",
    "log_min_duration_statement_ms": "$(echo $LOG_SLOW | xargs)",
    "autovacuum": "$(echo $AUTOVACUUM | xargs)",
    "random_page_cost": "$(echo $RANDOM_PAGE_COST | xargs)",
    "max_wal_size": "$(echo $MAX_WAL_SIZE | xargs)"
  },
  "runtime": {
    "active_connections": $(echo ${ACTIVE_CONN:-0} | xargs),
    "idle_connections": $(echo ${IDLE_CONN:-0} | xargs),
    "lock_waits": $(echo ${LOCK_WAITS:-0} | xargs),
    "buffer_cache_hit_rate_pct": $(echo ${CACHE_HIT:-0} | xargs)
  },
  "largest_tables": $LARGE_TABLES
}
EOF

# ── Oracle ──────────────────────────────────────────────────────────────────
elif [ "$DB_TYPE" = "oracle" ]; then
    ORA_QUERY() {
        sqlplus -S "${DB_USER}/${DB_PASS}@//${DB_HOST}:${DB_PORT}/${DB_NAME}" <<< "SET PAGESIZE 0 FEEDBACK OFF; $1 ;" 2>/dev/null | head -1 || echo ""
    }
    ORA_VERSION=$(ORA_QUERY "SELECT version FROM v\$instance")
    SGA_SIZE=$(ORA_QUERY "SELECT round(sum(bytes)/1024/1024/1024,1)||'G' FROM v\$sgainfo WHERE name='Maximum SGA Size'")
    PGA_TARGET=$(ORA_QUERY "SELECT value FROM v\$parameter WHERE name='pga_aggregate_target'")
    SESSIONS=$(ORA_QUERY "SELECT count(*) FROM v\$session WHERE status='ACTIVE'")

    cat <<EOF
{
  "type": "oracle",
  "version": "$(echo $ORA_VERSION | xargs)",
  "connection": {
    "host": "$DB_HOST",
    "port": $DB_PORT,
    "service": "$DB_NAME"
  },
  "config": {
    "sga_max_gb": "$(echo $SGA_SIZE | xargs)",
    "pga_aggregate_target": "$(echo $PGA_TARGET | xargs)"
  },
  "runtime": {
    "active_sessions": $(echo ${SESSIONS:-0} | xargs)
  }
}
EOF

# ── DB2 ────────────────────────────────────────────────────────────────────
elif [ "$DB_TYPE" = "db2" ]; then
    DB2_VERSION=$(db2 "db2level" 2>/dev/null | grep 'Informational tokens' | head -1 || echo "unknown")
    cat <<EOF
{
  "type": "db2",
  "version": "$(echo $DB2_VERSION | sed 's/"/\\"/g')",
  "connection": {
    "host": "$DB_HOST",
    "port": $DB_PORT,
    "database": "$DB_NAME"
  }
}
EOF

else
    echo '{"type": "'"$DB_TYPE"'", "version": "unknown"}'
fi
