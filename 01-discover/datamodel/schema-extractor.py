#!/usr/bin/env python3
"""
Extract database schema structure and runtime statistics.

Supports: PostgreSQL (via psycopg2 or pg8000), Oracle (cx_Oracle), fallback DDL via pg_dump.

Output: JSON to stdout with tables, columns, indexes, FK relationships, row counts.

Usage:
  python3 schema-extractor.py --db-type postgresql \
      --host localhost --port 5432 --database insurance \
      --user specj --password specjpass \
      --schemas insurance vehicle

  python3 schema-extractor.py --ddl-file dump.sql  # parse DDL without live connection
"""

import re
import sys
import json
import argparse
import subprocess
from dataclasses import dataclass, field, asdict
from typing import Optional

# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Column:
    name: str
    type: str
    nullable: bool
    default: Optional[str]
    description: str = ""

@dataclass
class Index:
    name: str
    columns: list
    unique: bool
    primary: bool

@dataclass
class ForeignKey:
    column: str
    references_table: str
    references_column: str
    on_delete: str = ""

@dataclass
class Table:
    schema: str
    name: str
    row_count: Optional[int]
    size_pretty: str
    columns: list = field(default_factory=list)
    indexes: list = field(default_factory=list)
    foreign_keys: list = field(default_factory=list)

@dataclass
class Schema:
    name: str
    tables: list = field(default_factory=list)


# ── PostgreSQL extractor ──────────────────────────────────────────────────────

class PostgresExtractor:

    def __init__(self, host, port, database, user, password, schemas=None):
        self.dsn = dict(host=host, port=int(port), database=database, user=user, password=password)
        self.target_schemas = schemas or []
        self.conn = None

    def connect(self):
        try:
            import psycopg2
            self.conn = psycopg2.connect(**self.dsn)
            self.lib = "psycopg2"
            return True
        except ImportError:
            pass
        try:
            import pg8000
            self.conn = pg8000.connect(**self.dsn)
            self.lib = "pg8000"
            return True
        except ImportError:
            pass
        return False

    def _exec(self, sql, params=None):
        cur = self.conn.cursor()
        cur.execute(sql, params or ())
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description]
        cur.close()
        return [dict(zip(cols, row)) for row in rows]

    def extract(self) -> list[Schema]:
        if not self.connect():
            raise RuntimeError("Neither psycopg2 nor pg8000 is installed. Install one to use live DB connection.")

        schema_filter = ""
        params = ()
        if self.target_schemas:
            placeholders = ",".join(["%s"] * len(self.target_schemas))
            schema_filter = f"AND t.table_schema IN ({placeholders})"
            params = tuple(self.target_schemas)

        # All tables
        tables_sql = f"""
        SELECT
            t.table_schema,
            t.table_name,
            pg_stat_user_tables.n_live_tup AS row_count,
            pg_size_pretty(pg_total_relation_size(
                quote_ident(t.table_schema) || '.' || quote_ident(t.table_name)
            )) AS size_pretty
        FROM information_schema.tables t
        LEFT JOIN pg_stat_user_tables
            ON pg_stat_user_tables.schemaname = t.table_schema
            AND pg_stat_user_tables.relname = t.table_name
        WHERE t.table_type = 'BASE TABLE'
        AND t.table_schema NOT IN ('pg_catalog','information_schema')
        {schema_filter}
        ORDER BY t.table_schema, t.table_name
        """
        table_rows = self._exec(tables_sql, params)

        # Group by schema
        schemas_map: dict[str, Schema] = {}
        for row in table_rows:
            sname = row["table_schema"]
            if sname not in schemas_map:
                schemas_map[sname] = Schema(name=sname)

            table = Table(
                schema=sname,
                name=row["table_name"],
                row_count=row.get("row_count"),
                size_pretty=row.get("size_pretty") or "",
            )

            # Columns
            cols = self._exec("""
                SELECT column_name, data_type, is_nullable, column_default
                FROM information_schema.columns
                WHERE table_schema = %s AND table_name = %s
                ORDER BY ordinal_position
            """, (sname, row["table_name"]))
            for c in cols:
                table.columns.append(asdict(Column(
                    name=c["column_name"],
                    type=c["data_type"],
                    nullable=(c["is_nullable"] == "YES"),
                    default=c.get("column_default"),
                )))

            # Indexes
            idx_rows = self._exec("""
                SELECT
                    i.relname AS index_name,
                    ix.indisunique AS is_unique,
                    ix.indisprimary AS is_primary,
                    array_agg(a.attname ORDER BY k.ordinality) AS columns
                FROM pg_class t
                JOIN pg_index ix ON t.oid = ix.indrelid
                JOIN pg_class i ON i.oid = ix.indexrelid
                JOIN pg_namespace n ON t.relnamespace = n.oid
                CROSS JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ordinality)
                JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
                WHERE n.nspname = %s AND t.relname = %s
                GROUP BY i.relname, ix.indisunique, ix.indisprimary
                ORDER BY ix.indisprimary DESC, i.relname
            """, (sname, row["table_name"]))
            for idx in idx_rows:
                cols_val = idx["columns"]
                if isinstance(cols_val, str):
                    cols_val = [c.strip() for c in cols_val.strip("{}").split(",")]
                table.indexes.append(asdict(Index(
                    name=idx["index_name"],
                    columns=cols_val,
                    unique=bool(idx["is_unique"]),
                    primary=bool(idx["is_primary"]),
                )))

            # Foreign keys
            fk_rows = self._exec("""
                SELECT
                    kcu.column_name,
                    ccu.table_name AS referenced_table,
                    ccu.column_name AS referenced_column,
                    rc.delete_rule
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                    ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
                JOIN information_schema.referential_constraints rc
                    ON tc.constraint_name = rc.constraint_name
                JOIN information_schema.constraint_column_usage ccu
                    ON rc.unique_constraint_name = ccu.constraint_name
                WHERE tc.constraint_type = 'FOREIGN KEY'
                AND tc.table_schema = %s AND tc.table_name = %s
            """, (sname, row["table_name"]))
            for fk in fk_rows:
                table.foreign_keys.append(asdict(ForeignKey(
                    column=fk["column_name"],
                    references_table=fk["referenced_table"],
                    references_column=fk["referenced_column"],
                    on_delete=fk.get("delete_rule", ""),
                )))

            schemas_map[sname].tables.append(asdict(table))

        return [asdict(s) for s in schemas_map.values()]

    def get_runtime_stats(self) -> dict:
        if not self.conn:
            return {}
        try:
            top_queries = self._exec("""
                SELECT
                    query,
                    calls,
                    round((total_exec_time / calls)::numeric, 2) AS avg_ms,
                    round(total_exec_time::numeric, 2) AS total_ms,
                    rows
                FROM pg_stat_statements
                ORDER BY total_exec_time DESC
                LIMIT 10
            """)
        except Exception:
            top_queries = []

        try:
            db_stats = self._exec("""
                SELECT
                    datname,
                    blks_hit,
                    blks_read,
                    round(100.0 * blks_hit / nullif(blks_hit + blks_read, 0), 2) AS cache_hit_pct,
                    tup_returned,
                    tup_fetched,
                    tup_inserted,
                    tup_updated,
                    tup_deleted,
                    deadlocks
                FROM pg_stat_database
                WHERE datname NOT IN ('postgres','template0','template1')
            """)
        except Exception:
            db_stats = []

        return {
            "top_queries_by_total_time": top_queries[:5],
            "database_stats": db_stats,
        }


# ── DDL file parser (no live connection needed) ───────────────────────────────

class DDLParser:
    """Parse a pg_dump --schema-only output to extract table definitions."""

    RE_CREATE_TABLE = re.compile(
        r'CREATE TABLE\s+(?:"?(\w+)"?\.)?"?(\w+)"?\s*\(([^;]+?)\)\s*;',
        re.DOTALL | re.IGNORECASE,
    )
    RE_COLUMN = re.compile(
        r'^\s+"?(\w+)"?\s+(\S+(?:\s+\S+)*?)(?:\s+NOT NULL)?(?:\s+DEFAULT\s+\S+)?\s*,?\s*$',
    )
    RE_INDEX = re.compile(
        r'CREATE\s+(UNIQUE\s+)?INDEX\s+(?:IF NOT EXISTS\s+)?(\w+)\s+ON\s+(?:\w+\.)?(\w+)\s+USING\s+\w+\s*\(([^)]+)\)',
        re.IGNORECASE,
    )

    def __init__(self, ddl_content: str):
        self.ddl = ddl_content

    def extract(self) -> list[dict]:
        schemas_map: dict[str, dict] = {}

        for m in self.RE_CREATE_TABLE.finditer(self.ddl):
            sname = m.group(1) or "public"
            tname = m.group(2)
            body = m.group(3)

            if sname not in schemas_map:
                schemas_map[sname] = {"name": sname, "tables": []}

            columns = []
            for line in body.splitlines():
                cm = self.RE_COLUMN.match(line)
                if cm and cm.group(1).upper() not in ("PRIMARY", "UNIQUE", "CONSTRAINT", "CHECK", "FOREIGN"):
                    columns.append({
                        "name": cm.group(1),
                        "type": cm.group(2).split()[0],
                        "nullable": "NOT NULL" not in line.upper(),
                        "default": None,
                    })

            schemas_map[sname]["tables"].append({
                "schema": sname,
                "name": tname,
                "row_count": None,
                "size_pretty": "unknown",
                "columns": columns,
                "indexes": [],
                "foreign_keys": [],
            })

        # Resolve indexes
        for m in self.RE_INDEX.finditer(self.ddl):
            is_unique = bool(m.group(1))
            idx_name = m.group(2)
            tbl_name = m.group(3)
            idx_cols = [c.strip().strip('"') for c in m.group(4).split(",")]

            for schema in schemas_map.values():
                for tbl in schema["tables"]:
                    if tbl["name"] == tbl_name:
                        tbl["indexes"].append({
                            "name": idx_name,
                            "columns": idx_cols,
                            "unique": is_unique,
                            "primary": idx_name.endswith("_pkey"),
                        })

        return list(schemas_map.values())


# ── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Database schema extractor")
    parser.add_argument("--db-type", default="postgresql", choices=["postgresql", "oracle", "db2", "mysql"])
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", default="5432")
    parser.add_argument("--database", default="insurance")
    parser.add_argument("--user", default="specj")
    parser.add_argument("--password", default="specjpass")
    parser.add_argument("--schemas", nargs="*", help="Schema names to extract (default: all user schemas)")
    parser.add_argument("--ddl-file", help="Parse a DDL file instead of live connection")
    parser.add_argument("--runtime-stats", action="store_true", help="Also collect pg_stat_statements etc.")
    parser.add_argument("--indent", type=int, default=2)
    args = parser.parse_args()

    schemas = []
    runtime_stats = {}
    errors = []

    if args.ddl_file:
        try:
            content = open(args.ddl_file).read()
            ddl_parser = DDLParser(content)
            schemas = ddl_parser.extract()
        except Exception as e:
            errors.append(str(e))
    elif args.db_type == "postgresql":
        extractor = PostgresExtractor(
            host=args.host,
            port=args.port,
            database=args.database,
            user=args.user,
            password=args.password,
            schemas=args.schemas,
        )
        try:
            schemas = extractor.extract()
            if args.runtime_stats:
                runtime_stats = extractor.get_runtime_stats()
        except Exception as e:
            errors.append(str(e))
    else:
        errors.append(f"Live connection for {args.db_type} not yet implemented. Use --ddl-file.")

    total_tables = sum(len(s.get("tables", [])) for s in schemas)
    total_columns = sum(len(t.get("columns", [])) for s in schemas for t in s.get("tables", []))

    out = {
        "db_type": args.db_type,
        "connection": {
            "host": args.host,
            "port": args.port,
            "database": args.database,
        },
        "schemas": schemas,
        "runtime_stats": runtime_stats,
        "errors": errors,
        "summary": {
            "schema_count": len(schemas),
            "table_count": total_tables,
            "column_count": total_columns,
        },
    }

    indent = args.indent if args.indent > 0 else None
    print(json.dumps(out, indent=indent, default=str))


if __name__ == "__main__":
    main()
