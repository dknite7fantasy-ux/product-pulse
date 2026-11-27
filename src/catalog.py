"""Discovers every table and column in the datasets listed in BQ_DATASETS.

The bot uses this two ways:
  - schema_overview(): a compact description of all tables for Claude's prompt
  - search_fields(term): find which tables contain a column/table matching a term

Nothing here is hard-coded to one dataset: add a dataset to BQ_DATASETS (and
give the service account read access to it) and restart the bot.

The table list is cached, and reloaded when it's older than REFRESH_SECONDS,
when a search finds nothing, or when someone says "@bot refresh" in Slack.
New tables inside an already-listed dataset show up without a restart.
"""
import time

import config
from src.bigquery_client import run_query

# Above this many characters, the prompt lists tables only and Claude uses
# search_fields to find columns (keeps prompts small for big warehouses).
MAX_OVERVIEW_CHARS = 12000
REFRESH_SECONDS = 10 * 60

_columns = None  # cached list of {"dataset", "table", "column", "type"}
loaded_at = 0.0  # time.time() of the last load; ask.py rebuilds its prompt when this changes


def refresh():
    """Reload the table list now. Returns {dataset: table_count} for reporting."""
    global _columns
    _columns = None
    all_columns()
    return {ds: len({c["table"] for c in _columns if c["dataset"] == ds}) for ds in config.BQ_DATASETS}


def all_columns():
    """Every column in every allowed dataset (cached; reloaded when stale)."""
    global _columns, loaded_at
    if _columns is not None and time.time() - loaded_at < REFRESH_SECONDS:
        return _columns

    loaded_at = time.time()
    _columns = []
    for dataset in config.BQ_DATASETS:
        try:
            rows = run_query(f"""
                SELECT table_name, column_name, data_type
                FROM `{dataset}.INFORMATION_SCHEMA.COLUMNS`
                ORDER BY table_name, ordinal_position""")
        except Exception as e:
            # Usually a typo in BQ_DATASETS or missing "BigQuery Data Viewer" access.
            print(f"[catalog] skipping {dataset}: {str(e)[:200]}")
            continue
        _columns += [
            {"dataset": dataset, "table": r["table_name"], "column": r["column_name"], "type": r["data_type"]}
            for r in rows
        ]
        print(f"[catalog] {dataset}: {len({r['table_name'] for r in rows})} tables")
    return _columns


def _tables():
    """{(dataset, table): [(column, type), ...]} in discovery order."""
    tables = {}
    for c in all_columns():
        tables.setdefault((c["dataset"], c["table"]), []).append((c["column"], c["type"]))
    return tables


def schema_overview():
    """Text listing each table and its columns, for Claude's system prompt."""
    tables = _tables()
    full = "\n".join(
        f"- `{ds}.{t}`({', '.join(col for col, _ in cols)})" for (ds, t), cols in tables.items()
    )
    if len(full) <= MAX_OVERVIEW_CHARS:
        return full
    return "\n".join(
        f"- `{ds}.{t}` ({len(cols)} columns; use search_fields to see them)"
        for (ds, t), cols in tables.items()
    )


def search_fields(term):
    """Columns whose column or table name contains `term` (case-insensitive). Max 50."""
    term = term.strip().lower()

    def _search():
        return [
            {"table": f"{c['dataset']}.{c['table']}", "column": c["column"], "type": c["type"]}
            for c in all_columns()
            if term in c["column"].lower() or term in c["table"].lower()
        ]

    matches = _search()
    if not matches:  # maybe the field is in a table added since the last load
        refresh()
        matches = _search()
    return {"match_count": len(matches), "matches": matches[:50]}
