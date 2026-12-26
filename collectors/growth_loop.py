#!/usr/bin/env python3
"""Growth feedback loop for SelfMediaWorkbench:
1. Auto-updates 实验批台账.md Section 一 (M1-M5 summary) from video_registry.json + workbench.db.
2. Backfills outcome_stats onto topics.json, cases.json, and creators.json (non-destructive).
3. Ranks idle primary-scope cases into data/.ai/growth_picks.json (low-fan + save/like + recency) + sequel suggestions.
"""
import argparse
import datetime
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import os

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DATA_DIR = Path(os.environ["METRICS_DATA_DIR"]).resolve() if os.environ.get("METRICS_DATA_DIR") else SCRIPT_DIR.parent
PROJECT_DIR = Path(os.environ["WORKBENCH_WORKSPACE"]).resolve() if os.environ.get("WORKBENCH_WORKSPACE") else DATA_DIR.parent
WB_DATA_DIR = Path(os.environ["WORKBENCH_DATA_DIR"]).resolve() if os.environ.get("WORKBENCH_DATA_DIR") else (PROJECT_DIR / "data")
WB_APP_DIR = REPO_ROOT / "app"
if str(WB_APP_DIR) not in sys.path:
    sys.path.insert(0, str(WB_APP_DIR))

from library import atomic_json

CST = datetime.timezone(datetime.timedelta(hours=8))
START_MARKER = "<!-- AUTO-FORMAT-SUMMARY:START -->"
END_MARKER = "<!-- AUTO-FORMAT-SUMMARY:END -->"

FORMAT_META = [
    ("M1", "极简实拍＋字卡（停发抖音）"),
    ("M2", "真人快口播＋功能微剧场"),
    ("M3", "真人拆解＋贴图/原帖白卡"),
    ("M4", "真人录屏实操／商单样片"),
    ("M5", "AI 小成品／工作流快讲"),
]


def _vid_num(vid: str) -> int:
    m = re.search(r"(\d+)$", str(vid or ""))
    return int(m.group(1)) if m else 999


def _load_latest_metrics(mdir: Path) -> Dict[str, Dict[str, Any]]:
    dbp = mdir / "workbench.db"
    if not dbp.is_file():
        dbp = mdir / "metrics.db"
    if not dbp.is_file():
        return {}
    conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT m.*
            FROM video_daily_metrics m
            INNER JOIN (
                SELECT video_id, platform, MAX(date) AS max_d
                FROM video_daily_metrics
                GROUP BY video_id, platform
            ) t ON m.video_id = t.video_id AND m.platform = t.platform AND m.date = t.max_d
            """
        ).fetchall()
    finally:
        conn.close()

    by_vid: Dict[str, Dict[str, Any]] = defaultdict(lambda: {
        "views": 0, "likes": 0, "favs": 0, "shares": 0, "comments": 0, "fans": 0,
        "xhs_views": 0, "xhs_likes": 0, "xhs_favs": 0, "xhs_fans": 0, "xhs_ctr": None, "xhs_purity": "",
        "wx_plays": 0, "wx_fans": 0, "dy_plays": 0, "dy_fans": 0, "bili_plays": 0,
        "platforms": {},
    })
    for r in rows:
        vid = r["video_id"]
        plat = r["platform"]
        d = by_vid[vid]
        views = int(r["views"] or 0)
        likes = int(r["likes"] or 0)
        favs = int(r["favs"] or 0)
        shares = int(r["shares"] or 0)
        comments = int(r["comments"] or 0)
        fans = int(r["net_fans"] or 0)
        d["views"] += views
        d["likes"] += likes
        d["favs"] += favs
        d["shares"] += shares
        d["comments"] += comments
        d["fans"] += fans
        d["platforms"][plat] = {"views": views, "likes": likes, "favs": favs, "fans": fans, "date": r["date"]}
        if plat == "xhs":
            d["xhs_views"] = views
            d["xhs_likes"] = likes
            d["xhs_favs"] = favs
            d["xhs_fans"] = fans
            d["xhs_ctr"] = r["ctr_pct"]
            d["xhs_purity"] = str(r["purity_grade"] or "")
        elif plat == "wx":
            d["wx_plays"] = views
            d["wx_fans"] = fans
        elif plat == "dy":
            d["dy_plays"] = views
            d["dy_fans"] = fans
        elif plat == "bili":
            d["bili_plays"] = views
    # Derived KPIs aligned to north star (高纯精准涨粉 + 藏赞比 + 爆款率)
    for vid, d in by_vid.items():
        d["fans_per_1k"] = round(d["fans"] * 1000.0 / max(1, d["views"]), 2) if d["views"] > 0 else 0.0
        d["save_like_ratio"] = round(d["xhs_favs"] / max(1, d["xhs_likes"]), 2) if d["xhs_likes"] > 0 else None
        best_p, best_v = "", 0
        for p, pv in d["platforms"].items():
            if pv["views"] > best_v:
                best_p, best_v = p, pv["views"]
        d["best_plat"] = best_p
    return dict(by_vid)


def _render_format_table(reg: Dict[str, Any], metrics_by_vid: Dict[str, Dict[str, Any]]) -> str:
    buckets: Dict[str, List[Tuple[str, Dict[str, Any]]]] = defaultdict(list)
    for v in reg.get("videos") or []:
        vid = str(v.get("id") or "")
        tpl = str(v.get("template") or "待标注").strip()
        if not vid:
            continue
        m = metrics_by_vid.get(vid)
        if m:
            buckets[tpl].append((vid, m))

    lines = [
        START_MARKER,
        f"> *自动刷新于 {datetime.datetime.now(CST).strftime('%Y-%m-%d %H:%M')}（真源：`video_registry.json` + `workbench.db`）*",
        "",
        "| 形态编号 | 画面形态名称 | 已发条数 | 过线条数（小红书≥200赞） | 平均跨端赞藏 | 平均千播涨粉 | 高纯占比 | 已归档期次 |",
        "|---|---|:---:|:---:|:---:|:---:|:---:|---|",
    ]
    for code, name in FORMAT_META:
        entries = sorted(buckets.get(code, []), key=lambda x: _vid_num(x[0]))
        if not entries:
            lines.append(f"| **{code}** | {name} | 0 | 0 | — | — | — | 待测 |")
            continue
        n = len(entries)
        pass_n = sum(1 for _, m in entries if m["xhs_likes"] >= 200)
        avg_lf = round(sum(m["likes"] + m["favs"] for _, m in entries) / n, 1)
        avg_f1k = round(sum(m["fans_per_1k"] for _, m in entries) / n, 2)
        with_pur = [m for _, m in entries if m["xhs_purity"]]
        pure_n = sum(1 for m in with_pur if "高纯" in m["xhs_purity"])
        pur_str = f"{pure_n}/{len(with_pur)}" if with_pur else "待回算"
        vids_str = "、".join(vid for vid, _ in entries)
        lines.append(f"| **{code}** | {name} | {n} | {pass_n} | {avg_lf} | {avg_f1k} | {pur_str} | {vids_str} |")
    lines.append(END_MARKER)
    return "\n".join(lines)


def _update_ledger_format_section(ledger_path: Path, table_md: str) -> bool:
    if not ledger_path.is_file():
        return False
    txt = ledger_path.read_text(encoding="utf-8")
    if START_MARKER in txt and END_MARKER in txt:
        new_txt = re.sub(
            re.escape(START_MARKER) + r"[\s\S]*?" + re.escape(END_MARKER),
            lambda _m: table_md,
            txt,
            count=1,
        )
    else:
        # Insert directly under Section 一 heading if markers not yet present
        pat = re.compile(r"(##\s*一、[^\n]*\n\n)(?:\|[\s\S]*?(?=\n\n>|\n\n---))")
        if not pat.search(txt):
            return False
        new_txt = pat.sub(lambda m: m.group(1) + table_md, txt, count=1)
    if new_txt == txt:
        return False
    tmp = ledger_path.with_suffix(".md.tmp")
    tmp.write_text(new_txt, encoding="utf-8")
    tmp.replace(ledger_path)
    return True


def _backfill_wb_outcomes(wb_data: Path, metrics_by_vid: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    """Backfill outcome_stats onto topics.json, cases.json, creators.json using Store lock."""
    stats = {"topics_updated": 0, "cases_updated": 0, "creators_updated": 0}
    if not (wb_data / "config.json").is_file():
        return stats
    from store import Store

    st = Store(wb_data)
    case_outcomes: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    def _upd_topics(items):
        changed = 0
        for t in items:
            eid = str(t.get("episode_id") or "").strip()
            if not eid or eid not in metrics_by_vid:
                continue
            m = metrics_by_vid[eid]
            snap = {
                "video_id": eid,
                "views": m["views"],
                "fans": m["fans"],
                "fans_per_1k": m["fans_per_1k"],
                "xhs_views": m["xhs_views"],
                "xhs_favs": m["xhs_favs"],
                "save_like_ratio": m["save_like_ratio"],
                "xhs_purity": m["xhs_purity"],
                "best_plat": m["best_plat"],
            }
            if t.get("outcome_stats") != snap:
                t["outcome_stats"] = snap
                changed += 1
            for cid in t.get("references") or []:
                if cid:
                    case_outcomes[str(cid)].append(snap)
        stats["topics_updated"] = changed
        return (items if changed else None), changed

    st.mutate("topics", _upd_topics)

    creator_outcomes: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    def _upd_cases(items):
        changed = 0
        for c in items:
            cid = str(c.get("id") or "")
            outs = case_outcomes.get(cid)
            if not outs:
                continue
            # Preserve per-episode list deduped by video_id
            dedup = {o["video_id"]: o for o in outs}
            val = [dedup[k] for k in sorted(dedup.keys(), key=_vid_num)]
            if c.get("outcome_stats") != val:
                c["outcome_stats"] = val
                changed += 1
            au = str(c.get("author") or "").strip()
            if au:
                creator_outcomes[au].extend(val)
        stats["cases_updated"] = changed
        return (items if changed else None), changed

    st.mutate("materials", _upd_cases)

    def _upd_creators(items):
        changed = 0
        for cr in items:
            nm = str(cr.get("name") or "").strip()
            outs = creator_outcomes.get(nm)
            if not outs:
                continue
            dedup = {o["video_id"]: o for o in outs}
            vals = list(dedup.values())
            pure_cnt = sum(1 for o in vals if "高纯" in (o.get("xhs_purity") or ""))
            agg = {
                "episodes": sorted(dedup.keys(), key=_vid_num),
                "avg_views": round(sum(o["views"] for o in vals) / len(vals)),
                "avg_fans_per_1k": round(sum(o["fans_per_1k"] for o in vals) / len(vals), 2),
                "total_fans": sum(o["fans"] for o in vals),
                "high_purity_ratio": f"{pure_cnt}/{len(vals)}",
            }
            if cr.get("outcome_stats") != agg:
                cr["outcome_stats"] = agg
                changed += 1
        stats["creators_updated"] = changed
        return (items if changed else None), changed

    st.mutate("creators", _upd_creators)
    return stats


def _build_growth_picks(wb_data: Path, reg: Dict[str, Any], metrics_by_vid: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    cases_p = wb_data / "cases.json"
    topics_p = wb_data / "topics.json"
    if not cases_p.is_file():
        return {"generated_at": "", "idle_picks": [], "missing_fans_count": 0, "sequels": []}

    cases = json.loads(cases_p.read_text(encoding="utf-8"))
    topics = json.loads(topics_p.read_text(encoding="utf-8")) if topics_p.is_file() else []
    used_case_ids = {str(r) for t in topics for r in (t.get("references") or []) if r}
    now_dt = datetime.datetime.now(CST)

    idle_picks: List[Dict[str, Any]] = []
    missing_fans_ids: List[str] = []
    primary_scope = None
    cfg_path = wb_data / "config.json"
    if cfg_path.is_file():
        try:
            scopes = json.loads(cfg_path.read_text(encoding="utf-8")).get("scopes") or []
            if scopes:
                primary_scope = str(scopes[0])
        except Exception:
            pass
    for c in cases:
        if primary_scope and c.get("account_scope") and c.get("account_scope") != primary_scope:
            continue
        cid = str(c.get("id") or "")
        if not cid or cid in used_case_ids:
            continue
        met = c.get("metrics") or {}
        likes = int(met.get("likes") or 0)
        saves = int(met.get("saves") or 0)
        sl_ratio = round(saves / max(1, likes), 2) if likes > 0 else 0.0
        afans = c.get("author_fans")
        afans_int = int(afans) if isinstance(afans, (int, float)) and afans > 0 else None
        if afans_int is None:
            missing_fans_ids.append(c.get("ref_code") or cid)
        is_low_fan = bool(afans_int is not None and afans_int <= 10000)

        age_days = None
        pub = str(c.get("published_at") or "").strip()
        if pub:
            try:
                pdt = datetime.datetime.fromisoformat(pub[:10])
                age_days = max(0, (now_dt.date() - pdt.date()).days)
            except ValueError:
                pass
        dur = float(c.get("duration_sec") or 0.0)
        # Transparent objective criteria tags (no opaque black-box scoring)
        hits = []
        if is_low_fan:
            hits.append("low_fan<=10k")
        if sl_ratio >= 1.0:
            hits.append("save>=like")
        if likes >= 500:
            hits.append("likes>=500")
        if age_days is not None and age_days <= 60:
            hits.append("recent<=60d")
        if 15 <= dur <= 180:
            hits.append("demo_len")

        idle_picks.append({
            "id": cid,
            "ref_code": c.get("ref_code") or cid,
            "title": str(c.get("title") or "")[:80],
            "author": str(c.get("author") or ""),
            "author_fans": afans_int,
            "likes": likes,
            "saves": saves,
            "save_like_ratio": sl_ratio,
            "duration_sec": dur,
            "age_days": age_days,
            "criteria_hits": hits,
            "hits_count": len(hits),
            "url": c.get("url") or "",
        })

    idle_picks.sort(key=lambda x: (x["hits_count"], x["save_like_ratio"], x["likes"]), reverse=True)

    # Sequel suggestions strictly from measured top fan/view winners
    titles = {str(v.get("id")): str(v.get("title") or "") for v in reg.get("videos") or []}
    sequels = []
    for vid, m in sorted(metrics_by_vid.items(), key=lambda kv: (kv[1]["fans"], kv[1]["views"]), reverse=True)[:3]:
        if m["views"] >= 1000 or m["fans"] >= 10:
            sequels.append({
                "video_id": vid,
                "title": titles.get(vid, vid),
                "views": m["views"],
                "fans": m["fans"],
                "fans_per_1k": m["fans_per_1k"],
                "save_like_ratio": m["save_like_ratio"],
                "xhs_purity": m["xhs_purity"],
                "next_step": "拆成同切口第 2/3 集或单工具深挖保姆教程（结尾补进主页钩子）",
            })

    return {
        "generated_at": now_dt.isoformat(timespec="seconds"),
        "idle_ai_total": len(idle_picks),
        "missing_fans_count": len(missing_fans_ids),
        "missing_fans_refs": missing_fans_ids[:40],
        "top_picks": idle_picks[:15],
        "sequels": sequels,
    }


def sync_all(mdir: Path = DATA_DIR, wb_data: Path = WB_DATA_DIR) -> Dict[str, Any]:
    reg_p = mdir / "video_registry.json"
    reg = json.loads(reg_p.read_text(encoding="utf-8")) if reg_p.is_file() else {"videos": []}
    metrics_by_vid = _load_latest_metrics(mdir)
    table_md = _render_format_table(reg, metrics_by_vid)
    ledger_updated = _update_ledger_format_section(mdir / "实验批台账.md", table_md)
    wb_stats = _backfill_wb_outcomes(wb_data, metrics_by_vid)
    picks = _build_growth_picks(wb_data, reg, metrics_by_vid)
    picks_path = wb_data / ".ai" / "growth_picks.json"
    atomic_json(picks_path, picks)
    return {
        "ledger_format_updated": ledger_updated,
        "wb_outcomes": wb_stats,
        "idle_ai_total": picks["idle_ai_total"],
        "missing_fans_count": picks["missing_fans_count"],
        "top_picks_count": len(picks["top_picks"]),
        "sequels_count": len(picks["sequels"]),
        "picks_file": str(picks_path),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--metrics-dir", default=str(DATA_DIR))
    p.add_argument("--wb-data", default=str(WB_DATA_DIR))
    args = p.parse_args()
    res = sync_all(Path(args.metrics_dir), Path(args.wb_data))
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
