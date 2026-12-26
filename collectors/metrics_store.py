#!/usr/bin/env python3
"""
Unified local + Git-friendly permanent metrics storage inside workbench.db (SQLite WAL).

Design:
- Local SQLite (`workbench.db`, WAL mode, Git-ignored): fast millisecond queries for
  unlimited multi-year daily totals, account summaries, per-video daily series,
  and frozen post-7d terminal records. Deterministically rebuildable at any time.
- Git-tracked durable truth files:
  1. `snapshots/YYYY-MM-DD.json.gz` (compact Gzip level-9 immutable raw API payloads)
  2. `snapshots/YYYY-MM-DD.analysis.json` (slimmed daily analysis referencing `frozen_refs`)
  3. `frozen_videos.jsonl` (once-ever frozen terminal 5-layer reports per closed video)
  4. `daily_history.jsonl` (append/upsert 1-line-per-day chronological time-series index)
  5. `video_registry.json` + `实验批台账.md` + `当前生产指令.md`
"""
from __future__ import annotations

import contextlib
import threading
import datetime
import fcntl
import gzip
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DATE_RAW_RE = re.compile(r"^(20\d{2}-\d{2}-\d{2})(?:-(morning))?\.json(\.gz)?$")
DATE_ANA_RE = re.compile(r"^(20\d{2}-\d{2}-\d{2})\.analysis\.json(\.gz)?$")


def _to_int(val: Any, default: int = 0) -> int:
    if val is None or val == "" or val == "-":
        return default
    try:
        return int(round(float(val)))
    except Exception:
        return default


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "" or val == "-":
        return None
    try:
        return float(val)
    except Exception:
        return None


def _vid_num(vid: Any) -> int:
    m = re.search(r"(\d+)$", str(vid or ""))
    return int(m.group(1)) if m else 0


_LOCK_STATE = threading.local()


@contextlib.contextmanager
def storage_lock(mdir: Path):
    lock_path = (mdir / ".metrics_store.lock").resolve()
    key = str(lock_path)
    depths = getattr(_LOCK_STATE, "depths", None)
    if depths is None:
        depths = {}
        _LOCK_STATE.depths = depths
    depth = depths.get(key, 0)
    if depth > 0:
        depths[key] = depth + 1
        try:
            yield
        finally:
            depths[key] = depth
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        depths[key] = 1
        try:
            yield
        finally:
            depths[key] = 0
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def load_json_auto(path: Path) -> Any:
    raw = path.read_bytes()
    if path.suffix == ".gz" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def save_json_atomic(path: Path, data: Any, indent: Optional[int] = 2) -> int:
    text = (
        json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
        if indent is not None
        else json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    raw = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return len(raw)


def save_json_gz_atomic(path: Path, data: Any, compresslevel: int = 9) -> Tuple[int, int, str]:
    raw_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=compresslevel, mtime=0)
    sha = hashlib.sha256(gz_bytes).hexdigest()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(gz_bytes)
    tmp.replace(path)
    return len(raw_bytes), len(gz_bytes), sha


def find_raw_snapshot_for_date(snap_dir: Path, date_str: str) -> Optional[Path]:
    for name in (f"{date_str}.json.gz", f"{date_str}.json"):
        p = snap_dir / name
        if p.is_file():
            return p
    return None


def list_raw_snapshots(snap_dir: Path, exclude: Optional[Path] = None) -> List[Path]:
    if not snap_dir.is_dir():
        return []
    ex_res = exclude.resolve() if exclude else None
    by_date: Dict[str, Path] = {}
    for p in snap_dir.iterdir():
        if not p.is_file():
            continue
        m = DATE_RAW_RE.match(p.name)
        if not m or m.group(2):  # skip -morning supplemental snapshots for T+1 baseline
            continue
        if ex_res and p.resolve() == ex_res:
            continue
        date_key = m.group(1)
        prev = by_date.get(date_key)
        # Prefer .json.gz over .json when both exist
        if prev is None or (p.suffix == ".gz" and prev.suffix != ".gz"):
            by_date[date_key] = p
    return [by_date[k] for k in sorted(by_date.keys(), reverse=True)]


def list_analysis_files(snap_dir: Path, exclude: Optional[Path] = None) -> List[Path]:
    if not snap_dir.is_dir():
        return []
    ex_res = exclude.resolve() if exclude else None
    by_date: Dict[str, Path] = {}
    for p in snap_dir.iterdir():
        if not p.is_file():
            continue
        m = DATE_ANA_RE.match(p.name)
        if not m:
            continue
        if ex_res and p.resolve() == ex_res:
            continue
        date_key = m.group(1)
        prev = by_date.get(date_key)
        if prev is None or p.suffix == ".json":
            by_date[date_key] = p
    return [by_date[k] for k in sorted(by_date.keys(), reverse=True)]


def read_jsonl_map(path: Path, key_field: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get(key_field):
            out[str(obj[key_field])] = obj
    return out


def write_jsonl_atomic(path: Path, items: Iterable[Dict[str, Any]]) -> None:
    lines = [json.dumps(it, ensure_ascii=False, separators=(",", ":")) for it in items]
    text = ("\n".join(lines) + "\n") if lines else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def load_frozen_map(mdir: Path, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Dict[str, Any]]:
    out = read_jsonl_map(mdir / "frozen_videos.jsonl", "id")
    if conn is not None:
        try:
            rows = conn.execute("SELECT video_id, final_json FROM videos WHERE is_frozen = 1 AND final_json IS NOT NULL").fetchall()
            for vid, raw in rows:
                if vid not in out and raw:
                    out[vid] = json.loads(raw)
        except Exception:
            pass
    return out


def hydrate_analysis(mdir: Path, analysis: Dict[str, Any], conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
    """Expand slim `frozen_refs` into full `videos` list without altering caller's historical order."""
    if not isinstance(analysis, dict):
        return analysis
    vids = list(analysis.get("videos") or [])
    refs = [str(x) for x in (analysis.get("frozen_refs") or []) if x]
    if not refs:
        return analysis
    frozen_map = load_frozen_map(mdir, conn=conn)
    have = {str(v.get("id")) for v in vids if isinstance(v, dict) and v.get("id")}
    hydrated: List[Dict[str, Any]] = list(vids)
    for rid in refs:
        if rid in have:
            continue
        rec = frozen_map.get(rid)
        if rec:
            hydrated.append(json.loads(json.dumps(rec, ensure_ascii=False)))
            have.add(rid)
    hydrated.sort(key=lambda r: _vid_num(r.get("id")))
    out = dict(analysis)
    out["videos"] = hydrated
    return out


def slim_analysis_copy(analysis: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Separate closed frozen video reports into once-ever records and keep daily JSON slim."""
    vids = analysis.get("videos") or []
    active: List[Dict[str, Any]] = []
    frozen_records: List[Dict[str, Any]] = []
    frozen_refs: List[str] = []
    for v in vids:
        if not isinstance(v, dict) or not v.get("id"):
            continue
        if v.get("window_closed"):
            frozen_refs.append(str(v["id"]))
            frozen_records.append(v)
        else:
            active.append(v)
    slim = dict(analysis)
    slim["videos"] = active
    if frozen_refs:
        slim["frozen_refs"] = frozen_refs
    else:
        slim.pop("frozen_refs", None)
    return slim, frozen_records


def db_path_for(mdir: Path) -> Path:
    return mdir / "workbench.db"


def open_db_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS daily_totals (
          date TEXT PRIMARY KEY,
          collected_at TEXT NOT NULL,
          mode TEXT NOT NULL,
          xhs_fans INTEGER DEFAULT 0,
          wx_fans INTEGER DEFAULT 0,
          dy_fans INTEGER DEFAULT 0,
          bili_fans INTEGER DEFAULT 0,
          total_fans INTEGER DEFAULT 0,
          delta_fans INTEGER DEFAULT 0,
          xhs_views INTEGER DEFAULT 0,
          wx_plays INTEGER DEFAULT 0,
          dy_plays INTEGER DEFAULT 0,
          bili_plays INTEGER DEFAULT 0,
          total_views INTEGER DEFAULT 0,
          active_videos_count INTEGER DEFAULT 0,
          alerts_count INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS account_daily (
          date TEXT NOT NULL,
          platform TEXT NOT NULL,
          collected_at TEXT NOT NULL,
          fans INTEGER,
          rise_fans_7d INTEGER,
          leave_fans_7d INTEGER,
          home_views_7d INTEGER,
          works_count INTEGER,
          total_plays INTEGER,
          summary_json TEXT NOT NULL,
          PRIMARY KEY (date, platform)
        );
        CREATE TABLE IF NOT EXISTS videos (
          video_id TEXT PRIMARY KEY,
          publish_date TEXT,
          title TEXT,
          template TEXT,
          benchmark TEXT,
          topic_category TEXT,
          format TEXT,
          eval_result TEXT,
          boss_prediction TEXT,
          xhs_id TEXT,
          wx_id TEXT,
          dy_id TEXT,
          bili_id TEXT,
          is_frozen INTEGER DEFAULT 0,
          frozen_at TEXT,
          final_json TEXT,
          updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS video_daily_metrics (
          date TEXT NOT NULL,
          video_id TEXT NOT NULL,
          platform TEXT NOT NULL,
          age_hours REAL,
          views INTEGER,
          likes INTEGER,
          favs INTEGER,
          comments INTEGER,
          shares INTEGER,
          coins INTEGER,
          ctr_pct REAL,
          exit2s_pct REAL,
          exit3s_pct REAL,
          finish5s_pct REAL,
          completion_rate_pct REAL,
          avg_sec REAL,
          social_spread_pct REAL,
          net_fans INTEGER,
          delta2s REAL,
          delta5s REAL,
          inter_beat_pct REAL,
          purity_grade TEXT,
          quadrant TEXT,
          metrics_json TEXT NOT NULL,
          PRIMARY KEY (date, video_id, platform)
        );
        CREATE TABLE IF NOT EXISTS snapshot_index (
          date TEXT PRIMARY KEY,
          collected_at TEXT NOT NULL,
          mode TEXT NOT NULL,
          raw_file TEXT NOT NULL,
          raw_bytes INTEGER DEFAULT 0,
          gz_bytes INTEGER DEFAULT 0,
          analysis_file TEXT NOT NULL,
          raw_sha256 TEXT
        );
        CREATE TABLE IF NOT EXISTS fans_daily_net (
          date TEXT NOT NULL,
          platform TEXT NOT NULL,
          net_fans INTEGER NOT NULL,
          source_date TEXT,
          PRIMARY KEY (date, platform)
        );
        CREATE TABLE IF NOT EXISTS fans_eod (
          date TEXT NOT NULL,
          platform TEXT NOT NULL,
          eod_fans INTEGER NOT NULL,
          source_date TEXT,
          PRIMARY KEY (date, platform)
        );
        CREATE INDEX IF NOT EXISTS idx_vdm_video_date ON video_daily_metrics(video_id, date);
        """
    )
    return conn


def _compute_history_row(date_str: str, analysis: Dict[str, Any], full_videos: List[Dict[str, Any]]) -> Dict[str, Any]:
    acc = analysis.get("account_summary") or {}
    xf = _to_int((acc.get("xhs") or {}).get("fans"), 0)
    wf = _to_int((acc.get("wx") or {}).get("fans"), 0)
    df = _to_int((acc.get("dy") or {}).get("fans"), 0)
    bf = _to_int((acc.get("bili") or {}).get("fans"), 0)
    tot = xf + wf + df + bf
    xv = sum(_to_int((v.get("xhs") or {}).get("views"), 0) for v in full_videos)
    wv = sum(_to_int((v.get("wx") or {}).get("plays"), 0) for v in full_videos)
    dv = sum(_to_int((v.get("dy") or {}).get("plays"), 0) for v in full_videos)
    bv = sum(_to_int((v.get("bili") or {}).get("plays"), 0) for v in full_videos)
    return {
        "date": date_str,
        "mmdd": date_str[5:],
        "collected_at": str(analysis.get("collected_at") or ""),
        "mode": str(analysis.get("mode") or "full"),
        "xhs_fans": xf,
        "wx_fans": wf,
        "dy_fans": df,
        "bili_fans": bf,
        "total_fans": tot,
        "delta_fans": 0,
        "xhs_views": xv,
        "wx_plays": wv,
        "dy_plays": dv,
        "bili_plays": bv,
        "total_views": xv + wv + dv + bv,
        "active_videos_count": sum(1 for v in full_videos if not v.get("window_closed")),
        "alerts_count": len(analysis.get("alerts") or []),
    }


def _recompute_daily_history_deltas(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = sorted(rows, key=lambda r: str(r.get("date") or ""))
    prev_tot: Optional[int] = None
    out: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        tot = _to_int(item.get("total_fans"), 0)
        item["delta_fans"] = (tot - prev_tot) if prev_tot is not None else 0
        prev_tot = tot
        out.append(item)
    return out


def _sync_registry_videos(conn: sqlite3.Connection, registry: Optional[Dict[str, Any]]) -> None:
    if not isinstance(registry, dict):
        return
    updated_at = str(registry.get("updated_at") or "")
    for v in registry.get("videos") or []:
        if not isinstance(v, dict) or not v.get("id"):
            continue
        pids = v.get("platform_ids") or {}
        conn.execute(
            """
            INSERT INTO videos (
              video_id, publish_date, title, template, benchmark, topic_category,
              format, eval_result, boss_prediction, xhs_id, wx_id, dy_id, bili_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
              publish_date=excluded.publish_date,
              title=excluded.title,
              template=excluded.template,
              benchmark=excluded.benchmark,
              topic_category=excluded.topic_category,
              format=excluded.format,
              eval_result=excluded.eval_result,
              boss_prediction=excluded.boss_prediction,
              xhs_id=excluded.xhs_id,
              wx_id=excluded.wx_id,
              dy_id=excluded.dy_id,
              bili_id=excluded.bili_id,
              updated_at=excluded.updated_at
            """,
            (
                v.get("id"),
                v.get("publish_date"),
                v.get("title"),
                v.get("template"),
                v.get("benchmark"),
                v.get("topic_category"),
                v.get("format"),
                v.get("eval_result"),
                v.get("boss_prediction"),
                pids.get("xhs"),
                pids.get("wx"),
                pids.get("dy"),
                pids.get("bili"),
                updated_at,
            ),
        )


def _extract_video_platform_row(date_str: str, v: Dict[str, Any], plat: str, pdata: Dict[str, Any]) -> Tuple[Any, ...]:
    age_h = _to_float(v.get("age_hours"))
    quad = str(v.get("quadrant") or "")
    views = likes = favs = comments = shares = coins = net_fans = None
    ctr = exit2 = exit3 = fin5 = comp = avg_s = spread = d2 = d5 = ibeat = None
    purity = None

    if plat == "xhs":
        views = _to_int(pdata.get("views"), 0)
        likes = _to_int(pdata.get("likes"), 0)
        favs = _to_int(pdata.get("favs"), 0)
        comments = _to_int(pdata.get("comments"), 0)
        shares = _to_int(pdata.get("shares"), 0)
        ctr = _to_float(pdata.get("ctr_pct"))
        exit2 = _to_float(pdata.get("exit2s_pct"))
        fin5 = _to_float(pdata.get("finish5s_pct"))
        comp = _to_float(pdata.get("finish_rate_pct"))
        avg_s = _to_float(pdata.get("avg_sec"))
        net_fans = _to_int(pdata.get("rise_fans"), 0) if pdata.get("rise_fans") is not None else None
        ibeat = _to_float(pdata.get("interaction_beat_pct"))
        deltas = ((pdata.get("trend") or {}).get("deltas")) or {}
        d2 = _to_float((deltas.get("2") or {}).get("delta"))
        d5 = _to_float((deltas.get("5") or {}).get("delta"))
        purity = ((pdata.get("portrait") or {}).get("grade")) or None
    elif plat == "wx":
        views = _to_int(pdata.get("plays"), 0)
        likes = _to_int(pdata.get("thumb_like"), 0)
        favs = _to_int(pdata.get("recommend_heart"), 0)
        comments = _to_int(pdata.get("comments"), 0)
        shares = _to_int(pdata.get("forwards"), 0)
        comp = _to_float(pdata.get("completion_rate_pct"))
        avg_s = _to_float(pdata.get("avg_sec"))
        spread = _to_float(pdata.get("social_spread_rate_pct"))
        net_fans = _to_int(pdata.get("follows"), 0)
    elif plat == "dy":
        views = _to_int(pdata.get("plays"), 0)
        likes = _to_int(pdata.get("likes"), 0)
        favs = _to_int(pdata.get("favs"), 0)
        comments = _to_int(pdata.get("comments"), 0)
        shares = _to_int(pdata.get("shares"), 0)
        exit2 = _to_float(pdata.get("exit2s_pct"))
        fin5 = _to_float(pdata.get("finish5s_pct"))
        comp = _to_float(pdata.get("completion_rate_pct"))
        avg_s = _to_float(pdata.get("avg_sec"))
        net_fans = _to_int(pdata.get("net_fans"), 0) if pdata.get("net_fans") is not None else None
    elif plat == "bili":
        views = _to_int(pdata.get("plays"), 0)
        likes = _to_int(pdata.get("likes"), 0)
        favs = _to_int(pdata.get("favs"), 0)
        coins = _to_int(pdata.get("coins"), 0)
        comments = _to_int(pdata.get("comments"), 0)
        shares = _to_int(pdata.get("shares"), 0)
        ctr = _to_float(pdata.get("ctr_pct"))
        exit3 = _to_float(pdata.get("exit3s_pct"))
        comp = _to_float(pdata.get("completion_rate_pct"))
        avg_s = _to_float(pdata.get("avg_sec"))
        net_fans = _to_int(pdata.get("net_fans"), 0) if pdata.get("net_fans") is not None else None

    return (
        date_str,
        str(v.get("id")),
        plat,
        age_h,
        views,
        likes,
        favs,
        comments,
        shares,
        coins,
        ctr,
        exit2,
        exit3,
        fin5,
        comp,
        avg_s,
        spread,
        net_fans,
        d2,
        d5,
        ibeat,
        purity,
        quad,
        json.dumps(pdata, ensure_ascii=False, separators=(",", ":")),
    )


def _write_day_to_conn(
    conn: sqlite3.Connection,
    date_str: str,
    full_analysis: Dict[str, Any],
    hrow: Dict[str, Any],
    raw_info: Optional[Dict[str, Any]] = None,
    analysis_rel: str = "",
) -> None:
    acc = full_analysis.get("account_summary") or {}
    collected_at = str(full_analysis.get("collected_at") or date_str)
    mode = str(full_analysis.get("mode") or "full")

    conn.execute(
        """
        INSERT INTO daily_totals (
          date, collected_at, mode, xhs_fans, wx_fans, dy_fans, bili_fans,
          total_fans, delta_fans, xhs_views, wx_plays, dy_plays, bili_plays,
          total_views, active_videos_count, alerts_count
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
          collected_at=excluded.collected_at,
          mode=excluded.mode,
          xhs_fans=excluded.xhs_fans,
          wx_fans=excluded.wx_fans,
          dy_fans=excluded.dy_fans,
          bili_fans=excluded.bili_fans,
          total_fans=excluded.total_fans,
          delta_fans=excluded.delta_fans,
          xhs_views=excluded.xhs_views,
          wx_plays=excluded.wx_plays,
          dy_plays=excluded.dy_plays,
          bili_plays=excluded.bili_plays,
          total_views=excluded.total_views,
          active_videos_count=excluded.active_videos_count,
          alerts_count=excluded.alerts_count
        """,
        (
            date_str,
            hrow["collected_at"],
            hrow["mode"],
            hrow["xhs_fans"],
            hrow["wx_fans"],
            hrow["dy_fans"],
            hrow["bili_fans"],
            hrow["total_fans"],
            hrow["delta_fans"],
            hrow["xhs_views"],
            hrow["wx_plays"],
            hrow["dy_plays"],
            hrow["bili_plays"],
            hrow["total_views"],
            hrow["active_videos_count"],
            hrow["alerts_count"],
        ),
    )

    plat_play_map = {
        "xhs": hrow["xhs_views"],
        "wx": hrow["wx_plays"],
        "dy": hrow["dy_plays"],
        "bili": hrow["bili_plays"],
    }
    for plat in ("xhs", "wx", "dy", "bili"):
        pa = acc.get(plat)
        if not isinstance(pa, dict):
            continue
        conn.execute(
            """
            INSERT INTO account_daily (
              date, platform, collected_at, fans, rise_fans_7d, leave_fans_7d,
              home_views_7d, works_count, total_plays, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, platform) DO UPDATE SET
              collected_at=excluded.collected_at,
              fans=excluded.fans,
              rise_fans_7d=excluded.rise_fans_7d,
              leave_fans_7d=excluded.leave_fans_7d,
              home_views_7d=excluded.home_views_7d,
              works_count=excluded.works_count,
              total_plays=excluded.total_plays,
              summary_json=excluded.summary_json
            """,
            (
                date_str,
                plat,
                collected_at,
                _to_int(pa.get("fans"), 0) if pa.get("fans") is not None else None,
                _to_int(pa.get("rise_fans_7d"), 0) if pa.get("rise_fans_7d") is not None else None,
                _to_int(pa.get("leave_fans_7d"), 0) if pa.get("leave_fans_7d") is not None else None,
                _to_int(pa.get("home_views_7d"), 0) if pa.get("home_views_7d") is not None else None,
                _to_int(pa.get("works_count"), 0) if pa.get("works_count") is not None else None,
                plat_play_map[plat],
                json.dumps(pa, ensure_ascii=False, separators=(",", ":")),
            ),
        )

    for v in full_analysis.get("videos") or []:
        if not isinstance(v, dict) or not v.get("id"):
            continue
        vid = str(v["id"])
        is_frozen = 1 if v.get("window_closed") else 0
        frozen_at = str(v.get("frozen_at") or "") if is_frozen else None
        final_json = json.dumps(v, ensure_ascii=False, separators=(",", ":")) if is_frozen else None
        conn.execute(
            """
            INSERT INTO videos (
              video_id, publish_date, title, template, benchmark, topic_category,
              is_frozen, frozen_at, final_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
              publish_date=COALESCE(excluded.publish_date, videos.publish_date),
              title=COALESCE(excluded.title, videos.title),
              template=COALESCE(excluded.template, videos.template),
              benchmark=COALESCE(excluded.benchmark, videos.benchmark),
              topic_category=COALESCE(excluded.topic_category, videos.topic_category),
              is_frozen=MAX(videos.is_frozen, excluded.is_frozen),
              frozen_at=COALESCE(videos.frozen_at, excluded.frozen_at),
              final_json=COALESCE(videos.final_json, excluded.final_json),
              updated_at=excluded.updated_at
            """,
            (
                vid,
                v.get("publish_date"),
                v.get("title"),
                v.get("template"),
                v.get("benchmark"),
                v.get("topic_category"),
                is_frozen,
                frozen_at,
                final_json,
                date_str,
            ),
        )
        # Active window videos get daily time-series rows; frozen videos keep their 7-day point frozen
        if not is_frozen:
            for plat in ("xhs", "wx", "dy", "bili"):
                pdata = v.get(plat)
                if not isinstance(pdata, dict):
                    continue
                row = _extract_video_platform_row(date_str, v, plat, pdata)
                conn.execute(
                    """
                    INSERT INTO video_daily_metrics (
                      date, video_id, platform, age_hours, views, likes, favs, comments,
                      shares, coins, ctr_pct, exit2s_pct, exit3s_pct, finish5s_pct,
                      completion_rate_pct, avg_sec, social_spread_pct, net_fans,
                      delta2s, delta5s, inter_beat_pct, purity_grade, quadrant, metrics_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(date, video_id, platform) DO UPDATE SET
                      age_hours=excluded.age_hours,
                      views=excluded.views,
                      likes=excluded.likes,
                      favs=excluded.favs,
                      comments=excluded.comments,
                      shares=excluded.shares,
                      coins=excluded.coins,
                      ctr_pct=excluded.ctr_pct,
                      exit2s_pct=excluded.exit2s_pct,
                      exit3s_pct=excluded.exit3s_pct,
                      finish5s_pct=excluded.finish5s_pct,
                      completion_rate_pct=excluded.completion_rate_pct,
                      avg_sec=excluded.avg_sec,
                      social_spread_pct=excluded.social_spread_pct,
                      net_fans=excluded.net_fans,
                      delta2s=excluded.delta2s,
                      delta5s=excluded.delta5s,
                      inter_beat_pct=excluded.inter_beat_pct,
                      purity_grade=excluded.purity_grade,
                      quadrant=excluded.quadrant,
                      metrics_json=excluded.metrics_json
                    """,
                    row,
                )

    if raw_info or analysis_rel:
        ri = raw_info or {}
        conn.execute(
            """
            INSERT INTO snapshot_index (
              date, collected_at, mode, raw_file, raw_bytes, gz_bytes, analysis_file, raw_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
              collected_at=excluded.collected_at,
              mode=excluded.mode,
              raw_file=excluded.raw_file,
              raw_bytes=excluded.raw_bytes,
              gz_bytes=excluded.gz_bytes,
              analysis_file=excluded.analysis_file,
              raw_sha256=excluded.raw_sha256
            """,
            (
                date_str,
                collected_at,
                mode,
                ri.get("raw_file") or "",
                _to_int(ri.get("raw_bytes"), 0),
                _to_int(ri.get("gz_bytes"), 0),
                analysis_rel,
                ri.get("sha256") or "",
            ),
        )


def _refresh_deltas_in_conn(conn: sqlite3.Connection) -> None:
    rows = [dict(r) for r in conn.execute("SELECT date, total_fans FROM daily_totals ORDER BY date ASC").fetchall()]
    prev: Optional[int] = None
    for r in rows:
        tot = _to_int(r.get("total_fans"), 0)
        d = (tot - prev) if prev is not None else 0
        prev = tot
        conn.execute("UPDATE daily_totals SET delta_fans = ? WHERE date = ?", (d, r["date"]))



FANS_NET_PLATFORMS = ("xhs", "wx", "dy", "bili")


def _date_from_ms(ms: Any) -> Optional[str]:
    try:
        v = float(ms)
        if v > 1e12:
            v /= 1000.0
        return datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d")
    except Exception:
        return None


def extract_daily_net_fans(raw: Dict[str, Any]) -> Dict[str, Dict[str, int]]:
    """Per-platform daily NET new fans (follow - unfollow) carried inside one raw snapshot.

    xhs: account_base.thirty.net_rise_fans_count_list (30 days) | dy: dashboard_fans_7d net_fans_cnt trends
    wx: fans_trend.netAdd (the 2 latest complete days) | bili: fans_stat_num (follow - unfollow of log_date)
    """
    out: Dict[str, Dict[str, int]] = {p: {} for p in FANS_NET_PLATFORMS}
    plats = (raw or {}).get("platforms") or {}
    collected = str((raw or {}).get("collected_at") or (raw or {}).get("date") or "")[:10]

    xhs = plats.get("xiaohongshu") or {}
    if xhs.get("status") == "ok":
        ab30 = (((xhs.get("account") or {}).get("account_base") or {}).get("thirty")) or {}
        for it in ab30.get("net_rise_fans_count_list") or []:
            d = _date_from_ms((it or {}).get("date"))
            if d and (it or {}).get("count") is not None:
                out["xhs"][d] = _to_int(it.get("count"), 0)

    wx = plats.get("wechat_channels") or {}
    if wx.get("status") == "ok" and collected:
        ft = ((wx.get("account") or {}).get("fans_trend")) or {}
        net = ft.get("netAdd")
        if isinstance(net, list) and net:
            try:
                base = datetime.date.fromisoformat(collected)
                n = len(net)
                for i, v in enumerate(net):
                    out["wx"][(base - datetime.timedelta(days=n - i)).isoformat()] = _to_int(v, 0)
            except Exception:
                pass

    dy = plats.get("douyin") or {}
    if dy.get("status") == "ok":
        metrics = ((dy.get("account") or {}).get("dashboard_fans_7d") or {}).get("metrics") or []
        for m in metrics:
            if (m or {}).get("english_metric_name") == "net_fans_cnt":
                for t in m.get("trends") or []:
                    ds = str((t or {}).get("date_time") or "")
                    if len(ds) == 8 and ds.isdigit() and t.get("value") is not None:
                        out["dy"][f"{ds[:4]}-{ds[4:6]}-{ds[6:]}"] = _to_int(t.get("value"), 0)

    bl = plats.get("bilibili") or {}
    if bl.get("status") == "ok":
        raw_fsn = ((bl.get("account") or {}).get("fans_stat_num"))
        fsn_items = []
        if isinstance(raw_fsn, list):
            fsn_items = [x for x in raw_fsn if isinstance(x, dict)]
        elif isinstance(raw_fsn, dict):
            nested = next((raw_fsn.get(k) for k in ("list", "result", "daily", "items", "stat_list") if isinstance(raw_fsn.get(k), list)), None)
            fsn_items = [x for x in nested if isinstance(x, dict)] if nested is not None else [raw_fsn]
        for fsn in fsn_items:
            ld = str(fsn.get("log_date") or "")
            if len(ld) == 8 and ld.isdigit() and ("follow" in fsn or "unfollow" in fsn):
                out["bili"][f"{ld[:4]}-{ld[4:6]}-{ld[6:]}"] = _to_int(fsn.get("follow"), 0) - _to_int(fsn.get("unfollow"), 0)
    return out


def extract_daily_eod_fans(raw: Dict[str, Any], bili_rule: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, int]]:
    """Extract authoritative end-of-day total fans reported by platform APIs (e.g. wx fans_trend.total, bili all_fans)."""
    out: Dict[str, Dict[str, int]] = {p: {} for p in FANS_NET_PLATFORMS}
    plats = (raw or {}).get("platforms") or {}
    collected = str((raw or {}).get("collected_at") or (raw or {}).get("date") or "")[:10]

    wx = plats.get("wechat_channels") or {}
    if wx.get("status") == "ok" and collected:
        ft = ((wx.get("account") or {}).get("fans_trend")) or {}
        totals = ft.get("total")
        if isinstance(totals, list) and totals:
            try:
                base = datetime.date.fromisoformat(collected)
                n = len(totals)
                for i, v in enumerate(totals):
                    if v is not None:
                        out["wx"][(base - datetime.timedelta(days=n - i)).isoformat()] = _to_int(v, 0)
            except Exception:
                pass

    bl = plats.get("bilibili") or {}
    if bl.get("status") == "ok":
        raw_fsn = ((bl.get("account") or {}).get("fans_stat_num"))
        fsn_items = []
        if isinstance(raw_fsn, list):
            fsn_items = [x for x in raw_fsn if isinstance(x, dict)]
        elif isinstance(raw_fsn, dict):
            nested = next((raw_fsn.get(k) for k in ("list", "result", "daily", "items", "stat_list") if isinstance(raw_fsn.get(k), list)), None)
            fsn_items = [x for x in nested if isinstance(x, dict)] if nested is not None else [raw_fsn]
        rule = bili_rule or {}
        offset = _to_int(rule.get("fans_offset"), 75)
        thresh = _to_int(rule.get("fans_full_threshold"), 1000)
        for fsn in fsn_items:
            ld = str(fsn.get("log_date") or "")
            if len(ld) == 8 and ld.isdigit() and fsn.get("all_fans") is not None:
                raw_f = _to_int(fsn.get("all_fans"), 0)
                out["bili"][f"{ld[:4]}-{ld[4:6]}-{ld[6:]}"] = raw_f if raw_f > thresh else max(0, raw_f - offset)
    return out


def _store_fans_net(
    conn: sqlite3.Connection,
    raw: Dict[str, Any],
    source_date: str,
    bili_rule: Optional[Dict[str, Any]] = None,
) -> None:
    for plat, series in extract_daily_net_fans(raw).items():
        for d, v in series.items():
            conn.execute(
                """
                INSERT INTO fans_daily_net (date, platform, net_fans, source_date) VALUES (?, ?, ?, ?)
                ON CONFLICT(date, platform) DO UPDATE SET net_fans=excluded.net_fans, source_date=excluded.source_date
                """,
                (d, plat, v, source_date),
            )
    for plat, series in extract_daily_eod_fans(raw, bili_rule=bili_rule).items():
        for d, v in series.items():
            conn.execute(
                """
                INSERT INTO fans_eod (date, platform, eod_fans, source_date) VALUES (?, ?, ?, ?)
                ON CONFLICT(date, platform) DO UPDATE SET eod_fans=excluded.eod_fans, source_date=excluded.source_date
                """,
                (d, plat, v, source_date),
            )


def _export_fans_net_jsonl(mdir: Path, conn: sqlite3.Connection) -> None:
    by_date: Dict[str, Dict[str, Any]] = {}
    for r in conn.execute("SELECT date, platform, net_fans FROM fans_daily_net ORDER BY date ASC").fetchall():
        by_date.setdefault(r["date"], {"date": r["date"]})[r["platform"]] = r["net_fans"]
    write_jsonl_atomic(mdir / "daily_fans_net.jsonl", [by_date[k] for k in sorted(by_date)])


def query_fans_net(mdir: Path, limit_days: int = 30, start_date: Optional[str] = None) -> List[Dict[str, Any]]:
    """Contiguous per-day net-new-fans rows (platform value None = that platform has no record that day)."""
    rows_map: Dict[str, Dict[str, Any]] = {}
    try:
        conn = _open_read_conn(mdir)
        try:
            for r in conn.execute("SELECT date, platform, net_fans FROM fans_daily_net").fetchall():
                rows_map.setdefault(r["date"], {})[r["platform"]] = r["net_fans"]
        finally:
            conn.close()
    except Exception:
        rows_map = {k: {p: v for p, v in obj.items() if p in FANS_NET_PLATFORMS} for k, obj in read_jsonl_map(mdir / "daily_fans_net.jsonl", "date").items()}
    if start_date:
        rows_map = {k: v for k, v in rows_map.items() if k >= start_date}
    if not rows_map:
        return []
    last = datetime.date.fromisoformat(max(rows_map))
    first_all = datetime.date.fromisoformat(min(rows_map))
    first = max(first_all, last - datetime.timedelta(days=max(1, limit_days) - 1))
    out: List[Dict[str, Any]] = []
    d = first
    while d <= last:
        ds = d.isoformat()
        r = rows_map.get(ds, {})
        item = {"date": ds, "mmdd": ds[5:]}
        item.update({p: r.get(p) for p in FANS_NET_PLATFORMS})
        item["total"] = sum(int(r.get(p) or 0) for p in FANS_NET_PLATFORMS)
        out.append(item)
        d += datetime.timedelta(days=1)
    return out


def _latest_real_account_row(
    conn: sqlite3.Connection, plat: str, cmp_op: str, bound_date: str
) -> Optional[sqlite3.Row]:
    rows = conn.execute(
        f"SELECT date, fans, collected_at, summary_json FROM account_daily WHERE platform=? AND date{cmp_op}? AND fans IS NOT NULL ORDER BY date DESC",
        (plat, bound_date),
    ).fetchall()
    for r in rows:
        try:
            sj = json.loads(r["summary_json"] or "{}")
            if isinstance(sj, dict) and sj.get("stale"):
                continue
        except Exception:
            pass
        return r
    return None


def _row_hour(row: sqlite3.Row) -> int:
    try:
        return int(str(row["collected_at"])[11:13])
    except Exception:
        return 23


def _infer_eod_fans_before_today(
    conn: sqlite3.Connection,
    plat: str,
    today: str,
    p_nets: Dict[str, int],
    p_eods: Dict[str, int],
) -> Tuple[Optional[str], Optional[int]]:
    """Reconstruct the most recent settled end-of-day (23:59) fan count strictly before `today`.

    Using chronological EOD chaining avoids double-counting late-evening (20:00-23:59) growth
    when yesterday's daily net-fans record subsequently settles.
    """
    rows = conn.execute(
        "SELECT date, fans, collected_at, summary_json FROM account_daily WHERE platform=? AND date<? AND fans IS NOT NULL ORDER BY date ASC",
        (plat, today),
    ).fetchall()
    acc_by_date: Dict[str, Tuple[int, int]] = {}
    for r in rows:
        try:
            sj = json.loads(r["summary_json"] or "{}")
            if isinstance(sj, dict) and sj.get("stale"):
                continue
        except Exception:
            pass
        acc_by_date[r["date"]] = (int(r["fans"]), _row_hour(r))

    all_dates = sorted({d for d in acc_by_date} | {d for d in p_nets if d < today} | {d for d in p_eods if d < today})
    eod_date: Optional[str] = None
    eod_val: Optional[int] = None
    for d in all_dates:
        if d in p_eods:
            eod_val = p_eods[d]
            eod_date = d
            continue
        if d in p_nets and eod_val is not None:
            net = p_nets[d]
            cand = eod_val + net
            if d in acc_by_date and net >= 0:
                cand = max(cand, acc_by_date[d][0])
            eod_val = cand
            eod_date = d
        elif d in acc_by_date:
            eod_val = acc_by_date[d][0]
            eod_date = d
    return eod_date, eod_val


def _compute_fan_growth_with_conn(
    conn: sqlite3.Connection,
    current: Dict[str, Any],
    today: str,
    start_date: Optional[str] = None,
) -> Dict[str, Any]:
    out = {"today": 0, "d7": 0, "d30": 0, "by_platform": {}}
    if not today:
        return out
    nets: Dict[str, Dict[str, int]] = {p: {} for p in FANS_NET_PLATFORMS}
    for r in conn.execute("SELECT date, platform, net_fans FROM fans_daily_net").fetchall():
        nets.setdefault(r["platform"], {})[r["date"]] = int(r["net_fans"])
    eods: Dict[str, Dict[str, int]] = {p: {} for p in FANS_NET_PLATFORMS}
    try:
        for r in conn.execute("SELECT date, platform, eod_fans FROM fans_eod").fetchall():
            eods.setdefault(r["platform"], {})[r["date"]] = int(r["eod_fans"])
    except Exception:
        pass
    today_d = datetime.date.fromisoformat(today)
    base_rows: Dict[str, Optional[sqlite3.Row]] = {}
    inc_total = 0
    for plat in FANS_NET_PLATFORMS:
        cur = current.get(plat)
        if cur is None:
            continue
        row = _latest_real_account_row(conn, plat, "<", today)
        base_rows[plat] = row
        p_nets = nets.get(plat, {})
        p_eods = eods.get(plat, {})
        eod_date, eod_val = _infer_eod_fans_before_today(conn, plat, today, p_nets, p_eods)
        inc = (int(cur) - eod_val) if eod_val is not None else 0
        out["by_platform"][plat] = inc
        inc_total += inc

    def window_total(days: int) -> int:
        lo = (today_d - datetime.timedelta(days=days - 1)).isoformat()
        if start_date and lo < start_date:
            lo = start_date
        total = 0
        for plat in FANS_NET_PLATFORMS:
            p_nets = nets.get(plat, {})
            settled_dates = [d for d in p_nets if lo <= d < today]
            settled_sum = sum(p_nets[d] for d in settled_dates)
            last_settled = max(settled_dates) if settled_dates else None
            cur = current.get(plat)
            b_row = base_rows.get(plat)
            if cur is not None and last_settled and b_row and b_row["date"] > last_settled:
                anchor = _latest_real_account_row(conn, plat, "<=", last_settled)
                if anchor:
                    a_date, a_fans = anchor["date"], int(anchor["fans"])
                    a_hour = _row_hour(anchor)
                    mid_settled = sum(
                        v for d, v in p_nets.items() if (d > a_date or (d == a_date and a_hour < 20)) and d <= last_settled
                    )
                    tail_inc = int(cur) - a_fans - mid_settled
                else:
                    tail_inc = out["by_platform"].get(plat, 0)
            else:
                tail_inc = out["by_platform"].get(plat, 0)
            total += settled_sum + tail_inc
        return total

    out["today"] = inc_total
    out["d7"] = window_total(7)
    out["d30"] = window_total(30)
    return out


def compute_fan_growth(mdir: Path, current: Dict[str, Any], today: str, start_date: Optional[str] = None) -> Dict[str, Any]:
    out = {"today": 0, "d7": 0, "d30": 0, "by_platform": {}}
    try:
        conn = _open_read_conn(mdir)
    except Exception:
        return out
    try:
        return _compute_fan_growth_with_conn(conn, current, today, start_date)
    finally:
        conn.close()


def query_overview_bundle(
    mdir: Path,
    current: Dict[str, Any],
    today: str,
    limit_days: int = 30,
    start_date: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Fetch history, fans_net, and fan_growth over ONE read-only SQLite connection."""
    conn = _open_read_conn(mdir)
    try:
        sql = "SELECT * FROM daily_totals ORDER BY date DESC"
        params: Tuple[Any, ...] = ()
        if limit_days and limit_days > 0:
            sql += " LIMIT ?"
            params = (int(limit_days),)
        try:
            h_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        except sqlite3.OperationalError:
            # Fresh unified workbench.db before metrics tables are initialized/populated
            return [], [], {"today": 0, "d7": 0, "d30": 0, "has_data": False}
        h_rows.reverse()
        history = [
            {
                "date": r["date"],
                "mmdd": r["date"][5:],
                "collected_at": r["collected_at"],
                "mode": r["mode"],
                "xhs_fans": _to_int(r["xhs_fans"]),
                "wx_fans": _to_int(r["wx_fans"]),
                "dy_fans": _to_int(r["dy_fans"]),
                "bili_fans": _to_int(r["bili_fans"]),
                "total_fans": _to_int(r["total_fans"]),
                "delta_fans": _to_int(r["delta_fans"]),
                "xhs_views": _to_int(r["xhs_views"]),
                "wx_plays": _to_int(r["wx_plays"]),
                "dy_plays": _to_int(r["dy_plays"]),
                "bili_plays": _to_int(r["bili_plays"]),
                "total_views": _to_int(r["total_views"]),
            }
            for r in h_rows
        ]
        rows_map: Dict[str, Dict[str, int]] = {}
        for r in conn.execute("SELECT date, platform, net_fans FROM fans_daily_net").fetchall():
            rows_map.setdefault(r["date"], {})[r["platform"]] = r["net_fans"]
        if start_date:
            rows_map = {k: v for k, v in rows_map.items() if k >= start_date}
        fans_net: List[Dict[str, Any]] = []
        if rows_map:
            last = datetime.date.fromisoformat(max(rows_map))
            first_all = datetime.date.fromisoformat(min(rows_map))
            first = max(first_all, last - datetime.timedelta(days=max(1, limit_days) - 1))
            d = first
            while d <= last:
                ds = d.isoformat()
                r = rows_map.get(ds, {})
                item = {"date": ds, "mmdd": ds[5:]}
                item.update({p: r.get(p) for p in FANS_NET_PLATFORMS})
                item["total"] = sum(int(r.get(p) or 0) for p in FANS_NET_PLATFORMS)
                fans_net.append(item)
                d += datetime.timedelta(days=1)
        growth = _compute_fan_growth_with_conn(conn, current, today, start_date)
        return history, fans_net, growth
    finally:
        conn.close()


def persist_daily_run(
    mdir: Path,
    analysis: Dict[str, Any],
    raw_path: Optional[Path] = None,
    analysis_path: Optional[Path] = None,
    registry: Optional[Dict[str, Any]] = None,
    raw_info: Optional[Dict[str, Any]] = None,
    raw_snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Atomically store slim analysis, frozen JSONL, daily history JSONL, and SQLite DB."""
    date_str = str(analysis.get("date") or "").strip()
    if not date_str:
        raise ValueError("analysis 缺少 date 字段")
    mode = str(analysis.get("mode") or "full").strip().lower()

    with storage_lock(mdir):
        conn = open_db(db_path_for(mdir))
        try:
            full_analysis = hydrate_analysis(mdir, analysis, conn=conn)
            slim_analysis, frozen_records = slim_analysis_copy(full_analysis)

            frozen_map = read_jsonl_map(mdir / "frozen_videos.jsonl", "id")
            for rec in frozen_records:
                vid = str(rec["id"])
                if vid not in frozen_map:
                    frozen_map[vid] = rec
            ordered_frozen = [frozen_map[k] for k in sorted(frozen_map.keys(), key=_vid_num)]
            write_jsonl_atomic(mdir / "frozen_videos.jsonl", ordered_frozen)

            if analysis_path is not None:
                save_json_atomic(analysis_path, slim_analysis, indent=2)

            existing_row = conn.execute("SELECT mode FROM daily_totals WHERE date = ?", (date_str,)).fetchone()
            skip_daily_overwrite = bool(mode == "morning" and existing_row and str(existing_row["mode"] or "") == "full")

            if not skip_daily_overwrite:
                h_map = read_jsonl_map(mdir / "daily_history.jsonl", "date")
                hrow = _compute_history_row(date_str, full_analysis, full_analysis.get("videos") or [])
                h_map[date_str] = hrow
                ordered_hist = _recompute_daily_history_deltas(list(h_map.values()))
                write_jsonl_atomic(mdir / "daily_history.jsonl", ordered_hist)
                synced_hrow = next((x for x in ordered_hist if x["date"] == date_str), hrow)
            else:
                ordered_hist = list(read_jsonl_map(mdir / "daily_history.jsonl", "date").values())
                synced_hrow = None

            if raw_info is None and raw_path is not None and raw_path.is_file():
                gz_b = raw_path.stat().st_size
                raw_info = {
                    "raw_file": str(raw_path.relative_to(mdir)) if raw_path.is_relative_to(mdir) else raw_path.name,
                    "raw_bytes": gz_b,
                    "gz_bytes": gz_b,
                    "sha256": hashlib.sha256(raw_path.read_bytes()).hexdigest(),
                }

            analysis_rel = ""
            if analysis_path is not None:
                analysis_rel = str(analysis_path.relative_to(mdir)) if analysis_path.is_relative_to(mdir) else analysis_path.name

            with conn:
                _sync_registry_videos(conn, registry)
                if synced_hrow is not None:
                    _write_day_to_conn(conn, date_str, full_analysis, synced_hrow, raw_info=raw_info, analysis_rel=analysis_rel)
                    _refresh_deltas_in_conn(conn)
                raw_obj = raw_snapshot
                if raw_obj is None and raw_path is not None and raw_path.is_file():
                    try:
                        raw_obj = load_json_auto(raw_path)
                    except Exception:
                        raw_obj = None
                if raw_obj is not None:
                    bili_rule = ((registry or {}).get("platform_rules") or {}).get("bili")
                    _store_fans_net(conn, raw_obj, date_str, bili_rule=bili_rule)
            _export_fans_net_jsonl(mdir, conn)
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            return {
                "date": date_str,
                "active_videos": len(slim_analysis.get("videos") or []),
                "frozen_total": len(ordered_frozen),
                "history_days": len(ordered_hist),
                "preserved_full": skip_daily_overwrite,
            }
        finally:
            conn.close()


def rebuild_db(mdir: Path, compress_raw: bool = False, slim_analyses: bool = False) -> Dict[str, Any]:
    """Rebuild metrics tables inside `workbench.db` (preserving content tables wb_items/wb_kv)."""
    snap_dir = mdir / "snapshots"
    reg_path = mdir / "video_registry.json"
    registry = load_json_auto(reg_path) if reg_path.is_file() else None

    with storage_lock(mdir):
        dbp = db_path_for(mdir)
        conn = open_db(dbp)
        # Drop ONLY metrics tables so unified content tables (wb_items, wb_kv) remain intact
        for _tbl in ("daily_totals", "account_daily", "videos", "video_daily_metrics", "snapshot_index", "fans_daily_net", "fans_eod"):
            conn.execute(f'DROP TABLE IF EXISTS "{_tbl}"')
        conn.commit()
        conn.close()

        conn = open_db(dbp)
        try:
            if compress_raw and snap_dir.is_dir():
                for raw_p in sorted(snap_dir.glob("20*.json")):
                    if raw_p.name.endswith(".analysis.json"):
                        continue
                    gz_p = raw_p.with_name(raw_p.name + ".gz")
                    if not gz_p.exists():
                        data = load_json_auto(raw_p)
                        save_json_gz_atomic(gz_p, data)

            frozen_map = read_jsonl_map(mdir / "frozen_videos.jsonl", "id")
            ana_files = sorted(list_analysis_files(snap_dir), key=lambda p: p.name)
            hist_rows: List[Dict[str, Any]] = []

            # Pass 1: collect any frozen records from legacy .analysis.json files + frozen_videos.jsonl
            parsed_analyses: List[Tuple[Path, Dict[str, Any]]] = []
            for ap in ana_files:
                ana = load_json_auto(ap)
                for v in ana.get("videos") or []:
                    if isinstance(v, dict) and v.get("id") and v.get("window_closed"):
                        frozen_map.setdefault(str(v["id"]), v)
                parsed_analyses.append((ap, ana))

            ordered_frozen = [frozen_map[k] for k in sorted(frozen_map.keys(), key=_vid_num)]
            write_jsonl_atomic(mdir / "frozen_videos.jsonl", ordered_frozen)

            with conn:
                _sync_registry_videos(conn, registry)
                for ap, ana in parsed_analyses:
                    date_str = str(ana.get("date") or ap.name[:10])
                    full_ana = hydrate_analysis(mdir, ana, conn=conn)
                    hrow = _compute_history_row(date_str, full_ana, full_ana.get("videos") or [])
                    hist_rows.append(hrow)

                    rp = find_raw_snapshot_for_date(snap_dir, date_str)
                    rinfo = None
                    if rp is not None and rp.is_file():
                        rbytes = rp.read_bytes()
                        rinfo = {
                            "raw_file": str(rp.relative_to(mdir)) if rp.is_relative_to(mdir) else rp.name,
                            "raw_bytes": len(rbytes),
                            "gz_bytes": len(rbytes) if rp.suffix == ".gz" else 0,
                            "sha256": hashlib.sha256(rbytes).hexdigest(),
                        }
                    arel = str(ap.relative_to(mdir)) if ap.is_relative_to(mdir) else ap.name
                    _write_day_to_conn(conn, date_str, full_ana, hrow, raw_info=rinfo, analysis_rel=arel)

                    if slim_analyses:
                        slim_ana, _ = slim_analysis_copy(full_ana)
                        save_json_atomic(ap, slim_ana, indent=2)

                _refresh_deltas_in_conn(conn)
                # Re-sync registry AFTER historical snapshots so edited metadata wins over stale snapshots.
                _sync_registry_videos(conn, registry)
                bili_rule = ((registry or {}).get("platform_rules") or {}).get("bili")
                for rp in reversed(list_raw_snapshots(snap_dir)):
                    try:
                        m = DATE_RAW_RE.match(rp.name)
                        _store_fans_net(conn, load_json_auto(rp), m.group(1) if m else rp.name[:10], bili_rule=bili_rule)
                    except Exception:
                        continue
            _export_fans_net_jsonl(mdir, conn)

            # Seed daily_history.jsonl merged with recomputed deltas
            h_map = read_jsonl_map(mdir / "daily_history.jsonl", "date")
            for hr in hist_rows:
                h_map[hr["date"]] = hr
            ordered_hist = _recompute_daily_history_deltas(list(h_map.values()))
            write_jsonl_atomic(mdir / "daily_history.jsonl", ordered_hist)
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            return verify_storage(mdir, conn=conn)
        finally:
            conn.close()


def ensure_db(mdir: Path) -> sqlite3.Connection:
    dbp = db_path_for(mdir)
    if not dbp.is_file() or dbp.stat().st_size == 0:
        with storage_lock(mdir):
            if not dbp.is_file() or dbp.stat().st_size == 0:
                rebuild_db(mdir)
    return open_db(dbp)


def _open_read_conn(mdir: Path) -> sqlite3.Connection:
    dbp = db_path_for(mdir)
    if not dbp.is_file() or dbp.stat().st_size == 0:
        conn = ensure_db(mdir)
        conn.close()
    return open_db_ro(dbp)


def query_history(mdir: Path, limit_days: int = 30) -> List[Dict[str, Any]]:
    try:
        conn = _open_read_conn(mdir)
        try:
            sql = "SELECT * FROM daily_totals ORDER BY date DESC"
            params: Tuple[Any, ...] = ()
            if limit_days and limit_days > 0:
                sql += " LIMIT ?"
                params = (int(limit_days),)
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            rows.reverse()
            return [
                {
                    "date": r["date"],
                    "mmdd": r["date"][5:],
                    "collected_at": r["collected_at"],
                    "mode": r["mode"],
                    "xhs_fans": _to_int(r["xhs_fans"]),
                    "wx_fans": _to_int(r["wx_fans"]),
                    "dy_fans": _to_int(r["dy_fans"]),
                    "bili_fans": _to_int(r["bili_fans"]),
                    "total_fans": _to_int(r["total_fans"]),
                    "delta_fans": _to_int(r["delta_fans"]),
                    "xhs_views": _to_int(r["xhs_views"]),
                    "wx_plays": _to_int(r["wx_plays"]),
                    "dy_plays": _to_int(r["dy_plays"]),
                    "bili_plays": _to_int(r["bili_plays"]),
                    "total_views": _to_int(r["total_views"]),
                }
                for r in rows
            ]
        finally:
            conn.close()
    except Exception:
        h_map = read_jsonl_map(mdir / "daily_history.jsonl", "date")
        ordered = _recompute_daily_history_deltas(list(h_map.values()))
        return ordered[-limit_days:] if (limit_days and limit_days > 0) else ordered


def query_video_timeseries(mdir: Path, video_id: str) -> List[Dict[str, Any]]:
    conn = _open_read_conn(mdir)
    try:
        rows = conn.execute(
            """
            SELECT date, platform, age_hours, views, likes, favs, comments, shares, coins,
                   ctr_pct, exit2s_pct, exit3s_pct, finish5s_pct, completion_rate_pct,
                   avg_sec, social_spread_pct, net_fans, delta2s, delta5s,
                   inter_beat_pct, purity_grade, quadrant
            FROM video_daily_metrics
            WHERE video_id = ?
            ORDER BY date ASC, platform ASC
            """,
            (video_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def verify_storage(mdir: Path, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
    own_conn = False
    if conn is None:
        conn = ensure_db(mdir)
        own_conn = True
    try:
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        totals = conn.execute("SELECT COUNT(*) FROM daily_totals").fetchone()[0]
        acc_cnt = conn.execute("SELECT COUNT(*) FROM account_daily").fetchone()[0]
        vids = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
        vdm = conn.execute("SELECT COUNT(*) FROM video_daily_metrics").fetchone()[0]
        idx = conn.execute("SELECT COUNT(*) FROM snapshot_index").fetchone()[0]
        dbp = db_path_for(mdir)
        return {
            "quick_check": qc,
            "db_bytes": dbp.stat().st_size if dbp.is_file() else 0,
            "daily_totals": totals,
            "account_daily": acc_cnt,
            "videos": vids,
            "video_daily_metrics": vdm,
            "snapshot_index": idx,
        }
    finally:
        if own_conn:
            conn.close()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Manage unified workbench.db metrics tables and compressed snapshots.")
    ap.add_argument("action", choices=["rebuild", "verify", "history", "fans-net"])
    ap.add_argument("--dir", default=str(Path(__file__).resolve().parent.parent))
    ap.add_argument("--compress-raw", action="store_true")
    ap.add_argument("--slim-analyses", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()
    target_dir = Path(args.dir).resolve()
    if args.action == "rebuild":
        res = rebuild_db(target_dir, compress_raw=args.compress_raw, slim_analyses=args.slim_analyses)
    elif args.action == "verify":
        res = verify_storage(target_dir)
    elif args.action == "fans-net":
        res = query_fans_net(target_dir, limit_days=args.days)
    else:
        res = query_history(target_dir, limit_days=args.days)
    print(json.dumps(res, ensure_ascii=False, indent=2))
