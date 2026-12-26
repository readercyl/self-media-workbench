#!/usr/bin/env python3
"""Unified SQLite WAL database (workbench.db) for SelfMediaWorkbench.

Stores both content tables (wb_items, wb_kv) and metrics tables (managed by
collectors/metrics_store.py) inside a single transactional workbench.db file.
"""
import contextlib
import datetime
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_FILENAME = "workbench.db"
CONTENT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS wb_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wb_items (
    table_name TEXT NOT NULL,
    id TEXT NOT NULL,
    ref_code TEXT NOT NULL DEFAULT '',
    account_scope TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL,
    PRIMARY KEY (table_name, id)
);
CREATE INDEX IF NOT EXISTS idx_wb_items_ref ON wb_items (table_name, ref_code);
CREATE INDEX IF NOT EXISTS idx_wb_items_scope ON wb_items (table_name, account_scope);
CREATE INDEX IF NOT EXISTS idx_wb_items_sort ON wb_items (table_name, sort_order);
"""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def db_path_for(root: Path) -> Path:
    return Path(root).expanduser().resolve() / DB_FILENAME


def open_conn(root: Path) -> sqlite3.Connection:
    dbp = db_path_for(root)
    dbp.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(dbp), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(CONTENT_SCHEMA_SQL)
    return conn


@contextlib.contextmanager
def connect(root: Path):
    conn = open_conn(root)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _safe_load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _item_id(row: Dict[str, Any], idx: int) -> str:
    val = str(row.get("id") or "").strip()
    if val:
        return val
    return f"__row_{idx}"


def migrate_json_if_needed(root: Path, table_files: Dict[str, str]) -> Dict[str, int]:
    """One-time atomic import from legacy JSON files into workbench.db if tables are empty."""
    root = Path(root).expanduser().resolve()
    migrated: Dict[str, int] = {}
    with connect(root) as conn:
        now = _now_iso()
        # config
        has_cfg = conn.execute("SELECT 1 FROM wb_kv WHERE key='config'").fetchone()
        if not has_cfg and (root / "config.json").is_file():
            cfg = _safe_load_json(root / "config.json", None)
            if isinstance(cfg, dict):
                conn.execute(
                    "INSERT OR REPLACE INTO wb_kv(key, value, updated_at) VALUES ('config', ?, ?)",
                    (json.dumps(cfg, ensure_ascii=False), now),
                )
                migrated["config"] = 1
        # tikhub_ledger
        has_led = conn.execute("SELECT 1 FROM wb_kv WHERE key='tikhub_ledger'").fetchone()
        if not has_led and (root / "tikhub_ledger.json").is_file():
            led = _safe_load_json(root / "tikhub_ledger.json", None)
            if isinstance(led, dict):
                conn.execute(
                    "INSERT OR REPLACE INTO wb_kv(key, value, updated_at) VALUES ('tikhub_ledger', ?, ?)",
                    (json.dumps(led, ensure_ascii=False), now),
                )
                migrated["tikhub_ledger"] = 1
        # content tables
        for tbl, fname in table_files.items():
            cnt = conn.execute("SELECT COUNT(*) FROM wb_items WHERE table_name=?", (tbl,)).fetchone()[0]
            fpath = root / fname
            if cnt == 0 and fpath.is_file():
                rows = _safe_load_json(fpath, [])
                if isinstance(rows, list) and rows:
                    _replace_table_in_conn(conn, tbl, rows, now)
                    migrated[tbl] = len(rows)
    return migrated


def _replace_table_in_conn(conn: sqlite3.Connection, table: str, rows: List[Dict[str, Any]], now: str) -> None:
    conn.execute("DELETE FROM wb_items WHERE table_name=?", (table,))
    params = []
    seen_ids = set()
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        rid = _item_id(row, idx)
        if rid in seen_ids:
            rid = f"{rid}__dup_{idx}"
        seen_ids.add(rid)
        params.append((
            table,
            rid,
            str(row.get("ref_code") or "").strip(),
            str(row.get("account_scope") or "").strip(),
            str(row.get("created_at") or "").strip(),
            str(row.get("updated_at") or now).strip(),
            idx,
            json.dumps(row, ensure_ascii=False),
        ))
    if params:
        conn.executemany(
            """INSERT OR REPLACE INTO wb_items
               (table_name, id, ref_code, account_scope, created_at, updated_at, sort_order, payload)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            params,
        )


def read_table(root: Path, table: str) -> List[Dict[str, Any]]:
    with connect(root) as conn:
        cur = conn.execute(
            "SELECT payload FROM wb_items WHERE table_name=? ORDER BY sort_order ASC",
            (table,),
        )
        out = []
        for r in cur.fetchall():
            try:
                obj = json.loads(r["payload"])
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
        return out


def write_table(root: Path, table: str, rows: List[Dict[str, Any]]) -> None:
    with connect(root) as conn:
        _replace_table_in_conn(conn, table, rows, _now_iso())


def read_kv(root: Path, key: str, default: Any = None) -> Any:
    with connect(root) as conn:
        row = conn.execute("SELECT value FROM wb_kv WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default


def write_kv(root: Path, key: str, value: Any) -> None:
    with connect(root) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO wb_kv(key, value, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(value, ensure_ascii=False), _now_iso()),
        )


def migrate_legacy_metrics_db(old_metrics_db: Path, target_unified_db: Path) -> Dict[str, int]:
    """Copy metrics tables from legacy metrics.db into unified workbench.db if not yet migrated."""
    counts: Dict[str, int] = {}
    if not old_metrics_db.is_file() or old_metrics_db.resolve() == target_unified_db.resolve():
        return counts
    metrics_tables = (
        "daily_totals",
        "account_daily",
        "videos",
        "video_daily_metrics",
        "snapshot_index",
        "fans_daily_net",
        "fans_eod",
    )
    target_unified_db.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(old_metrics_db), timeout=10.0)
    dst = sqlite3.connect(str(target_unified_db), timeout=15.0)
    try:
        dst.execute("PRAGMA journal_mode=WAL")
        dst.execute("PRAGMA busy_timeout=5000")
        existing = {r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        src_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for tbl in metrics_tables:
            if tbl not in src_tables:
                continue
            try:
                ddl_row = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
                if tbl not in existing and ddl_row and ddl_row[0]:
                    dst.execute(ddl_row[0])
                dst_cnt = dst.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
                if dst_cnt > 0:
                    continue
                src_cols = [d[0] for d in src.execute(f'SELECT * FROM "{tbl}" LIMIT 0').description]
                dst_cols = [r[1] for r in dst.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
                common_cols = [c for c in src_cols if c in dst_cols]
                if not common_cols:
                    continue
                col_list = ",".join(f'"{c}"' for c in common_cols)
                placeholders = ",".join("?" for _ in common_cols)
                rows = src.execute(f'SELECT {col_list} FROM "{tbl}"').fetchall()
                if not rows:
                    continue
                dst.executemany(f'INSERT OR REPLACE INTO "{tbl}" ({col_list}) VALUES ({placeholders})', rows)
                counts[tbl] = len(rows)
            except Exception as exc:
                print(f"[unified_db] skip legacy table {tbl}: {exc}")
        dst.commit()
    finally:
        src.close()
        dst.close()
    return counts


def stats(root: Path) -> Dict[str, Any]:
    dbp = db_path_for(root)
    if not dbp.is_file():
        return {"exists": False, "path": str(dbp)}
    with connect(root) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
        wb_counts = {
            r[0]: r[1]
            for r in conn.execute("SELECT table_name, COUNT(*) FROM wb_items GROUP BY table_name").fetchall()
        }
        kv_keys = [r[0] for r in conn.execute("SELECT key FROM wb_kv ORDER BY key").fetchall()]
    return {"exists": True, "path": str(dbp), "tables": tables, "wb_items": wb_counts, "wb_kv": kv_keys}
